import contextlib
import io
import json
import re
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "signoff-artifact"
SAMPLE = SKILL / "examples" / "sample-signoff"
FIXTURE = SAMPLE / "signoff.json"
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


def png_bytes(width=4, height=3):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    rows = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(SAMPLE / "media", self.tmp / "media")

    def write(self, data, name="signoff.json"):
        path = self.tmp / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def tmp_codes(self, data, severity=None):
        return codes(data, severity, root=self.tmp)

    def render(self, data, **kw):
        path = self.write(data)
        code, _ = run("render", str(path), *sum(([k, v] for k, v in kw.items()), []))
        self.assertEqual(code, 0)
        return (self.tmp / "signoff.html").read_text(encoding="utf-8")


class ValidateTests(TmpCase):
    def test_valid_fixture_passes_strict(self):
        code, _ = run("validate", str(FIXTURE), "--strict")
        self.assertEqual(code, 0)

    def test_missing_lens(self):
        data = load()
        del data["lenses"]["fit"]
        self.assertIn("missing-lens", codes(data, "error"))

    def test_duplicate_lens_key_in_raw_json(self):
        raw = FIXTURE.read_text(encoding="utf-8").replace('"fit": {', '"fit": {"status": "pass", "summary": "x", "highlights": []}, "fit": {', 1)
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

    def test_unknown_lens_and_blank_summary(self):
        data = load()
        data["lenses"]["style"] = {"status": "pass", "summary": "x", "highlights": []}
        data["lenses"]["quality"]["summary"] = "  "
        found = codes(data, "error")
        self.assertIn("unknown-lens", found)
        self.assertIn("bad-shape", found)

    def test_na_needs_a_reason_on_every_lens_and_shows_it(self):
        data = load()
        data["lenses"]["experience"] = {"status": "n/a", "summary": "No screens in this work."}
        self.assertIn("na-no-reason", codes(data, "error"))
        data["lenses"]["experience"]["reason"] = "This work has no user interface."
        self.assertNotIn("na-no-reason", codes(data))
        data["lenses"]["fit"] = {"status": "n/a", "summary": "None."}
        self.assertIn("na-no-reason", codes(data, "error"))

    def test_a_lens_that_applies_needs_a_highlight(self):
        data = load()
        data["lenses"]["fit"]["highlights"] = []
        self.assertIn("missing-field", codes(data, "error"))

    def test_invalid_statuses(self):
        for mutate in (lambda d: d["work"].update(verdict="done"),
                       lambda d: d["lenses"]["fit"].update(status="ok"),
                       lambda d: d["use_cases"][0]["scenarios"][0].update(kind="happy"),
                       lambda d: d["use_cases"][0]["scenarios"][0]["trace"]["steps"][0].update(kind="shout")):
            data = load()
            mutate(data)
            self.assertIn("bad-status", codes(data, "error"))

    def test_inconclusive_is_rejected_everywhere(self):
        for mutate in (lambda d: d["work"].update(verdict="inconclusive"),
                       lambda d: d["lenses"]["fit"].update(status="inconclusive"),
                       lambda d: d["skill_eval"].update(gate_verdict="inconclusive")):
            data = load()
            mutate(data)
            self.assertIn("inconclusive-not-allowed", codes(data, "error"))
            code, _ = run("render", str(self.write(data)))
            self.assertEqual(code, 1)
            self.assertFalse((self.tmp / "signoff.html").exists())

    def test_review_rounds_and_inconclusive_sections_are_not_part_of_a_signoff(self):
        for section, value in (("review_rounds", []), ("inconclusive_checks", []), ("open_items", []), ("out_of_scope", ["x"])):
            data = load()
            data[section] = value
            self.assertIn("removed-section", codes(data, "error"), section)

    def test_test_lists_and_commit_tables_are_gone(self):
        for mutate in (lambda d: d["use_cases"][0].update(tests=[]),
                       lambda d: d["use_cases"][0].update(commits=["e4f5a6b"]),
                       lambda d: d["work"]["repos"][0].update(commits=[{"sha": "e4f5a6b", "message": "x"}])):
            data = load()
            mutate(data)
            self.assertIn("removed-field", codes(data, "error"))

    def test_bad_schema_and_duplicate_ids(self):
        data = load()
        data["schema"] = "signoff/0"
        data["use_cases"][1]["id"] = "UC1"
        data["use_cases"][0]["scenarios"][1]["id"] = "s1"
        data["work"]["repos"][1]["name"] = "pdf-summary"
        found = codes(data, "error")
        self.assertIn("bad-schema", found)
        self.assertEqual(found.count("duplicate-id"), 3)

    def test_every_use_case_needs_scenarios_with_observable_evidence(self):
        data = load()
        data["use_cases"][0]["scenarios"] = []
        self.assertIn("missing-field", codes(data, "error"))
        data = load()
        scenario = data["use_cases"][0]["scenarios"][2]
        del scenario["trace"]
        self.assertIn("no-evidence", codes(data, "error"))
        scenario["trace"] = {"steps": []}
        self.assertIn("missing-field", codes(data, "error"))

    def test_every_repo_needs_a_plain_language_summary(self):
        data = load()
        del data["work"]["repos"][0]["summary"]
        self.assertIn("missing-field", codes(data, "error"))
        data = load()
        data["work"]["repos"][0]["summary"] = "  "
        self.assertIn("bad-shape", codes(data, "error"))

    def test_unit_test_counts_are_checked(self):
        for bad in ({"passed": 5, "total": 4}, {"passed": -1, "total": 4}, {"passed": "5", "total": 5}, {"passed": 0, "total": 0}):
            data = load()
            data["work"]["repos"][0]["unit_tests"] = bad
            self.assertIn("bad-shape", codes(data, "error"), bad)
        data = load()
        data["work"]["repos"][0]["unit_tests"] = {"passed": 34, "total": 35}
        self.assertIn("ready-with-failing-tests", codes(data, "warning"))
        data["work"]["verdict"] = "changes-needed"
        self.assertNotIn("ready-with-failing-tests", codes(data))

    def test_lens_refs_must_name_a_scenario(self):
        data = load()
        data["lenses"]["correctness"]["highlights"][0]["refs"] = ["UC9/s1"]
        self.assertIn("bad-ref", codes(data, "error"))

    def test_unsafe_links_are_errors_and_never_anchored(self):
        for bad in ("../secret.md", "javascript:alert(1)", "http://example.com/x", "/etc/passwd", "C:/x", "https://user@example.com/x", "https://example.com:8080/x"):
            data = load()
            data["skill_eval"]["results_link"] = bad
            self.assertIn("bad-link", codes(data, "error"), bad)

    def test_render_refuses_path_traversal(self):
        data = load()
        data["skill_eval"]["results_link"] = "../outside.md"
        code, _ = run("render", str(self.write(data)))
        self.assertEqual(code, 1)
        self.assertFalse((self.tmp / "signoff.html").exists())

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
        data["deferred"] = {}
        code, _ = run("validate", str(self.write(data)))
        self.assertEqual(code, 1)


