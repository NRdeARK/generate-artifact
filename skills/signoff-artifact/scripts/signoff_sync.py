#!/usr/bin/env python3
"""signoff_sync: validate and render a `signoff/1` sign-off file (signoff.json) for the dev-flow Sign-off stage.

Stdlib only. Never touches the network. Thai copy is optional and lives in a sibling <stem>.th.json.

    signoff_sync.py validate  <signoff.json> [--strict]
    signoff_sync.py render    <signoff.json> [-o <out.html>] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
    signoff_sync.py i18n-diff <signoff.json>

Exit codes: 0 ok; 1 errors (or warnings under --strict); 2 bad JSON, missing file or missing shared/.
"""
import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

if sys.version_info < (3, 9):
    sys.exit("signoff_sync needs Python 3.9 or newer. Run it with a newer interpreter.")

SKILL_DIR = Path(__file__).resolve().parent.parent  # resolve() first, so a symlinked skill still finds the real plugin
TEMPLATES = SKILL_DIR / "templates"
SHARED_DIR = SKILL_DIR.parent.parent / "shared"


def _import_core():
    """The plugin-root shared core, or None when shared/ is missing (main() then exits 2 with a clear message)."""
    if not (SHARED_DIR / "artifact_core.py").is_file():
        return None
    if str(SHARED_DIR) not in sys.path:
        sys.path.insert(0, str(SHARED_DIR))
    import artifact_core
    return artifact_core


core = _import_core()
if core is not None:
    from artifact_core import DataError, Finding, DEFAULT_THEME, FONT_MODES, copy_fonts, flatten_text, source_hash, th_usable  # noqa: F401
    _Renderer = core.Renderer
else:
    class DataError(Exception):
        """A data file or shared asset is unreadable or invalid. The message says what to fix."""

    class _MissingCore:
        def __getattr__(self, name):
            raise DataError(f"shared/ is missing: expected {SHARED_DIR / 'artifact_core.py'}. "
                            "Reinstall the generate-artifact plugin; shared/ must sit next to skills/.")

    core, _Renderer = _MissingCore(), object
    DEFAULT_THEME, FONT_MODES = "anthropic", ("local", "google")

log = logging.getLogger("signoff_sync")

SCHEMA = "signoff/1"
VERDICTS = ("ready", "changes-needed", "blocked", "inconclusive")
LENSES = ("correctness", "quality", "fit", "experience", "responsibility")
LENS_STATUS = ("pass", "concern", "n/a", "inconclusive")
TEST_STATUS = ("pass", "fail", "inconclusive")
SEVERITIES = ("blocker", "major", "minor", "nit")
CLOSED_ACTIONS = ("fixed", "resolved", "no-change")  # any other action leaves a finding open
GATE_VERDICTS = ("pass", "block", "inconclusive")
EVAL_MODES = ("new", "update")


# --------------------------------------------------------------------------- links

def classify_link(root, value):
    """('url', value) for a plain https link, ('path', target) for a workspace-confined relative path, else None."""
    if not isinstance(value, str):
        return None
    if value.startswith("https://"):
        try:
            host = urlparse(value).hostname
            netloc = urlparse(value).netloc
        except ValueError:
            return None
        ok = bool(host) and netloc.lower() == host and core.safe_url(value, hosts=(netloc,))
        return ("url", value) if ok else None
    target = core.resolve_rel_path(root, value)
    return ("path", target) if target else None


def href_for(link, out_dir):
    """The href for a classified link, relative to the output folder; None when no safe href exists."""
    kind, target = link
    if kind == "url":
        return target
    try:
        return Path(os.path.relpath(target, Path(out_dir).resolve())).as_posix()
    except ValueError:  # another drive on Windows
        return None


# --------------------------------------------------------------------------- validation

