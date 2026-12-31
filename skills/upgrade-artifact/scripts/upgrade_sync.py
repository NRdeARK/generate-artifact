#!/usr/bin/env python3
"""upgrade_sync: validate, approve and render an upgrade artifact (goal-first work on something that already exists).

Stdlib only, no network. One JSON file per tab, one file per rehearsal round. See ../upgrade.md for the fields.

    upgrade_sync.py validate  <dir> [--strict]
    upgrade_sync.py render    <dir> [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
    upgrade_sync.py approve   <dir> <tab>      after the user said yes in chat; refuses while that tab has errors
    upgrade_sync.py stamp     <dir> <NN.json>  right after a rehearsal round: ties each step result to the plan as it was run
    upgrade_sync.py i18n-diff <dir>

Exit codes: 0 ok; 1 findings; 2 unreadable data or missing shared/.
"""
import argparse
import json
import logging
import re
import sys
from datetime import date, datetime
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("upgrade_sync needs Python 3.9 or newer. Run it with a newer interpreter.")

SKILL_DIR = Path(__file__).resolve().parent.parent
SHARED_DIR = SKILL_DIR.parent / "solution-artifact" / "shared"
if not (SHARED_DIR / "page_kit.py").is_file():
    sys.stderr.write(f"shared/ is missing: expected {SHARED_DIR / 'page_kit.py'}. Reinstall the generate-artifact plugin; shared/ comes inside skills/solution-artifact/.\n")
    sys.exit(2)
sys.path.insert(0, str(SHARED_DIR))
import artifact_core as core  # noqa: E402
import page_kit as kit  # noqa: E402
import system_map  # noqa: E402
import timing  # noqa: E402
from artifact_core import DataError, Finding, esc  # noqa: E402

log = logging.getLogger("upgrade_sync")

SCHEMA = "upgrade/1"
TABS = ("goal", "current", "gap", "work", "rehearsal", "deploy")
FILES = {"goal": "goal.json", "current": "current.json", "gap": "gap.json", "work": "work.json", "rehearsal": "rehearsals/plan.json", "deploy": "deploy.json"}

SPEC_AREAS = ("version", "config", "capacity", "data", "interfaces", "access", "operations", "cost")
SYSTEM_KINDS = ("app", "service", "database", "storage", "queue", "infrastructure", "tool", "external")
HUMAN_KINDS = ("process", "team")
REQUIRED_AREAS = {**{k: SPEC_AREAS for k in SYSTEM_KINDS}, **{k: ("access", "operations", "cost") for k in HUMAN_KINDS}}
SWEEP_AREAS = ("architecture", "data", "integrations", "infrastructure", "tooling", "security", "process", "people", "cost")
MEASURES = ("number", "state", "level")  # how a goal is measured: an amount, a sentence people can check, or a step on a named scale
SPEC_STATES = ("verified", "assumed", "unknown")
SOURCES = ("command", "file", "console", "doc", "person")
LIVE_SOURCES = ("command", "file", "console")  # a doc or a person can be out of date, so they never make a fact "verified"
REHEARSAL_HELP = {"never": "never rehearsed (a dry run does not count). Rehearse it, or say why not in not_rehearsed {reason}.",
                  "failed": "failed in its latest rehearsal.", "partial": "passed only in a partial round. Run it in a full round.",
                  "changed": "the step was edited after it was rehearsed, or the round was never stamped. Rehearse it again."}
CHANGES = ("added", "changed", "removed", "kept")
RUN_KINDS = ("dry-run", "partial", "full", "rollback")
RESULTS = ("pass", "fail", "skipped")
PHASES = ("before", "during", "after")
WORK_PHASES = ("prepare", "rehearse", *PHASES)  # the default shape of every work page
AFTER_KINDS = ("test", "run", "setup", "check")
RISKS = ("low", "medium", "high")
REACH = ("separate", "real")
STALE_DAYS = 30

TEXT_KEYS = {"title", "what", "why", "metric", "how", "summary", "caption", "role", "name", "finding", "reason", "to_find_out", "before", "after", "keeps_working_check",
             "detail", "done_when", "goal", "pass_when", "differs_from_real", "data", "note", "fix", "decision", "do", "check", "trigger", "impact", "why_not", "option", "chosen", "flow", "question", "means", "trigger", "relies_on", "if_it_fails", "short", "plain", "asks", "go_back"}
NOT_TEXT = {"checked", "source", "value", "evidence", "id", "src", "command", "phase"}


# --------------------------------------------------------------------------- data

class Project:
    """The parsed folder. A file that is absent means that tab has not been drafted yet."""

    def __init__(self, root):
        self.root = Path(root)
        if not self.root.is_dir():
            raise DataError(f"{root} is not a folder. Pass the upgrade folder (docs/upgrade/<slug>).")
        self.data = {tab: core.read_json(self.root / rel) for tab, rel in FILES.items() if (self.root / rel).is_file()}
        if not self.data:
            raise DataError(f"no data in {root}. Start with goal.json (see upgrade.md).")
        files = [path for path in sorted((self.root / "rehearsals").glob("*.json")) if path.name != "plan.json"]
        self.stray = [path.name for path in files if not path.stem.isdecimal()]
        rounds = [(path.name, core.read_json(path)) for path in files if path.stem.isdecimal()]
        self.rounds = sorted(rounds, key=lambda item: (str(item[1].get("date")), int(Path(item[0]).stem)))  # oldest first
        self.th = core.read_json(self.root / "i18n" / "th.json")
        self.progress = core.read_json(self.root / "progress.json")

    def items(self, tab, key):
        value = self.data.get(tab, {}).get(key)
        return [i for i in value if isinstance(i, dict)] if isinstance(value, list) else []

    @property
    def title(self):
        return self.data.get("goal", {}).get("title") or self.root.name

    @property
    def goals(self):
        return {g["id"]: g for g in self.items("goal", "success") if isinstance(g.get("id"), str)}

    @property
    def components(self):
        return {c["id"]: c for c in self.items("current", "components") if isinstance(c.get("id"), str)}

    @property
    def specs(self):
        """{'component.spec': (component, spec, index)}"""
        out = {}
        for cid, comp in self.components.items():
            for index, spec in enumerate(comp.get("specs") or []):
                if isinstance(spec, dict) and isinstance(spec.get("id"), str):
                    out[f"{cid}.{spec['id']}"] = (comp, spec, index)
        return out

    @property
    def links(self):
        """{link id: (component it starts from, link, index)}: every arrow between two parts."""
        return {link["id"]: (comp, link, index) for comp in self.components.values()
                for index, link in enumerate(comp.get("depends_on") or []) if isinstance(link, dict) and isinstance(link.get("id"), str)}

    def arrows(self, known):
        """[(link id, from, to)] in the direction things move."""
        return [(lid, *((link["to"], comp["id"]) if link.get("moves") == "in" else (comp["id"], link["to"])))
                for lid, (comp, link, _) in self.links.items() if link.get("to") in known and link["to"] != comp["id"]]

    @property
    def changes(self):
        return {c["id"]: c for c in self.items("gap", "changes") if isinstance(c.get("id"), str)}

    @property
    def tasks(self):
        return {t["id"]: t for t in self.items("work", "tasks") if isinstance(t.get("id"), str)}

    @property
    def deploy_is_draft(self):
        """Step ids are needed before the first rehearsal, long before the whole deploy plan is written."""
        return self.data.get("deploy", {}).get("draft") is True

    def has(self, tab):
        return tab in self.data and not (tab == "deploy" and self.deploy_is_draft)

    @property
    def rollback_steps(self):
        steps = (self.data.get("deploy", {}).get("rollback") or {}).get("steps") if isinstance(self.data.get("deploy", {}).get("rollback"), dict) else None
        return [s for s in steps if isinstance(s, dict) and isinstance(s.get("id"), str)] if isinstance(steps, list) else []

    def plan_hashes(self):
        """{step id: hash of what the plan says to do}. A round keeps the hashes it was run with."""
        steps = [s for phase in PHASES for s in self.steps(phase)] + self.rollback_steps
        return {s["id"]: core.source_hash({"do": s.get("do"), "command": s.get("command")}) for s in steps}

    def steps(self, phase):
        return [s for s in self.items("deploy", phase) if isinstance(s.get("id"), str)]

    def source(self, tab):
        """Everything the user approves on a tab, diagrams included: used for the approval fingerprint."""
        data = self.data.get(tab)
        return {"data": data, "rounds": [r for _, r in self.rounds] if tab == "rehearsal" else None, "diagrams": self.diagram_text(data)}

    def diagram_text(self, value):
        if isinstance(value, list):
            return [text for item in value for text in self.diagram_text(item)]
        if not isinstance(value, dict):
            return []
        target = core.resolve_rel_path(self.root, value["src"]) if isinstance(value.get("src"), str) else None
        own = [target.read_text(encoding="utf-8", errors="replace")] if target and target.is_file() else []
        return own + [text for item in value.values() for text in self.diagram_text(item)]

    def approval(self, tab):
        """'draft' (never approved), 'ok', or 'warn' (edited since)."""
        approved = (self.progress.get("approved") or {}).get(tab)
        return "draft" if not approved else "ok" if approved == fingerprint(self, tab) else "warn"

    def round_steps(self, data):
        return {s["step"]: s for s in data.get("steps") or [] if isinstance(s, dict) and isinstance(s.get("step"), str)}

    def runs_of(self, step_id):
        """[(round, step)] newest first. Dry runs change nothing, so they prove neither that a step works nor how long it takes."""
        found = [(data, self.round_steps(data).get(step_id)) for _, data in reversed(self.rounds) if data.get("kind") in ("partial", "full")]
        return [(data, step) for data, step in found if step and step.get("result") != "skipped"]

    def rehearsed(self, step_id):
        """(state, round, step). States: never, failed (newest run failed), partial (no full round passed), changed (the plan was
        edited, or the round was not stamped), ok. Only a passing full round gives a time."""
        runs = self.runs_of(step_id)
        if not runs:
            return "never", None, None
        if runs[0][1].get("result") != "pass":
            return ("failed", *runs[0])
        full = next(((d, s) for d, s in runs if d.get("kind") == "full" and s.get("result") == "pass"), None)
        if full is None:
            return ("partial", *runs[0])
        return ("ok" if full[1].get("plan") == self.plan_hashes().get(step_id) else "changed", *full)