class MediaTests(TmpCase):
    def set_shot(self, data, src):
        data["use_cases"][0]["scenarios"][0]["screenshots"][0]["src"] = src
        return data

    def test_unsafe_media_paths_are_rejected_and_nothing_is_rendered(self):
        for bad in ("../outside.png", "/etc/passwd.png", "C:/x.png", "media\\shot-s1-desktop.png", "https://example.com/x.png", "javascript:alert(1)", "data:image/png;base64,AAAA", "//host/x.png"):
            data = self.set_shot(load(), bad)
            self.assertIn("bad-media", self.tmp_codes(data, "error"), bad)
            code, _ = run("render", str(self.write(data)))
            self.assertEqual(code, 1, bad)
            self.assertFalse((self.tmp / "signoff.html").exists(), bad)

    def test_a_symlink_out_of_the_workspace_is_rejected(self):
        outside = self.tmp.parent / (self.tmp.name + "-outside")
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "secret.png").write_bytes(png_bytes())
        try:
            (self.tmp / "media" / "link.png").symlink_to(outside / "secret.png")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not permitted here (inconclusive, not passed)")
        self.assertIn("bad-media", self.tmp_codes(self.set_shot(load(), "media/link.png"), "error"))

    def test_missing_file_wrong_extension_and_wrong_content(self):
        self.assertIn("media-missing", self.tmp_codes(self.set_shot(load(), "media/nope.png"), "error"))
        (self.tmp / "media" / "doc.txt").write_text("hi", encoding="utf-8")
        self.assertIn("bad-media", self.tmp_codes(self.set_shot(load(), "media/doc.txt"), "error"))
        (self.tmp / "media" / "fake.png").write_text("not a png", encoding="utf-8")
        self.assertIn("bad-media", self.tmp_codes(self.set_shot(load(), "media/fake.png"), "error"))

    def test_oversized_media_is_rejected(self):
        (self.tmp / "media" / "big.png").write_bytes(png_bytes() + b"\0" * (so.MAX_MEDIA_BYTES + 1))
        self.assertIn("media-too-large", self.tmp_codes(self.set_shot(load(), "media/big.png"), "error"))

    def test_screenshots_need_a_caption_and_a_viewport(self):
        data = load()
        del data["use_cases"][0]["scenarios"][0]["screenshots"][0]["viewport"]
        del data["use_cases"][0]["scenarios"][0]["screenshots"][1]["caption"]
        self.assertEqual(self.tmp_codes(data, "error").count("missing-field"), 2)

    def test_header_readers_find_the_size_of_every_raster_type(self):
        self.assertEqual(so.image_size(png_bytes(7, 5), ".png"), (7, 5))
        jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x20\x00\x30\x03" + b"\0" * 12
        self.assertEqual(so.image_size(jpeg, ".jpg"), (48, 32))
        vp8x = b"RIFF\0\0\0\0WEBPVP8X" + b"\0" * 8 + (63).to_bytes(3, "little") + (31).to_bytes(3, "little")
        self.assertEqual(so.image_size(vp8x, ".webp"), (64, 32))
        vp8 = b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 10 + struct.pack("<HH", 40, 20)
        self.assertEqual(so.image_size(vp8, ".webp"), (40, 20))
        self.assertIsNone(so.image_size(b"junk", ".png"))
        self.assertIsNone(so.image_size(png_bytes(), ".jpg"))

    def test_jpeg_and_webp_are_accepted_when_the_header_is_real(self):
        (self.tmp / "media" / "ok.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x20\x00\x30\x03" + b"\0" * 12)
        data = self.set_shot(load(), "media/ok.jpg")
        self.assertEqual(self.tmp_codes(data, "error"), [])
        self.assertIn("data:image/jpeg;base64,", self.render(data))

    def test_svg_is_sanitized_and_reported(self):
        (self.tmp / "media" / "evil.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" onload="alert(1)"><script>alert(1)</script><rect width="5" height="5" onclick="x()"/>'
            '<foreignObject><div>hi</div></foreignObject></svg>', encoding="utf-8")
        data = self.set_shot(load(), "media/evil.svg")
        self.assertIn("svg-sanitized", self.tmp_codes(data, "warning"))
        page = self.render(data)
        self.assertNotIn("alert(1)", page)
        self.assertNotIn("foreignObject", page)
        self.assertNotIn("onclick", page)

    def test_svg_style_and_remote_urls_are_stripped_in_any_case(self):
        (self.tmp / "media" / "css.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="5" height="5" style="position:fixed;background-image:URL(https://attacker.example/p)"/>'
            '<rect width="1" height="1" fill="URL(https://attacker.example/q)"/></svg>', encoding="utf-8")
        data = self.set_shot(load(), "media/css.svg")
        self.assertIn("svg-sanitized", self.tmp_codes(data, "warning"))
        page = self.render(data)
        self.assertNotIn("attacker.example", page)
        self.assertNotIn("position:fixed", page)

    def test_negative_viewbox_origin_and_uppercase_url_refs_work(self):
        (self.tmp / "media" / "neg.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-10 -10 20 20"><defs><marker id="a"><path d="M0 0"/></marker></defs>'
            '<line x1="0" y1="0" x2="5" y2="5" marker-end="URL( #a)"/><line x1="0" y1="0" x2="5" y2="5" marker-end="URL(#a)"/></svg>', encoding="utf-8")
        data = self.set_shot(load(), "media/neg.svg")
        self.assertEqual(self.tmp_codes(data, "error"), [])
        page = self.render(data)
        self.assertRegex(page, r'(?i)marker-end="URL\(#m\d+-a\)"')

    def test_svg_numbers_may_use_leading_dots_and_exponents(self):
        for box in ("-.5 -.5 20 20", "0 0 1e2 1e2"):
            (self.tmp / "media" / "n.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}"><rect width="1" height="1"/></svg>', encoding="utf-8")
            self.assertEqual(self.tmp_codes(self.set_shot(load(), "media/n.svg"), "error"), [], box)
        (self.tmp / "media" / "z.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 0 5"><rect/></svg>', encoding="utf-8")
        self.assertIn("bad-media", self.tmp_codes(self.set_shot(load(), "media/z.svg"), "error"))

    def test_svg_viewbox_must_be_unitless_numbers(self):
        for box in ("0 0 100px 100px", "0 0 abc 5"):
            (self.tmp / "media" / "u.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}"><rect width="1" height="1"/></svg>', encoding="utf-8")
            self.assertIn("bad-media", self.tmp_codes(self.set_shot(load(), "media/u.svg"), "error"), box)
        (self.tmp / "media" / "u.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100px 100px" width="40" height="20"><rect width="1" height="1"/></svg>', encoding="utf-8")
        loaded = so.load_media(self.tmp, "media/u.svg")  # a bad viewBox falls back to width/height and is rewritten
        self.assertEqual((loaded["width"], loaded["height"]), (40, 20))
        self.assertIn('viewBox="0 0 40 20"', so.scope_svg(loaded["svg"], "m1-", "x"))

    def test_local_hrefs_are_percent_encoded(self):
        r = so.Signoff(load(), FIXTURE.parent, FIXTURE.parent)
        self.assertIn('href="report%231%20x.html"', r.ref("report#1 x.html"))

    def test_scope_links_and_summary_highlight_are_removed(self):
        data = load()
        data["work"]["scope_links"] = [{"label": "Scope report", "path_or_url": "SCOPE-REPORT-1.md"}]
        data["summary"]["highlight"] = "callout"
        found = [f.where for f in so.validate_data(data, FIXTURE.parent) if f.code == "removed-field"]
        self.assertEqual(sorted(found), ["summary.highlight", "work.scope_links"])

    def test_sample_webp_screenshots_are_real_lossy_and_lossless_files(self):
        kinds = set()
        for name, size in (("shot-s1-desktop", (1280, 780)), ("shot-s1-mobile", (360, 740)), ("shot-s2-error", (1280, 620))):
            raw = (FIXTURE.parent / "media" / f"{name}.webp").read_bytes()
            kinds.add(raw[12:16])
            self.assertEqual(so.image_size(raw, ".webp"), size, name)
        self.assertEqual(kinds, {b"VP8 ", b"VP8L"})

    def test_truncated_webp_is_rejected(self):
        for tail in (b"VP8X", b"VP8L", b"VP8 "):
            self.assertIsNone(so.image_size(b"RIFF" + bytes(4) + b"WEBP" + tail, ".webp"), tail)

    def test_explicit_null_on_an_optional_list_is_an_error_not_a_crash(self):
        data = load()
        data["lenses"]["correctness"]["highlights"][0]["refs"] = None
        data["work"]["repos"][0]["highlights"] = None
        found = self.tmp_codes(data, "error")
        self.assertEqual(found.count("bad-shape"), 2)
        self.assertEqual(run("render", str(self.write(data)))[0], 1)

    def test_unusable_svg_is_an_error(self):
        for name, text in (("a.svg", "<html/>"), ("b.svg", "<!DOCTYPE svg [<!ENTITY x 'y'>]><svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 1 1'/>"),
                           ("c.svg", "<svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>")):
            (self.tmp / "media" / name).write_text(text, encoding="utf-8")
            self.assertIn("bad-media", self.tmp_codes(self.set_shot(load(), f"media/{name}"), "error"), name)


class RenderTests(TmpCase):
    def test_default_output_is_stem_html_with_both_languages(self):
        shutil.copy(SAMPLE / "signoff.th.json", self.tmp / "signoff.th.json")
        page = self.render(load())
        self.assertIn('data-l="en"', page)
        self.assertIn('data-l="th"', page)
        self.assertIn("สรุป PDF: หน้าสแกน", page)
        self.assertIn("ยูนิตเทสต์ผ่านทั้งหมด (35/35)", page)
        self.assertTrue((self.tmp / "fonts").is_dir())

    def test_output_flag_and_dry_run(self):
        path = self.write(load())
        out = self.tmp / "sub" / "x.html"
        self.assertEqual(run("render", str(path), "-o", str(out), "--dry-run")[0], 0)
        self.assertFalse(out.exists())
        self.assertEqual(run("render", str(path), "-o", str(out))[0], 0)
        self.assertTrue(out.is_file())

    def test_bad_theme_exits_2(self):
        self.assertEqual(run("render", str(self.write(load())), "--theme", "nope")[0], 2)

    def test_three_tabs_and_five_lens_subtabs(self):
        page = self.render(load())
        for tab in ("overview", "usecases", "lenses"):
            self.assertIn(f'id="view-{tab}"', page)
            self.assertIn(f'href="#{tab}"', page)
        self.assertEqual(len(re.findall(r'<section class="tab-section', page)), 3)
        self.assertEqual(len(re.findall(r'role="tab"', page)), 5)
        self.assertEqual(len(re.findall(r'role="tabpanel"', page)), 5)
        for name in so.LENSES:
            self.assertIn(f'data-lens-btn="{name}"', page)
            self.assertIn(f'id="lens-{name}"', page)
        self.assertIn("data-set-lang", page)

    def test_n_a_experience_lens_is_muted_with_its_reason_never_hidden(self):
        data = load()
        data["lenses"]["experience"] = {"status": "n/a", "summary": "Nothing to look at.", "reason": "This work has no user interface."}
        page = self.render(data)
        self.assertIn('class="so-lt muted"', page)
        self.assertIn('data-lens-btn="experience"', page)
        panel = page.split('id="lens-experience"')[1].split('role="tabpanel"')[0]
        self.assertIn("This work has no user interface.", panel)
        self.assertIn("so-pill na", panel)

    def test_overview_explains_each_repo_in_words_with_a_quiet_unit_test_line(self):
        page = self.render(load())
        overview = page.split('id="view-overview"')[1].split('id="view-usecases"')[0]
        self.assertIn("The summarizer can now read scanned PDFs", overview)
        self.assertIn("All unit tests pass (35/35)", overview)
        self.assertIn("All unit tests pass (8/8)", overview)
        for noise in ("e4f5a6b", "base_commit", "feat: OCR"):
            self.assertNotIn(noise, page)
        self.assertNotIn("<table", overview)

    def test_a_partial_unit_test_result_is_shown_honestly(self):
        data = load()
        data["work"]["repos"][0]["unit_tests"] = {"passed": 34, "total": 35}
        data["work"]["verdict"] = "changes-needed"
        page = self.render(data)
        self.assertIn("34 of 35 unit tests pass", page)

    def test_no_review_rounds_no_inconclusive_no_test_names(self):
        page = self.render(load()).split("<body")[1]  # the shared stylesheet keeps tokens for other skills; the page body must not mention them
        self.assertNotIn("so-rounds", page)
        self.assertNotIn("nconclusive", page)
        self.assertNotIn("Review round", page)
        self.assertNotIn("test_", page)

    def test_deferred_section_lists_reason_and_revisit(self):
        page = self.render(load())
        deferred = page.split('id="so-deferred"')[1].split("</section>")[0]
        self.assertIn("Handwriting recognition", deferred)
        self.assertIn("Revisit when", deferred)
        data = load()
        data["deferred"] = []
        self.assertIn("Nothing was deferred.", self.render(data))

    def test_use_cases_show_every_scenario_with_its_evidence(self):
        page = self.render(load())
        cases = page.split('id="view-usecases"')[1].split('id="view-lenses"')[0]
        self.assertIn('class="side"', cases)
        for uc in ("uc-UC1", "uc-UC2"):
            self.assertIn(f'id="{uc}"', cases)
        self.assertEqual(len(re.findall(r'class="card so-scn ', cases)), 6)
        for kind in ("good", "bad", "edge"):
            self.assertIn(f'so-tag {kind}', cases)
        self.assertEqual(cases.count('<table class="so-trace-table">'), 6)
        self.assertIn("Mobile 360px", cases)
        self.assertIn("Desktop 1280px", cases)
        self.assertIn("pdf-summary run mixed.pdf --json", cases)
        self.assertIn("What the user sees", cases)
        self.assertIn("What happened behind the scenes", cases)

    def test_screenshots_are_embedded_and_zoomable(self):
        page = self.render(load())
        self.assertIn("data:image/webp;base64,", page)
        self.assertNotIn('src="media/', page)
        self.assertIn('class="expand"', page)
        self.assertIn('class="diagram-frame"', page)
        self.assertIn('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 780"', page)  # a raster is wrapped so the shared viewer zooms it

    def test_inline_svgs_get_their_own_ids(self):
        page = self.render(load())
        self.assertEqual(len(re.findall(r'<marker id="m\d+-flow-uc\d-arrow"', page)), 2)
        self.assertNotIn('id="arrow"', page)
        self.assertRegex(page, r'marker-end="url\(#m\d+-flow-uc\d-arrow(-acc)?\)"')
        self.assertNotIn('fill="#m', page)  # colours are not references

    @staticmethod
    def trace_block(page, index=0):
        return page.split('<div class="so-trace">')[index + 1].split('<div class="so-trace">')[0]

    @staticmethod
    def en(markup):
        return re.findall(r'data-l="en">(.*?)</', markup)

    def test_trace_is_a_compact_table_with_the_check_below_it(self):
        block = self.trace_block(self.render(load()))
        self.assertEqual([self.en(h)[0] for h in re.findall(r"<th>(.*?)</th>", block)], ["#", "From \u2192 To", "What", "Result"])
        rows = re.findall(r'<tr><td class="so-n">(\d+)</td><td class="so-route">(.*?)</td><td>.*?</td><td class="so-result">(.*?)</td></tr>', block)
        self.assertEqual(rows, [("1", "Page &rarr; API", "202 queued"), ("2", "Worker &rarr; OCR", "ok"), ("3", "Page &rarr; API", "200 done")])
        self.assertLess(block.index("</table>"), block.index('class="so-check pass"'), "the check is a line under the table, not a row")
        self.assertEqual(block.count("so-check pass"), 1)
        self.assertNotIn("so-step", block)

    def test_trace_has_thai_headers_and_labels_for_the_language_toggle(self):
        block = self.trace_block(self.render(load()))
        self.assertIn('data-l="th">\u0e17\u0e33\u0e2d\u0e30\u0e44\u0e23<', block)
        self.assertIn('data-l="th">\u0e41\u0e2a\u0e14\u0e07\u0e02\u0e49\u0e2d\u0e21\u0e39\u0e25\u0e14\u0e34\u0e1a<', block)

    def test_raw_payloads_sit_in_a_collapsed_disclosure(self):
        block = self.trace_block(self.render(load()))
        self.assertRegex(block, r'<details class="so-raw"><summary>')
        self.assertNotIn("so-raw\" open", block)
        raw = block.split('<details class="so-raw">')[1]
        self.assertIn("202 Accepted", raw)
        self.assertIn("POST /v1/summaries", raw)
        self.assertEqual(len(re.findall(r'class="so-raw-item"', raw)), 5, "one payload per step that has one")
        self.assertNotIn("202 Accepted", block.split('<details class="so-raw">')[0], "payloads are not in the table")

    def test_print_opens_the_disclosure_and_a_narrow_screen_scrolls_the_table(self):
        js = (SKILL / "templates" / "signoff.js").read_text(encoding="utf-8")
        self.assertIn('"beforeprint"', js)
        self.assertIn("details.so-raw", js)
        self.assertIn('"afterprint"', js)
        css = (SKILL / "templates" / "signoff.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.so-trace-scroll \{[^}]*overflow-x: auto")
        self.assertRegex(css, r"\.so-trace-table \{[^}]*min-width: \d+px")
        for old in (".so-steps", ".so-step ", ".so-step-label", ".so-kind"):
            self.assertNotIn(old, css, f"old trace style left behind: {old}")

    def test_old_trace_data_without_the_new_fields_still_renders(self):
        data = load()
        for uc in data["use_cases"]:
            for scenario in uc["scenarios"]:
                for step in scenario["trace"]["steps"]:
                    for key in ("from", "to", "result", "pair", "passed"):
                        step.pop(key, None)
        self.assertEqual(self.tmp_codes(data, "error"), [])
        block = self.trace_block(self.render(data))
        rows = re.findall(r'<tr><td class="so-n">(\d+)</td><td class="so-route">(.*?)</td>', block)
        self.assertEqual(len(rows), 5, "one row per step, the check is a line")
        self.assertIn('<span class="so-dir out">', rows[0][1])
        self.assertIn('<span class="so-dir in">', rows[1][1])
        self.assertIn("so-check pass", block)

    def test_pair_folds_a_response_into_the_row_above(self):
        data = load()
        steps = data["use_cases"][0]["scenarios"][0]["trace"]["steps"]
        steps[1].pop("pair")
        block = self.trace_block(self.render(data))
        self.assertEqual(len(re.findall(r'<td class="so-n">', block)), 4)

    def test_pair_is_only_valid_on_a_response_after_an_outbound_step(self):
        for index, pair_step in ((0, {"pair": True}), (5, {"pair": True}), (2, {"pair": True})):
            data = load()
            data["use_cases"][0]["scenarios"][0]["trace"]["steps"][index].update(pair_step)
            self.assertIn("bad-pair", self.tmp_codes(data, "error"), index)

    def test_failed_check_and_bad_field_types(self):
        data = load()
        data["use_cases"][0]["scenarios"][0]["trace"]["steps"][5]["passed"] = False
        self.assertIn('class="so-check fail"', self.render(data))
        for key, value in (("from", 3), ("result", ""), ("passed", "yes"), ("pair", "yes"), ("pair", None)):
            data = load()
            data["use_cases"][0]["scenarios"][0]["trace"]["steps"][1][key] = value
            self.assertIn("bad-shape", self.tmp_codes(data, "error"), key)

    def test_route_result_and_payloads_are_escaped(self):
        data = load()
        step = data["use_cases"][0]["scenarios"][0]["trace"]["steps"][0]
        step.update({"from": "<b>A</b>", "to": "<i>B</i>", "result": "<u>ok</u>"})
        block = self.trace_block(self.render(data))
        for raw in ("<b>A</b>", "<i>B</i>", "<u>ok</u>"):
            self.assertNotIn(raw, block)
        self.assertIn("&lt;b&gt;A&lt;/b&gt; &rarr; &lt;i&gt;B&lt;/i&gt;", block)

    def test_trace_route_and_result_are_never_translated(self):
        entries = so.build_entries(load())
        paths = {path for key, text in entries.items() if key.startswith("uc.") for path in text}
        self.assertFalse(any(path.endswith((".from", ".to", ".result")) for path in paths))

    def test_quality_lens_has_a_quiet_unit_test_line_per_repo_and_experience_has_screenshots(self):
        page = self.render(load())
        quality = page.split('id="lens-quality"')[1].split('role="tabpanel"')[0]
        self.assertIn("Unit tests by repo", quality)
        self.assertIn("35/35", quality)
        experience = page.split('id="lens-experience"')[1].split('role="tabpanel"')[0]
        self.assertIn("Mobile 360px", experience)

    def test_lens_evidence_links_to_scenarios(self):
        page = self.render(load())
        self.assertIn('href="#scn-UC1-s1"', page)
        self.assertIn('id="scn-UC1-s1"', page)

    def test_skill_eval_card_is_optional(self):
        self.assertIn('id="so-skill-eval"', self.render(load()))
        data = load()
        del data["skill_eval"]
        self.assertNotIn('id="so-skill-eval"', self.render(data))

    def test_verdict_pills_carry_a_word_and_no_heavy_tick_boxes(self):
        data = load()
        data["work"]["verdict"] = "blocked"
        page = self.render(data)
        self.assertIn("so-pill block big", page)
        self.assertIn("Blocked", page)
        self.assertNotIn('class="st ', page)  # the shared bordered tick chips are not used here
        self.assertNotIn("\\2713", page.split("</style>")[0].split(".so-pill")[1] if ".so-pill" in page else "")

    def test_html_is_escaped(self):
        data = load()
        evil = '<script>alert(1)</script>"><img src=x onerror=alert(1)>'
        scenario = data["use_cases"][0]["scenarios"][0]
        data["work"]["title"] = evil
        data["summary"]["goal"] = evil
        data["work"]["repos"][0]["summary"] = evil
        data["work"]["repos"][0]["highlights"][0] = evil
        data["use_cases"][0]["id"] = evil
        for lens in data["lenses"].values():  # the id changed, so references to it would no longer resolve
            for item in lens["highlights"]:
                item.pop("refs", None)
        data["use_cases"][0]["title"] = evil
        scenario["narrative"] = evil
        scenario["screenshots"][0]["caption"] = evil
        scenario["screenshots"][0]["viewport"] = evil
        scenario["diagram"]["caption"] = evil
        scenario["trace"]["steps"][0]["detail"] = evil
        scenario["trace"]["steps"][0]["label"] = evil
        data["deferred"][0]["item"] = evil
        data["lenses"]["fit"]["highlights"][0]["detail"] = evil
        data["skill_eval"]["arms"] = [evil, {"k": evil}]
        page = self.render(data)
        self.assertNotIn("<script>alert(1)", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)", page)

    def test_no_link_for_unsafe_value_even_if_it_slips_through(self):
        r = so.Signoff(load(), FIXTURE.parent, FIXTURE.parent)
        self.assertNotIn("<a ", r.ref("javascript:alert(1)"))
        self.assertNotIn("<a ", r.ref("../x.md"))
        self.assertIn('href="https://claude.ai/x"', r.ref("https://claude.ai/x"))

    def test_print_css_shows_everything(self):
        page = self.render(load())
        self.assertIn("@media print", page)
        self.assertIn("break-inside: avoid", page)
        self.assertEqual(page.count("<details"), page.count('<details class="so-raw">'))  # the only collapsed thing is the raw payloads...
        self.assertIn('"beforeprint"', page)  # ...and print opens them
        self.assertIn("details.so-raw", page)
        self.assertRegex(page, r"@media print \{[^@]*\.so-lens:not\(\.active\) \{ display: flex; \}")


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
        th = json.loads((SAMPLE / "signoff.th.json").read_text(encoding="utf-8"))
        th["summary"]["text"].pop("goal")  # missing
        th["work"]["source_hash"] = "000000000000"  # stale
        (self.tmp / "signoff.th.json").write_text(json.dumps(th, ensure_ascii=False), encoding="utf-8")
        _, out = run("i18n-diff", str(path))
        status = {i["key"]: i["status"] for i in json.loads(out)}
        self.assertEqual(status, {"summary": "missing", "work": "stale"})
        self.assertEqual({f.code for f in so.th_findings(load(), path)}, {"th-missing", "th-stale"})

    def test_editing_english_makes_thai_stale(self):
        data = load()
        data["use_cases"][0]["scenarios"][0]["trace"]["steps"][0]["label"] = "Changed label."
        path = self.write(data)
        shutil.copy(SAMPLE / "signoff.th.json", self.tmp / "signoff.th.json")
        _, out = run("i18n-diff", str(path))
        self.assertEqual({i["key"]: i["status"] for i in json.loads(out)}, {"uc.UC1": "stale"})

    def test_trace_payloads_are_never_translated(self):
        entries = so.build_entries(load())
        self.assertFalse(any(path.endswith("detail") and key.startswith("uc.") for key, text in entries.items() for path in text))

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
        for template in (SKILL / "templates").glob("*.html"):
            for key in re.findall(r"\{\{ui:([\w.]+)\}\}", template.read_text(encoding="utf-8")):
                self.assertIn(key, en, f"{template.name}: {key}")
        script = (SKILL / "scripts" / "signoff_sync.py").read_text(encoding="utf-8")
        for key in re.findall(r'"(so_[a-z_]*[a-z])"', script):  # full keys only; "so_kind_" style prefixes are built at run time
            self.assertIn(key, en, key)
        for kind in so.SCENARIO_KINDS:
            self.assertIn(f"so_kind_{kind}", en)
        for kind in so.STEP_KINDS:
            self.assertIn(f"so_step_{kind}", en)
        for lens in so.LENSES:
            self.assertIn(f"so_lens_{lens}", en)
            self.assertIn(f"so_q_{lens}", en)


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
