import contextlib
import copy
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "signoff-artifact"
FIXTURE = SKILL / "examples" / "sample-signoff" / "signoff.json"
sys.path.insert(0, str(SKILL / "scripts"))

import signoff_sync as so  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = so.main(list(argv))
    return code, out.getvalue()


def load():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def codes(data, severity=None, root=None):
    found = so.validate_data(data, root or FIXTURE.parent, json.dumps(data))
    return [f.code for f in found if severity is None or f.severity == severity]


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, data, name="signoff.json"):
        path = self.tmp / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path


class ValidateTests(TmpCase):
    def test_valid_fixture_passes_strict(self):
        code, _ = run("validate", str(FIXTURE), "--strict")
        self.assertEqual(code, 0)

    def test_missing_lens(self):
        data = load()
        del data["lenses"]["fit"]
        self.assertIn("missing-lens", codes(data, "error"))

    def test_duplicate_lens_key_in_raw_json(self):
        raw = FIXTURE.read_text(encoding="utf-8").replace('"fit": {', '"fit": {"status": "pass", "evidence": "x"}, "fit": {', 1)
        path = self.tmp / "signoff.json"
        path.write_text(raw, encoding="utf-8")
        code, out = run("validate", str(path))
        self.assertEqual(code, 1)
        self.assertIn("duplicate-lens", out)

    def test_null_lens_is_an_error_not_a_crash(self):
        data = load()
        data["lenses"]["fit"] = None
        self.assertIn("bad-shape", codes(data, "error"))
        code, _ = run("render", str(self.write(data)))
        self.assertEqual(code, 1)

    def test_unknown_lens_and_blank_evidence(self):
        data = load()
        data["lenses"]["style"] = {"status": "pass", "evidence": "x"}
        data["lenses"]["quality"]["evidence"] = "  "
        found = codes(data, "error")
        self.assertIn("unknown-lens", found)
        self.assertIn("bad-shape", found)

    def test_na_needs_reason_except_experience(self):
        data = load()
        data["lenses"]["fit"] = {"status": "n/a", "evidence": "none"}
        self.assertIn("na-no-reason", codes(data, "error"))
        data["lenses"]["fit"]["reason"] = "No scope pages exist for this work."
        self.assertNotIn("na-no-reason", codes(data))

    def test_invalid_statuses(self):
        for mutate in (lambda d: d["work"].update(verdict="done"),
                       lambda d: d["lenses"]["fit"].update(status="ok"),
                       lambda d: d["use_cases"][0]["tests"][0].update(status="skipped"),
                       lambda d: d["review_rounds"][0]["findings"][0].update(severity="huge")):
            data = load()
            mutate(data)
            self.assertIn("bad-status", codes(data, "error"))

    def test_bad_schema_and_duplicate_uc(self):
        data = load()
        data["schema"] = "signoff/2"
        data["use_cases"][1]["id"] = "UC1"
        found = codes(data, "error")
        self.assertIn("bad-schema", found)
        self.assertIn("duplicate-id", found)

    def test_unsafe_links_are_errors_and_never_anchored(self):
        for bad in ("../secret.md", "javascript:alert(1)", "http://example.com/x", "/etc/passwd", "C:/x", "https://user@example.com/x", "https://example.com:8080/x"):
            data = load()
            data["work"]["scope_links"][0]["path_or_url"] = bad
            data["review_rounds"][0]["report_ref"] = bad
            self.assertIn("bad-link", codes(data, "error"), bad)

    def test_render_refuses_path_traversal(self):
        data = load()
        data["work"]["scope_links"][0]["path_or_url"] = "../outside.md"
        path = self.write(data)
        code, _ = run("render", str(path))
        self.assertEqual(code, 1)
        self.assertFalse((self.tmp / "signoff.html").exists())

    def test_ready_with_open_blocker_warns(self):
        data = load()
        data["review_rounds"][0]["findings"][0]["action"] = "open"
        self.assertIn("ready-with-open-blocker", codes(data, "warning"))
        path = self.write(data)
        self.assertEqual(run("validate", str(path), "--strict")[0], 1)
        self.assertEqual(run("validate", str(path))[0], 0)  # a warning only fails under --strict

    def test_ready_with_inconclusive_lens_warns(self):
        data = load()
        data["lenses"]["fit"]["status"] = "inconclusive"
        self.assertIn("ready-with-inconclusive", codes(data, "warning"))
        data["work"]["verdict"] = "inconclusive"
        self.assertNotIn("ready-with-inconclusive", codes(data))

    def test_multi_repo_commits(self):
        data = load()
        self.assertEqual(len(data["work"]["repos"]), 2)
        self.assertNotIn("unknown-commit", codes(data))
        data["use_cases"][1]["commits"].append("deadbee")
        self.assertIn("unknown-commit", codes(data, "warning"))
        page = so.Signoff(load(), FIXTURE.parent, FIXTURE.parent).page()
        for sha in ("e4f5a6b", "f6a7b8c", "9b8a7c6"):
            self.assertIn(sha, page)
        self.assertIn("pdf-summary-docs", page)

    def test_skill_eval_validation(self):
        data = load()
        data["skill_eval"]["gate_verdict"] = "pass-ish"
        self.assertIn("bad-status", codes(data, "error"))
        data = load()
        data["skill_eval"]["results_link"] = "benchmark.md"
        self.assertIn("fallback-note-missing", codes(data, "warning"))
        data["skill_eval"]["fallback_note"] = "Skill-eval plugin unavailable."
        self.assertNotIn("fallback-note-missing", codes(data))
        data["skill_eval"]["results_link"] = "skill-eval.html"  # the rendered page needs no fallback note
        del data["skill_eval"]["fallback_note"]
        self.assertNotIn("fallback-note-missing", codes(data))
        data = load()
        del data["skill_eval"]
        self.assertEqual(codes(data, "error"), [])

    def test_exit_codes_for_bad_input(self):
        self.assertEqual(run("validate", str(self.tmp / "nope.json"))[0], 2)
        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        self.assertEqual(run("validate", str(bad))[0], 2)
        arr = self.tmp / "arr.json"
        arr.write_text("[]", encoding="utf-8")
        self.assertEqual(run("validate", str(arr))[0], 2)

    def test_wrong_shapes_do_not_crash(self):
        data = load()
        data["use_cases"] = "oops"
        data["lenses"] = []
        data["work"]["repos"] = [1]
        code, _ = run("validate", str(self.write(data)))
        self.assertEqual(code, 1)