class Checker:
    """Collects findings. Helpers return the value when it has the right shape, else None (after reporting it)."""

    def __init__(self, root):
        self.root, self.findings = Path(root), []

    def add(self, severity, code, where, message):
        self.findings.append(Finding(severity, code, where, message))

    def error(self, code, where, message):
        self.add("error", code, where, message)

    def warn(self, code, where, message):
        self.add("warning", code, where, message)

    def get(self, parent, key, kind, where, required=True):
        label = {str: "a string", dict: "an object", list: "a list"}[kind]
        value = parent.get(key)
        if value is None:
            if required:
                self.error("missing-field", f"{where}.{key}", f"required field is missing. Add {label}.")
            return None
        if not isinstance(value, kind) or (kind is str and not value.strip()):
            self.error("bad-shape", f"{where}.{key}", f"must be {label}{' and not blank' if kind is str else ''}, found {value!r:.60}.")
            return None
        return value

    def enum(self, parent, key, allowed, where, required=True):
        value = self.get(parent, key, str, where, required)
        if value is not None and value not in allowed:
            self.error("bad-status", f"{where}.{key}", f"'{value}' is not one of {', '.join(allowed)}.")
            return None
        return value

    def link(self, value, where):
        """Error `bad-link` for anything that is not a safe https URL or a workspace-confined relative path."""
        link = classify_link(self.root, value)
        if link is None:
            self.error("bad-link", where, f"{value!r:.80} is not a safe link. Use a relative path inside the workspace "
                       "(no '..', no absolute path, no scheme) or an https:// URL. It is never rendered as a link.")
        elif link[0] == "path" and not link[1].exists():
            self.add("info", "link-missing", where, f"{value} does not exist yet (checked relative to {self.root}).")
        return link

    def objects(self, parent, key, where, required=True):
        items = self.get(parent, key, list, where, required)
        if items is None:
            return []
        good = []
        for index, item in enumerate(items):
            if isinstance(item, dict):
                good.append((index, item))
            else:
                self.error("bad-shape", f"{where}.{key}[{index}]", f"must be an object, found {item!r:.60}.")
        return good


def check_work(c, data):
    work = c.get(data, "work", dict, "$")
    if work is None:
        return {}, set()
    for key in ("slug", "title", "branch"):
        c.get(work, key, str, "work")
    c.enum(work, "verdict", VERDICTS, "work")
    shas = set()
    repos = c.objects(work, "repos", "work")
    if not repos:
        c.error("missing-field", "work.repos", "at least one repository is required.")
    for i, repo in repos:
        where = f"work.repos[{i}]"
        c.get(repo, "name", str, where)
        for key in ("branch", "base_commit"):
            c.get(repo, key, str, where, required=False)
        for j, commit in c.objects(repo, "commits", where):
            sha = c.get(commit, "sha", str, f"{where}.commits[{j}]")
            c.get(commit, "message", str, f"{where}.commits[{j}]")
            shas.add(sha)
    for i, item in c.objects(work, "scope_links", "work", required=False):
        c.get(item, "label", str, f"work.scope_links[{i}]")
        if c.get(item, "path_or_url", str, f"work.scope_links[{i}]") is not None:
            c.link(item["path_or_url"], f"work.scope_links[{i}].path_or_url")
    return work, {s for s in shas if s}


def check_use_cases(c, data, shas):
    seen = set()
    for i, uc in c.objects(data, "use_cases", "$"):
        where = f"use_cases[{i}]"
        uc_id = c.get(uc, "id", str, where)
        if uc_id in seen:
            c.error("duplicate-id", where, f"use case id '{uc_id}' appears more than once. Ids must be unique.")
        seen.add(uc_id)
        for key in ("title", "summary"):
            c.get(uc, key, str, where)
        c.enum(uc, "review_verdict", VERDICTS, where)
        commits = c.get(uc, "commits", list, where)
        for sha in commits or []:
            if not isinstance(sha, str) or not sha.strip():
                c.error("bad-shape", f"{where}.commits", f"each commit must be a non-blank string, found {sha!r:.40}.")
            elif not any(known.startswith(sha) or sha.startswith(known) for known in shas):
                c.warn("unknown-commit", f"{where}.commits", f"{sha} is not listed in any work.repos[].commits. Add it there or fix the sha.")
        tests = c.objects(uc, "tests", where)
        for j, test in tests:
            c.get(test, "name", str, f"{where}.tests[{j}]")
            c.enum(test, "status", TEST_STATUS, f"{where}.tests[{j}]")
            c.get(test, "evidence", str, f"{where}.tests[{j}]")