def build_entries(project):
    """{key: {path: english}}. One entry per item with an id, so an edit makes only that item's Thai stale."""
    entries = {}

    def add(stem, data):
        rest = {}
        for key, value in data.items():
            if isinstance(value, list) and value and all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in value):
                for item in value:
                    keys = TEXT_KEYS | {"now", "target"} if stem == "goal" and item.get("type") == "state" else TEXT_KEYS
                    entries[f"{stem}.{item['id']}"] = core.flatten_text(item, keys, NOT_TEXT)
            else:
                rest[key] = value
        entries[stem] = core.flatten_text(rest, TEXT_KEYS, NOT_TEXT)

    for tab, data in project.data.items():
        add(tab, data)
    for _, data in project.rounds:
        entries[f"round.{data.get('id')}"] = core.flatten_text(data, TEXT_KEYS, NOT_TEXT)
    return {key: text for key, text in entries.items() if text}


# --------------------------------------------------------------------------- validation

def parse_day(value):
    """The day of 'YYYY-MM-DD', with or without a full time after it; None for anything else."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def check_goal(c, p):
    data = p.data["goal"]
    for key in ("title", "what", "why"):
        c.get(data, key, "goal")
    success = c.objects(data, "success", "goal", ident="id")
    if not success:
        c.error("no-measure", "goal.success", "a goal needs at least one measure, or nobody can tell when it is reached.")
    for item in success:
        where = f"goal.success.{item['id']}"
        for key in ("metric", "target", "how"):
            c.get(item, key, where)
        if not c.get(item, "now", where, required=False):
            c.warn("no-baseline", f"{where}.now", "the starting value is unknown, so progress cannot be shown. Measure it before the upgrade.")
        check_measure(c, item, where)
    for index, item in enumerate(c.objects(data, "out_of_scope", "goal", required=False)):
        c.get(item, "what", f"goal.out_of_scope[{index}]")
    c.diagrams(data, "diagrams", "goal")


def check_measure(c, item, where):
    """A goal without a number still needs an answer nobody can argue about: a yes/no question, or a place on a named scale."""
    kind = c.enum(item, "type", MEASURES, where) if "type" in item else "number"
    now, target = item.get("now"), item.get("target")
    if kind == "number" and isinstance(target, str) and not re.search(r"\d", target):
        c.error("not-a-number", f"{where}.target", "no number here. Use type 'state' with a yes/no question, or type 'level' with a scale.")
    if kind == "state":
        question = c.get(item, "question", where)
        if question and not question.rstrip().endswith("?"):
            c.error("bad-question", f"{where}.question", "write a question someone can answer yes or no after the upgrade.")
        if now and now == target:
            c.error("no-progress", where, "now and target are the same, so there is nothing to reach.")
    if kind == "level":
        levels = c.objects(item, "levels", where)
        for index, level in enumerate(levels):
            for key in ("name", "means"):
                c.get(level, key, f"{where}.levels[{index}]")
        names = [level.get("name") for level in levels]
        if len(names) < 2 or len(set(names)) != len(names):
            c.error("bad-levels", f"{where}.levels", "list at least two different levels, lowest first.")
        for key, value in (("now", now), ("target", target)):
            if value and value not in names:
                c.error("bad-level", f"{where}.{key}", f"'{value}' is not one of the levels.")
        if now in names and target in names and names.index(now) >= names.index(target):
            c.error("no-progress", where, "the target must be a higher level than now. List the levels lowest first.")


def repo_root(root):
    """The repo root: above docs/upgrade/<slug>, else the nearest folder with .git; None when neither fits."""
    root = Path(root).resolve()
    if root.parent.name == "upgrade" and root.parent.parent.name == "docs":
        return root.parents[2]
    return next((folder for folder in root.parents if (folder / ".git").exists()), None)


def check_file_ref(c, ref, where, evidence=None):
    """A `file` source must be path:line, that line must exist, and pasted evidence must really be there."""
    match = re.fullmatch(r"(.+?):(\d+)(?:-(\d+))?", ref)
    if not match:
        c.error("bad-source", where, f"'{ref}' must be path:line, so the reader can open the exact place.")
        return
    base = repo_root(c.root)
    if base is None:
        c.warn("source-unopened", where, "no repo found above this folder, so the file could not be opened. Keep the data in docs/upgrade/<slug>.")
        return
    target = core.resolve_rel_path(base, match.group(1))
    if target is None or not target.is_file():
        c.error("source-missing", where, f"{match.group(1)} was not found under {base}.")
        return
    number, lines = int(match.group(2)), [squash(x) for x in target.read_text(encoding="utf-8", errors="replace").splitlines()]
    last = int(match.group(3) or number)
    if not 1 <= number <= last <= len(lines):
        c.error("source-missing", where, f"{match.group(1)} has no line {number}{f'-{last}' if last != number else ''}; it has {len(lines)}.")
        return
    quoted = [squash(x) for x in (evidence or "").splitlines() if x.strip()]
    near = lines[max(0, number - 4):last + 3 + len(quoted)]
    for line in quoted:
        if not any(line in x for x in near):
            c.error("evidence-mismatch", where, f"'{line[:60]}' is not in {match.group(1)} near line {number}. Paste the real lines.")
            return


def squash(text):
    return " ".join(text.split())


def check_day(c, parent, key, where):
    """A date that is valid and not in the future; None otherwise."""
    text = c.get(parent, key, where)
    day = parse_day(text) if text else None
    if text and day is None:
        c.error("bad-date", f"{where}.{key}", "use YYYY-MM-DD.")
    elif day and day > date.today():
        c.error("bad-date", f"{where}.{key}", f"{day} is in the future.")
        return None
    return day


def check_spec(c, spec, where, as_of, later_tabs):
    c.enum(spec, "area", SPEC_AREAS, where)
    c.get(spec, "name", where)
    if spec.get("status") == "unknown" and spec.get("value"):
        c.error("unknown-with-value", f"{where}.value", "an unknown fact has no value. Remove it, or mark the fact 'assumed'.")
    elif spec.get("status") != "unknown":
        c.get(spec, "value", where)
    check_proof(c, spec, where, as_of, later_tabs)


def check_link(c, link, where, as_of, later_tabs, drawn):
    """A critical arrow, where a mistake breaks the plan, is opened in full. Any other needs one sentence; the rest is optional."""
    full = link.get("critical") is True
    c.enum(link, "moves", ("out", "in"), where, required=False)
    c.get(link, "flow", where)
    for key in ("trigger", "relies_on", "if_it_fails"):
        c.get(link, key, where, required=full)
    label = c.get(link, "label", where, required=False)
    if label and drawn and not any(label.lower() in text.lower() for text in drawn):
        c.warn("label-not-drawn", f"{where}.label", f"'{label}' is not in any diagram on this page. Use the words on the arrow.")
    for index, item in enumerate(c.objects(link, "carries", where, required=full and link.get("status") != "unknown")):
        for key in ("name", "detail"):
            c.get(item, key, f"{where}.carries[{index}]")
    if full and link.get("status") != "unknown" and link.get("carries") == []:
        c.error("empty-link", f"{where}.carries", "list each thing that goes through, one by one: every page, message, file or command. If you cannot, mark it 'unknown'.")
    check_proof(c, link, where, as_of, later_tabs)


def check_proof(c, spec, where, as_of, later_tabs):
    """The rules a fact and a link share: a status, where it was read, the pasted proof, and the gate for critical ones."""
    state = c.enum(spec, "status", SPEC_STATES, where)
    critical = c.get(spec, "critical", where, bool, required=False)
    if state in ("assumed", "unknown"):
        c.get(spec, "to_find_out", where)
    source = c.get(spec, "source", where, dict, required=state != "unknown")  # checked whenever present: the page shows it
    checked = c.get(spec, "checked", where, dict, required=state == "verified")
    if source is not None:
        kind, ref = c.enum(source, "type", SOURCES, f"{where}.source"), c.get(source, "ref", f"{where}.source")
        if kind == "file" and ref:
            evidence = checked.get("evidence") if state == "verified" and checked else None
            check_file_ref(c, ref, f"{where}.source.ref", evidence if isinstance(evidence, str) else None)
        if state == "verified" and kind and kind not in LIVE_SOURCES:
            c.error("weak-source", f"{where}.source", f"a {kind} can be out of date. Check the running system, the code or the console, or mark this 'assumed'.")
    if checked is not None:
        day = check_day(c, checked, "at", f"{where}.checked")
        c.get(checked, "evidence", f"{where}.checked")
        if day and as_of and (as_of - day).days > STALE_DAYS:
            c.warn("stale-check", f"{where}.checked.at", f"checked {(as_of - day).days} days before the snapshot date. Check it again.")
    accepted = c.get(spec, "accepted", where, dict, required=False)
    if accepted is not None:
        for key in ("by", "at", "reason"):
            c.get(accepted, key, f"{where}.accepted")
    if critical and state in ("assumed", "unknown"):
        if not accepted:
            message = f"a critical fact is still {state}. Verify it, or record the user's decision in 'accepted' {{by, at, reason}}."
            (c.error if later_tabs else c.warn)("critical-unverified", where, message)


def check_current(c, p):
    data = p.data["current"]
    c.get(data, "summary", "current")
    as_of = check_day(c, data, "as_of", "current")
    if not c.diagrams(data, "diagrams", "current"):
        c.warn("no-diagram", "current.diagrams", "show the current architecture as at least one diagram.")
    later = [tab for tab in TABS[2:] if p.has(tab)]
    comps = c.objects(data, "components", "current", ident="id")
    if not comps:
        c.error("missing-field", "current.components", "list every part that takes part in the goal, including tools, processes and people.")
    known = {comp["id"] for comp in comps}
    linked, link_ids, drawn = set(), set(), p.diagram_text(data)
    for comp in comps:
        where = f"current.{comp['id']}"
        c.get(comp, "name", where)
        c.get(comp, "role", where)
        kind = c.enum(comp, "kind", SYSTEM_KINDS + HUMAN_KINDS, where)
        specs = c.objects(comp, "specs", where, ident="id")
        for spec in specs:
            check_spec(c, spec, f"{where}.{spec['id']}", as_of, later)
        waived = {}
        for index, item in enumerate(c.objects(comp, "not_applicable", where, required=False)):
            area = c.enum(item, "area", SPEC_AREAS, f"{where}.not_applicable[{index}]")
            if c.get(item, "reason", f"{where}.not_applicable[{index}]") and area:
                waived[area] = True
        covered = {s.get("area") for s in specs}
        for area in sorted(covered & set(waived)):
            c.error("area-conflict", f"{where}.{area}", "has facts and is also marked not applicable. Keep one.")
        for area in REQUIRED_AREAS.get(kind, ()):
            if area not in covered and area not in waived:
                c.error("area-missing", f"{where}.{area}", "nobody looked here yet. Add a fact, add an 'unknown' with to_find_out, or mark it not_applicable with a reason.")
        for index, link in enumerate(c.objects(comp, "depends_on", where, ident="id")):
            target = c.get(link, "to", f"{where}.depends_on[{index}]")
            check_link(c, link, f"{where}.{link['id']}", as_of, later, drawn)
            if link["id"] in link_ids:
                c.error("duplicate-id", f"{where}.{link['id']}", "another part already has a link with this id.")
            link_ids.add(link["id"])
            if target and target not in known:
                c.error("bad-ref", f"{where}.depends_on[{index}].to", f"'{target}' is not a listed component.")
            elif target:
                linked |= {comp["id"], target}
        for index, item in enumerate(c.objects(comp, "issues", where, required=False)):
            c.get(item, "what", f"{where}.issues[{index}]")
    for cid in sorted(known - linked) if len(known) > 1 else ():
        c.warn("isolated-component", f"current.{cid}", "nothing depends on it and it depends on nothing. Is a connection missing?")
    for comp in comps:
        if comp.get("kind") in SYSTEM_KINDS and not any(isinstance(s, dict) and s.get("critical") is True for s in comp.get("specs") or []):
            c.warn("no-critical-fact", f"current.{comp['id']}", "no fact is marked critical. Which one would change the plan if it were wrong? Mark it.")
    if comps and not any(s.get("critical") is True for _, s, _ in p.specs.values()):
        c.error("no-critical-fact", "current", "nothing is marked critical, so nothing guards the later pages.")
    check_map(c, p, data, comps)
    sweep = {}
    for index, item in enumerate(c.objects(data, "surroundings", "current")):
        where = f"current.surroundings[{index}]"
        area = c.enum(item, "area", SWEEP_AREAS, where)
        c.get(item, "finding", where)
        c.refs(item, "components", known, where, required=False)
        if area in sweep:
            c.error("duplicate-area", where, f"'{area}' is listed twice.")
        sweep[area] = True
    for area in SWEEP_AREAS:
        if area not in sweep:
            c.error("sweep-missing", f"current.surroundings.{area}", "say what was found here, or that you looked and nothing applies.")


def check_map(c, p, data, comps):
    """The clickable map must hold every part and every arrow, or the reader cannot find what is missing."""
    spots = c.get(data, "map", "current", dict)
    if spots is None or not comps:
        return
    cells, known = {}, {comp["id"] for comp in comps}
    for cid, cell in spots.items():
        where = f"current.map.{cid}"
        if cid not in known:
            c.error("bad-ref", where, "is not a listed component.")
        elif not (isinstance(cell, list) and len(cell) == 2 and all(type(n) is int and 0 <= n <= 9 for n in cell)):
            c.error("bad-shape", where, "use [column, row], whole numbers from 0 to 9.")
        elif tuple(cell) in cells.values():
            c.error("map-overlap", where, f"another part is already at {cell}.")
        else:
            cells[cid] = tuple(cell)
    for comp in comps:
        if comp["id"] not in spots:
            c.error("not-on-map", f"current.map.{comp['id']}", "give it a place as [column, row].")
        if len(c.get(comp, "short", f"current.{comp['id']}", required=False) or comp.get("name") or "") > 22:
            c.error("too-long", f"current.{comp['id']}.short", "the box holds 22 characters. Add a shorter 'short'.")
    for lid, (_, link, _) in p.links.items():
        label = c.get(link, "short", f"current.{lid}")
        if label and len(label) > 16:
            c.error("too-long", f"current.{lid}.short", "an arrow holds 16 characters.")
    if len(cells) == len(known):
        for lid in system_map.layout(cells, p.arrows(known))[1]:
            c.error("map-blocked", f"current.{lid}", "its arrow would run through another box. Move one of the parts on the map.")


def check_gap(c, p):
    data, goals, comps, specs = p.data["gap"], p.goals, p.components, p.specs
    c.get(data, "summary", "gap")
    changes = c.objects(data, "changes", "gap", ident="id")
    touched, served, moved = set(), set(), set()
    for change in changes:
        where = f"gap.{change['id']}"
        kind = c.enum(change, "change", CHANGES, where)
        comp = c.get(change, "component", where)
        if comp and kind != "added" and comp not in comps:
            c.error("bad-ref", f"{where}.component", f"'{comp}' is not on the current page. Only an 'added' change may name something new.")
        touched.add(comp)
        moved |= set(c.refs(change, "links", p.links, where, required=False))
        if kind == "added" and comp not in comps:
            c.get(change, "name", where)  # it has no entry on the current page to take a name from
        spec = c.get(change, "spec", where, required=False)
        if spec:
            if f"{comp}.{spec}" not in specs:
                c.error("bad-ref", f"{where}.spec", f"'{comp}.{spec}' is not a fact on the current page.")
            elif change.get("before"):
                c.error("copied-before", f"{where}.before", "remove it: the value is read from the current page, so the two can never disagree.")
        elif kind in ("changed", "removed"):
            c.get(change, "before", where)
        if kind == "kept":
            c.get(change, "keeps_working_check", where)
        elif kind:
            c.get(change, "why", where)
            c.enum(change, "risk", RISKS, where)
            served |= set(c.refs(change, "goals", goals, where))
            if kind != "removed":
                c.get(change, "after", where)
    for cid in comps:
        if cid not in touched:
            c.error("component-unaddressed", f"gap.{cid}", "say what happens to it. If nothing changes, add it as 'kept' with how you will check it still works.")
    for lid, (_, link, _) in p.links.items():
        if lid not in moved:
            c.error("link-unaddressed", f"gap.{lid}", f"say what happens to this connection ({link.get('flow')}). Name it in links[] of a change, or of a 'kept' entry whose check covers it.")
    for gid in goals:
        if gid not in served:
            c.error("goal-unaddressed", f"gap.{gid}", "no change moves this measure. Add one, or drop the measure from the goal.")
    for key in ("before", "after"):
        diagram = c.get(data, f"diagram_{key}", "gap", dict, required=False)
        if diagram is None:
            c.warn("no-diagram", f"gap.diagram_{key}", "a before/after pair shows the difference faster than the table.")
        else:
            c.diagrams({"d": [diagram]}, "d", f"gap.diagram_{key}")


def check_work(c, p):
    data, changes = p.data["work"], p.changes
    tasks = c.objects(data, "tasks", "work", ident="id")
    known, covered = {t["id"] for t in tasks}, set()
    for task in tasks:
        where = f"work.{task['id']}"
        for key in ("title", "detail", "done_when"):
            c.get(task, key, where)
        for index, item in enumerate(c.objects(task, "do", where)):
            c.get(item, "what", f"{where}.do[{index}]")
        c.get(task, "asks", where, required=False)
        c.enum(task, "phase", WORK_PHASES, where)
        c.enum(task, "reach", REACH, where)
        if task.get("reach") == "real":
            c.get(task, "go_back", where)
        covered |= set(c.refs(task, "changes", changes, where))
        c.refs(task, "needs", known, where, required=False)
    phase_of = {t["id"]: t.get("phase") for t in tasks}
    for phase in WORK_PHASES:
        if phase not in phase_of.values():
            c.error("phase-empty", f"work.{phase}", "every upgrade prepares, rehearses and goes live (before, during, after). Add at least one task here.")
    graph = {t["id"]: [n for n in t.get("needs") or [] if n in known] for t in tasks}
    for tid, needs in graph.items():
        for other in needs:
            if phase_of[tid] in WORK_PHASES and phase_of[other] in WORK_PHASES and WORK_PHASES.index(phase_of[other]) > WORK_PHASES.index(phase_of[tid]):
                c.error("phase-order", f"work.{tid}.needs", f"{other} is in a later phase, so it cannot be finished first.")
    if order(graph) is None:
        c.error("task-cycle", "work.tasks", "tasks need each other in a circle, so there is no order to do them in.")
    for cid, change in changes.items():
        if change.get("change") != "kept" and cid not in covered:
            c.error("change-without-task", f"work.{cid}", "nobody does this change. Add a task that covers it.")
    for index, item in enumerate(c.objects(data, "decisions", "work", required=False)):
        where = f"work.decisions[{index}]"
        for key in ("title", "chosen", "why"):
            c.get(item, key, where)
        for j, other in enumerate(c.objects(item, "rejected", where)):
            c.get(other, "option", f"{where}.rejected[{j}]")
            c.get(other, "why_not", f"{where}.rejected[{j}]")


def order(graph):
    """Task ids in an order that respects `needs`, or None when there is a cycle."""
    done, pending = [], dict(graph)
    while pending:
        ready = [k for k, needs in pending.items() if all(n in done for n in needs)]
        if not ready:
            return None
        done += ready
        for key in ready:
            del pending[key]
    return done


def check_rehearsal(c, p):
    data = p.data["rehearsal"]
    planned = c.objects(data, "rounds", "rehearsal", ident="id")
    for item in planned:
        where = f"rehearsal.{item['id']}"
        c.enum(item, "kind", RUN_KINDS, where)
        for key in ("environment", "goal", "pass_when"):
            c.get(item, key, where)
    plan_ids, seen = {i["id"] for i in planned}, set()
    hashes = p.plan_hashes()
    for name in p.stray:
        c.error("bad-round-file", f"rehearsals/{name}", "not read. Name every round NN.json (01.json, 02.json), failed ones included.")
    for name, run in p.rounds:
        where = f"rehearsals/{name}"
        ident = c.get(run, "id", where)
        if ident in seen:
            c.error("bad-id", f"{where}.id", f"'{ident}' was already used by another round. Never overwrite a round; add a new file.")
        seen.add(ident)
        if ident and ident not in plan_ids:
            c.error("bad-ref", f"{where}.id", f"'{ident}' is not in rehearsals/plan.json. Add the round to the plan first.")
        check_day(c, run, "date", where)
        c.enum(run, "kind", RUN_KINDS, where)
        for key in ("environment", "data", "differs_from_real", "decision"):
            c.get(run, key, where)
        steps = c.objects(run, "steps", where)
        if not steps:
            c.error("missing-field", f"{where}.steps", "a round without step results proves nothing.")
        done = set()
        for index, step in enumerate(steps):
            swhere = f"{where}.steps[{index}]"
            ref = c.get(step, "step", swhere)
            if ref in done:
                c.error("bad-id", f"{swhere}.step", f"'{ref}' is already in this round, and only one result would count. Run it again in a new round.")
            done.add(ref)
            if ref and hashes and ref not in hashes:
                c.error("bad-ref", f"{swhere}.step", f"'{ref}' is not a deploy or rollback step. Use the step id so rounds can be compared.")
            if step.get("result") != "skipped" and not step.get("plan"):
                c.warn("not-stamped", swhere, "run the stamp command right after the round, or this result cannot count as proof.")
            result = c.enum(step, "result", RESULTS, swhere)
            seconds = c.number(step, "seconds", swhere, required=False)
            if result in ("pass", "fail"):
                c.get(step, "evidence", swhere)
                if seconds is None:
                    c.warn("no-time", f"{swhere}.seconds", "not timed, so the deploy plan cannot estimate this step from it.")
            if result in ("fail", "skipped"):
                c.get(step, "note", swhere)
        for index, problem in enumerate(c.objects(run, "problems", where, required=False)):
            pwhere = f"{where}.problems[{index}]"
            c.get(problem, "what", pwhere)
            if c.enum(problem, "status", ("open", "fixed"), pwhere) == "fixed":
                c.get(problem, "fix", pwhere)


def check_deploy(c, p):
    data, seen = p.data["deploy"], set()
    if c.get(data, "draft", "deploy", bool, required=False):
        for phase in PHASES:
            for step in c.objects(data, phase, "deploy", required=False, ident="id"):
                c.get(step, "do", f"deploy.{phase}.{step['id']}")
                c.get(step, "command", f"deploy.{phase}.{step['id']}", required=False)
        for step in c.objects(c.get(data, "rollback", "deploy", dict, required=False) or {}, "steps", "deploy.rollback", required=False, ident="id"):
            c.get(step, "do", f"deploy.rollback.{step['id']}")
            c.get(step, "command", f"deploy.rollback.{step['id']}", required=False)
        return
    c.get(data, "window", "deploy")
    measured = set()
    for phase in PHASES:
        steps = c.objects(data, phase, "deploy", ident="id")
        if not steps:
            c.error("missing-field", f"deploy.{phase}", "needs at least one step.")
        for step in steps:
            where = f"deploy.{phase}.{step['id']}"
            if step["id"] in seen:
                c.error("bad-id", where, "step ids must be unique across before, during and after.")
            seen.add(step["id"])
            for key in ("do", "check"):
                c.get(step, key, where)
            c.get(step, "command", where, required=False)
            c.number(step, "minutes", where, required=False)
            c.get(step, "irreversible", where, bool, required=False)
            c.refs(step, "tasks", p.tasks, where, required=False)
            goals = set(c.refs(step, "goals", p.goals, where, required=False))
            if phase == "after":
                c.enum(step, "kind", AFTER_KINDS, where)
                measured |= goals
            if phase == "during" and c.get(step, "not_rehearsed", where, dict, required=False) is None:
                state = p.rehearsed(step["id"])[0]
                if state != "ok":
                    c.warn(f"step-{state}", where, REHEARSAL_HELP[state])
            elif phase == "during":
                c.get(step["not_rehearsed"], "reason", f"{where}.not_rehearsed")
    for gid in p.goals:
        if gid not in measured:
            c.error("goal-not-measured", f"deploy.after.{gid}", "no step after the upgrade measures this goal. Add one with goals: [\"%s\"]." % gid)
    rollback = c.get(data, "rollback", "deploy", dict)
    if rollback is not None:
        c.get(rollback, "trigger", "deploy.rollback")
        steps = c.objects(rollback, "steps", "deploy.rollback", ident="id")
        if not steps:
            c.error("missing-field", "deploy.rollback.steps", "say how to go back. If a step cannot be undone, mark it irreversible.")
        for step in steps:
            if step["id"] in seen:
                c.error("bad-id", f"deploy.rollback.{step['id']}", "already used by another deploy step.")
            for key in ("do", "check"):
                c.get(step, key, f"deploy.rollback.{step['id']}")
            c.get(step, "command", f"deploy.rollback.{step['id']}", required=False)
        if "rehearsal" in p.data and rollback_gaps(p):
            c.warn("rollback-not-rehearsed", "deploy.rollback", f"no rollback round has passed these steps as written: {', '.join(rollback_gaps(p))}.")


def rollback_gaps(p):
    """Rollback step ids that the newest rollback round did not pass exactly as the plan says now."""
    hashes = p.plan_hashes()
    newest = next((p.round_steps(run) for _, run in reversed(p.rounds) if run.get("kind") == "rollback"), {})
    return [s["id"] for s in p.rollback_steps if newest.get(s["id"], {}).get("result") != "pass" or newest[s["id"]].get("plan") != hashes[s["id"]]]


CHECKS = {"goal": check_goal, "current": check_current, "gap": check_gap, "work": check_work, "rehearsal": check_rehearsal, "deploy": check_deploy}


def fingerprint(project, tab):
    return core.source_hash(project.source(tab))


def check_progress(c, p):
    """The user approves tab by tab. A later tab may not exist before `current` is approved: every later page builds on it."""
    progress = p.progress
    if progress and progress.get("mode") not in ("step", "auto"):
        c.error("bad-progress", "progress.json.mode", "use 'step' or 'auto'.")
    approved = progress.get("approved") or {}
    if not isinstance(approved, dict) or any(tab not in TABS for tab in approved):
        c.error("bad-progress", "progress.json.approved", f"must map tab names ({', '.join(TABS)}) to fingerprints. Use the approve command.")
        return
    for index, tab in enumerate(TABS):
        if not p.has(tab):
            if any(p.has(later) for later in TABS[index + 1:]):
                c.error("tab-skipped", FILES[tab], f"{tab} is missing but a later tab exists. Draft the tabs in order: {', '.join(TABS)}.")
        elif tab in approved and approved[tab] != fingerprint(p, tab):
            c.warn("changed-after-approval", tab, "edited since the user approved it. Show the user what changed and approve again.")
        elif tab not in approved and any(p.has(later) for later in TABS[index + 1:]):
            (c.error if tab == "current" else c.warn)("not-approved", tab, "a later tab was drafted before the user approved this one.")


def validate(project):
    checker = kit.Checker(project.root)
    for tab in TABS:
        data = project.data.get(tab)
        if data is None:
            continue
        if data.get("schema") != SCHEMA:
            checker.error("bad-schema", FILES[tab], f"schema must be '{SCHEMA}', found {data.get('schema')!r:.40}.")
        try:
            CHECKS[tab](checker, project)
        except (TypeError, AttributeError, KeyError) as exc:
            checker.error("bad-shape", FILES[tab], f"unexpected data shape ({type(exc).__name__}: {exc}). Compare with examples/sample-upgrade.")
        checker.secrets(data, FILES[tab])
    if project.rounds and "rehearsal" not in project.data:
        checker.error("tab-skipped", FILES["rehearsal"], "rehearsal results exist without a plan.")
    checker.secrets([run for _, run in project.rounds], "rehearsals")
    checker.secrets(project.th, "i18n/th.json")
    check_progress(checker, project)
    for key, status, _ in core.i18n_diff(build_entries(project), project.th):
        checker.error(f"th-{status}", f"i18n/th.json:{key}", f"Thai is {status}. Run i18n-diff and update it.")
    return checker.findings


# --------------------------------------------------------------------------- rendering

def spec_state(spec):
    return "accepted" if spec.get("status") != "verified" and spec.get("accepted") else spec["status"]


class UpgradeSite(kit.TabbedSite):
    def __init__(self, project, **kwargs):
        totals = timing.page_totals(project.root)
        super().__init__(project.root, build_entries(project), project.th, totals, template_dirs=(SKILL_DIR / "templates",), **kwargs)
        self.p = project

    # --- small pieces
    def ref(self, ident, prefix=""):
        return f'<a class="ref" href="#{prefix}{esc(ident, quote=True)}">{esc(ident)}</a>'

    def comp_name(self, cid):
        comp = self.p.components.get(cid)
        return f'<a class="ref" href="#c-{esc(cid, quote=True)}">{self.tx(f"current.{cid}", "name")}</a>' if comp else esc(str(cid))

    def goal_refs(self, item):
        return " ".join(self.ref(g, "g-") for g in item.get("goals") or [])

    def hero(self, tab, body_html=""):
        return self.lead(f"up_tab_{tab}", self.ui(f"up_q_{tab}"), body_html)

    # --- 1 goal
    def tab_goal(self):
        data = self.p.data["goal"]
        rows = [[self.goal_name(g),
                 self.measured(g, "now"), f'<strong>{self.measured(g, "target")}</strong>', self.how_measured(g)]
                for g in self.p.goals.values()]
        out = self.lead("up_tab_goal", self.tx("goal", "title"),
                        f'<p class="kit-lead">{self.tx("goal", "what")}</p>')
        out += self.section("up_why", f'<p class="kit-body">{self.tx("goal", "why")}</p>')
        out += self.section("up_success", self.table("Success measures", [self.ui(k) for k in ("up_measure", "up_now", "up_target", "up_how_measured")], rows), "up_success_note")
        scope = data.get("out_of_scope") or []
        if scope:
            out += self.section("up_out_of_scope", "<ul>" + "".join(f"<li>{self.tx('goal', f'out_of_scope.{i}.what')}</li>" for i in range(len(scope))) + "</ul>")
        return out + self.figures(data.get("diagrams"), "goal", "diagrams")

    def measured(self, goal, key):
        """The now or target value: a number as written, a translated sentence, or a level with its place on the scale."""
        value, entry = goal.get(key), f"goal.{goal['id']}"
        if not value:
            return self.mark("unknown", "up_not_measured")
        if goal.get("type") == "state":
            return self.tx(entry, key)
        if goal.get("type") == "level":
            names = [level["name"] for level in goal["levels"]]
            index = names.index(value)
            return f'{self.tx(entry, f"levels.{index}.name")} <span class="muted">({index + 1}/{len(names)})</span>'
        return esc(value)

    def how_measured(self, goal):
        entry = f"goal.{goal['id']}"
        out = self.tx(entry, "how")
        if goal.get("type") == "state":
            out += f'<br><strong>{self.tx(entry, "question")}</strong>'
        if goal.get("type") == "level":
            out += '<ol class="up-levels">' + "".join(f'<li><strong>{self.tx(entry, f"levels.{i}.name")}</strong>: {self.tx(entry, f"levels.{i}.means")}</li>' for i in range(len(goal["levels"]))) + "</ol>"
        return out

    def goal_name(self, goal):
        return f'<span id="g-{esc(goal["id"], quote=True)}" class="kit-anchor"><code>{esc(goal["id"])}</code> {self.tx("goal." + goal["id"], "metric")}</span>'

    # --- 2 current
    def tab_current(self):
        data, comps = self.p.data["current"], self.p.components
        all_specs = [(comp, spec, index) for comp, spec, index in self.p.specs.values()]
        out = self.hero("current", f'<p class="kit-lead">{self.tx("current", "summary")}</p><p class="muted">{self.ui("up_as_of")} {esc(data["as_of"])}</p>')
        out += self.section("up_architecture", self.figures(data.get("diagrams"), "current", "diagrams") or self.empty("up_no_diagram"))
        out += self.section("up_explore", self.explore(), "up_explore_note")
        out += self.section("up_unverified", self.unverified(all_specs), "up_unverified_note", "unverified")
        sweep = {item["area"]: (i, item) for i, item in enumerate(data["surroundings"])}
        rows = [[self.ui(f"up_sweep_{area}"), self.tx("current", f"surroundings.{sweep[area][0]}.finding"), ", ".join(self.comp_name(x) for x in sweep[area][1].get("components") or []) or "&ndash;"]
                for area in SWEEP_AREAS if area in sweep]
        out += self.section("up_surroundings", self.table("Surroundings", [self.ui(k) for k in ("up_area", "up_found", "up_parts")], rows), "up_surroundings_note")
        return out + self.section("up_coverage", self.coverage(comps), "up_coverage_note")

    def unverified(self, all_specs):
        facts = [(comp, spec, f"specs.{i}") for comp, spec, i in all_specs] + [(comp, link, f"depends_on.{i}") for comp, link, i in self.p.links.values()]
        open_specs = [(comp, spec, at) for comp, spec, at in facts if spec["status"] != "verified"]
        if not open_specs:
            return f'<p>{self.ui("up_all_verified")}</p>'
        open_specs.sort(key=lambda x: (not x[1].get("critical"), x[1]["status"] != "unknown"))
        rows = []
        for comp, spec, at in open_specs:
            key = f"current.{comp['id']}"
            what = f'{self.comp_name(comp["id"])}: {self.tx(key, f"{at}.name")}' if "name" in spec else f'<a class="ref" href="#l-{esc(spec["id"], quote=True)}">{self.link_name(comp, spec)}</a>'
            accepted = f'<br><span class="muted">{self.ui("up_accepted_by")} {esc(spec["accepted"]["by"])}, {esc(spec["accepted"]["at"])}: {self.tx(key, f"{at}.accepted.reason")}</span>' if spec.get("accepted") else ""
            rows.append([what + (f' {self.mark("critical")}' if spec.get("critical") else ""),
                         self.mark(spec_state(spec)) + (f' <code>{esc(spec["value"])}</code>' if spec.get("value") else ""), self.tx(key, f"{at}.to_find_out") + accepted])
        return self.table("Facts not verified", [self.ui(k) for k in ("up_fact", "up_status", "up_to_find_out")], rows)

    def link_name(self, comp, link):
        """Reads in the direction things move, with the same words as the map."""
        ends = [self.short_name(comp["id"]), self.short_name(link["to"])]
        return " &rarr; ".join(reversed(ends) if link.get("moves") == "in" else ends)

    def explore(self):
        """One map, one panel: pick a box or an arrow and read about it right there. Without scripts, and in print, every panel shows."""
        comps, links = self.p.components, self.p.links
        cells = {cid: tuple(cell) for cid, cell in self.p.data["current"]["map"].items()}
        width, height = system_map.size(cells.values())
        wires, buttons = [], []
        for lid, points in system_map.layout(cells, self.p.arrows(set(comps)))[0].items():
            comp, link, index = links[lid]
            line = "M" + " L".join(f"{x:g} {y:g}" for x, y in points)
            show, (x, y) = f'data-show="l-{esc(lid, quote=True)}"', system_map.label_spot(points)
            wires.append(f'<g {show}><path class="up-wire-hit" d="{line}"/><path class="up-wire" d="{line}"/></g>')
            buttons.append(f'<button type="button" class="up-tag{self.state_class([link])}" {show} style="left:{x:g}px;top:{y:g}px">{self.state_marks([link])}<span class="up-words">{self.tx("current." + comp["id"], f"depends_on.{index}.short")}</span></button>')
        for cid, comp in comps.items():
            x, y = system_map.box(cells[cid])
            buttons.append(f'<button type="button" class="up-node{self.state_class(comp["specs"], comp.get("issues"))}" data-show="c-{esc(cid, quote=True)}" style="left:{x}px;top:{y}px;width:{system_map.BOX_W}px;height:{system_map.BOX_H}px">{self.state_marks(comp["specs"], comp.get("issues"), fine=True)}<span class="up-words">{self.short_name(cid)}</span></button>')
        start = next((f"l-{lid}" for lid, (_, link, _) in links.items() if link.get("critical")), f"c-{next(iter(comps))}")
        panels = "".join(self.link(*item) for item in links.values()) + "".join(self.component(comp) for comp in comps.values())
        return self.part("up_explore", start=esc(start, quote=True), width=width, height=height, wires="".join(wires), buttons="".join(buttons), panels=panels)

    def states(self, facts, issues=None):
        """What the reader should notice on the map: a known problem first, then anything not verified."""
        found = [("bad", "!", "up_state_bad")] if issues else []
        return found + ([("unsure", "?", "up_state_unsure")] if any(fact["status"] != "verified" for fact in facts) else [])

    def state_class(self, facts, issues=None):
        return " " + next((name for name, _, _ in self.states(facts, issues)), "fine")

    def state_marks(self, facts, issues=None, fine=False):
        """Sign and words beside the colour, so the state never depends on colour alone."""
        found = self.states(facts, issues) or ([("fine", "&#10003;", "up_state_fine")] if fine else [])
        return "".join(f'<span class="up-sign {name}" aria-hidden="true">{sign}</span><span class="up-said">{self.ui(label)}: </span>' for name, sign, label in found)

    def short_name(self, cid):
        key = f"current.{cid}"
        return self.tx(key, "short" if self.p.components[cid].get("short") else "name")

    def link_facts(self, comp, link, index):
        """One label and one answer per row, always in the same order, so every connection reads the same way."""
        key, at = f"current.{comp['id']}", f"depends_on.{index}"
        carries = "".join(f'<li><strong>{self.tx(key, f"{at}.carries.{i}.name")}</strong> <span class="muted">{self.tx(key, f"{at}.carries.{i}.detail")}</span></li>' for i in range(len(link.get("carries") or [])))
        rows = [("up_carries", f"<ul>{carries}</ul>" if carries else "", "")]
        rows += [(label, self.tx(key, f"{at}.{field}") if link.get(field) else "", cls) for field, label, cls in (("trigger", "up_link_when", ""), ("relies_on", "up_relies_on", ""), ("if_it_fails", "up_if_it_fails", ' class="up-risk"'))]
        return "".join(f"<div{cls}><dt>{self.ui(label)}</dt><dd>{text}</dd></div>" for label, text, cls in rows if text)

    def link(self, comp, link, index):
        key, at, checked, source = f"current.{comp['id']}", f"depends_on.{index}", link.get("checked") or {}, link.get("source") or {}
        origin = f'<p>{self.ui("up_src_" + source["type"])}: <code>{esc(source["ref"])}</code></p>' if source else ""
        proof = f'<details><summary>{self.ui("up_evidence")} &middot; {esc(checked["at"])}</summary>{origin}<pre>{esc(checked["evidence"])}</pre></details>' if checked else origin
        return self.part("up_link", id=esc(link["id"], quote=True), flow=self.tx(key, f"{at}.flow"), name=self.link_name(comp, link), label=f'<span class="pill">{esc(link["label"])}</span>' if link.get("label") else "",
                         status="" if link["status"] == "verified" else self.mark(spec_state(link)), rows=self.link_facts(comp, link, index), proof=proof)

    def coverage(self, comps):
        """One line per part: the areas looked at, open ones first and marked, then the areas that do not apply."""
        rows = []
        for comp in comps.values():
            waived = {i.get("area") for i in comp.get("not_applicable") or []}
            open_areas, settled = [], []
            for area in SPEC_AREAS:
                states = [spec_state(s) for s in comp.get("specs") or [] if s["area"] == area]
                worst = next((s for s in ("unknown", "assumed", "accepted") if s in states), None)
                if worst:
                    open_areas.append(f'<span class="mark mark-{worst}">{self.ui(f"up_area_{area}")}: {self.ui(f"kit_{worst}")}</span>')
                elif states:
                    settled.append(self.ui(f"up_area_{area}"))
            skipped = " &middot; ".join(self.ui(f"up_area_{a}") for a in SPEC_AREAS if a in waived)
            rows.append([self.comp_name(comp["id"]), " ".join([*open_areas, " &middot; ".join(settled)]).strip() or "&ndash;", f'<span class="up-skipped">{skipped or "&ndash;"}</span>'])
        return self.table("Areas looked at in each part", [self.ui(k) for k in ("up_part", "up_looked_at", "up_not_relevant")], rows, "up-coverage")

    def component(self, comp):
        key, rows = f"current.{comp['id']}", []
        for index, spec in enumerate(comp.get("specs") or []):
            source, checked = spec.get("source") or {}, spec.get("checked") or {}
            origin = f'{self.ui("up_src_" + source["type"])}<br><code>{esc(source["ref"])}</code>' if source else "&ndash;"
            proof = f'<details><summary>{self.ui("up_evidence")} &middot; {esc(checked["at"])}</summary><pre>{esc(checked["evidence"])}</pre></details>' if checked else "&ndash;"
            rows.append([f'{self.tx(key, f"specs.{index}.name")}' + (f' {self.mark("critical")}' if spec.get("critical") else "") + f'<br><span class="muted">{self.ui("up_area_" + spec["area"])}</span>',
                         f'<code>{esc(spec["value"])}</code>' if spec.get("value") else "?", self.mark(spec_state(spec)), origin, proof])
        table = self.table(f"Facts: {comp['name']}", [self.ui(k) for k in ("up_fact", "up_value", "up_status", "up_source", "up_proof")], rows)
        waived = "".join(f'<li><strong>{self.ui("up_area_" + n["area"])}:</strong> {self.tx(key, f"not_applicable.{i}.reason")}</li>' for i, n in enumerate(comp.get("not_applicable") or []))
        need = [(self.tx(key, f"specs.{i}.name"), self.plain(key, i, spec), "") for i, spec in enumerate(comp.get("specs") or []) if spec.get("critical") or spec["status"] != "verified"]
        watch = "".join(f'<li>{self.tx(key, f"issues.{i}.what")}</li>' for i in range(len(comp.get("issues") or [])))
        if watch:
            need.append((self.ui("up_watch"), f"<ul>{watch}</ul>", ' class="up-risk"'))
        facts = "".join(f"<div{cls}><dt>{label}</dt><dd>{text}</dd></div>" for label, text, cls in need)
        return self.part("up_component", id=esc(comp["id"], quote=True), name=self.tx(key, "name"), role=self.tx(key, "role"), facts=facts, table=table, waived=self.block("up_not_applicable", waived))

    def plain(self, key, index, spec):
        """A fact in everyday words when the data has them, else its exact value; anything not verified says so."""
        text = self.tx(key, f"specs.{index}.plain") if spec.get("plain") else f'<code>{esc(spec["value"])}</code>' if spec.get("value") else ""
        return text if spec["status"] == "verified" else f'{text} {self.mark(spec_state(spec))} {self.tx(key, f"specs.{index}.to_find_out")}'

    def block(self, title_key, items):
        return f'<div><span class="lbl">{self.ui(title_key)}</span><ul>{items}</ul></div>' if items else ""

    # --- 3 gap
    def before(self, change):
        if change.get("spec"):
            spec = self.p.specs[f"{change['component']}.{change['spec']}"][1]
            return f'<code>{esc(spec["value"])}</code>' if spec.get("value") else self.mark("unknown")
        return self.tx(f"gap.{change['id']}", "before") or "&ndash;"

    def moved_links(self, change):
        """The arrows this change is responsible for, each linking to its details on the current page."""
        found = [(lid, *self.p.links[lid]) for lid in change.get("links") or []]
        return "".join(f'<br><a class="ref up-moved" href="#l-{esc(lid, quote=True)}">{self.link_name(comp, link)}</a>' for lid, comp, link, _ in found)

    def tab_gap(self):
        data, changes = self.p.data["gap"], self.p.changes
        out = self.hero("gap", f'<p class="kit-lead">{self.tx("gap", "summary")}</p>')
        pair = {k: self.figure(data[f"diagram_{k}"], "gap", f"diagram_{k}.caption") for k in ("before", "after") if data.get(f"diagram_{k}")}
        if len(pair) == 1:
            out += self.section("up_picture", *pair.values())
        elif pair:
            out += self.section("up_picture", self.part("pair", attrs="", before=pair["before"], after=pair["after"], compare=self.part("compare_button")))
        rows = [[f'<span id="x-{esc(cid, quote=True)}" class="kit-anchor"><code>{esc(cid)}</code> {self.tx(f"gap.{cid}", "name") or self.comp_name(x["component"])}</span>{self.moved_links(x)}', self.badge(x["change"]), self.before(x),
                 self.tx(f"gap.{cid}", "after") or "&ndash;", self.tx(f"gap.{cid}", "why"), self.ui(f"up_risk_{x['risk']}"), self.goal_refs(x)]
                for cid, x in changes.items() if x["change"] != "kept"]
        heads = [self.ui(k) for k in ("up_part", "up_change", "up_before", "up_after", "up_why", "up_risk", "up_goal")]
        out += self.section("up_changes", self.table("Changes", heads, rows) if rows else self.empty())
        kept = [[f'<span id="x-{esc(cid, quote=True)}" class="kit-anchor"><code>{esc(cid)}</code> {self.comp_name(x["component"])}</span>{self.moved_links(x)}', self.tx(f"gap.{cid}", "keeps_working_check")] for cid, x in changes.items() if x["change"] == "kept"]
        out += self.section("up_kept", self.table("Kept as is", [self.ui("up_part"), self.ui("up_keeps_check")], kept) if kept else self.empty(), "up_kept_note")
        goals = [[self.goal_name_plain(g), self.measured(g, "now"), self.measured(g, "target"), " ".join(self.ref(cid, "x-") for cid, x in changes.items() if gid in (x.get("goals") or []))] for gid, g in self.p.goals.items()]
        return out + self.section("up_goal_cover", self.table("Goal coverage", [self.ui(k) for k in ("up_measure", "up_now", "up_target", "up_moved_by")], goals))

    def goal_name_plain(self, goal):
        return f'{self.ref(goal["id"], "g-")} {self.tx("goal." + goal["id"], "metric")}'

    def badge(self, change):
        cls = {"added": "new", "changed": "changed", "removed": "removed", "kept": "unchanged"}[change]
        return self.part("badge", status=cls, label=self.ui(f"up_ch_{change}"))

    # --- 4 work
    def tab_work(self):
        tasks = self.p.tasks
        ids = order({k: [n for n in t.get("needs") or [] if n in tasks] for k, t in tasks.items()})
        ids.sort(key=lambda tid: WORK_PHASES.index(tasks[tid]["phase"]))  # stable: keeps the order inside a phase
        number = {tid: n for n, tid in enumerate(ids, 1)}
        side, blocks, phase = "", "", None
        for tid in ids:
            task, key = tasks[tid], f"work.{tid}"
            if task["phase"] != phase:
                phase = task["phase"]
                if phase in ("prepare", "rehearse", "before"):
                    group = "live" if phase == "before" else phase
                    side += f'<span class="lbl up-phase">{self.ui("up_phase_" + group)}</span>'
                    blocks += f'<header class="up-phase-head"><h2>{self.ui("up_phase_" + group)}</h2><p class="kit-note">{self.ui(f"up_phase_{group}_note")}</p></header>'
                if phase in PHASES:
                    side += f'<span class="up-subphase">{self.ui("up_phase_" + phase)}</span>'
                    blocks += f'<h3 class="up-subphase">{self.ui("up_phase_" + phase)}</h3>'
            practice = phase == "rehearse"
            real = task["reach"] == "real"
            side += self.part("up_task_link", id=esc(tid, quote=True), number=number[tid], title=self.tx(key, "title"), sub=self.ui("up_ask_first") if task.get("asks") else "")
            rows = [("up_r_pass_when" if practice else "up_done_when", self.tx(key, "done_when"), ""), ("up_go_back", self.tx(key, "go_back") if task.get("go_back") else "", ' class="up-risk"' if real else ""),
                    ("up_asks", self.tx(key, "asks") if task.get("asks") else "", ""),
                    ("up_needs", ", ".join(f'<a class="ref" href="#t-{esc(x, quote=True)}">{number[x]}. {self.tx(f"work.{x}", "title")}</a>' for x in task.get("needs") or []), ""),
                    ("up_changes", " ".join(self.ref(x, "x-") for x in task["changes"]), "")]
            blocks += self.part("up_task", id=esc(tid, quote=True), number=number[tid], title=self.tx(key, "title"), detail=self.tx(key, "detail"), todo=self.ui("up_what_to_try" if practice else "up_what_to_do"),
                                tags=f'<span class="pill up-{task["reach"]}">{self.ui("up_reach_" + task["reach"])}</span>' + (f' <span class="pill up-ask">{self.ui("up_ask_first")}</span>' if task.get("asks") else ""),
                                do="".join(f'<li>{self.tx(key, f"do.{i}.what")}</li>' for i in range(len(task["do"]))),
                                rows="".join(f"<div{cls}><dt>{self.ui(label)}</dt><dd>{text}</dd></div>" for label, text, cls in rows if text))
        cards = []
        for i, item in enumerate(self.p.data["work"].get("decisions") or []):
            base = f"decisions.{i}"
            rejected = "".join(f'<li><strong>{self.tx("work", f"{base}.rejected.{j}.option")}</strong>: {self.tx("work", f"{base}.rejected.{j}.why_not")}</li>' for j in range(len(item["rejected"])))
            cards.append(self.part("up_decision", title=self.tx("work", f"{base}.title"), chosen=self.tx("work", f"{base}.chosen"), why=self.tx("work", f"{base}.why"), rejected=rejected))
        if cards:
            side += f'<a class="up-side-last" href="#decisions">{self.ui("up_decisions")}</a>'
            blocks += self.section("up_decisions", f'<div class="grid2">{"".join(cards)}</div>', ident="decisions")
        return self.hero("work") + self.part("up_work", side=side, blocks=blocks)

    # --- 5 rehearsal
    def readiness(self):
        """[(ok, label_key, detail)]. Computed from the results; nobody can simply declare it ready."""
        during = self.p.steps("during")
        exempt = [s["id"] for s in during if s.get("not_rehearsed")]
        failing = [s["id"] for s in during if s["id"] not in exempt and self.p.rehearsed(s["id"])[0] != "ok"]
        problems = [x for _, run in self.p.rounds for x in run.get("problems") or [] if x["status"] == "open"]
        gaps = rollback_gaps(self.p)
        return [(bool(during) and not failing and not exempt, "up_ready_steps", esc(", ".join(failing + exempt)) if during else self.ui("up_no_deploy_yet")),
                *([(False, "up_ready_exempt", esc(", ".join(exempt)))] if exempt else []),
                (bool(self.p.rounds) and not problems, "up_ready_problems", str(len(problems)) if problems else ""),
                (bool(self.p.rollback_steps) and not gaps, "up_ready_rollback", esc(", ".join(gaps)))]

    def tab_rehearsal(self):
        runs = {run["id"]: run for _, run in self.p.rounds}
        checks = self.readiness()
        ready = all(ok for ok, _, _ in checks)
        items = "".join(f'<li>{self.mark("ok" if ok else "bad", "kit_yes" if ok else "kit_no")} {self.ui(key)}{f' <span class="muted">({detail})</span>' if detail and not ok else ""}</li>' for ok, key, detail in checks)
        out = self.hero("rehearsal", f'<p class="up-ready">{self.mark("ok" if ready else "bad", "up_ready" if ready else "up_not_ready")}</p><ul class="kit-plain">{items}</ul>')
        out += self.section("up_compare", self.compare(list(runs.values())), "up_compare_note") if runs else ""
        planned = self.p.items("rehearsal", "rounds")
        return out + self.section("up_rounds", "".join(self.round_card(plan, runs.get(plan["id"])) for plan in planned))

    def like(self, run):
        """Rounds are comparable only when all of this is the same."""
        return run["kind"], run["environment"], run["data"]

    def compare(self, runs):
        """One row per step, one column per round. A time difference is shown only between comparable rounds."""
        titles = {s["id"]: self.tx(f"deploy.{s['id']}", "do") for phase in PHASES for s in self.p.steps(phase)}
        titles.update({s["id"]: self.tx("deploy", f"rollback.steps.{i}.do") for i, s in enumerate(self.p.rollback_steps)})
        step_ids = [s for s in titles] + [s for run in runs for s in self.p.round_steps(run) if s not in titles]
        ran = [s for s in dict.fromkeys(step_ids) if any(s in self.p.round_steps(run) for run in runs)]
        rows = []
        for sid in ran:
            cells = [f'<code>{esc(sid)}</code> {titles.get(sid, "")}']
            for index, run in enumerate(runs):
                step = self.p.round_steps(run).get(sid)
                if not step:
                    cells.append("&ndash;")
                    continue
                cell = self.mark(step["result"])
                if step.get("seconds") is not None:
                    cell += f' {timing.duration(step["seconds"], exact=True)}'
                    peer = next((r for r in reversed(runs[:index]) if self.like(r) == self.like(run)), None)
                    earlier = self.p.round_steps(peer).get(sid, {}) if peer else {}
                    old = earlier.get("seconds") if earlier.get("result") == step["result"] == "pass" and step.get("plan") and earlier.get("plan") == step["plan"] else None  # a failed run stops early
                    if old is not None and old != step["seconds"]:
                        faster = step["seconds"] < old
                        cell += f'<br><span class="muted">{self.ui("up_faster" if faster else "up_slower")} {timing.duration(abs(step["seconds"] - old), exact=True)} ({esc(peer["id"])})</span>'
                cells.append(cell)
            rows.append(cells)
        total = [f'<strong>{self.ui("up_total_time")}</strong>']
        for run in runs:
            times = [s["seconds"] for s in run["steps"] if s.get("seconds") is not None]
            missing = sum(1 for s in run["steps"] if s["result"] != "skipped" and s.get("seconds") is None)
            total.append((f"<strong>{timing.duration(sum(times), exact=True)}</strong>" if times else self.ui("tm_none")) + (f' <span class="muted">({missing} {self.ui("up_untimed")})</span>' if missing else "") +
                         (f'<br>{self.mark("warn", "up_incomplete")}' if any(s["result"] != "pass" for s in run["steps"]) else ""))
        heads = [self.ui("up_step")] + [f'<a class="ref" href="#r-{esc(r["id"], quote=True)}">{esc(r["id"])}</a> {self.ui("up_run_" + r["kind"])}<br><span class="muted">{esc(r["environment"])}<br>{self.tx("round." + r["id"], "data")}</span>' for r in runs]
        mixed = len({self.like(r) for r in runs}) > 1
        return (f'<p class="kit-callout">{self.ui("up_mixed_rounds")}</p>' if mixed else "") + self.table("Rounds compared", heads, rows + [total])

    def round_card(self, plan, run):
        pkey = f"rehearsal.{plan['id']}"
        slots = dict(id=esc(plan["id"], quote=True), kind=self.ui("up_run_" + (run or plan)["kind"]), environment=esc((run or plan)["environment"]), goal=self.tx(pkey, "goal"), pass_when=self.tx(pkey, "pass_when"))
        if not run:
            return self.part("up_round_planned", status=self.mark("draft", "up_not_run"), **slots)
        key = f"round.{run['id']}"
        failed = any(s["result"] == "fail" for s in run["steps"])
        partial = any(s["result"] == "skipped" for s in run["steps"])
        rows = [[f'<code>{esc(s["step"])}</code>', self.mark(s["result"]), timing.duration(s["seconds"], exact=True) if s.get("seconds") is not None else self.ui("tm_none"),
                 (self.tx(key, f"steps.{i}.note") or "") + (f'<details><summary>{self.ui("up_evidence")}</summary><pre>{esc(s["evidence"])}</pre></details>' if s.get("evidence") else "")] for i, s in enumerate(run["steps"])]
        problems = "".join(f'<li>{self.mark("bad" if x["status"] == "open" else "ok", "up_p_" + x["status"])} {self.tx(key, f"problems.{i}.what")}' +
                           (f'<br><span class="muted">{self.ui("up_fix")}: {self.tx(key, f"problems.{i}.fix")}</span>' if x.get("fix") else "") + "</li>" for i, x in enumerate(run.get("problems") or []))
        return self.part("up_round", status=self.mark("fail" if failed else "warn" if partial else "pass", "kit_fail" if failed else "up_partial" if partial else "kit_pass"), date=esc(run["date"]),
                         data=self.tx(key, "data"), differs=self.tx(key, "differs_from_real"), decision=self.tx(key, "decision"), problems=self.block("up_problems", problems),
                         table=self.table(f"Results of {run['id']}", [self.ui(k) for k in ("up_step", "up_result", "up_time", "up_proof")], rows), **slots)

    # --- 6 deploy
    def is_guess(self, step):
        state, _, result = self.p.rehearsed(step["id"])
        return step.get("minutes") is not None and not (state == "ok" and result.get("seconds") is not None)

    def step_time(self, step):
        """(minutes_or_None, html). A rehearsed time wins over a guess, and the page says which one it is."""
        state, run, result = self.p.rehearsed(step["id"])
        if state == "ok" and result.get("seconds") is not None:
            return result["seconds"], f'{timing.duration(result["seconds"], exact=True)}<br><span class="muted">{self.ui("up_from_round")} {esc(run["id"])}<br>{esc(run["environment"])}</span>'
        if step.get("minutes") is not None:
            return step["minutes"] * 60, f'{timing.duration(step["minutes"] * 60)}<br><span class="muted">{self.ui("up_guess")}</span>'
        return None, self.ui("tm_none")

    def tab_deploy(self):
        data, out = self.p.data["deploy"], ""
        totals = {phase: [self.step_time(s)[0] for s in self.p.steps(phase)] for phase in PHASES}
        out += self.hero("deploy", f'<p class="kit-lead">{esc(data["window"])}</p>')
        out += self.stats([(timing.duration(sum(t for t in times if t is not None)) if any(t is not None for t in times) else "?",
                            self.ui(f"up_ph_{phase}") + (f' &middot; {self.ui("up_has_guess")}' if any(self.is_guess(s) for s in self.p.steps(phase)) else "") + (f' ({sum(1 for t in times if t is None)} {self.ui("up_untimed")})' if None in times else "")) for phase, times in totals.items()])
        no_return = next((s["id"] for phase in PHASES for s in self.p.steps(phase) if s.get("irreversible")), None)
        for phase in PHASES:
            out += self.section(f"up_ph_{phase}", f'<ol class="kit-steps">{"".join(self.deploy_step(s, phase, s["id"] == no_return) for s in self.p.steps(phase))}</ol>', f"up_ph_{phase}_note")
        back = data["rollback"]
        steps = "".join(self.part("up_step", id=f"s-{esc(s['id'], quote=True)}", num=esc(s["id"]), tags="", do=self.tx("deploy", f"rollback.steps.{i}.do"), command=self.command(s), check=self.tx("deploy", f"rollback.steps.{i}.check"), time="", note="")
                        for i, s in enumerate(back["steps"]))
        point = f'<p class="kit-callout bad">{self.ui("up_no_return")} {self.ref(no_return, "s-")}</p>' if no_return else f'<p class="kit-callout">{self.ui("up_always_return")}</p>'
        return out + self.section("up_rollback", f'<p><strong>{self.ui("up_trigger")}:</strong> {self.tx("deploy", "rollback.trigger")}</p>{point}<ol class="kit-steps">{steps}</ol>')

    def command(self, step):
        return f"<pre>{esc(step['command'])}</pre>" if step.get("command") else ""

    def deploy_step(self, step, phase, is_no_return):
        key, tags, note = f"deploy.{step['id']}", "", ""
        if phase == "after":
            tags += f' <span class="pill">{self.ui("up_after_" + step["kind"])}</span>'
        tags += f' {self.mark("critical", "up_irreversible")}' if step.get("irreversible") else ""
        if phase == "during":
            state = self.p.rehearsed(step["id"])[0]
            if step.get("not_rehearsed"):
                tags, note = tags + f' {self.mark("warn", "up_re_never")}', f'<p class="muted">{self.tx(key, "not_rehearsed.reason")}</p>'
            else:
                tags += " " + self.mark({"ok": "ok", "failed": "bad"}.get(state, "warn"), f"up_re_{state}")
        tags += f' {self.goal_refs(step)}' + "".join(" " + self.ref(t, "t-") for t in step.get("tasks") or [])
        line = f'<li class="up-no-return" aria-hidden="true">{self.ui("up_no_return_line")}</li>' if is_no_return else ""
        return line + self.part("up_step", id=f"s-{esc(step['id'], quote=True)}", num=esc(step["id"]), tags=tags, do=self.tx(key, "do"), command=self.command(step), check=self.tx(key, "check"), time=self.step_time(step)[1], note=note)

    def render(self):
        self.template("upgrade.html")  # registers the parts
        tabs = [(tab, self.ui(f"up_tab_{tab}"), getattr(self, f"tab_{tab}")() if self.p.has(tab) else None) for tab in TABS]
        css = (SKILL_DIR / "templates" / "upgrade.css").read_text(encoding="utf-8")
        return self.page(title=self.p.title, brand=self.tx("goal", "title"), nav_label="Upgrade tabs", tabs=tabs, page_css=css, footer=self.ui("up_footer"))


# --------------------------------------------------------------------------- commands

def report(command, succeeded=0, failed=0, skipped=0):
    log.info("Summary [%s] %s: processed=%d succeeded=%d failed=%d skipped=%d", command, datetime.now().isoformat(timespec="seconds"), succeeded + failed + skipped, succeeded, failed, skipped)


def with_time(project, findings):
    return findings + timing.check(project.root, [tab for tab in TABS if project.has(tab)], "error")


def cmd_validate(args):
    project = Project(args.dir)
    findings = with_time(project, validate(project))
    for finding in findings:
        print(finding)
    errors, warnings = (sum(1 for f in findings if f.severity == s) for s in ("error", "warning"))
    log.info("%s %d errors, %d warnings", "FAIL" if errors else "ok  ", errors, warnings)
    bad = bool(errors or (args.strict and warnings))
    report("validate", succeeded=int(not bad), failed=int(bad), skipped=len(TABS) - len(project.data))
    return int(bad)


def cmd_render(args):
    """Refuses on any error except missing Thai (the page then falls back to English and says so in the log)."""
    project = Project(args.dir)
    findings = with_time(project, validate(project))
    blocking = [f for f in findings if f.severity == "error" and not f.code.startswith("th-")]
    for finding in findings:
        (log.error if finding in blocking else log.warning)("%s", finding)
    if blocking:
        log.error("FAIL   not rendered: fix %d error(s) first.", len(blocking))
        report("render", failed=1)
        return 1
    page = UpgradeSite(project, theme=args.theme, fonts=args.fonts).render()
    target = project.root / "build" / "index.html"
    if not args.dry_run:
        target.parent.mkdir(exist_ok=True)
        target.write_text(page, encoding="utf-8")
    log.info("%s %s (%d bytes, tabs: %s)", "would write" if args.dry_run else "wrote ", target, len(page.encode("utf-8")), ", ".join(project.data))
    report("render", succeeded=1, skipped=len(TABS) - len(project.data))
    return 0


def belongs_to(where, tab):
    """True when a finding is about this tab: its data, its file, its rehearsal rounds or its Thai."""
    where = where.replace("i18n/th.json:", "", 1)
    return where.split(".")[0].split("/")[0] in ((tab, "rehearsals", "round") if tab == "rehearsal" else (tab,))


def cmd_approve(args):
    project = Project(args.dir)
    if not project.has(args.tab):
        raise DataError(f"{args.tab} has no data yet, or is still a draft ({FILES[args.tab]}).")
    findings = validate(project)
    blocking = [f for f in findings if f.severity == "error" and f.code != "not-approved" and (belongs_to(f.where, args.tab) or f.code == "secret" or f.where == "progress.json.approved")]
    approved = project.progress.get("approved") or {}
    pending = [t for t in TABS[:TABS.index(args.tab)] if project.approval(t) != "ok"] if isinstance(approved, dict) else []
    if args.tab != "goal":  # the gate every later page depends on: critical facts must be verified or accepted first
        blocking += [f for f in findings if f.code == "critical-unverified" and f not in blocking]
    if blocking or pending:
        for finding in blocking:
            log.error("%s", finding)
        log.error("FAIL   %s not approved: %s", args.tab, f"{pending[0]} is not approved, or was edited since; approve it first" if pending else f"{len(blocking)} finding(s) to fix")
        report("approve", failed=1)
        return 1
    mode = project.progress.get("mode")
    progress = {"mode": mode if mode in ("step", "auto") else "step", "approved": {**approved, args.tab: fingerprint(project, args.tab)}}
    (project.root / "progress.json").write_text(json.dumps(progress, indent=1) + "\n", encoding="utf-8")
    if args.tab in timing.open_states(timing.load(project.root)):
        timing.record(project.root, "stop", args.tab)
    log.info("ok     %s approved", args.tab)
    report("approve", succeeded=1)
    return 0


def cmd_stamp(args):
    """Tie a round's results to the plan as it stands now. Refuses to stamp twice, so later plan edits cannot be hidden."""
    project, path = Project(args.dir), Path(args.dir) / "rehearsals" / args.round
    data = dict(project.rounds).get(args.round)
    if data is None:
        raise DataError(f"{path} not found. Pass the file name of a round, e.g. 02.json.")
    steps, hashes = list(project.round_steps(data).values()), project.plan_hashes()
    if any(s.get("plan") for s in steps):
        raise DataError(f"{path} is already stamped. If the plan changed, rehearse again in a new round.")
    unknown = [s["step"] for s in steps if s["step"] not in hashes]
    if unknown or not steps:
        raise DataError(f"{path}: {'no steps' if not steps else 'not in deploy.json: ' + ', '.join(unknown)}.")
    for step in steps:
        step["plan"] = hashes[step["step"]]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    log.info("ok     %s: %d steps stamped", args.round, len(steps))
    report("stamp", succeeded=1)
    return 0


