import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
UPGRADE = REPO / "skills" / "upgrade-artifact"
PAGE = REPO / "skills" / "page-artifact"
for folder in (REPO / "skills" / "solution-artifact" / "shared", UPGRADE / "scripts", PAGE / "scripts"):
    sys.path.insert(0, str(folder))

import artifact_core as core  # noqa: E402
import page_sync as ps  # noqa: E402
import system_map  # noqa: E402
import timing  # noqa: E402
import upgrade_sync as up  # noqa: E402

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def quiet(fn, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = fn(list(argv))
    return code, out.getvalue()


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)


class TimingTests(TmpCase):
    def rec(self, command, section, minutes):
        return timing.record(self.tmp, command, section, T0 + timedelta(minutes=minutes))

    def test_work_and_waiting_are_separate_and_resume_adds_up(self):
        for args in (("start", "a", 0), ("wait", "a", 10), ("start", "a", 70), ("stop", "a", 75)):
            self.rec(*args)
        entry = timing.summarize(timing.load(self.tmp))["a"]
        self.assertEqual((entry["work"], entry["wait"], entry["open"]), (15 * 60, 60 * 60, None))

    def test_long_unbroken_stretch_is_flagged_on_the_page(self):
        self.rec("start", "a", 0)
        self.rec("stop", "a", 300)
        self.rec("start", "b", 301)
        self.rec("stop", "b", 310)
        totals, renderer = timing.summarize(timing.load(self.tmp)), core.Renderer()
        self.assertIn("idle session", timing.section_line(renderer, totals, "a"))
        self.assertNotIn("idle session", timing.section_line(renderer, totals, "b"))

    def test_hide_leaves_the_times_off_and_keeps_recording(self):
        self.rec("start", "a", 0)
        shown, renderer = timing.page_totals(self.tmp), core.Renderer()
        self.assertIn("time-line", timing.section_line(renderer, shown, "a"))
        self.assertEqual(quiet(timing.main, "hide", str(self.tmp))[0], 0)
        self.rec("stop", "a", 9)
        hidden = timing.page_totals(self.tmp)
        self.assertEqual((timing.section_line(renderer, hidden, "a"), timing.total_line(renderer, hidden)), ("", ""))
        self.assertEqual(hidden["a"]["work"], 9 * 60)
        self.assertEqual(quiet(timing.main, "unhide", str(self.tmp))[0], 0)
        self.assertIn("9 min", timing.section_line(renderer, timing.page_totals(self.tmp), "a"))

    def test_start_closes_the_other_section(self):
        self.rec("start", "a", 0)
        self.rec("start", "b", 5)
        totals = timing.summarize(timing.load(self.tmp), T0 + timedelta(minutes=8))
        self.assertEqual((totals["a"]["work"], totals["b"]["work"], totals["b"]["open"]), (300, 180, "work"))

    def test_repeat_is_skipped_and_wait_needs_start(self):
        with self.assertRaises(core.DataError):
            self.rec("wait", "a", 0)
        self.rec("start", "a", 0)
        self.assertEqual(self.rec("start", "a", 3), [])

    def test_damaged_or_backdated_file_is_refused(self):
        self.rec("start", "a", 10)
        path = self.tmp / "timing.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["events"].append({"at": T0.isoformat(), "section": "a", "event": "stop"})
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(core.DataError):
            timing.load(self.tmp)

    def test_single_file_gets_its_own_timing_file(self):
        target = self.tmp / "signoff.json"
        target.write_text("{}", encoding="utf-8")
        timing.record(target, "start", "overview", T0)
        self.assertTrue((self.tmp / "signoff.timing.json").is_file())

    def test_folder_of_a_single_file_page_is_refused(self):
        (self.tmp / "page.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(core.DataError):
            self.rec("start", "a", 0)

    def test_clock_that_moves_back_and_empty_section_do_not_damage_the_file(self):
        self.rec("start", "a", 10)
        self.rec("stop", "a", 4)
        self.assertEqual(timing.summarize(timing.load(self.tmp))["a"]["work"], 0)
        with self.assertRaises(core.DataError):
            self.rec("start", " ", 20)
        self.assertEqual(len(timing.load(self.tmp)), 2)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["timing.json"])

    def test_hidden_times_stay_hidden_before_anything_is_timed(self):
        page = self.tmp / "page.json"
        shutil.copy(PAGE / "examples" / "sample-report" / "page.json", page)
        quiet(timing.main, "hide", str(page))
        self.assertEqual(quiet(ps.main, "render", str(page), "-o", str(self.tmp / "o.html"))[0], 0)
        self.assertNotIn("data-time-section", (self.tmp / "o.html").read_text(encoding="utf-8"))

    def test_total_counts_only_the_sections_on_the_page(self):
        self.rec("start", "overveiw", 0)
        self.rec("start", "overview", 5)
        self.assertIn("1/2", timing.total_line(core.Renderer(), timing.page_totals(self.tmp), ["overview", "usecases"]))

    def test_artifact_folder_may_also_hold_a_single_file_page(self):
        for name in ("signoff.json", "intent.md"):
            (self.tmp / name).write_text("{}", encoding="utf-8")
        self.assertEqual(timing.path_for(self.tmp).name, "timing.json")

    def test_existing_skills_show_the_time(self):
        """Never timed: every section says 'no data'. Timed: the real numbers."""
        scripts = {name: REPO / "skills" / name / "scripts" for name in ("solution-artifact", "signoff-artifact", "skill-eval-artifact")}
        for folder in scripts.values():
            sys.path.insert(0, str(folder))
        import artifact_sync
        import signoff_sync
        project = self.tmp / "p"
        shutil.copytree(REPO / "skills/solution-artifact/examples/sample-project/docs/artifact", project, ignore=shutil.ignore_patterns("build"))
        self.assertEqual(quiet(artifact_sync.main, "render", str(project))[0], 0)
        html = (project / "build" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('class="time-line"'), 6)
        self.assertIn("no data", html)
        timing.record(project, "start", "tab2", T0)
        timing.record(project, "stop", "tab2", T0 + timedelta(minutes=12))
        quiet(artifact_sync.main, "render", str(project))
        html = (project / "build" / "index.html").read_text(encoding="utf-8")
        self.assertIn("12 min", html)
        self.assertIn("1/6", html)
        shutil.copytree(REPO / "skills/signoff-artifact/examples/sample-signoff", self.tmp / "s", ignore=shutil.ignore_patterns("*.timing.json"))
        source = self.tmp / "s" / "signoff.json"
        timing.record(source, "start", "overview", T0)
        timing.record(source, "stop", "overview", T0 + timedelta(minutes=7))
        code, _ = quiet(signoff_sync.main, "render", str(source), "-o", str(self.tmp / "s" / "o.html"))
        self.assertEqual(code, 0)
        self.assertIn("7 min", (self.tmp / "s" / "o.html").read_text(encoding="utf-8"))