def is_open_blocker(finding):
    return finding.get("severity") == "blocker" and finding.get("action") not in CLOSED_ACTIONS


def check_rounds(c, data):
    open_blockers, numbers = [], set()
    for i, rnd in c.objects(data, "review_rounds", "$"):
        where = f"review_rounds[{i}]"
        number = rnd.get("round")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            c.error("bad-shape", f"{where}.round", f"must be a positive integer, found {number!r:.40}.")
        elif number in numbers:
            c.error("duplicate-id", f"{where}.round", f"round {number} appears more than once.")
        else:
            numbers.add(number)
        reviewer = c.get(rnd, "reviewer", dict, where)
        if reviewer is not None:
            for key in ("name", "vendor"):
                c.get(reviewer, key, str, f"{where}.reviewer")
            c.get(reviewer, "mode", str, f"{where}.reviewer", required=False)
        c.enum(rnd, "verdict", VERDICTS, where)
        for key in ("report_ref", "review_ref"):
            if c.get(rnd, key, str, where, required=False) is not None:
                c.link(rnd[key], f"{where}.{key}")
        for j, finding in c.objects(rnd, "findings", where):
            fwhere = f"{where}.findings[{j}]"
            c.get(finding, "id", str, fwhere)
            c.enum(finding, "severity", SEVERITIES, fwhere)
            c.enum(finding, "lens", LENSES, fwhere)
            for key in ("summary", "action", "evidence"):
                c.get(finding, key, str, fwhere)
            c.get(finding, "reason", str, fwhere, required=False)
            if is_open_blocker(finding):
                open_blockers.append(finding.get("id", fwhere))
    return open_blockers


def check_lenses(c, data):
    """Returns the lenses whose status is `inconclusive`. Duplicate keys cannot survive json.loads, so read_signoff
    flags them separately (see duplicate_lens_keys)."""
    lenses = c.get(data, "lenses", dict, "$")
    inconclusive = []
    if lenses is None:
        return inconclusive
    for name in LENSES:
        if name not in lenses:
            c.error("missing-lens", f"lenses.{name}", "all 5 lenses are required. Add it with a status and evidence.")
    for name in lenses:
        if name not in LENSES:
            c.error("unknown-lens", f"lenses.{name}", f"'{name}' is not one of {', '.join(LENSES)}.")
    for name in LENSES:
        if name not in lenses:
            continue
        lens = lenses[name]
        where = f"lenses.{name}"
        if not isinstance(lens, dict):
            c.error("bad-shape", where, "must be an object {status, evidence}.")
            continue
        status = c.enum(lens, "status", LENS_STATUS, where)
        c.get(lens, "evidence", str, where)
        c.get(lens, "reason", str, where, required=False)
        if status == "n/a" and name != "experience" and not str(lens.get("reason") or "").strip():
            c.error("na-no-reason", where, "'n/a' is only allowed for experience, or with a non-blank 'reason'.")
        if status == "inconclusive":
            inconclusive.append(name)
    return inconclusive


