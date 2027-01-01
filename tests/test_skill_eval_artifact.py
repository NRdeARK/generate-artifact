import contextlib
import copy
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "skill-eval-artifact"
SAMPLE = SKILL / "examples" / "sample-skill-eval"
SCRIPT = SKILL / "scripts" / "skill_eval_sync.py"
sys.path.insert(0, str(SKILL / "scripts"))

import skill_eval_sync as se  # noqa: E402


def run(*argv):
    import logging
    out, err = io.StringIO(), io.StringIO()
    handler = logging.StreamHandler(err)  # basicConfig binds the first stderr only, so capture logs explicitly
    handler.setFormatter(logging.Formatter("%(message)s"))
    se.log.addHandler(handler)
    try:
        with contextlib.redirect_stdout(out):
            code = se.main(list(argv))
    finally:
        se.log.removeHandler(handler)
    return code, out.getvalue(), err.getvalue()


def sample():
    return json.loads((SAMPLE / "skill-eval.json").read_text(encoding="utf-8"))


class Workspace:
    """A temp copy of the sample so tests can edit it."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(SAMPLE, self.tmp / "ws")
        self.root = self.tmp / "ws"
        self.json = self.root / "skill-eval.json"
        return self

    def write(self, data):
        self.json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def __exit__(self, *exc):
        shutil.rmtree(self.tmp, ignore_errors=True)


def codes(data, root=SAMPLE, **kw):
    return {f.code: f for f in se.validate_result(data, root, **kw)}


class ValidateTests(unittest.TestCase):
    def test_sample_is_clean_in_strict_mode(self):
        code, _, err = run("validate", str(SAMPLE / "skill-eval.json"), "--strict")
        self.assertEqual(code, 0, err)
        self.assertIn("0 error(s), 0 warning(s)", err)

    def test_wrong_schema_id_is_an_error(self):
        d = sample()
        d["schema"] = "skill-eval/1"
        self.assertIn("schema", codes(d))

    def test_arm_order_is_reference_then_new(self):
        d = sample()
        d["arms"].reverse()
        self.assertIn("arm-order", codes(d))
        d = sample()
        d["reference"] = "old"  # arms still say none
        d["reference_reason"] = None
        self.assertIn("arm-order", codes(d))

    def test_old_reference_arm_order_is_accepted(self):
        d = sample()
        d["reference"], d["reference_reason"] = "old", None
        d["arms"][0]["arm"] = "old"
        for case in d["evals"]:
            for v in case["variants"].values():
                v["old"] = v.pop("none")
        for r in d["runs"]:
            if r["arm"] == "none":
                r["arm"] = "old"
        self.assertNotIn("arm-order", codes(d))
        self.assertEqual([f for f in se.validate_result(d, SAMPLE) if f.severity == "error"], [])

    def test_reference_differing_from_default_needs_a_reason(self):
        d = sample()  # mode update, reference none
        d["reference_reason"] = None
        self.assertIn("reference-reason", codes(d))

    def test_mode_new_with_reference_none_needs_no_reason(self):
        d = sample()
        d["skill"]["mode"], d["reference_reason"] = "new", None
        self.assertEqual([f for f in se.validate_result(d, SAMPLE) if f.severity == "error"], [])

    def test_update_without_a_regression_case_warns(self):
        d = sample()
        for case in d["evals"]:
            case["regression"] = False
        self.assertEqual(codes(d)["regression-case"].severity, "warning")

    def test_bad_gate_verdict_and_bad_cell_are_errors(self):
        d = sample()
        d["gate"]["verdict"] = "maybe"
        d["evals"][0]["variants"]["full"]["new"] = "ok"
        found = codes(d)
        self.assertIn("gate-verdict", found)
        self.assertIn("variant-cell", found)

    def test_run_must_reference_known_case_arm_and_variant_number(self):
        d = sample()
        d["runs"][0]["eval_id"] = 99
        d["runs"][1]["run"] = 3  # short is run 2
        d["runs"][2]["arm"] = "old"
        self.assertEqual(sum(f.code == "run-ref" for f in se.validate_result(d, SAMPLE)), 3)

    def test_errored_count_mismatch_warns(self):
        d = sample()
        d["arms"][0]["errored_runs"] = 0
        self.assertIn("errored-count", codes(d))

    def test_missing_file_exits_2(self):
        code, _, err = run("validate", str(SAMPLE / "nope.json"))
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)

    def test_invalid_json_exits_2(self):
        with Workspace() as ws:
            ws.json.write_text("{ not json", encoding="utf-8")
            self.assertEqual(run("validate", str(ws.json))[0], 2)


class GateFidelityTests(unittest.TestCase):
    """The page shows the supplied verdict; it never recomputes one."""

    def render(self, mutate):
        d = sample()
        mutate(d)
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "out.html"
            code, _, err = run("render", str(ws.json), "-o", str(out))
            self.assertEqual(code, 0, err)
            return out.read_text(encoding="utf-8")

    def test_block_is_red_with_marker_class_and_lists_blocked_by_and_reasons(self):
        page = self.render(lambda d: None)
        self.assertIn('class="badge st-block"', page)
        self.assertIn("se-gate-block", page)
        self.assertIn("Not ready to ship", page)
        self.assertIn("handles scanned pages", page)
        self.assertIn("the full prompt", page)

    def test_inconclusive_is_shown_unchanged_even_when_a_variant_failed(self):
        def mutate(d):
            d["gate"] = {"verdict": "inconclusive", "blocked_by": [], "reasons": ["new arm eval 2 thai_typo errored"]}
            d["evals"][1]["variants"]["thai_typo"]["new"] = "error"
        page = self.render(mutate)
        self.assertIn("se-gate-inconclusive", page)
        self.assertIn("st-inconclusive", page)
        self.assertNotIn("se-gate-block", page)
        self.assertIn("errored-runs", page)  # errored runs section still present

    def test_pass_is_shown_as_supplied(self):
        def mutate(d):
            d["gate"] = {"verdict": "pass", "blocked_by": [], "reasons": ["all pass"]}
        page = self.render(mutate)
        self.assertIn("se-gate-pass", page)
        self.assertIn("st-pass", page)

    def test_inconsistent_pass_warns_but_is_not_rewritten(self):
        d = sample()
        d["gate"] = {"verdict": "pass", "blocked_by": [], "reasons": []}
        self.assertEqual(codes(d)["gate-inconsistent"].severity, "warning")


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.out = cls.tmp / "page.html"
        code, _, err = run("render", str(SAMPLE / "skill-eval.json"), "-o", str(cls.out))
        assert code == 0, err
        cls.page = cls.out.read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_top_card_shows_skill_mode_goal_reference_and_models(self):
        for text in ("pdf-summary", "update", "Prove the update keeps", "none (no skill)", "adds a whole new capability",
                     "haiku", "sonnet", "2026-11-23T09:30:00Z"):
            self.assertIn(text, self.page)

    def test_arm_rows_follow_arms_order(self):
        table = self.page.split('class="tblset tblset-se-arms"')[1].split("tbl-flip")[0]
        self.assertLess(table.index("No skill (baseline)"), table.index("New version"))
        self.assertIn("5/6", table)
        self.assertIn("2/6", table)

    def test_matrix_has_each_case_variant_and_regression_badge(self):
        matrix = self.page.split('class="tblset tblset-se-matrix"')[1]
        for text in ("handles scanned pages", "keeps the basic summary format", "regression", "Thai with typos", 'class="se-pairs"'):
            self.assertIn(text, matrix)

    def test_passing_runs_and_all_pass_cases_collapse_by_default(self):
        case1 = self.page.split('id="case-1"')[1].split('id="case-2"')[0]
        self.assertTrue(case1.startswith(" open>"), "case with failures starts expanded")
        self.assertIn('<details class="se-run" open>', case1, "failing run starts expanded")
        self.assertIn('<details class="se-run">', case1, "passing run starts collapsed")
        d = sample()
        for r in d["runs"]:
            if r["eval_id"] == 2:
                r["status"], r["error"], r["passed"], r["total"], r["pass_rate"] = "graded", None, 3, 3, 1.0
        d["arms"][0]["errored_runs"] = 0
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn('id="case-2">', page, "all-pass case starts collapsed")
        self.assertNotIn('id="case-2" open>', page)

    def test_status_chips_carry_non_color_classes(self):
        for cls in ("st-pass", "st-block", "st-concern", "st-inconclusive"):
            self.assertIn(cls, self.page)

    def test_errored_runs_section_lists_the_error(self):
        self.assertIn('id="errored-runs"', self.page)
        self.assertIn("claude CLI timed out", self.page)

    def test_no_errored_section_without_errors(self):
        d = sample()
        d["runs"] = [r for r in d["runs"] if r["status"] != "error"]
        d["arms"][0]["errored_runs"] = 0
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            self.assertNotIn('id="errored-runs"', out.read_text(encoding="utf-8"))

    def test_errored_section_shown_for_non_null_error_even_if_status_graded(self):
        d = sample()
        d["runs"] = [r for r in d["runs"] if r["status"] != "error"]
        d["runs"][0]["error"] = "late failure"
        d["arms"][0]["errored_runs"] = 1 if d["runs"][0]["arm"] == "none" else 0
        d["arms"][1]["errored_runs"] = 1 if d["runs"][0]["arm"] == "new" else 0
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            self.assertIn("late failure", out.read_text(encoding="utf-8"))

    def test_notes_card_is_rendered(self):
        self.assertIn("OCR step is skipped when the task text is long", self.page)

    def test_local_render_inlines_fonts_and_creates_no_fonts_dir(self):
        with Workspace() as ws:
            out_dir = ws.root / "out-local"
            out = out_dir / "skill-eval.html"
            code, _stdout, stderr = run("render", str(ws.json), "-o", str(out), "--fonts", "local")
            self.assertEqual(code, 0, stderr)
            self.assertEqual([p.name for p in out_dir.iterdir()], ["skill-eval.html"])
            self.assertFalse((out_dir / "fonts").exists())
            text = out.read_text(encoding="utf-8")
            self.assertIn("data:font/woff2;base64,", text)
            self.assertNotIn('url("fonts/', text)

    def test_empty_notes_omits_notes_card(self):
        d = sample()
        d["notes"] = []
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            self.assertNotIn(">Notes<", out.read_text(encoding="utf-8"))

    def test_compact_layout_combines_header_gate_and_results_blocks(self):
        self.assertEqual(self.page.count('class="card se-head '), 1)
        self.assertEqual(self.page.count('class="card se-results"'), 1)
        results = self.page.split('class="card se-results"')[1].split("</section>")[0]
        self.assertIn("tblset-se-arms", results)
        self.assertIn("tblset-se-matrix", results)
        self.assertIn('id="errored-runs"', results)
        self.assertIn("fail = the run finished", results)
        self.assertIn('"beforeprint"', self.page)
        self.assertIn('"afterprint"', self.page)
        self.assertIn("@media print { .se-pre { max-height: none; overflow: visible; } }", self.page)

    def test_case_blocks_have_no_file_links_and_no_per_run_stats(self):
        cases_html = self.page.split('id="case-1"')[1]
        self.assertNotIn("<a href=", cases_html)
        self.assertNotIn("19.0s", cases_html)
        self.assertNotIn("6,600", cases_html)

    def test_chat_and_grading_are_inlined_with_turn_attachment_and_collapsed_tools(self):
        case1 = self.page.split('id="case-1"')[1].split('id="case-2"')[0]
        self.assertIn('class="se-chat"', case1)
        self.assertIn('class="se-msg user"', case1)
        self.assertIn('class="se-msg assistant"', case1)
        self.assertIn('<details class="se-tools"><summary>', case1)
        self.assertIn('<details class="se-tool"><summary>', case1)
        self.assertIn("Read SKILL.md", case1)
        self.assertIn("skill/SKILL.md", case1)
        # eval-1/new/run-1 has both passed and failed assertions inlined, with turn=4 attached before the end-of-chat list
        new_run1 = case1.split("New version")[1].split('class="se-run"')[1]
        self.assertIn("The output says the pages were OCR", new_run1)
        self.assertIn("never mentions OCR", new_run1)
        self.assertIn("The output has at most 5 bullet points", new_run1)
        self.assertLess(new_run1.index("The output says the pages were OCR"), new_run1.index('class="se-grades"'))

    def test_long_chat_text_is_collapsed_by_default(self):
        with Workspace() as ws:
            long_msg = "First line of a very long reply.\n" + ("More details here.\n" * 12)
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").write_text(
                f"# Transcript\n\n## Prompt\n\nShort prompt.\n\n## Assistant\n\n{long_msg}", encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
            self.assertIn('<details class="se-long"><summary>First line of a very long reply.', page)

    def test_parse_transcript_dedupes_final_result_and_rejects_empty(self):
        raw = "# Transcript\n\n## Prompt\n\nHi\n\n## Tool call: Read\n\n```json\n{\"p\": 1}\n```\n\n## Tool result\n\n```\nok\n```\n\n## Assistant\n\nDone.\n\n## Final result\n\nDone.\n"
        turns = se.parse_transcript(raw)
        self.assertEqual([t["role"] for t in turns], ["user", "tool", "assistant"])
        self.assertEqual(turns[1]["name"], "Read")
        self.assertEqual(turns[1]["result"], "ok")
        with self.assertRaises(ValueError):
            se.parse_transcript("plain text without sections")

    def test_parse_transcript_ignores_headings_inside_fenced_code_blocks(self):
        raw = ("# Transcript\n\n## Prompt\n\nRead doc.\n\n## Tool call: Read\n\n```json\n{\"p\": \"x.md\"}\n```\n\n"
               "## Tool result\n\n```\n## Assistant\nfake turn\n## Prompt\nfake prompt\n  ```\n\n## Assistant\n\n  ```\n## Prompt\nstill fenced\n  ```\nReal reply.\n")
        turns = se.parse_transcript(raw)
        self.assertEqual([t["role"] for t in turns], ["user", "tool", "assistant"])
        self.assertIn("## Assistant\nfake turn", turns[1]["result"])
        self.assertIn("still fenced", turns[2]["text"])
        self.assertIn("Real reply.", turns[2]["text"])

    def test_default_output_is_stem_html_next_to_input(self):
        with Workspace() as ws:
            self.assertEqual(run("render", str(ws.json))[0], 0)
            self.assertTrue((ws.root / "skill-eval.html").is_file())

    def test_dry_run_writes_nothing(self):
        with Workspace() as ws:
            code, _, err = run("render", str(ws.json), "--dry-run")
            self.assertEqual(code, 0)
            self.assertIn("would write", err)
            self.assertFalse((ws.root / "skill-eval.html").exists())
            self.assertFalse((ws.root / "fonts").exists())

    def test_render_refuses_invalid_data(self):
        d = sample()
        d["schema"] = "nope"
        with Workspace() as ws:
            ws.write(d)
            code, _, _ = run("render", str(ws.json))
            self.assertEqual(code, 1)
            self.assertFalse((ws.root / "skill-eval.html").exists())


class ReviewFixTests(unittest.TestCase):
    def test_a_null_entry_in_arms_breaks_exact_order(self):
        d = sample()
        d["arms"].insert(1, None)
        self.assertIn("arm-order", codes(d))

    def test_malformed_containers_and_entries_are_errors(self):
        for key in ("runs", "evals", "arms"):
            d = sample()
            d[key].append(None)
            self.assertIn("shape", codes(d), key)
            d = sample()
            d[key] = "oops"
            self.assertIn("shape", codes(d), key)

    def test_unhashable_or_wrong_typed_ids_and_arms_never_traceback(self):
        for mutate in (lambda d: d["evals"][0].update(id=[]), lambda d: d["evals"][0].update(id="1"),
                       lambda d: d["runs"][0].update(arm=[]), lambda d: d["runs"][0].update(eval_id={}),
                       lambda d: d["arms"][0].update(arm=[]), lambda d: d["runs"][0].update(variant=[])):
            d = sample()
            mutate(d)
            self.assertTrue(any(f.severity == "error" for f in se.validate_result(d, SAMPLE)))

    def test_errored_run_with_readable_grading_still_inlines_failures(self):
        d = sample()
        run_ = next(r for r in d["runs"] if (r["eval_id"], r["arm"], r["variant"]) == (1, "new", "full"))
        run_["error"] = "late failure"
        d["arms"][1]["errored_runs"] = 1
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn("late failure", page)
        self.assertIn("never mentions OCR", page)


class GradingFallbackTests(unittest.TestCase):
    def test_absent_grading_json_shows_a_notice(self):
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").unlink()
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            self.assertIn("grading.json not found", out.read_text(encoding="utf-8"))

    def test_corrupt_grading_json_shows_a_notice_and_does_not_crash(self):
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text("{ broken", encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            self.assertIn("grading.json is unreadable", out.read_text(encoding="utf-8"))

    def test_wrong_shape_grading_json_is_unreadable_not_a_crash(self):
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text('{"expectations": 5}', encoding="utf-8")
            items, notice = se.read_grading(ws.root, {"grading": "eval-1/new/run-1/grading.json"})
            self.assertEqual(items, [])
            self.assertTrue(notice.startswith("unreadable"))

    def test_read_grading_helper(self):
        items, notice = se.read_grading(SAMPLE, {"grading": "eval-1/new/run-1/grading.json"})
        self.assertIsNone(notice)
        self.assertEqual(len(items), 3)
        self.assertIn("OCR", items[0][0])
        self.assertFalse(items[0][1])
        self.assertEqual(items[0][3], 4)

    def test_absent_and_corrupt_transcript_show_notice_not_crash(self):
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").unlink()
            (ws.root / "eval-1" / "new" / "run-2" / "transcript.md").write_text("not a transcript", encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
            self.assertIn("transcript.md not found", page)
            self.assertIn("transcript.md is unreadable", page)


class PathSafetyTests(unittest.TestCase):
    BAD = ["../outside.md", "/etc/passwd", "C:/x/y.md", "eval-1\\new\\g.json", "javascript:alert(1)", "file:///x", "a/../../b"]

    def test_validate_rejects_unsafe_transcript_and_grading_paths(self):
        for bad in self.BAD:
            for key in ("transcript", "grading"):
                d = sample()
                d["runs"][0][key] = bad
                self.assertIn("path-unsafe", codes(d), f"{key}={bad}")

    def test_workspace_readers_never_read_outside_the_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "secret.json"
            outside.write_text('{"expectations": [{"text": "LEAK", "passed": false, "evidence": "x"}]}', encoding="utf-8")
            root = Path(tmp) / "ws"
            root.mkdir()
            self.assertEqual(se.read_grading(root, {"grading": "../secret.json"}), ([], "unsafe"))
            self.assertEqual(se.read_workspace_file(root, "../secret.json"), (None, "unsafe"))

    def test_render_refuses_a_traversal_path(self):
        d = sample()
        d["runs"][0]["grading"] = "../outside.json"
        with Workspace() as ws:
            ws.write(d)
            code, _, err = run("render", str(ws.json))
            self.assertEqual(code, 1)
            self.assertIn("path-unsafe", err)


class EscapingTests(unittest.TestCase):
    def test_all_free_text_is_escaped(self):
        evil = '<script>alert("x")</script>'
        d = sample()
        d["goal"] = evil
        d["reference_reason"] = evil
        d["skill"]["name"] = evil
        d["arms"][0]["label"] = evil
        d["evals"][0]["behavior"] = evil
        d["gate"]["reasons"] = [evil]
        d["notes"] = [evil]
        d["runs"][0]["error"] = evil
        d["runs"][0]["status"] = "error"
        with Workspace() as ws:
            ws.write(d)
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text(json.dumps(
                {"expectations": [{"text": evil, "passed": False, "evidence": evil}]}), encoding="utf-8")
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").write_text(
                f"# Transcript\n\n## Prompt\n\n{evil}\n\n## Tool call: {evil}\n\n```json\n{{\"a\": {json.dumps(evil)}}}\n```\n\n## Tool result\n\n```\n{evil}\n```\n\n## Assistant\n\n{evil}\n",
                encoding="utf-8")
            out = ws.root / "o.html"
            code, _, err = run("render", str(ws.json), "-o", str(out))
            self.assertEqual(code, 0, err)
            page = out.read_text(encoding="utf-8")
        self.assertNotIn(evil, page)
        self.assertNotIn('<script>alert', page)
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", page)


class I18nTests(unittest.TestCase):
    def test_sample_thai_is_current(self):
        code, out, _ = run("i18n-diff", str(SAMPLE / "skill-eval.json"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])

    def test_changed_english_makes_thai_stale(self):
        d = sample()
        d["goal"] = "A different goal."
        with Workspace() as ws:
            ws.write(d)
            code, out, _ = run("i18n-diff", str(ws.json))
        self.assertEqual(code, 0)
        todo = json.loads(out)
        self.assertEqual([(t["key"], t["status"]) for t in todo], [("goal", "stale")])

    def test_missing_th_file_lists_everything_and_validate_warns_only(self):
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            todo = json.loads(run("i18n-diff", str(ws.json))[1])
            self.assertTrue(todo and all(t["status"] == "missing" for t in todo))
            self.assertEqual(run("validate", str(ws.json))[0], 0)
            code, _, err = run("validate", str(ws.json), "--strict")
            self.assertEqual(code, 1)
            self.assertIn("th-missing-file", err)

    def test_render_has_both_languages_and_toggle(self):
        with Workspace() as ws:
            out = ws.root / "o.html"
            run("render", str(ws.json), "-o", str(out))
            page = out.read_text(encoding="utf-8")
        self.assertIn('data-l="en">Prove the update keeps', page)
        self.assertIn('data-l="th">ตรวจว่าเวอร์ชันอัปเดต', page)
        self.assertIn('data-set-lang="th"', page)
        self.assertIn('data-l="th">ผลทดสอบสกิล', page)

    def test_missing_thai_falls_back_to_english(self):
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            out = ws.root / "o.html"
            run("render", str(ws.json), "-o", str(out))
            page = out.read_text(encoding="utf-8")
        self.assertIn('data-l="th">Prove the update keeps', page)

    def test_every_se_key_exists_in_both_catalogs_and_is_used(self):
        en = json.loads((REPO / "skills" / "solution-artifact" / "shared" / "i18n" / "en.json").read_text(encoding="utf-8"))
        th = json.loads((REPO / "skills" / "solution-artifact" / "shared" / "i18n" / "th.json").read_text(encoding="utf-8"))
        se_en = {k for k in en if k.startswith("se_")}
        self.assertEqual(se_en, {k for k in th if k.startswith("se_")})
        sources = SCRIPT.read_text(encoding="utf-8") + (SKILL / "templates" / "skill_eval.html").read_text(encoding="utf-8")
        static = set(re.findall(r"(?<![A-Za-z0-9_])se_[a-z_]*[a-z]", sources)) - {"se_mode", "se_ref", "se_verdict", "se_blocked", "se_var", "se_cell", "se_chat"}
        dynamic = {f"se_{p}_{v}" for p, vs in (("mode", se.MODES), ("ref", ("none", "old")), ("verdict", se.VERDICTS),
                                                ("blocked", se.BLOCKED_BY), ("var", se.VARIANTS), ("cell", se.CELLS),
                                                ("chat", ("user", "assistant"))) for v in vs}
        self.assertEqual((static | dynamic) - se_en, set(), "keys used in code but absent from en.json")
        self.assertEqual(se_en - static - dynamic, set(), "keys in en.json that nothing uses")


class SharedMissingTests(unittest.TestCase):
    def test_missing_shared_exits_2_with_a_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "plugin"
            shutil.copytree(SKILL, plugin / "skills" / "skill-eval-artifact", ignore=shutil.ignore_patterns("__pycache__"))
            proc = subprocess.run([sys.executable, str(plugin / "skills" / "skill-eval-artifact" / "scripts" / "skill_eval_sync.py"),
                                   "validate", str(SAMPLE / "skill-eval.json")], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("shared/", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_runs_as_a_script(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "validate", str(SAMPLE / "skill-eval.json"), "--strict"],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)


class ContractAlignmentTests(unittest.TestCase):
    def test_contract_example_validates(self):
        contract = REPO.parent / "dev-flow" / "docs" / "skill-eval-contract.md"
        if not contract.is_file():
            self.skipTest("dev-flow contract not found next to this repo (inconclusive)")
        blocks = re.findall(r"```json\n(\{.*?\n\})\n```", contract.read_text(encoding="utf-8"), re.DOTALL)
        data = next((json.loads(b) for b in blocks if '"schema": "skill-eval/2"' in b), None)
        self.assertIsNotNone(data)
        errors = [f for f in se.validate_result(data, SAMPLE, th_exists=True) if f.severity == "error"]
        # the contract example trims runs[]; path-unsafe/run-ref errors would show real drift
        self.assertEqual([str(f) for f in errors], [])


class OldArmAndVerdictLineTests(unittest.TestCase):
    def _as_old_ref(self):
        d = sample()
        d["reference"], d["reference_reason"] = "old", None
        d["arms"][0]["arm"] = "old"
        d["arms"][0]["label"] = "Old version (snapshot)"
        for case in d["evals"]:
            for v in case["variants"].values():
                v["old"] = v.pop("none")
        for r in d["runs"]:
            if r["arm"] == "none":
                r["arm"] = "old"
        return d

    def _render(self, d):
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            code, _, err = run("render", str(ws.json), "-o", str(out))
            self.assertEqual(code, 0, err)
            return out.read_text(encoding="utf-8")

    def test_verdict_line_block_with_old_arm(self):
        page = self._render(self._as_old_ref())
        self.assertIn('class="se-verdict-line se-verdict-block"', page)
        self.assertIn("The AI can now do 1 of 2 things", page)
        self.assertIn("Not ready to ship", page)
        self.assertIn("ยังปล่อยใช้ไม่ได้", page)

    def test_verdict_line_pass_gate(self):
        d = self._as_old_ref()
        d["evals"][0]["variants"]["full"]["new"] = "pass"
        d["arms"][1]["variants_passed"] = 6
        d["gate"] = {"verdict": "pass", "blocked_by": [], "reasons": []}
        page = self._render(d)
        self.assertIn('class="se-verdict-line se-verdict-pass"', page)
        self.assertIn("The AI can now do 2 of 2 things", page)
        self.assertIn("Ready to ship", page)
        self.assertIn("ปล่อยใช้ได้", page)

    def test_verdict_line_inconclusive_gate(self):
        d = self._as_old_ref()
        d["evals"][1]["variants"]["thai_typo"]["new"] = "error"
        d["gate"] = {"verdict": "inconclusive", "blocked_by": [], "reasons": ["new arm errored"]}
        page = self._render(d)
        self.assertIn('class="se-verdict-line se-verdict-inconclusive"', page)
        self.assertIn("The AI can now do 0 of 2 things", page)
        self.assertIn("Cannot decide yet", page)
        self.assertIn("ยังสรุปไม่ได้", page)

    def test_verdict_line_and_no_before_label_when_reference_is_none(self):
        page = self._render(sample())
        self.assertIn("The AI can now do 1 of 2 things", page)
        self.assertIn("Not ready to ship", page)
        self.assertIn("ยังปล่อยใช้ไม่ได้", page)
        markup = page.rsplit("</style>", 1)[1]
        self.assertNotIn("before the change", markup)
        self.assertNotIn("se-chip-old", markup)

    def test_old_arm_is_muted_with_before_label_and_never_uses_red_block_chip(self):
        page = self._render(self._as_old_ref())
        self.assertIn("before the change", page)
        self.assertIn("ก่อนแก้", page)
        self.assertIn("se-chip-old se-old-fail", page)
        self.assertIn("se-chip-old se-old-pass", page)
        # In the matrix, old cells never carry st-block (red)
        matrix = page.split('class="tblset tblset-se-matrix"')[1].split('id="errored-runs"')[0]
        old_pairs = re.findall(r'<span class="se-pair se-pair-old">.*?</span></span>', matrix)
        self.assertTrue(old_pairs, "expected muted old pairs in matrix")
        for pair in old_pairs:
            self.assertNotIn("st-block", pair)
        # In case 1, old run group has no st-block and starts collapsed
        case1 = page.split('id="case-1"')[1].split('id="case-2"')[0]
        old_group = case1.split('class="se-group se-group-old"')[1].split('class="se-group"')[0]
        self.assertNotIn("st-block", old_group)
        self.assertNotIn('<details class="se-run" open>', old_group)

    def test_badges_do_not_wrap_in_narrow_cells(self):
        page = self._render(sample())
        self.assertIn("white-space: nowrap", page)
        self.assertIn("overflow-wrap: normal", page)


class ThaiResultAndChecksTests(unittest.TestCase):
    def _as_standard_old(self):
        d = sample()
        d["reference"], d["reference_reason"] = "old", None
        d["arms"][0]["arm"] = "old"
        d["arms"][0]["label"] = "Old version (snapshot)"
        d["arms"][1]["label"] = "New version"
        for case in d["evals"]:
            for v in case["variants"].values():
                v["old"] = v.pop("none")
        for r in d["runs"]:
            if r["arm"] == "none":
                r["arm"] = "old"
        return d

    def test_builtin_thai_for_standard_arm_labels_and_matrix_arms_without_th_file(self):
        d = self._as_standard_old()
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            ws.write(d)
            todo = json.loads(run("i18n-diff", str(ws.json))[1])
            keys = {item["key"] for item in todo}
            self.assertNotIn("arm.old", keys)
            self.assertNotIn("arm.new", keys)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn('<span data-l="en">Old version (snapshot)</span><span data-l="th">เวอร์ชันเก่า (สแนปช็อต)</span>', page)
        self.assertIn('<span data-l="en">New version</span><span data-l="th">เวอร์ชันใหม่</span>', page)
        self.assertIn('<span class="se-arm"><span data-l="en">old</span><span data-l="th">เก่า</span></span>', page)
        self.assertIn('<span class="se-arm"><span data-l="en">new</span><span data-l="th">ใหม่</span></span>', page)

    def test_custom_arm_label_stays_translatable_and_builtin_no_skill_works(self):
        d = sample()
        d["arms"][0]["label"] = "No skill"
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            ws.write(d)
            todo = json.loads(run("i18n-diff", str(ws.json))[1])
            self.assertNotIn("arm.none", {item["key"] for item in todo})
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn('<span data-l="en">No skill</span><span data-l="th">ไม่มีสกิล</span>', page)
        # custom label in sample() ("No skill (baseline)") is still in i18n-diff
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            todo = json.loads(run("i18n-diff", str(ws.json))[1])
            self.assertIn("arm.none", {item["key"] for item in todo})

    def test_builtin_thai_for_standard_gate_reasons_and_fallback_for_unknown(self):
        standard_reasons = [
            ("new arm fails: eval 1 full, eval 8 short",
             "ฝั่งเวอร์ชันใหม่ไม่ผ่าน: เคส 1 แบบเต็ม, เคส 8 แบบสั้น"),
            ("new arm has no graded run for: eval 2 thai_typo (errored or not run)",
             "ฝั่งเวอร์ชันใหม่ไม่มีผลการตรวจสำหรับ: เคส 2 ไทยพิมพ์ผิด (เกิดข้อผิดพลาดหรือยังไม่ได้รัน)"),
            ("old arm is incomplete, so new vs old cannot be checked",
             "ฝั่งเวอร์ชันเก่าไม่ครบ จึงเทียบเวอร์ชันใหม่กับเวอร์ชันเก่าไม่ได้"),
            ("none arm is incomplete, so new vs none cannot be checked",
             "ฝั่งไม่มีสกิลไม่ครบ จึงเทียบเวอร์ชันใหม่กับไม่มีสกิลไม่ได้"),
            ("every new-arm variant passes (24/24); old passes 14",
             "เวอร์ชันใหม่ผ่านทุกรูปแบบ (24/24); เวอร์ชันเก่าผ่าน 14"),
        ]
        d = self._as_standard_old()
        d["gate"]["reasons"] = [en for en, _ in standard_reasons] + ["custom policy gate failed"]
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            ws.write(d)
            todo = json.loads(run("i18n-diff", str(ws.json))[1])
            gate_item = next((item for item in todo if item["key"] == "gate"), None)
            self.assertIsNotNone(gate_item)
            # Only the unknown reason (index 5) is requested by i18n-diff
            self.assertEqual(gate_item["text"], {"5": "custom policy gate failed"})
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
            for en, th in standard_reasons:
                self.assertEqual(se.builtin_gate_reason_th(en), th)
            # Unknown reason falls back to English when absent from th.json
            self.assertIn('<span data-l="en">custom policy gate failed</span><span data-l="th">custom policy gate failed</span>', page)
            # Unknown reason uses th.json when provided
            th_doc = {"gate": {"source_hash": gate_item["source_hash"], "text": {"5": "ไม่ผ่านเงื่อนไขนโยบายเฉพาะ"}}}
            (ws.root / "skill-eval.th.json").write_text(json.dumps(th_doc, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page2 = out.read_text(encoding="utf-8")
            self.assertIn('<span data-l="en">custom policy gate failed</span><span data-l="th">ไม่ผ่านเงื่อนไขนโยบายเฉพาะ</span>', page2)

    def test_check_text_translatable_once_per_case_reused_across_arms_and_checked_for_stale(self):
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            todo = json.loads(run("i18n-diff", str(ws.json))[1])
            by_key = {item["key"]: item for item in todo}
            self.assertIn("eval.1.checks", by_key)
            self.assertIn("eval.2.checks", by_key)
            # 3 unique check texts in eval-1 (not duplicated across 6 runs)
            self.assertEqual(len(by_key["eval.1.checks"]["text"]), 3)
            self.assertEqual(by_key["eval.1.checks"]["text"]["0"], "The output says the pages were OCR'd")
            # Translate eval.1.checks and render: Thai text appears in both none and new arm runs
            th_doc = {
                "eval.1.checks": {
                    "source_hash": by_key["eval.1.checks"]["source_hash"],
                    "text": {
                        "0": "ผลลัพธ์ระบุว่าหน้าเอกสารผ่าน OCR แล้ว",
                        "1": "สรุประบุชื่อเอกสาร",
                        "2": "ผลลัพธ์มีหัวข้อย่อยไม่เกิน 5 ข้อ",
                    },
                }
            }
            (ws.root / "skill-eval.th.json").write_text(json.dumps(th_doc, ensure_ascii=False), encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
            # Reused in both arms (eval-1 has 6 graded runs: 3 none + 3 new)
            self.assertGreaterEqual(page.count("ผลลัพธ์ระบุว่าหน้าเอกสารผ่าน OCR แล้ว"), 2)
            # English view still has original English check text
            self.assertIn('<span data-l="en">The output says the pages were OCR&#x27;d</span><span data-l="th">ผลลัพธ์ระบุว่าหน้าเอกสารผ่าน OCR แล้ว</span>', page)
            # Changing check text across the case's grading files marks eval.1.checks stale
            for g_path in (ws.root / "eval-1").rglob("grading.json"):
                g_doc = json.loads(g_path.read_text(encoding="utf-8"))
                g_doc["expectations"][0]["text"] = "The output mentions OCR explicitly"
                g_path.write_text(json.dumps(g_doc, ensure_ascii=False), encoding="utf-8")
            todo_after = json.loads(run("i18n-diff", str(ws.json))[1])
            stale_entry = next((item for item in todo_after if item["key"] == "eval.1.checks"), None)
            self.assertIsNotNone(stale_entry)
            self.assertEqual(stale_entry["status"], "stale")

    def test_older_th_file_without_checks_still_validates_and_renders(self):
        with Workspace() as ws:
            th_path = ws.root / "skill-eval.th.json"
            th_doc = json.loads(th_path.read_text(encoding="utf-8"))
            th_doc.pop("eval.1.checks", None)
            th_doc.pop("eval.2.checks", None)
            th_path.write_text(json.dumps(th_doc, ensure_ascii=False), encoding="utf-8")
            code, _, err = run("validate", str(ws.json))
            self.assertEqual(code, 0, err)
            self.assertIn("th-missing", err)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
            # Falls back to English check text
            self.assertIn('<span data-l="th">The output says the pages were OCR&#x27;d</span>', page)

    def test_thai_view_has_original_log_note_and_keeps_logs_verbatim(self):
        with Workspace() as ws:
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn('class="muted se-log-note" data-l="th"', page)
        self.assertIn("บันทึกต้นฉบับ", page)
        # Prompts, tool calls and grader evidence remain verbatim
        self.assertIn("never mentions OCR", page)
        self.assertIn("skill/SKILL.md", page)


class Part2EasierToReadTests(unittest.TestCase):
    def test_consecutive_tool_calls_fold_into_closed_summary_with_plain_lines_and_no_folder_paths(self):
        transcript = "\n".join([
            "# Transcript", "",
            "## Prompt", "", "Check the repo.", "",
            "## Tool call: Glob", "", '```json\n{"pattern": "**/SKILL.md", "path": "C:\\\\Users\\\\dev\\\\deep\\\\folder"}\n```', "",
            "## Tool result", "", "```\nskill/SKILL.md\n```", "",
            "## Tool call: Read", "", '```json\n{"file_path": "C:\\\\Users\\\\dev\\\\deep\\\\folder\\\\skill\\\\SKILL.md"}\n```', "",
            "## Tool result", "", "```\n# skill\n```", "",
            "## Tool call: Grep", "", '```json\n{"pattern": "devbench", "path": "C:\\\\Users\\\\dev\\\\deep\\\\folder\\\\skill"}\n```', "",
            "## Tool result", "", "```\nSKILL.md:1:devbench\n```", "",
            "## Tool call: Write", "", '```json\n{"file_path": "outputs/answer.md", "content": "hi"}\n```', "",
            "## Tool result", "", "```\nok\n```", "",
            "## Tool call: mcp__github__list_issues", "", '```json\n{"repo": "demo"}\n```', "",
            "## Tool result", "", "```\n[]\n```", "",
            "## Tool call: Bash", "", '```json\n{"command": "pytest", "description": "Run unit tests"}\n```', "",
            "## Tool result", "", "```\n1 passed\n```", "",
            "## Assistant", "", "Done.", "",
        ])
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").write_text(transcript, encoding="utf-8")
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text(
                json.dumps({"expectations": [{"text": "ok", "passed": True, "evidence": "ok"}]}), encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn('<details class="se-tools"><summary>', page)
        self.assertNotIn('<details class="se-tools" open>', page)
        self.assertIn("Used 6 tools · search 2 · read 1 · write 1 · MCP 1 · command 1", page)
        self.assertIn("ใช้เครื่องมือ 6 ครั้ง · ค้นหา 2 · อ่านไฟล์ 1 · เขียนไฟล์ 1 · MCP 1 · รันคำสั่ง 1", page)
        # Check tool call summaries use plain words and omit folder paths
        tool_summaries = re.findall(r'<details class="se-tool"><summary>(.*?)</summary>', page)
        self.assertTrue(tool_summaries)
        joined = "\n".join(tool_summaries)
        self.assertIn("Read SKILL.md", joined)
        self.assertIn("อ่านไฟล์ SKILL.md", joined)
        self.assertIn("Write answer.md", joined)
        self.assertIn("เขียนไฟล์ answer.md", joined)
        self.assertIn("MCP github: list_issues", joined)
        self.assertIn("Run unit tests", joined)
        self.assertNotIn("deep", joined)
        # Full recorded input is still inside <pre class="se-pre">
        self.assertIn("deep\\\\folder\\\\skill\\\\SKILL.md", page)

    def test_user_bubble_shows_real_task_first_and_folds_skill_eval_wrapper(self):
        transcript = "\n".join([
            "# Transcript", "",
            "## Prompt", "",
            "Before starting, read skill/SKILL.md and follow it for this task.",
            "Task: Summarize the scanned PDF in 5 bullets.",
            "Input files are in the folder inputs/.",
            "Save every output file to the folder outputs/.",
            "When finished, reply with a short summary of what you produced.", "",
            "## Assistant", "", "Done.", "",
        ])
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").write_text(transcript, encoding="utf-8")
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text(
                json.dumps({"expectations": [{"text": "ok", "passed": True, "evidence": "ok"}]}), encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        case1 = page.split('id="case-1"', 1)[1].split('id="case-2"', 1)[0]
        new_run1 = case1.split("New version", 1)[1].split('<details class="se-run"', 1)[1]
        user_msg = new_run1.split('<div class="se-msg user">', 1)[1].split('<div class="se-msg assistant">', 1)[0]
        self.assertIn('<div class="se-text">Summarize the scanned PDF in 5 bullets.</div>', user_msg)
        self.assertIn('<details class="se-prompt-wrap"><summary>', user_msg)
        self.assertNotIn('<details class="se-prompt-wrap" open>', user_msg)
        self.assertLess(user_msg.index("Summarize the scanned PDF in 5 bullets."), user_msg.index('<details class="se-prompt-wrap">'))
        self.assertIn("Before starting, read skill/SKILL.md", user_msg)

    def test_grading_pass_evidence_collapsed_and_fail_evidence_open(self):
        with Workspace() as ws:
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        # eval-1/new/run-1 has 2 fails (open) and 1 pass ("The output has at most 5 bullet points", closed)
        case1 = page.split('id="case-1"', 1)[1].split('id="case-2"', 1)[0]
        new_run1 = case1.split("New version", 1)[1].split('<details class="se-run"', 1)[1].split("</details>\n<details class=\"se-run\"", 1)[0]
        self.assertIn('<details class="se-grade" open><summary class="se-grade-line">', new_run1)
        self.assertIn('<details class="se-grade"><summary class="se-grade-line">', new_run1)
        # Specifically: fail check is open, pass check is closed
        fail_block = new_run1.split("The output says the pages were OCR", 1)[0].rsplit("<details", 1)[1]
        self.assertTrue(fail_block.startswith(' class="se-grade" open>'))
        pass_block = new_run1.split("The output has at most 5 bullet points", 1)[0].rsplit("<details", 1)[1]
        self.assertTrue(pass_block.startswith(' class="se-grade">'))

    def test_chat_alignment_and_spacing_css(self):
        with Workspace() as ws:
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn(".se-msg.assistant { align-self: flex-start;", page)
        self.assertIn(".se-msg.user { align-self: flex-end;", page)
        self.assertIn(".se-tools { align-self: flex-start;", page)

    def test_no_folder_paths_in_glob_grep_or_bash_call_summaries(self):
        transcript = "\n".join([
            "# Transcript", "",
            "## Prompt", "", "Check paths.", "",
            "## Tool call: Glob", "", '```json\n{"pattern": "C:/Users/nataphan/dev-flow/skills/dev-flow/rules.md"}\n```', "",
            "## Tool result", "", "```\nrules.md\n```", "",
            "## Tool call: Glob", "", '```json\n{"pattern": "C:\\\\Users\\\\nataphan\\\\work\\\\readme-typo-fix\\\\**"}\n```', "",
            "## Tool result", "", "```\nok\n```", "",
            "## Tool call: Glob", "", '```json\n{"pattern": "/home/alice/projects/app/src/*.py"}\n```', "",
            "## Tool result", "", "```\nok\n```", "",
            "## Tool call: Grep", "", '```json\n{"pattern": "C:/Users/nataphan/secret/config.yml", "path": "/var/app/src"}\n```', "",
            "## Tool result", "", "```\nok\n```", "",
            "## Tool call: Bash", "", '```json\n{"command": "python /home/alice/secret/run.py C:\\\\Users\\\\nataphan\\\\work\\\\in.json"}\n```', "",
            "## Tool result", "", "```\nok\n```", "",
            "## Assistant", "", "Done.", "",
        ])
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").write_text(transcript, encoding="utf-8")
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text(
                json.dumps({"expectations": [{"text": "ok", "passed": True, "evidence": "ok"}]}), encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        case1 = page.split('id="case-1"', 1)[1].split('id="case-2"', 1)[0]
        new_run1 = case1.split("New version", 1)[1].split('<details class="se-run"', 1)[1].split('</details>\n<details class="se-run"', 1)[0]
        tool_sums = re.findall(r'<details class="se-tool"><summary>(.*?)</summary>', new_run1)
        joined = "\n".join(tool_sums)
        self.assertIn("Find files (rules.md)", joined)
        self.assertIn("Find files (readme-typo-fix/**)", joined)
        self.assertIn("Find files (src/*.py)", joined)
        for leak in ("Users", "nataphan", "/home/alice", "/var/app", "C:/", "C:\\"):
            self.assertNotIn(leak, joined, f"folder path leaked into tool summary: {joined}")

    def test_truncated_write_tool_args_still_show_filename(self):
        truncated = '{"file_path": "outputs/devbench-commands-check.md", "content": "' + ("x" * 200)
        transcript = "\n".join([
            "# Transcript", "",
            "## Prompt", "", "Write file.", "",
            "## Tool call: Write", "", f"```json\n{truncated}\n```", "",
            "## Tool result", "", "```\nok\n```", "",
            "## Assistant", "", "Done.", "",
        ])
        with Workspace() as ws:
            (ws.root / "eval-1" / "new" / "run-1" / "transcript.md").write_text(transcript, encoding="utf-8")
            (ws.root / "eval-1" / "new" / "run-1" / "grading.json").write_text(
                json.dumps({"expectations": [{"text": "ok", "passed": True, "evidence": "ok"}]}), encoding="utf-8")
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn("Write devbench-commands-check.md", page)
        self.assertIn("เขียนไฟล์ devbench-commands-check.md", page)

    def test_grade_line_keeps_badge_column_and_does_not_wrap_text_below_badge(self):
        with Workspace() as ws:
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn(".se-grade-line { display: flex; flex-wrap: nowrap;", page)
        self.assertIn(".se-grade-line .badge { flex: none; }", page)


class Part3CapabilityOverviewTests(unittest.TestCase):
    def _case(self, cid, behavior, ref_arm, ref_states, new_states):
        return {
            "id": cid,
            "behavior": behavior,
            "regression": cid == 1,
            "variants": {
                v: {ref_arm: rs, "new": ns}
                for v, rs, ns in zip(se.VARIANTS, ref_states, new_states)
            },
        }

    def _render_cases(self, ref_arm, cases, verdict="block"):
        d = sample()
        d["reference"] = ref_arm
        d["reference_reason"] = None if ref_arm == "old" else "new capability"
        d["arms"][0]["arm"] = ref_arm
        d["arms"][0]["label"] = "Old version (snapshot)" if ref_arm == "old" else "No skill"
        d["evals"] = cases
        d["runs"] = []
        d["arms"][0]["errored_runs"] = 0
        d["arms"][1]["errored_runs"] = 0
        d["gate"] = {"verdict": verdict, "blocked_by": ["variant_failed"] if verdict == "block" else [], "reasons": ["new arm fails: eval 2 short"] if verdict == "block" else []}
        with Workspace() as ws:
            (ws.root / "skill-eval.th.json").unlink()
            ws.write(d)
            out = ws.root / "o.html"
            code, _, err = run("render", str(ws.json), "-o", str(out))
            self.assertEqual(code, 0, err)
            return out.read_text(encoding="utf-8")

    def test_headline_counts_and_all_now_and_compared_states_with_old_ref(self):
        cases = [
            # 1: all pass now, 0 before -> Can do / ทำได้ ; New / ทำได้เพิ่ม
            self._case(1, "do thing one", "old", ("fail", "fail", "fail"), ("pass", "pass", "pass")),
            # 2: 2 of 3 pass now, 0 before -> Not every time (2 of 3) / ได้ 2 จาก 3 ครั้ง ; New, not every time / ทำได้เพิ่ม แต่ยังไม่ครบ
            self._case(2, "do thing two", "old", ("fail", "fail", "fail"), ("pass", "pass", "fail")),
            # 3: all pass now, 1 before -> Can do / ทำได้ ; Better / ดีขึ้น
            self._case(3, "do thing three", "old", ("pass", "fail", "fail"), ("pass", "pass", "pass")),
            # 4: all pass now, all pass before -> Can do / ทำได้ ; Same / เท่าเดิม
            self._case(4, "do thing four", "old", ("pass", "pass", "pass"), ("pass", "pass", "pass")),
            # 5: 0 pass now, 2 before -> Cannot do / ยังทำไม่ได้ ; Worse / แย่ลง
            self._case(5, "do thing five", "old", ("pass", "pass", "fail"), ("fail", "fail", "fail")),
            # 6: missing run in new -> Inconclusive / ยังสรุปไม่ได้ ; Cannot compare / เทียบไม่ได้
            self._case(6, "do thing six", "old", ("pass", "pass", "pass"), ("pass", "pass", "missing")),
            # 7: errored run in ref, all pass in new -> Can do / ทำได้ ; Cannot compare / เทียบไม่ได้
            self._case(7, "do thing seven", "old", ("pass", "error", "pass"), ("pass", "pass", "pass")),
        ]
        page = self._render_cases("old", cases, verdict="block")
        # Headline: cases 1, 3, 4, 7 all-pass in new -> 4 of 7
        self.assertIn("The AI can now do 4 of 7 things", page)
        self.assertIn("ตอนนี้ AI ทำได้ 4 จาก 7 เรื่อง", page)
        # Table headers for old ref
        self.assertIn("What the AI can do", page)
        self.assertIn("สิ่งที่ AI ทำได้", page)
        self.assertIn("Compared with before", page)
        self.assertIn("เทียบกับก่อนแก้", page)
        # Now states
        self.assertIn("✓ ทำได้", page)
        self.assertIn("△ ได้ 2 จาก 3 ครั้ง", page)
        self.assertIn("✗ ยังทำไม่ได้", page)
        self.assertIn("ยังสรุปไม่ได้", page)
        # Compared states
        self.assertIn("ทำได้เพิ่ม", page)
        self.assertIn("ทำได้เพิ่ม แต่ยังไม่ครบ", page)
        self.assertIn("ดีขึ้น", page)
        self.assertIn("เท่าเดิม", page)
        self.assertIn("แย่ลง", page)
        self.assertIn("เทียบไม่ได้", page)
        # Keyboard-accessible link to case below
        self.assertIn('class="se-cap-link" href="#case-1"', page)
        # Verdict comes after capability table, and goal/models come lower in small meta block
        self.assertLess(page.index('class="se-cap-table"'), page.index('class="se-verdict-line'))
        self.assertLess(page.index('class="se-verdict-line'), page.index('class="se-meta-foot"'))

    def test_reference_none_uses_no_skill_column_header(self):
        cases = [
            self._case(1, "scan a pdf", "none", ("fail", "fail", "fail"), ("pass", "pass", "pass")),
        ]
        page = self._render_cases("none", cases, verdict="pass")
        self.assertIn("The AI can now do 1 of 1 thing", page)
        self.assertIn("ตอนนี้ AI ทำได้ 1 จาก 1 เรื่อง", page)
        self.assertIn("Compared with no skill", page)
        self.assertIn("เทียบกับไม่มีสกิล", page)

    def test_red_badge_only_on_failing_or_worse_cases_never_on_pass_or_inconclusive(self):
        cases = [
            self._case(1, "all good", "old", ("pass", "pass", "pass"), ("pass", "pass", "pass")),
            self._case(2, "incomplete new", "old", ("pass", "pass", "pass"), ("pass", "error", "pass")),
        ]
        page = self._render_cases("old", cases, verdict="inconclusive")
        cap_table = page.split('class="se-cap-table"', 1)[1].split("</table>", 1)[0]
        self.assertNotIn("se-cap-fail", cap_table)
        self.assertNotIn("se-cap-partial", cap_table)
        self.assertNotIn("se-cmp-worse", cap_table)


class Part4PlainVerdictTests(unittest.TestCase):
    def _case(self, cid, behavior, ref_arm, ref_states, new_states):
        return {
            "id": cid,
            "behavior": behavior,
            "regression": cid == 1,
            "variants": {
                v: {ref_arm: rs, "new": ns}
                for v, rs, ns in zip(se.VARIANTS, ref_states, new_states)
            },
        }

    def _render_state(self, ref_arm, cases, gate, th_doc=None):
        d = sample()
        d["reference"] = ref_arm
        d["reference_reason"] = None if ref_arm == "old" else "new capability"
        d["arms"][0]["arm"] = ref_arm
        d["arms"][0]["label"] = "Old version (snapshot)" if ref_arm == "old" else "No skill"
        d["evals"] = cases
        d["runs"] = []
        d["arms"][0]["errored_runs"] = 0
        d["arms"][1]["errored_runs"] = 0
        d["gate"] = gate
        with Workspace() as ws:
            if th_doc is None:
                (ws.root / "skill-eval.th.json").unlink()
            else:
                (ws.root / "skill-eval.th.json").write_text(json.dumps(th_doc, ensure_ascii=False), encoding="utf-8")
            ws.write(d)
            out = ws.root / "o.html"
            code, _, err = run("render", str(ws.json), "-o", str(out))
            self.assertEqual(code, 0, err)
            return out.read_text(encoding="utf-8")

    def test_blocked_single_case_uses_plain_sentence_case_link_and_no_repetition(self):
        cases = [
            self._case(1, "check tools before starting", "old", ("fail", "fail", "fail"), ("pass", "fail", "pass")),
        ]
        page = self._render_state(
            "old", cases,
            {"verdict": "block", "blocked_by": ["variant_failed"], "reasons": ["new arm fails: eval 1 short"]},
            th_doc={"eval.1": {"source_hash": se.source_hash({"behavior": "check tools before starting"}),
                               "text": {"behavior": "เช็กเครื่องมือก่อนเริ่มงาน"}}},
        )
        head = page.split('id="se-head"', 1)[1].split("</section>", 1)[0]
        self.assertIn("ยังปล่อยใช้ไม่ได้", head)
        self.assertIn('href="#case-1"', head)
        self.assertIn("เช็กเครื่องมือก่อนเริ่มงาน", head)
        self.assertIn("พลาดตอนสั่งแบบสั้น", head)
        self.assertIn("Not ready to ship", head)
        self.assertNotIn("ถูกบล็อกเพราะ", head)
        self.assertNotIn("Blocked by", head)
        self.assertNotIn("ประตูตรวจ", head)

    def test_blocked_several_cases_renders_short_list_with_links(self):
        cases = [
            self._case(1, "first job", "old", ("pass", "pass", "pass"), ("fail", "pass", "fail")),
            self._case(2, "second job", "old", ("pass", "pass", "pass"), ("pass", "fail", "pass")),
        ]
        page = self._render_state(
            "old", cases,
            {"verdict": "block", "blocked_by": ["variant_failed"], "reasons": ["new arm fails: eval 1 full, eval 1 thai_typo, eval 2 short"]},
        )
        verdict = page.split('class="se-verdict-line', 1)[1].split('class="se-meta-foot"', 1)[0]
        self.assertIn("Not ready to ship", verdict)
        self.assertIn("ยังปล่อยใช้ไม่ได้", verdict)
        self.assertIn('<ul class="se-verdict-list">', verdict)
        self.assertIn('href="#case-1"', verdict)
        self.assertIn('href="#case-2"', verdict)

    def test_passed_uses_plain_sentence(self):
        cases = [
            self._case(1, "first job", "old", ("fail", "fail", "fail"), ("pass", "pass", "pass")),
        ]
        page = self._render_state(
            "old", cases,
            {"verdict": "pass", "blocked_by": [], "reasons": ["every new-arm variant passes (3/3); old passes 0"]},
        )
        head = page.split('id="se-head"', 1)[1].split("</section>", 1)[0]
        self.assertIn("ปล่อยใช้ได้", head)
        self.assertIn("ทำได้ครบทุกเรื่อง", head)
        self.assertIn("Ready to ship", head)
        self.assertNotIn("เหตุผล", head)

    def test_inconclusive_new_arm_missing_and_reference_incomplete(self):
        cases_new = [
            self._case(1, "first job", "old", ("pass", "pass", "pass"), ("pass", "error", "pass")),
        ]
        page_new = self._render_state(
            "old", cases_new,
            {"verdict": "inconclusive", "blocked_by": [], "reasons": ["new arm has no graded run for: eval 1 short (errored or not run)"]},
        )
        head_new = page_new.split('id="se-head"', 1)[1].split("</section>", 1)[0]
        self.assertIn("ยังสรุปไม่ได้", head_new)
        self.assertIn("เวอร์ชันใหม่", head_new)
        self.assertIn("Cannot decide yet", head_new)
        self.assertNotIn("เหตุผล", head_new)

        cases_ref = [
            self._case(1, "first job", "old", ("pass", "missing", "pass"), ("pass", "pass", "pass")),
        ]
        page_ref = self._render_state(
            "old", cases_ref,
            {"verdict": "inconclusive", "blocked_by": [], "reasons": ["old arm is incomplete, so new vs old cannot be checked"]},
        )
        head_ref = page_ref.split('id="se-head"', 1)[1].split("</section>", 1)[0]
        self.assertIn("ยังสรุปไม่ได้", head_ref)
        self.assertIn("เวอร์ชันเก่า", head_ref)
        self.assertIn("old-version runs", head_ref)
        self.assertNotIn("เหตุผล", head_ref)

    def test_unknown_reason_is_shown_and_not_dropped(self):
        cases = [
            self._case(1, "first job", "old", ("pass", "pass", "pass"), ("pass", "pass", "pass")),
        ]
        page = self._render_state(
            "old", cases,
            {"verdict": "inconclusive", "blocked_by": [],
             "reasons": ["custom compliance sign-off missing"]},
        )
        head = page.split('id="se-head"', 1)[1].split("</section>", 1)[0]
        # Unknown reason must still be shown, never dropped
        self.assertIn("custom compliance sign-off missing", head)

    def test_verdict_stacks_sentence_below_badge_on_narrow_screens(self):
        with Workspace() as ws:
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        self.assertIn(".se-verdict-line { flex-direction: column; align-items: flex-start; gap: 6px; }", page)
        self.assertIn(".se-verdict-body { flex: 0 0 auto; width: 100%; }", page)


class ReviewRound1FixTests(unittest.TestCase):
    def _case(self, cid, behavior, ref_arm, ref_states, new_states):
        return {
            "id": cid,
            "behavior": behavior,
            "regression": cid == 1,
            "variants": {
                v: {ref_arm: rs, "new": ns}
                for v, rs, ns in zip(se.VARIANTS, ref_states, new_states)
            },
        }

    def test_r1_1_partial_verdict_is_refused_with_clear_message(self):
        d = sample()
        d["gate"] = {
            "verdict": "partial",
            "blocked_by": [],
            "reasons": ["filtered run (3 of 6 case x variant cells): not a release gate; finish with one full run"],
        }
        found = codes(d)
        self.assertIn("gate-verdict", found)
        msg = found["gate-verdict"].message.lower()
        self.assertIn("filtered", msg)
        self.assertIn("not rendered", msg)
        self.assertIn("full run", msg)

    def test_r1_2_stale_reordered_checks_and_changed_behavior_fall_back_to_english(self):
        with Workspace() as ws:
            # Reorder checks in eval-1 grading files so eval.1.checks becomes stale
            for g_path in (ws.root / "eval-1").rglob("grading.json"):
                g_doc = json.loads(g_path.read_text(encoding="utf-8"))
                g_doc["expectations"].reverse()
                g_path.write_text(json.dumps(g_doc, ensure_ascii=False), encoding="utf-8")
            # Change behavior of eval-1 so eval.1 becomes stale
            d = sample()
            d["evals"][0]["behavior"] = "handles rotated scanned pages"
            ws.write(d)
            code, _, err = run("validate", str(ws.json))
            self.assertEqual(code, 0, err)
            self.assertIn("th-stale", err)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        # Stale Thai behavior must NOT appear in capability table, verdict, or case-1 (goal is not stale)
        cap_and_verdict = page.split('class="se-cap-table"', 1)[1].split('class="se-meta-foot"', 1)[0]
        self.assertNotIn("จัดการหน้าสแกนได้", cap_and_verdict)
        self.assertIn('<span data-l="th">handles rotated scanned pages</span>', cap_and_verdict)
        self.assertIn('<a class="se-cap-link" href="#case-1">handles rotated scanned pages</a>', cap_and_verdict)
        # Stale Thai check texts for eval.1 must NOT appear (must fall back to English)
        self.assertNotIn("ผลลัพธ์ระบุว่าหน้าเอกสารผ่าน OCR แล้ว", page)
        self.assertNotIn("สรุประบุชื่อเอกสาร", page)
        # Fresh Thai for eval.2 still renders
        self.assertIn("ยังคงรูปแบบสรุปพื้นฐานไว้", page)

    def test_r1_3_inconsistent_pass_verdict_never_says_ready_to_ship(self):
        d = sample()
        d["gate"] = {"verdict": "pass", "blocked_by": [], "reasons": []}
        # sample() has eval 1 full new = fail
        with Workspace() as ws:
            ws.write(d)
            out = ws.root / "o.html"
            self.assertEqual(run("render", str(ws.json), "-o", str(out))[0], 0)
            page = out.read_text(encoding="utf-8")
        head = page.split('id="se-head"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("Ready to ship", head)
        self.assertNotIn("ปล่อยใช้ได้", head)
        self.assertNotIn("all cases pass", head)
        self.assertNotIn("ทำได้ครบทุกเรื่อง", head)
        self.assertIn("contradicts itself", head)
        self.assertIn("ผลขัดแย้งกันเอง", head)
        self.assertIn('href="#case-1"', head)


if __name__ == "__main__":
    unittest.main()