class RenderTests(TmpCase):
    def render(self, data, **kw):
        path = self.write(data)
        code, _ = run("render", str(path), *sum(([k, v] for k, v in kw.items()), []))
        self.assertEqual(code, 0)
        return (self.tmp / "signoff.html").read_text(encoding="utf-8")

    def test_default_output_is_stem_html_with_both_languages(self):
        shutil.copy(FIXTURE.with_name("signoff.th.json"), self.tmp / "signoff.th.json")
        page = self.render(load())
        self.assertIn('data-l="en"', page)
        self.assertIn('data-l="th"', page)
        self.assertIn("สรุป PDF: หน้าสแกน", page)
        self.assertTrue((self.tmp / "fonts").is_dir())

    def test_scope_link_labels_are_translated(self):
        shutil.copy(FIXTURE.with_name("signoff.th.json"), self.tmp / "signoff.th.json")
        page = self.render(load())
        self.assertIn('data-l="th">รายงานขอบเขต</span></a>', page)

    def test_output_flag_and_dry_run(self):
        path = self.write(load())
        out = self.tmp / "sub" / "x.html"
        self.assertEqual(run("render", str(path), "-o", str(out), "--dry-run")[0], 0)
        self.assertFalse(out.exists())
        self.assertEqual(run("render", str(path), "-o", str(out))[0], 0)
        self.assertTrue(out.is_file())

    def test_bad_theme_exits_2(self):
        self.assertEqual(run("render", str(self.write(load())), "--theme", "nope")[0], 2)

    def test_inconclusive_is_separate_from_passed(self):
        page = self.render(load())
        section = page.split('id="so-inconclusive"')[1].split("</section>")[0]
        self.assertIn("Large-scan timing", section)
        self.assertIn("test_large_scan_timing", section)
        self.assertNotIn("test_scanned_pdf", section)
        self.assertIn("2 passed", page)  # UC1
        self.assertIn("1 passed", page)  # UC2 counts the inconclusive test apart
        self.assertIn("1 inconclusive", page)
        self.assertIn("st-inconclusive", page)

    def test_empty_inconclusive_section_still_renders(self):
        data = load()
        data["inconclusive_checks"] = []
        data["use_cases"][1]["tests"][1]["status"] = "pass"
        page = self.render(data)
        self.assertIn('id="so-inconclusive"', page)
        self.assertNotIn("test_large_scan_timing</td><td>No", page.split('id="so-inconclusive"')[1].split("</section>")[0])

    def test_skill_eval_card_is_optional(self):
        self.assertIn('id="so-skill-eval"', self.render(load()))
        data = load()
        del data["skill_eval"]
        self.assertNotIn('id="so-skill-eval"', self.render(data))

    def test_verdict_chips_carry_text_not_only_colour(self):
        data = load()
        data["work"]["verdict"] = "blocked"
        page = self.render(data)
        self.assertIn("st-block", page)
        self.assertIn("Blocked", page)

    def test_html_is_escaped(self):
        data = load()
        evil = '<script>alert(1)</script>"><img src=x onerror=alert(1)>'
        data["work"]["title"] = evil
        data["summary"]["goal"] = evil
        data["use_cases"][0]["tests"][0]["name"] = evil
        data["use_cases"][0]["id"] = evil
        data["work"]["repos"][0]["commits"][0]["message"] = evil
        data["open_items"] = [evil]
        data["skill_eval"]["arms"] = [evil, {"k": evil}]
        data["lenses"]["fit"]["evidence"] = evil
        page = self.render(data)
        self.assertNotIn("<script>alert(1)", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)", page)

    def test_no_link_for_unsafe_value_even_if_it_slips_through(self):
        r = so.Signoff(load(), FIXTURE.parent, FIXTURE.parent)
        self.assertNotIn("<a ", r.ref("javascript:alert(1)"))
        self.assertNotIn("<a ", r.ref("../x.md"))
        self.assertIn('href="https://claude.ai/x"', r.ref("https://claude.ai/x"))

    def test_print_css(self):
        page = self.render(load())
        self.assertIn("@media print", page)
        self.assertIn("break-inside: avoid", page)
        self.assertNotIn("<details", page)  # nothing collapsed, so a printout shows everything

    def test_status_tokens_from_shared_core(self):
        page = self.render(load())
        for cls in ("st-pass", "st-inconclusive", "st-concern"):
            self.assertIn(cls, page)
        self.assertIn("--inconclusive-bg", page)