def check_tail(c, data):
    for key in ("open_items", "out_of_scope"):
        items = c.get(data, key, list, "$")
        for index, item in enumerate(items or []):
            if not isinstance(item, str) or not item.strip():
                c.error("bad-shape", f"{key}[{index}]", f"must be a non-blank string, found {item!r:.60}.")
    for i, item in c.objects(data, "inconclusive_checks", "$"):
        for key in ("check", "reason"):
            c.get(item, key, str, f"inconclusive_checks[{i}]")
    skill = c.get(data, "skill_eval", dict, "$", required=False)
    if skill is None:
        return
    for key in ("skill_name", "reference"):
        c.get(skill, key, str, "skill_eval")
    c.enum(skill, "mode", EVAL_MODES, "skill_eval")
    c.enum(skill, "gate_verdict", GATE_VERDICTS, "skill_eval")
    arms = c.get(skill, "arms", list, "skill_eval")
    for index, arm in enumerate(arms or []):
        if not isinstance(arm, (str, dict)):
            c.error("bad-shape", f"skill_eval.arms[{index}]", f"must be a string or an object, found {arm!r:.60}.")
    c.get(skill, "fallback_note", str, "skill_eval", required=False)
    link = c.link(skill["results_link"], "skill_eval.results_link") if c.get(skill, "results_link", str, "skill_eval") else None
    rendered_page = link and link[0] == "path" and link[1].suffix.lower() in (".html", ".htm")
    if link and link[0] == "path" and not rendered_page and not str(skill.get("fallback_note") or "").strip():
        c.warn("fallback-note-missing", "skill_eval.fallback_note",
               "results_link points to a workspace file that is not the rendered skill-eval page (.html), "
               "so fallback_note must say why (plugin unavailable or explicit override).")


def duplicate_lens_keys(text):
    """Names that appear twice inside the `lenses` object. json.loads keeps only the last, so detect them while parsing."""
    found = []

    def hook(pairs):
        names = [k for k, _ in pairs]
        found.extend(sorted({n for n in names if n in LENSES and names.count(n) > 1}))
        return dict(pairs)

    try:
        json.loads(text, object_pairs_hook=hook)
    except ValueError:
        pass
    return found


def read_signoff(path):
    """(data, raw_text) for signoff.json. A missing file, bad JSON or a non-object raise DataError (exit 2)."""
    path = Path(path)
    if not path.is_file():
        raise DataError(f"{path} does not exist. Pass the path to signoff.json.")
    return core.read_json(path), path.read_text(encoding="utf-8")


def validate_data(data, root, raw_text=""):
    """All findings for a parsed signoff.json. `root` is the workspace folder that relative links must stay inside."""
    c = Checker(root)
    if data.get("schema") != SCHEMA:
        c.error("bad-schema", "schema", f"must be '{SCHEMA}', found {data.get('schema')!r:.40}.")
    c.get(data, "generated_at", str, "$")
    work, shas = check_work(c, data)
    summary = c.get(data, "summary", dict, "$")
    for key in ("goal", "outcome"):
        if summary is not None:
            c.get(summary, key, str, "summary")
    if summary is not None:
        c.get(summary, "highlight", str, "summary", required=False)
    check_use_cases(c, data, shas)
    open_blockers = check_rounds(c, data)
    inconclusive_lenses = check_lenses(c, data)
    for name in duplicate_lens_keys(raw_text):
        c.error("duplicate-lens", f"lenses.{name}", "lens appears more than once. Keep one entry.")
    check_tail(c, data)
    if work.get("verdict") == "ready":
        if open_blockers:
            c.warn("ready-with-open-blocker", "work.verdict", f"verdict is 'ready' but blocker findings are still open: {', '.join(open_blockers)}.")
        if inconclusive_lenses:
            c.warn("ready-with-inconclusive", "work.verdict", f"verdict is 'ready' but these lenses are inconclusive: {', '.join(inconclusive_lenses)}.")
    return c.findings


# --------------------------------------------------------------------------- translation (sibling <stem>.th.json)

def th_path(path):
    return Path(path).parent / f"{Path(path).stem}.th.json"