def cmd_i18n_diff(args):
    project = Project(args.dir)
    todo = [{"key": k, "status": s, "source_hash": core.source_hash(t), "text": t} for k, s, t in core.i18n_diff(build_entries(project), project.th)]
    log.info("%d entries need Thai. Write them to i18n/th.json as {key: {source_hash, text}}.", len(todo))
    print(json.dumps(todo, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("validate", cmd_validate), ("render", cmd_render), ("approve", cmd_approve), ("stamp", cmd_stamp), ("i18n-diff", cmd_i18n_diff)):
        cmd = sub.add_parser(name)
        cmd.add_argument("dir", help="the upgrade folder, docs/upgrade/<slug>")
        cmd.set_defaults(handler=handler)
        if name == "approve":
            cmd.add_argument("tab", choices=TABS)
        if name == "stamp":
            cmd.add_argument("round", help="file name of the round, e.g. 02.json")
        if name == "validate":
            cmd.add_argument("--strict", action="store_true", help="treat warnings as errors")
        if name == "render":
            cmd.add_argument("--theme", default=core.DEFAULT_THEME)
            cmd.add_argument("--fonts", choices=core.FONT_MODES, default="local")
            cmd.add_argument("--dry-run", action="store_true", help="log what would be written; write nothing")
    args = parser.parse_args(argv)
    try:
        core.ensure()
        return args.handler(args)
    except DataError as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