class I18nTests(TmpCase):
    def test_fixture_thai_is_complete(self):
        code, out = run("i18n-diff", str(FIXTURE))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])

    def test_missing_thai_file_warns(self):
        path = self.write(load())
        found = [f.code for f in so.th_findings(load(), path)]
        self.assertEqual(found, ["th-missing"])
        self.assertEqual(run("validate", str(path), "--strict")[0], 1)
        self.assertEqual(run("validate", str(path))[0], 0)
        _, out = run("i18n-diff", str(path))
        self.assertIn("summary", {i["key"] for i in json.loads(out)})

    def test_stale_and_missing_entries(self):
        path = self.write(load())
        th = json.loads(FIXTURE.with_name("signoff.th.json").read_text(encoding="utf-8"))
        th["summary"]["text"].pop("goal")  # missing
        th["work"]["source_hash"] = "000000000000"  # stale
        (self.tmp / "signoff.th.json").write_text(json.dumps(th, ensure_ascii=False), encoding="utf-8")
        _, out = run("i18n-diff", str(path))
        status = {i["key"]: i["status"] for i in json.loads(out)}
        self.assertEqual(status, {"summary": "missing", "work": "stale"})
        self.assertEqual({f.code for f in so.th_findings(load(), path)}, {"th-missing", "th-stale"})

    def test_editing_english_makes_thai_stale(self):
        data = load()
        data["summary"]["outcome"] = "Changed outcome."
        path = self.write(data)
        shutil.copy(FIXTURE.with_name("signoff.th.json"), self.tmp / "signoff.th.json")
        _, out = run("i18n-diff", str(path))
        self.assertEqual({i["key"]: i["status"] for i in json.loads(out)}, {"summary": "stale"})

    def test_corrupt_thai_file_exits_2(self):
        path = self.write(load())
        (self.tmp / "signoff.th.json").write_text("{oops", encoding="utf-8")
        self.assertEqual(run("i18n-diff", str(path))[0], 2)
        self.assertEqual(run("validate", str(path))[0], 2)

    def test_so_keys_exist_in_both_catalogs(self):
        en = json.loads((REPO / "shared" / "i18n" / "en.json").read_text(encoding="utf-8"))
        th = json.loads((REPO / "shared" / "i18n" / "th.json").read_text(encoding="utf-8"))
        so_en = {k for k in en if k.startswith("so_")}
        self.assertTrue(so_en)
        self.assertEqual(so_en, {k for k in th if k.startswith("so_")})
        template = (SKILL / "templates" / "signoff.html").read_text(encoding="utf-8")
        import re
        for key in re.findall(r"\{\{ui:(\w+)\}\}", template):
            self.assertIn(key, en)


class SharedMissingTests(TmpCase):
    def test_missing_shared_exits_2(self):
        plugin = self.tmp / "plugin"
        shutil.copytree(SKILL, plugin / "skills" / "signoff-artifact")  # no shared/ next to skills/
        import subprocess
        done = subprocess.run([sys.executable, str(plugin / "skills" / "signoff-artifact" / "scripts" / "signoff_sync.py"), "validate", str(FIXTURE)],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 2)
        self.assertIn("shared/", done.stderr)
        self.assertNotIn("Traceback", done.stderr)


if __name__ == "__main__":
    unittest.main()