def build_entries(data):
    """{key: {dotted.path: english}}: the translatable prose, grouped so one edit makes one entry stale.
    Ids, shas, names, statuses, verdicts, paths and commit messages are never translated."""
    def collect(**fields):
        return {k: v for k, v in fields.items() if isinstance(v, str) and v.strip()}

    def objects(items):
        return [i for i in items if isinstance(i, dict)]

    entries = {}
    work = data.get("work") if isinstance(data.get("work"), dict) else {}
    entries["work"] = collect(title=work.get("title"), **{f"scope_links.{i}.label": s.get("label")
                              for i, s in enumerate(work.get("scope_links") or []) if isinstance(s, dict)})
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    entries["summary"] = collect(goal=summary.get("goal"), outcome=summary.get("outcome"), highlight=summary.get("highlight"))
    for uc in objects(data.get("use_cases") or []):
        fields = {"title": uc.get("title"), "summary": uc.get("summary")}
        fields.update({f"tests.{j}.evidence": t.get("evidence") for j, t in enumerate(uc.get("tests") or []) if isinstance(t, dict)})
        entries[f"uc.{uc.get('id')}"] = collect(**fields)
    for rnd in objects(data.get("review_rounds") or []):
        fields = {}
        for j, f in enumerate(rnd.get("findings") or []):
            if isinstance(f, dict):
                fields.update({f"findings.{j}.{k}": f.get(k) for k in ("summary", "action", "evidence", "reason")})
        entries[f"round.{rnd.get('round')}"] = collect(**fields)
    lenses = data.get("lenses") if isinstance(data.get("lenses"), dict) else {}
    entries["lenses"] = collect(**{f"{n}.{k}": lenses[n].get(k) for n in LENSES if isinstance(lenses.get(n), dict) for k in ("evidence", "reason")})
    entries["open_items"] = collect(**{str(i): t for i, t in enumerate(data.get("open_items") or [])})
    entries["out_of_scope"] = collect(**{str(i): t for i, t in enumerate(data.get("out_of_scope") or [])})
    entries["inconclusive_checks"] = collect(**{f"{i}.{k}": c.get(k) for i, c in enumerate(data.get("inconclusive_checks") or [])
                                                if isinstance(c, dict) for k in ("check", "reason")})
    skill = data.get("skill_eval") if isinstance(data.get("skill_eval"), dict) else {}
    entries["skill_eval"] = collect(fallback_note=skill.get("fallback_note"))
    return {key: text for key, text in entries.items() if text}


def load_th(path):
    """(th_dict, exists). A present but unreadable Thai file raises DataError (exit 2)."""
    target = th_path(path)
    return (core.read_json(target), True) if target.is_file() else ({}, False)


def th_findings(data, path):
    """Warnings `th-missing` / `th-stale` against <stem>.th.json. Thai is optional but never silent."""
    th, exists = load_th(path)
    where = th_path(path).name
    if not exists:
        return [Finding("warning", "th-missing", where, "no Thai file. The page falls back to English. "
                        "Run i18n-diff, write the Thai into the file, or log the decision to ship English only.")]
    return [Finding("warning", f"th-{status}", f"{where}:{key}", f"Thai is {status} for {len(text)} field(s). Run i18n-diff and update it.")
            for key, status, text in core.i18n_diff(build_entries(data), th)]


# --------------------------------------------------------------------------- rendering

STATUS_CLASS = {"pass": "st-pass", "ready": "st-pass", "fail": "st-block", "block": "st-block", "blocked": "st-block",
                "concern": "st-concern", "changes-needed": "st-concern", "inconclusive": "st-inconclusive"}