class UpgradeTests(TmpCase):
    def setUp(self):
        super().setUp()
        shutil.copytree(UPGRADE / "examples" / "sample-upgrade", self.tmp / "r", ignore=shutil.ignore_patterns("build"))
        self.dir = self.tmp / "r" / "docs" / "upgrade" / "postgres-17"

    def edit(self, rel, change):
        path = self.dir / rel
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def found(self, severity=None):
        return {(f.code, f.where) for f in up.validate(up.Project(self.dir)) if (severity is None or f.severity == severity) and not f.code.startswith("th-")}

    def codes(self, severity=None):
        return {code for code, _ in self.found(severity)}

    def spec(self, change, component=0, index=0):
        self.edit("current.json", lambda d: change(d["components"][component]["specs"][index]))

    def link(self, change, component=1, index=0):
        self.edit("current.json", lambda d: change(d["components"][component]["depends_on"][index]))

    def only(self, *keep):
        for tab, rel in up.FILES.items():
            if tab not in keep:
                (self.dir / rel).unlink()
        if "rehearsal" not in keep:
            shutil.rmtree(self.dir / "rehearsals")

    def html(self):
        code, _ = quiet(up.main, "render", str(self.dir))
        self.assertEqual(code, 0)
        return (self.dir / "build" / "index.html").read_text(encoding="utf-8")

    def test_empty_proof_is_not_proof(self):
        for change in ({"source": {}}, {"checked": {}}):
            with self.subTest(change=change):
                kept = {}
                self.spec(lambda x: (kept.update(x), x.update(status="verified", **change)))
                self.assertIn("missing-field", self.codes("error"))
                self.spec(lambda x: x.update(kept))

    def test_half_filled_proof_on_an_open_fact_is_an_error_not_a_crash(self):
        self.spec(lambda x: x.update(status="unknown", to_find_out="Ask.", source={"ref": "x"}, checked={"note": "tried"}))
        self.assertIn("missing-field", self.codes("error"))

    def test_date_with_words_after_it_is_refused(self):
        self.edit("current.json", lambda d: d.update(as_of=d["as_of"] + " or so"))
        self.assertIn("bad-date", self.codes("error"))

    def test_line_range_covers_its_last_line(self):
        (self.tmp / "r" / ".git").mkdir(exist_ok=True)
        (self.tmp / "r" / "a.txt").write_text("".join(f"line number {i}\n" for i in range(1, 31)), encoding="utf-8")
        for ref, codes in (("a.txt:1-20", set()), ("a.txt:1-99", {"source-missing"}), ("a.txt:9-3", {"source-missing"}), ("a.txt:1", {"evidence-mismatch"})):
            checker = up.kit.Checker(self.dir)
            up.check_file_ref(checker, ref, "x", "line number 18")
            self.assertEqual({f.code for f in checker.findings}, codes, ref)

    def test_same_step_twice_in_one_round_is_refused(self):
        self.edit("rehearsals/02.json", lambda d: d["steps"].insert(0, {**d["steps"][0], "result": "fail", "note": "x"}))
        self.assertIn("bad-id", self.codes("error"))

    def test_draft_plan_cannot_put_html_on_the_page(self):
        self.edit("deploy.json", lambda d: (d.update(draft=True), d["rollback"]["steps"][0].update(id="<img src=x>")))
        self.assertIn("bad-id", self.codes("error"))
        self.assertNotIn("<img src=x>", up.UpgradeSite(up.Project(self.dir)).render())

    def test_command_and_goals_are_checked_in_every_phase(self):
        self.edit("deploy.json", lambda d: (d["before"][0].update(command=["ls"], goals=["NOPE"]), d["during"][0].update(not_rehearsed={})))
        self.assertTrue({"bad-shape", "bad-ref", "missing-field"} <= self.codes("error"))

    def test_untimed_rehearsal_leaves_the_total_marked_as_a_guess(self):
        site = up.UpgradeSite(up.Project(self.dir))
        site.p.rehearsed = lambda _: ("ok", {"id": "R", "environment": "e"}, {})
        self.assertTrue(site.is_guess({"id": "X", "minutes": 15}))
        self.assertFalse(site.is_guess({"id": "X"}))

    def test_one_picture_is_shown_and_kept_changes_can_be_linked(self):
        self.edit("gap.json", lambda d: d.pop("diagram_after"))
        site = up.UpgradeSite(up.Project(self.dir))
        site.template("upgrade.html")
        page, kept = site.tab_gap(), [c for c, x in site.p.changes.items() if x["change"] == "kept"]
        self.assertIn("kit-figure", page)
        self.assertTrue(kept and all(f'id="x-{c}"' in page for c in kept))

    def test_approve_stops_on_a_secret_in_thai_and_on_a_damaged_progress_file(self):
        self.edit("i18n/th.json", lambda d: d.update(extra={"text": {"x": "password=hunter2secret99"}}))
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "goal")[0], 1)
        self.edit("i18n/th.json", lambda d: d.pop("extra"))
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "goal")[0], 0)
        self.edit("progress.json", lambda d: d.update(approved=["goal"]))
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "goal")[0], 1)

    def test_every_link_lists_what_goes_through_it(self):
        self.link(lambda l: l.update(carries=[]))
        self.assertIn("empty-link", self.codes("error"))

    def test_link_needs_when_what_it_relies_on_and_what_fails(self):
        for key in ("trigger", "relies_on", "if_it_fails", "carries"):
            with self.subTest(key=key):
                kept = {}
                self.link(lambda l: kept.update({key: l.pop(key)}))
                self.assertTrue(any(code == "missing-field" and "API-DB" in where for code, where in self.found("error")))
                self.link(lambda l: l.update(kept))

    def test_verified_link_needs_proof_and_critical_unknown_link_blocks(self):
        self.link(lambda l: l.pop("checked"))
        self.assertTrue(any("API-DB" in where for _, where in self.found("error")))
        self.link(lambda l: (l.update(status="unknown", to_find_out="Read the code."), l.pop("source"), l.pop("carries")))
        self.assertIn(("critical-unverified", "current.CMP-API.API-DB"), self.found("error"))

    def test_current_page_goes_from_the_picture_to_the_lookup_tables(self):
        html = self.html()
        titles = ["Architecture today", "Look closer", "What we do not know yet", "Surroundings", "Where we looked"]
        spots = [re.search(rf"<h2[^>]*>(?:(?!</h2>).)*{title}", html, re.S).start() for title in titles]
        self.assertEqual(spots, sorted(spots))

    def test_a_simple_link_needs_only_one_sentence(self):
        self.link(lambda l: [l.pop(k) for k in ("carries", "trigger", "relies_on", "if_it_fails")], component=3)
        self.assertFalse(any("RELEASE-API" in where for _, where in self.found("error")))

    def test_map_shows_every_part_and_arrow_with_its_own_panel(self):
        html = self.html()
        for ident in ("c-CMP-DB", "c-CMP-API", "c-CMP-EXPORT", "c-CMP-RELEASE", "l-API-DB", "l-EXPORT-DB", "l-RELEASE-API"):
            self.assertRegex(html, f'<button type="button" [^>]*data-show="{ident}"')
            self.assertIn(f'<article class="card up-panel" id="{ident}"', html)

    def test_map_colours_say_what_is_wrong_or_uncertain(self):
        html = self.html()
        self.assertRegex(html, 'class="up-node bad" data-show="c-CMP-DB"')
        self.assertRegex(html, 'class="up-node fine" data-show="c-CMP-RELEASE"')
        self.assertRegex(html, 'class="up-tag unsure" data-show="l-RELEASE-API"')
        self.assertRegex(html, 'class="up-tag fine" data-show="l-API-DB"')
        self.edit("current.json", lambda d: d["components"][0].pop("issues"))
        self.assertRegex(self.html(), 'class="up-node unsure" data-show="c-CMP-DB"')

    def test_work_page_has_a_side_index_and_one_block_per_task(self):
        html = self.html()
        for number, ident in enumerate(("T1", "T2", "T3", "T5", "T6", "T7", "T4", "T8"), 1):
            self.assertIn(f'<a href="#t-{ident}"><strong>{number}</strong>', html)
            self.assertIn(f'<article class="card up-step" id="t-{ident}">', html)
        self.assertIn('href="#decisions"', html)
        self.assertIn('id="decisions"', html)

    def test_work_page_always_goes_prepare_rehearse_go_live(self):
        html = self.html()
        places = [html.index(f"<h2><span data-l=\"en\">{title}") for title in ("Get ready", "Rehearse", "Go live")]
        self.assertEqual(places, sorted(places))
        self.edit("work.json", lambda d: d["tasks"][0].update(needs=["T8"]))
        self.assertIn(("phase-order", "work.T1.needs"), self.found("error"))
        self.edit("work.json", lambda d: d["tasks"].pop())
        self.assertIn(("phase-empty", "work.after"), self.found("error"))

    def test_task_needs_actions_and_a_way_back_when_it_touches_real_things(self):
        self.edit("work.json", lambda d: d["tasks"][0].pop("do"))
        self.edit("work.json", lambda d: d["tasks"][1].pop("reach"))
        self.edit("work.json", lambda d: d["tasks"][2].pop("go_back"))
        where = {place for _, place in self.found("error")}
        for place in ("work.T1.do", "work.T2.reach", "work.T3.go_back"):
            self.assertIn(place, where)

    def test_map_problems_are_errors(self):
        def place(**cells):
            self.edit("current.json", lambda d: d["map"].update({k.replace("_", "-"): v for k, v in cells.items()}))
        place(CMP_DB=[1, 0])
        self.assertIn("map-overlap", self.codes("error"))
        place(CMP_DB=[2, 0], CMP_API=[0, 1], CMP_RELEASE=[1, 0], CMP_EXPORT=[1, 1])
        self.assertIn("map-blocked", self.codes("error"))
        self.edit("current.json", lambda d: d["map"].pop("CMP-DB"))
        self.assertIn("not-on-map", self.codes("error"))
        self.link(lambda l: l.update(short="far too long for an arrow"))
        self.assertIn("too-long", self.codes("error"))

    def test_map_arrows_never_cross_a_box(self):
        cells = {"A": (0, 0), "B": (1, 1), "C": (2, 0), "D": (0, 2), "E": (2, 2)}
        links = [("ab", "A", "B"), ("ac", "A", "C"), ("ae", "A", "E"), ("db", "D", "B"), ("ca", "C", "A"), ("bc", "B", "C"), ("ad", "A", "D")]
        routes, blocked = system_map.layout(cells, links)
        self.assertFalse(blocked)
        for ident, points in routes.items():
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                for cell in cells.values():
                    left, top = system_map.box(cell)
                    inside = max(x1, x2) > left and min(x1, x2) < left + system_map.BOX_W and max(y1, y2) > top and min(y1, y2) < top + system_map.BOX_H
                    self.assertFalse(inside, f"{ident} crosses {cell}")

    def test_every_link_must_be_addressed_by_a_change(self):
        self.edit("gap.json", lambda d: [x.pop("links", None) for x in d["changes"] if x["id"] == "CH-5"])
        self.assertIn(("link-unaddressed", "gap.RELEASE-API"), self.found("error"))

    def test_label_must_match_the_diagram(self):
        self.link(lambda l: l.update(label="NOT ON THE PICTURE"))
        self.assertIn("label-not-drawn", self.codes("warning"))

    def test_page_opens_every_link_and_names_the_unsure_one(self):
        html = self.html()
        for lid in ("API-DB", "EXPORT-DB", "RELEASE-API"):
            self.assertIn(f'id="l-{lid}"', html)
        self.assertIn("POST /status", html)
        self.assertIn("Watch one release on staging", html)

    def test_sample_is_clean(self):
        self.assertEqual([str(f) for f in up.validate(up.Project(self.dir)) if f.severity == "error"], [])

    def test_unlooked_area_is_an_error(self):
        self.edit("current.json", lambda d: d["components"][1].pop("not_applicable"))
        self.assertIn(("area-missing", "current.CMP-API.data"), self.found("error"))

    def test_missing_surrounding_is_an_error(self):
        self.edit("current.json", lambda d: d["surroundings"].pop())
        self.assertIn(("sweep-missing", "current.surroundings.cost"), self.found("error"))

    def test_verified_needs_evidence_and_a_live_source(self):
        self.spec(lambda s: s.pop("checked"))
        self.assertIn(("missing-field", "current.CMP-DB.engine.checked"), self.found("error"))
        self.spec(lambda s: s["source"].update(type="doc"))
        self.assertIn("weak-source", self.codes("error"))

    def test_file_source_must_point_at_a_real_line(self):
        self.spec(lambda s: s["source"].update(ref="infra/db.tf:999"), index=2)
        self.assertIn("source-missing", self.codes("error"))

    def test_critical_unverified_warns_alone_and_blocks_later_tabs_and_approval(self):
        def assume(spec):
            spec.update(status="assumed", to_find_out="run it")
            spec.pop("checked")
        self.spec(assume)
        self.assertIn("critical-unverified", self.codes("error"))
        self.only("goal", "current")
        self.assertIn("critical-unverified", self.codes("warning"))
        (self.dir / "progress.json").write_text(json.dumps({"approved": {"goal": up.fingerprint(up.Project(self.dir), "goal")}}), encoding="utf-8")
        quiet_i18n(self.dir)
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "current")[0], 1)
        self.spec(lambda s: s.update(accepted={"by": "PM", "at": "2026-12-09", "reason": "ok"}))
        quiet_i18n(self.dir)
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "current")[0], 0)

    def test_marking_nothing_critical_is_an_error(self):
        self.edit("current.json", lambda d: [s.pop("critical", None) for c in d["components"] for s in c["specs"]])
        self.assertIn(("no-critical-fact", "current"), self.found("error"))

    def test_dry_run_proves_nothing(self):
        self.edit("rehearsals/02.json", lambda d: d.update(kind="dry-run"))
        self.assertIn(("step-never", "deploy.during.D4"), self.found("warning"))
        self.assertFalse(up.UpgradeSite(up.Project(self.dir)).readiness()[0][0])

    def test_exempt_step_keeps_the_page_from_saying_ready(self):
        self.edit("deploy.json", lambda d: d["during"][0].update(not_rehearsed={"reason": "x"}))
        self.assertEqual(up.UpgradeSite(up.Project(self.dir)).readiness()[1][:2], (False, "up_ready_exempt"))

    def test_secret_in_evidence_is_refused(self):
        self.spec(lambda s: s["checked"].update(evidence="password=hunter2secret99"))
        self.assertIn("secret", self.codes("error"))

    def test_later_tab_needs_approved_current(self):
        (self.dir / "progress.json").unlink()
        self.assertIn(("not-approved", "current"), self.found("error"))

    def test_edit_after_approval_warns_but_the_page_shows_no_approval_status(self):
        self.edit("current.json", lambda d: d.update(summary="Changed later."))
        self.assertIn("changed-after-approval", self.codes("warning"))
        html = self.html()
        for label in ("Edited since approval", "Not approved yet", "Every page is approved", "แก้ไขหลังอนุมัติ", "ยังไม่อนุมัติ"):
            self.assertNotIn(label, html)

    def test_everything_is_traced(self):
        self.edit("gap.json", lambda d: d["changes"].pop(4))
        self.assertIn(("component-unaddressed", "gap.CMP-RELEASE"), self.found("error"))
        self.edit("work.json", lambda d: d["tasks"].pop(2))
        self.assertIn(("change-without-task", "work.CH-3"), self.found("error"))
        self.edit("deploy.json", lambda d: d["after"][0].update(goals=["G1"]))
        self.assertIn(("goal-not-measured", "deploy.after.G2"), self.found("error"))

    def test_before_value_comes_from_the_current_page(self):
        self.edit("gap.json", lambda d: d["changes"][0].update(before="14"))
        self.assertIn("copied-before", self.codes("error"))

    def measure(self, index, **change):
        self.edit("goal.json", lambda d: d["success"][index].update(change))
        return self.codes("error")

    def test_goals_without_numbers(self):
        html = self.html()
        for text in ("The team gets a message the same day", "ทีมได้รับข้อความภายในวันเดียวกัน", "(1/3)", "(3/3)", "nobody has tried them"):
            self.assertIn(text, html)
        self.assertIn("not-a-number", self.measure(2, target="Faster"))
        self.assertIn("bad-question", self.measure(3, question="It works"))
        self.assertIn("no-progress", self.measure(3, now="Same", target="Same"))

    def test_level_goal_must_move_up_a_known_scale(self):
        self.assertIn("no-progress", self.measure(4, now="Rehearsed", target="Written"))
        self.assertIn("bad-level", self.measure(4, target="Perfect"))
        self.assertIn("bad-levels", self.measure(4, levels=[{"name": "None", "means": "x"}]))

    def test_task_cycle(self):
        self.edit("work.json", lambda d: d["tasks"][0].update(needs=["T4"]))
        self.assertIn("task-cycle", self.codes("error"))

    def test_readiness_is_computed(self):
        site = up.UpgradeSite(up.Project(self.dir))
        self.assertEqual([ok for ok, _, _ in site.readiness()], [True, True, False])
        self.assertIn("Not ready yet", self.html())
        self.add_round("03.json", "R3", "rollback", ["K1"])
        self.assertIn(("rollback-not-rehearsed", "deploy.rollback"), self.found("warning"))
        (self.dir / "rehearsals" / "03.json").unlink()
        self.add_round("03.json", "R3", "rollback", ["K1", "K2"])
        self.approve_all()
        self.assertTrue(all(ok for ok, _, _ in up.UpgradeSite(up.Project(self.dir)).readiness()))
        self.edit("deploy.json", lambda d: d["during"][2].update(command="drop everything"))
        self.assertIn(("step-changed", "deploy.during.D3"), self.found("warning"))
        html = self.html()
        self.assertIn("Changed since rehearsal", html)
        self.assertIn("Not ready yet", html)

    def add_round(self, name, ident, kind, steps, result="pass", stamp=True, **more):
        run = {"id": ident, "date": "2026-12-16", "kind": kind, "environment": "test copy of production", "data": "x", "differs_from_real": "x", "decision": "x",
               "steps": [{"step": s, "result": result, "seconds": 2, "evidence": "ok", "note": "n"} for s in steps], **more}
        (self.dir / "rehearsals" / name).write_text(json.dumps(run), encoding="utf-8")
        if stamp:
            self.assertEqual(quiet(up.main, "stamp", str(self.dir), name)[0], 0)

    def approve_all(self):
        quiet_i18n(self.dir)
        project = up.Project(self.dir)
        (self.dir / "progress.json").write_text(json.dumps({"mode": "step", "approved": {t: up.fingerprint(project, t) for t in up.TABS}}), encoding="utf-8")

    def test_later_tabs_cannot_be_approved_on_a_changed_current_state(self):
        self.approve_all()
        self.edit("current.json", lambda d: d.update(summary="Changed later."))
        quiet_i18n(self.dir)
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "deploy")[0], 1)

    def test_diagram_edit_counts_as_a_change(self):
        svg = self.dir / "diagrams" / "before.svg"
        svg.write_text(svg.read_text(encoding="utf-8").replace("Status API", "Other API"), encoding="utf-8")
        self.assertIn(("changed-after-approval", "current"), self.found("warning"))

    def test_newer_failure_and_small_partial_runs(self):
        self.add_round("10.json", "R4", "partial", ["D3"], environment="laptop")
        site = up.UpgradeSite(up.Project(self.dir))
        self.assertEqual(site.step_time({"id": "D3"})[0], 365)
        self.add_round("11.json", "R5", "partial", ["D3"], result="fail")
        self.assertIn(("step-failed", "deploy.during.D3"), self.found("warning"))

    def test_round_file_with_another_name_is_not_ignored(self):
        self.add_round("r3-failed.json", "R3", "full", ["D3"], result="fail", stamp=False)
        self.assertIn(("bad-round-file", "rehearsals/r3-failed.json"), self.found("error"))

    def test_stamp_only_once(self):
        self.assertEqual(quiet(up.main, "stamp", str(self.dir), "02.json")[0], 2)

    def test_draft_step_list_renders_and_cannot_be_approved(self):
        shutil.rmtree(self.dir / "rehearsals")
        steps = [{"id": "D1", "do": "Stop"}]
        (self.dir / "deploy.json").write_text(json.dumps({"schema": "upgrade/1", "draft": True, "during": steps}), encoding="utf-8")
        self.assertEqual(self.codes("error"), set())
        self.assertEqual(self.html().count('class="tab-section'), 4)
        self.assertEqual(quiet(up.main, "approve", str(self.dir), "deploy")[0], 2)

    def test_file_evidence_must_be_in_the_file(self):
        self.spec(lambda s: s["checked"].update(evidence='instance_class = "db.r6g.16xlarge"'), index=2)
        self.assertIn("evidence-mismatch", self.codes("error"))

    def test_line_zero_future_dates_and_odd_numbers(self):
        self.spec(lambda s: s["source"].update(ref="infra/db.tf:0"), index=2)
        self.assertIn("source-missing", self.codes("error"))
        self.spec(lambda s: s["checked"].update(at="2099-01-01"))
        self.assertIn("bad-date", self.codes("error"))
        for value in (float("nan"), float("inf"), -5):
            self.edit("deploy.json", lambda d: d["before"][0].update(minutes=value))
            self.assertIn(("bad-shape", "deploy.before.B1.minutes"), self.found("error"))
        self.spec(lambda s: s.update(accepted=True), index=7)
        self.assertIn(("bad-shape", "current.CMP-DB.price.accepted"), self.found("error"))

    def test_common_secret_forms(self):
        for text in ('PGPASSWORD="Sup3rSecret99"', '{"password": "Hunter2hunter2"}', "postgres://admin:Sup3rSecret99@db:5432/x", "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPx",
                     "Authorization: Bearer abcdefgh12345678xyz", "PASSWORD=abc*Sup3rSecret99"):
            with self.subTest(text=text):
                self.assertTrue(up.kit.SECRET.search(text))
        for text in ("password=***", "postgres://admin:***@db/x", 'os.environ["DATABASE_URL"]', "token: $TOKEN12345"):
            with self.subTest(text=text):
                self.assertFalse(up.kit.SECRET.search(text))

    def test_time_difference_only_between_comparable_passing_runs(self):
        self.assertIn("faster by", self.html())
        self.edit("rehearsals/01.json", lambda d: d.update(environment="laptop"))
        html = self.html()
        self.assertNotIn("faster by", html)
        self.assertIn("not directly comparable", html)

    def test_rehearsed_time_beats_the_guess(self):
        self.edit("deploy.json", lambda d: d["during"][2].update(minutes=99))
        html = self.html()
        self.assertIn("6 min 5 s", html)
        self.assertNotIn("99 min", html)

    def test_early_stage_renders_with_later_tabs_disabled(self):
        self.only("goal")
        (self.dir / "progress.json").unlink()
        self.assertEqual(self.html().count('class="tab-section'), 1)

    def test_page_is_well_formed_and_escaped(self):
        self.edit("goal.json", lambda d: d.update(what="<script>alert(1)</script>"))
        html = self.html()
        self.assertNotIn("<script>alert(1)", html)
        ids = re.findall(r'\sid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        body = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
        self.assertEqual(set(re.findall(r'class="ref" href="#([^"]+)"', body)) - set(ids), set())
        self.assertNotIn("{{", body)

    def test_bad_shapes_never_crash(self):
        for rel in up.FILES.values():
            original = (self.dir / rel).read_text(encoding="utf-8")
            for key in json.loads(original):
                for bad in (None, 3, "x", [], [3], {}, [{}]):
                    self.edit(rel, lambda d: d.update({key: bad}))
                    with self.subTest(file=rel, key=key, bad=bad):
                        self.assertIn(quiet(up.main, "render", str(self.dir), "--dry-run")[0], (0, 1, 2))
                    (self.dir / rel).write_text(original, encoding="utf-8")


def quiet_i18n(folder):
    """Give every entry placeholder Thai, so only the check under test can fail."""
    project = up.Project(folder)
    th = {k: {"source_hash": core.source_hash(t), "text": {p: "ไทย" for p in t}} for k, t in up.build_entries(project).items()}
    (folder / "i18n" / "th.json").write_text(json.dumps(th, ensure_ascii=False), encoding="utf-8")


class NotTimedTests(TmpCase):
    """Each page type asks for the time in its own way: new kinds refuse, older kinds warn and still render."""

    def run_script(self, script, *args):
        done = subprocess.run([sys.executable, str(REPO / "skills" / script), *map(str, args)], capture_output=True, text=True, encoding="utf-8")
        return done.returncode, done.stdout + done.stderr

    def copy(self, source, *leave_out):
        shutil.copytree(REPO / "skills" / source, self.tmp / "x", ignore=shutil.ignore_patterns("build", *leave_out))
        return self.tmp / "x"

    def test_upgrade_is_refused(self):
        root = self.copy("upgrade-artifact/examples/sample-upgrade", "timing.json") / "docs/upgrade/postgres-17"
        for command in ("validate", "render"):
            code, out = self.run_script("upgrade-artifact/scripts/upgrade_sync.py", command, root)
            self.assertEqual((code, "not-timed" in out), (1, True))

    def test_older_kinds_warn_and_still_render(self):
        for script, source, name in (("signoff-artifact/scripts/signoff_sync.py", "signoff-artifact/examples/sample-signoff", "signoff.json"),
                                     ("skill-eval-artifact/scripts/skill_eval_sync.py", "skill-eval-artifact/examples/sample-skill-eval", "skill-eval.json"),
                                     ("solution-artifact/scripts/artifact_sync.py", "solution-artifact/examples/sample-project/docs/artifact", "")):
            with self.subTest(script=script):
                root = self.copy(source, "*timing.json", "progress.json")
                code, out = self.run_script(script, "validate", root / name)
                self.assertEqual((code, "not-timed" in out), (0, True), out)
                self.assertEqual(self.run_script(script, "render", root / name)[0], 0)
                shutil.rmtree(root)

    def test_approved_solution_stages_are_left_alone(self):
        root = self.copy("solution-artifact/examples/sample-project/docs/artifact", "timing.json")
        (root / "progress.json").write_text(json.dumps({"mode": "step", "approved": ["intent", "tab1", "tab2", "tab3", "tab4", "tab5"]}), encoding="utf-8")
        self.assertNotIn("not-timed", self.run_script("solution-artifact/scripts/artifact_sync.py", "validate", root)[1])


class PageTests(TmpCase):
    def load(self, name="sample-report"):
        return json.loads((PAGE / "examples" / name / "page.json").read_text(encoding="utf-8"))

    def codes(self, data):
        return {f.code for f in ps.validate(data, {}, self.tmp) if f.severity == "error"}

    def test_samples_are_clean_and_render(self):
        for name in ("sample-report", "sample-dashboard"):
            source = PAGE / "examples" / name / "page.json"
            self.assertEqual(quiet(ps.main, "validate", str(source), "--strict")[0], 0)
            self.assertEqual(quiet(ps.main, "render", str(source), "-o", str(self.tmp / "o.html"))[0], 0)

    def test_a_page_with_no_time_is_refused_until_the_clock_runs(self):
        page = self.tmp / "page.json"
        page.write_text(json.dumps(self.load()), encoding="utf-8")
        code, out = quiet(ps.main, "validate", str(page))
        self.assertEqual((code, "not-timed" in out), (1, True))
        self.assertEqual(quiet(ps.main, "render", str(page))[0], 1)
        self.assertFalse((self.tmp / "build").exists())
        first, second = (tab["id"] for tab in self.load()["tabs"])
        timing.record(page, "start", first)
        self.assertEqual([(f.severity, second in f.message) for f in timing.check(page, [first, second], "error")], [("warning", True)])
        self.assertEqual(quiet(ps.main, "render", str(page))[0], 0)

    def test_hidden_times_are_not_asked_for(self):
        page = self.tmp / "page.json"
        page.write_text(json.dumps(self.load()), encoding="utf-8")
        quiet(timing.main, "hide", str(page))
        self.assertEqual(quiet(ps.main, "render", str(page))[0], 0)

    def test_numbers_without_a_source_warn(self):
        data = self.load()
        data["tabs"][0]["blocks"][0].pop("source")
        self.assertIn("no-source", {f.code for f in ps.validate(data, {}, self.tmp)})

    def test_bad_blocks_are_errors(self):
        for block in ({"type": "chart"}, {"type": "table", "caption": "x", "columns": ["a", "b"], "rows": [["1"]]}, {"type": "bars", "caption": "x", "items": [{"label": "a", "value": -1}]},
                      {"type": "compare", "caption": "x", "options": [{"name": "a", "why": "b"}], "criteria": []}, {"type": "stats", "items": []}, 5):
            data = self.load()
            data["tabs"][0]["blocks"] = [block]
            with self.subTest(block=block):
                self.assertTrue(self.codes(data))

    def test_title_and_unit_follow_the_language(self):
        data = self.load("sample-dashboard")
        data["tabs"][0]["blocks"][1]["unit"] = "pages"
        key = f"{data['tabs'][0]['id']}.1"
        html = ps.PageSite(data, {"page": {"text": {"title": "ชื่อไทย"}}, key: {"text": {"unit": "หน้า"}}}, self.tmp).render()
        self.assertRegex(html, r'class="project"><span data-l="en">[^<]+</span><span data-l="th">ชื่อไทย</span>')
        self.assertIn('<span data-l="en">pages</span><span data-l="th">หน้า</span>', html)

    def test_all_zero_bars_render(self):
        data = self.load("sample-dashboard")
        for item in data["tabs"][0]["blocks"][1]["items"]:
            item["value"] = 0
        self.assertIn("pg-bar", ps.PageSite(data, {}, self.tmp).render())


    def test_optional_text_and_reserved_tab_id_are_checked(self):
        data = self.load()
        data["tabs"][0]["blocks"] = [{"type": "steps", "source": 3, "items": [{"title": "a", "body": ["b"]}]}, {"type": "cards", "items": [{"title": "a", "body": "b", "tag": 1}]}]
        self.assertEqual(sum(1 for f in ps.validate(data, {}, self.tmp) if f.code == "bad-shape"), 3)
        data = self.load()
        data["tabs"][0]["id"] = "tab"
        self.assertIn("bad-id", self.codes(data))


class CoreInputTests(TmpCase):
    SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="{}"><rect fill="{}" width="4" height="4"/></svg>'

    def test_svg_references(self):
        for value, ok in (("URL(https://evil.example/x)", False), ("url( //evil.example/x )", False), ("url(https://evil.example/x", False), ("url(&quot;#a&quot;)", True), ("url( #a )", True)):
            clean, problems = core.sanitize_svg(self.SVG.format("0 0 9 9", value))
            self.assertEqual((not problems, "fill=" in clean), (ok, ok), value)

    def test_viewbox(self):
        for box, ok in (("0 0 1e3 400", True), ("0,0,9,9", True), ("0 0 . 100", False), ("0 0 0 100", False), ("0 0 nan 9", False), ("", False)):
            (self.tmp / "a.svg").write_text(self.SVG.format(box, "red"), encoding="utf-8")
            self.assertEqual(bool(up.kit.read_svg(self.tmp, "a.svg")[0]), ok, box)

    def test_damaged_thai_shows_english(self):
        for th in ({"page": None}, {"page": {"text": None}}, {"page": {"text": {"t": 123}}}, {"page": {"text": {"t": "  "}}}):
            self.assertIn('<span data-l="th">Hi</span>', core.tx({"page": {"t": "Hi"}}, th, "page", "t"))

    def test_file_that_is_not_utf8_has_a_clear_message(self):
        (self.tmp / "a.json").write_bytes(b'{"a": "\xff"}')
        with self.assertRaises(core.DataError):
            core.read_json(self.tmp / "a.json")


class SharedLookTests(unittest.TestCase):
    def test_no_hard_coded_colours(self):
        for path in (REPO / "skills/solution-artifact/shared/templates/kit.css", UPGRADE / "templates/upgrade.css", PAGE / "templates/page.css"):
            self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", path.read_text(encoding="utf-8")), [], path.name)

    def test_ui_strings_exist_in_both_languages(self):
        en, th = (json.loads((REPO / "skills/solution-artifact/shared/i18n" / f"{lang}.json").read_text(encoding="utf-8")) for lang in ("en", "th"))
        self.assertEqual(set(en), set(th))
        needed = [f"up_area_{a}" for a in up.SPEC_AREAS] + [f"up_sweep_{a}" for a in up.SWEEP_AREAS] + [f"up_kind_{k}" for k in up.SYSTEM_KINDS + up.HUMAN_KINDS] + \
            [f"up_run_{k}" for k in up.RUN_KINDS] + [f"up_risk_{r}" for r in up.RISKS] + [f"up_src_{s}" for s in up.SOURCES] + [f"up_after_{k}" for k in up.AFTER_KINDS] + [f"pg_kind_{k}" for k in ps.KINDS]
        self.assertEqual([k for k in needed if k not in en], [])


if __name__ == "__main__":
    unittest.main()