class Signoff(_Renderer):
    def __init__(self, data, root, out_dir, th=None, **kwargs):
        super().__init__(template_dirs=(TEMPLATES,), **kwargs)
        self.data, self.root, self.out_dir = data, Path(root), Path(out_dir)
        self.entries, self.th_text = build_entries(data), th or {}

    def chip(self, status, label_key, big=False):
        return self.part("chip", cls=STATUS_CLASS[status], extra=" so-verdict" if big else "", label=self.ui(label_key))

    def verdict(self, value, big=False):
        return self.chip(value, "so_v_" + value.replace("-", "_"), big)

    def ref(self, value, label=None, label_html=None):
        """A link only when it passes the same check as validation; otherwise plain escaped text.
        label_html is trusted markup (a translated label); label is plain text."""
        text = label_html or core.esc(label or value)
        link = classify_link(self.root, value)
        href = href_for(link, self.out_dir) if link else None
        return f'<a class="ref" href="{core.esc(href, quote=True)}">{text}</a>' if href else text

    def plain(self, value):
        return core.esc(str(value))

    def lens_row(self, name, lens):
        status = lens["status"]
        chip = f'<span class="so-na">{self.ui("so_st_na")}</span>' if status == "n/a" else self.chip(status, "so_st_" + status)
        reason = f' <em>{self.tx("lenses", f"{name}.reason")}</em>' if lens.get("reason") else ""
        return self.part("lens_row", lens=self.ui("so_lens_" + name), status=chip,
                         evidence=self.tx("lenses", f"{name}.evidence"), reason=reason)

    def repos(self):
        out = []
        for repo in self.data["work"]["repos"]:
            meta = "".join(f"<span>{self.ui(label)}: <code>{self.plain(repo[key])}</code></span>"
                           for key, label in (("branch", "so_branch"), ("base_commit", "so_base")) if repo.get(key))
            rows = "".join(f'<tr><td class="so-sha">{self.plain(c["sha"])}</td><td>{self.plain(c["message"])}</td></tr>' for c in repo["commits"])
            out.append(self.part("repo", name=self.plain(repo["name"]), meta=meta, rows=rows))
        return "".join(out)

    def use_cases(self):
        out = []
        for uc in self.data["use_cases"]:
            key, tests = f"uc.{uc['id']}", uc["tests"]
            counts = {s: sum(1 for t in tests if t["status"] == s) for s in TEST_STATUS}
            rows = "".join(f'<tr><td>{self.plain(t["name"])}</td><td>{self.chip(t["status"], "so_st_" + t["status"])}</td>'
                           f'<td>{self.tx(key, f"tests.{j}.evidence")}</td></tr>' for j, t in enumerate(tests))
            out.append(self.part(
                "uc", anchor=core.esc(uc["id"], quote=True), title=f'{self.plain(uc["id"])}: {self.tx(key, "title")}',
                verdict_label=self.ui("so_review_verdict"), verdict_chip=self.verdict(uc["review_verdict"]), summary=self.tx(key, "summary"),
                commits=" ".join(f'<code class="so-sha">{self.plain(c)}</code>' for c in uc["commits"]) or self.ui("so_none"),
                tests_summary=self.ui_fmt("so_tests_summary", passed=counts["pass"], failed=counts["fail"], inconclusive=counts["inconclusive"]),
                tests=rows))
        return "".join(out) or self.plain_none()

    def plain_none(self):
        return f"<p>{self.ui('so_none')}</p>"

    def rounds(self):
        out = []
        for rnd in self.data["review_rounds"]:
            key, who = f"round.{rnd['round']}", rnd["reviewer"]
            reviewer = f'{self.plain(who["name"])} ({self.plain(who["vendor"])}{", " + self.plain(who["mode"]) if who.get("mode") else ""})'
            refs = "".join(f'<span>{self.ui(label)}: {self.ref(rnd[k])}</span>' for k, label in (("report_ref", "so_report"), ("review_ref", "so_review")) if rnd.get(k))
            findings = rnd["findings"]
            rows = "".join(
                f'<tr><td>{self.plain(f["id"])}: {self.tx(key, f"findings.{j}.summary")}</td>'
                f'<td class="so-nw"><span class="so-sev">{self.ui("so_sev_" + f["severity"])}</span></td><td class="so-nw">{self.ui("so_lens_" + f["lens"])}</td>'
                f'<td class="so-nw">{self.tx(key, f"findings.{j}.action")}</td><td>{self.tx(key, f"findings.{j}.evidence")}'
                f'{" <em>" + self.tx(key, f"findings.{j}.reason") + "</em>" if f.get("reason") else ""}</td></tr>' for j, f in enumerate(findings))
            out.append(self.part("round", number=self.plain(rnd["round"]), verdict_chip=self.verdict(rnd["verdict"]), reviewer=reviewer, refs=refs,
                                 findings=self.part("findings_table", rows=rows) if findings else f"<p>{self.ui('so_no_findings')}</p>"))
        return "".join(out) or self.plain_none()

    def inconclusive(self):
        """Dedicated amber section: checks that could not run. Never merged into passed tests."""
        rows = []
        for i, item in enumerate(self.data["inconclusive_checks"]):
            rows.append(f'<tr><td>{self.ui("so_src_check")}</td><td>{self.tx("inconclusive_checks", f"{i}.check")}</td><td>{self.tx("inconclusive_checks", f"{i}.reason")}</td></tr>')
        for uc in self.data["use_cases"]:
            for j, test in enumerate(uc["tests"]):
                if test["status"] == "inconclusive":
                    rows.append(f'<tr><td>{self.ui("so_src_test")}</td><td>{self.plain(uc["id"])}: {self.plain(test["name"])}</td><td>{self.tx("uc." + uc["id"], f"tests.{j}.evidence")}</td></tr>')
        for name in LENSES:
            lens = self.data["lenses"][name]
            if lens["status"] == "inconclusive":
                rows.append(f'<tr><td>{self.ui("so_src_lens")}</td><td>{self.ui("so_lens_" + name)}</td><td>{self.tx("lenses", f"{name}.evidence")}</td></tr>')
        return self.part("inconclusive_table", rows="".join(rows)) if rows else self.plain_none()

    def bullets(self, key, items):
        return "<ul>" + "".join(f"<li>{self.tx(key, str(i))}</li>" for i in range(len(items))) + "</ul>" if items else self.plain_none()

    def skill_eval(self):
        skill = self.data.get("skill_eval")
        if not skill:
            return ""
        arms = ", ".join(self.plain(a) if isinstance(a, str) else self.plain("; ".join(f"{k}: {v}" for k, v in a.items())) for a in skill["arms"]) or self.ui("so_none")
        note = f'<p><strong>{self.ui("so_fallback")}:</strong> {self.tx("skill_eval", "fallback_note")}</p>' if skill.get("fallback_note") else ""
        return self.part("skill_eval", gate_chip=self.chip(skill["gate_verdict"], "so_st_" + skill["gate_verdict"]),
                         skill_name=self.plain(skill["skill_name"]), mode=self.plain(skill["mode"]), reference=self.plain(skill["reference"]),
                         results=self.ref(skill["results_link"]), arms=arms, fallback=note)

    def page(self):
        data, work = self.data, self.data["work"]
        links = "".join(f'<span>{self.ref(s["path_or_url"], label_html=self.tx("work", f"scope_links.{i}.label"))}</span> '
                        for i, s in enumerate(work.get("scope_links", [])))
        highlight = f'<p class="so-hl">{self.tx("summary", "highlight")}</p>' if data["summary"].get("highlight") else ""
        content = self.fill(
            self.template("signoff.html"), summary_heading=f'{self.ui("so_title")}: {self.tx("work", "title")}',
            verdict_chip=self.verdict(work["verdict"], big=True), branch=self.plain(work["branch"]), generated_at=self.plain(data["generated_at"]),
            goal=self.tx("summary", "goal"), outcome=self.tx("summary", "outcome"), highlight=highlight,
            scope_links=f'<div class="so-meta"><strong>{self.ui("so_scope_links")}:</strong> {links}</div>' if links else "",
            lens_rows="".join(self.lens_row(name, data["lenses"][name]) for name in LENSES), repos=self.repos(), use_cases=self.use_cases(),
            rounds=self.rounds(), inconclusive=self.inconclusive(), open_items=self.bullets("open_items", data["open_items"]),
            out_of_scope=self.bullets("out_of_scope", data["out_of_scope"]), skill_eval=self.skill_eval())
        return self.standalone_page(title=f'{work["title"]} - sign-off', heading=work["title"], subtitle=f'{work["slug"]} · {work["branch"]}',
                                    content=content, footer=self.ui("so_footer"))


# --------------------------------------------------------------------------- commands

class Summary:
    def __init__(self):
        self.succeeded = self.failed = self.skipped = 0

    def report(self, command):
        log.info("summary %s %s: processed %d, succeeded %d, failed %d, skipped %d", command, datetime.now().isoformat(timespec="seconds"),
                 self.succeeded + self.failed + self.skipped, self.succeeded, self.failed, self.skipped)


def all_findings(path):
    data, raw = read_signoff(path)
    root = Path(path).resolve().parent
    try:
        found = validate_data(data, root, raw)
        if not any(f.severity == "error" for f in found):
            found += th_findings(data, path)
    except (TypeError, AttributeError, KeyError) as exc:
        found = [Finding("error", "bad-shape", str(path), f"unexpected data shape ({type(exc).__name__}: {exc}). Lists must be lists and objects must be objects.")]
    return data, found


def cmd_validate(args):
    summary = Summary()
    _, findings = all_findings(args.signoff)
    for finding in findings:
        print(finding)
    errors = sum(1 for f in findings if f.severity == "error")
    warnings = sum(1 for f in findings if f.severity == "warning")
    log.info("%s %s: %d errors, %d warnings", "FAIL " if errors else "ok   ", args.signoff, errors, warnings)
    bad = errors or (args.strict and warnings)
    summary.failed, summary.succeeded = int(bool(bad)), int(not bad)
    summary.report("validate")
    return 1 if bad else 0


def cmd_render(args):
    summary, path = Summary(), Path(args.signoff)
    data, findings = all_findings(path)
    errors = [f for f in findings if f.severity == "error"]
    for finding in findings:
        log.warning("%s", finding) if finding.severity != "error" else log.error("%s", finding)
    if errors:
        log.error("FAIL   %s: %d validation error(s); fix them before rendering.", path, len(errors))
        summary.failed += 1
        summary.report("render")
        return 1
    target = Path(args.output) if args.output else path.with_suffix(".html")
    th, _ = load_th(path)
    try:
        site = Signoff(data, path.resolve().parent, target.resolve().parent, th=th, theme=args.theme, fonts=args.fonts)
        page = site.page()
    except (KeyError, ValueError, TypeError, AttributeError) as exc:  # DataError (a bad theme) propagates to main(): exit 2
        log.error("FAIL   %s: %s", target, exc)
        summary.failed += 1
        summary.report("render")
        return 1
    size = len(page.encode("utf-8"))
    if args.dry_run:
        log.info("would write %s (%d bytes)", target, size)
        for font in site.font_files:
            log.info("would copy %s", target.parent / "fonts" / font.name)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
        copy_fonts(site.font_files, target.parent)
        log.info("wrote  %s (%d bytes)", target, size)
    summary.succeeded += 1
    summary.report("render")
    return 0


def cmd_i18n_diff(args):
    data, raw = read_signoff(args.signoff)
    th, _ = load_th(args.signoff)
    todo = [{"key": key, "status": status, "source_hash": source_hash(text), "text": text} for key, status, text in core.i18n_diff(build_entries(data), th)]
    for item in todo:
        log.info("%-8s %s (%d fields)", item["status"], item["key"], len(item["text"]))
    log.info("%d entries need Thai. Write them to %s as {key: {source_hash, text}}.", len(todo), th_path(args.signoff).name)
    print(json.dumps(todo, ensure_ascii=False, indent=2))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler, helptext in [("validate", cmd_validate, "check signoff.json against signoff/1"), ("render", cmd_render, "render the sign-off page"),
                                    ("i18n-diff", cmd_i18n_diff, "list missing or stale Thai")]:
        cmd = sub.add_parser(name, help=helptext)
        cmd.add_argument("signoff", help="path to signoff.json")
        cmd.set_defaults(handler=handler)
        if name == "validate":
            cmd.add_argument("--strict", action="store_true", help="treat warnings as errors")
        if name == "render":
            cmd.add_argument("-o", "--output", help="output HTML path (default: <stem>.html next to the input)")
            cmd.add_argument("--theme", default=DEFAULT_THEME, help="theme name in shared/themes/ or path to a .css file (default anthropic)")
            cmd.add_argument("--fonts", choices=FONT_MODES, default="local", help="local: copy woff2 files to fonts/ next to the page (default); google: load from Google Fonts")
            cmd.add_argument("--dry-run", action="store_true", help="log what would be written; write nothing")
    return parser


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    try:
        core.ensure()  # a missing shared/ is a DataError (exit 2), never a raw ImportError
        args = build_parser().parse_args(argv)
        return args.handler(args)
    except DataError as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
