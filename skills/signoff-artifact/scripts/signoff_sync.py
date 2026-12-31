#!/usr/bin/env python3
"""signoff_sync: validate and render a `signoff/1` sign-off file (signoff.json) for the dev-flow Sign-off stage.

Stdlib only. Never touches the network. Thai copy is optional and lives in a sibling <stem>.th.json.
A sign-off page is for finished work: it has two tabs (Overview, Use cases & E2E). Unfinished checks
block sign-off before this tool runs, so `inconclusive` is rejected rather than rendered.

    signoff_sync.py validate  <signoff.json> [--strict]
    signoff_sync.py render    <signoff.json> [-o <out.html>] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
    signoff_sync.py i18n-diff <signoff.json>

Exit codes: 0 ok; 1 errors (or warnings under --strict); 2 bad JSON, missing file or missing shared/.
"""
import argparse
import base64
import json
import logging
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

if sys.version_info < (3, 9):
    sys.exit("signoff_sync needs Python 3.9 or newer. Run it with a newer interpreter.")

SKILL_DIR = Path(__file__).resolve().parent.parent  # resolve() first, so a symlinked skill still finds the real plugin
TEMPLATES = SKILL_DIR / "templates"
SHARED_DIR = SKILL_DIR.parent / "solution-artifact" / "shared"


def _import_core():
    """The shared core, or None when shared/ is missing (main() then exits 2 with a clear message)."""
    if not (SHARED_DIR / "artifact_core.py").is_file():
        return None
    if str(SHARED_DIR) not in sys.path:
        sys.path.insert(0, str(SHARED_DIR))
    import artifact_core
    return artifact_core


core = _import_core()
if core is not None:
    import timing
    from artifact_core import DataError, Finding, DEFAULT_THEME, FONT_MODES, source_hash  # noqa: F401
    _Renderer = core.Renderer
else:
    class DataError(Exception):
        """A data file or shared asset is unreadable or invalid. The message says what to fix."""

    class _MissingCore:
        def __getattr__(self, name):
            raise DataError(f"shared/ is missing: expected {SHARED_DIR / 'artifact_core.py'}. "
                            "Reinstall the generate-artifact plugin; shared/ comes inside skills/solution-artifact/.")

    core, _Renderer = _MissingCore(), object
    DEFAULT_THEME, FONT_MODES = "anthropic", ("local", "google")

log = logging.getLogger("signoff_sync")

SCHEMA = "signoff/1"
VERDICTS = ("ready", "changes-needed", "blocked")
SCENARIO_KINDS = ("good", "bad", "edge")
STEP_KINDS = ("action", "request", "call", "command", "response", "output", "assertion", "note")
OUTBOUND, INBOUND = ("action", "request", "call", "command"), ("response", "output", "assertion")
PAIRABLE = ("response", "output")  # may fold into the row of the outbound step just before it (`pair: true`)
GATE_VERDICTS = ("pass", "block")
EVAL_MODES = ("new", "update")
MEDIA_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}
MAX_MEDIA_BYTES = 3_000_000
REMOVED_SECTIONS = {  # section -> why it has no place in a sign-off page
    "lenses": "lenses are a review checklist (see dev-flow stages/signoff.md), not a sign-off page tab; put any remaining concern in 'deferred'",
    "review_rounds": "review rounds are process noise; they belong in REVIEW-n.md / work state",
    "inconclusive_checks": "a check that could not run blocks sign-off before this page exists",
    "open_items": "open items block sign-off; list only intentional follow-ups under 'deferred'",
    "out_of_scope": "renamed: list intentional follow-ups under 'deferred' with a reason",
}
REMOVED_FIELDS = {  # (object, field) -> why
    ("use_cases", "tests"): "test name lists are noise; describe each scenario under 'scenarios' instead",
    ("use_cases", "commits"): "commit lists are noise; explain what changed under work.repos[].summary",
    ("use_cases", "review_verdict"): "a use case is shown through its scenarios, not a verdict",
    ("repos", "commits"): "commit tables are noise; explain what changed in work.repos[].summary",
    ("work", "scope_links"): "scope/tracking links are not shown; the page itself is the sign-off record",
    ("summary", "highlight"): "the callout box is not shown; put the point in 'outcome'",
}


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
        return quote(Path(os.path.relpath(target, Path(out_dir).resolve())).as_posix(), safe="/")
    except ValueError:  # another drive on Windows
        return None


# --------------------------------------------------------------------------- media (screenshots, diagrams)

class MediaError(ValueError):
    """A screenshot or diagram file cannot be embedded. `code` is the finding code; the message says what to fix."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def image_size(data, ext):
    """(width, height) read from the file header of a png, jpeg or webp; None when the header is not valid."""
    try:
        if ext == ".png" and data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if ext in (".jpg", ".jpeg") and data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker == 0xFF or marker == 0x01 or 0xD0 <= marker <= 0xD8:
                    i += 1 if marker == 0xFF else 2
                    continue
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    height, width = struct.unpack(">HH", data[i + 5:i + 9])
                    return width, height
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
        if ext == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if (chunk == b"VP8X" and len(data) < 30) or (chunk == b"VP8 " and len(data) < 30) or (chunk == b"VP8L" and len(data) < 25):
                return None
            if chunk == b"VP8X":
                return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
            if chunk == b"VP8 ":
                width, height = struct.unpack("<HH", data[26:30])
                return width & 0x3FFF, height & 0x3FFF
            if chunk == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    except (struct.error, IndexError):
        return None
    return None


def _float(value, units=True):
    """A finite float from an SVG number such as -.5, 1e2 or 12px (`px` only when units=True); None when it is not one."""
    match = re.match(r"^\s*([-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?)\s*" + (r"(?:px)?\s*" if units else "") + "$", value or "")
    number = float(match.group(1)) if match else None
    return number if number is not None and number == number and abs(number) != float("inf") else None


def _number(value):
    """A positive finite SVG number, else None."""
    number = _float(value)
    return number if number and number > 0 else None


def _viewbox_size(root_el):
    """(width, height) from a valid viewBox (four unitless numbers, positive size; the origin may be negative), else None."""
    box = (root_el.get("viewBox") or "").replace(",", " ").split()
    nums = [_float(v, units=False) for v in box]
    if len(box) == 4 and None not in nums and nums[2] > 0 and nums[3] > 0:
        return nums[2], nums[3]
    return None


def _external_url(value):
    """True when a css url(...) in the value points anywhere but a local #id (any letter case, any spacing)."""
    return any(not inner.strip().strip("'\"").strip().startswith("#") for inner in re.findall(r"url\(([^)]*)\)", value, re.I))


def load_media(root, src):
    """Read one workspace-confined media file. Returns {'kind': 'svg'|'raster', 'mime', 'width', 'height', 'svg' | 'data', 'problems'}.
    Raises MediaError(code, message) for an unsafe path, a bad extension, a missing or oversized file, or content that is not what its extension says."""
    target = core.resolve_rel_path(root, src)
    if target is None:
        raise MediaError("bad-media", f"{src!r:.80} is not a safe path. Use a relative path inside the workspace (no '..', no absolute path, no scheme, no backslash).")
    ext = target.suffix.lower()
    if ext not in MEDIA_EXT:
        raise MediaError("bad-media", f"{src} must be one of {', '.join(sorted(MEDIA_EXT))}.")
    if not target.is_file():
        raise MediaError("media-missing", f"{src} does not exist (checked relative to {root}). Add the file; it is embedded into the page.")
    if target.stat().st_size > MAX_MEDIA_BYTES:
        raise MediaError("media-too-large", f"{src} is larger than {MAX_MEDIA_BYTES // 1_000_000} MB. Crop or compress it.")
    data = target.read_bytes()
    if ext == ".svg":
        try:
            clean, problems = core.sanitize_svg(data.decode("utf-8"))
        except UnicodeDecodeError:
            raise MediaError("bad-media", f"{src} is not UTF-8 text.") from None
        if not clean:
            raise MediaError("bad-media", f"{src} is not a usable SVG: {'; '.join(problems)}.")
        root_el = ET.fromstring(clean)
        for element in root_el.iter():  # inline CSS can overlay the page or fetch remote files: drop it, and any non-local url() in any case
            for attr, value in list(element.attrib.items()):
                if attr.split("}")[-1].lower() == "style" or _external_url(value):
                    del element.attrib[attr]
                    problems = problems + [f"attribute {attr.split('}')[-1]} is not allowed"]
        clean = ET.tostring(root_el, encoding="unicode")
        width, height = _number(root_el.get("width")), _number(root_el.get("height"))
        size = _viewbox_size(root_el)
        if size:
            width, height = size
        if not width or not height:
            raise MediaError("bad-media", f"{src} needs a viewBox (or numeric width and height) so it can be scaled.")
        return {"kind": "svg", "mime": MEDIA_EXT[ext], "width": width, "height": height, "svg": clean, "problems": problems}
    size = image_size(data, ext)
    if not size or not all(size):
        raise MediaError("bad-media", f"{src} is not a valid {ext[1:]} image (the file header does not match its extension).")
    return {"kind": "raster", "mime": MEDIA_EXT[ext], "width": size[0], "height": size[1], "data": data, "problems": []}


def scope_svg(clean, prefix, caption):
    """The sanitized SVG ready to inline: ids prefixed (many SVGs share one page), a <title> and role=img, no fixed width/height."""
    root_el = ET.fromstring(clean)
    if not _viewbox_size(root_el):  # load_media already checked that a valid viewBox, or width and height, exists
        root_el.set("viewBox", f"0 0 {_number(root_el.get('width')):g} {_number(root_el.get('height')):g}")
    for attr in ("width", "height"):
        root_el.attrib.pop(attr, None)
    root_el.set("role", "img")
    title_tag = f"{{{core.SVG_NS}}}title"
    if not any(child.tag == title_tag for child in root_el):
        title = ET.Element(title_tag)
        title.text = caption
        root_el.insert(0, title)
    for element in root_el.iter():
        for attr, value in list(element.attrib.items()):
            if attr == "id":
                element.set(attr, prefix + value)
            elif re.search(r"url\(\s*['\"]?#", value, re.I):
                element.set(attr, re.sub(r"url\(\s*(['\"]?)#", lambda m: f"url({m.group(1)}#{prefix}", value, flags=re.I))
            elif attr.split("}")[-1] == "href" and value.startswith("#"):  # not fill="#FAF9F5": only references
                element.set(attr, "#" + prefix + value[1:])
    return ET.tostring(root_el, encoding="unicode")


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
        label = {str: "a string", dict: "an object", list: "a list", bool: "true or false"}[kind]
        value = parent.get(key)
        if value is None:
            if required:
                self.error("missing-field", f"{where}.{key}", f"required field is missing. Add {label}.")
            elif key in parent:
                self.error("bad-shape", f"{where}.{key}", f"must be {label} or left out, not null.")
            return None
        if not isinstance(value, kind) or (kind is str and not value.strip()):
            self.error("bad-shape", f"{where}.{key}", f"must be {label}{' and not blank' if kind is str else ''}, found {value!r:.60}.")
            return None
        return value

    def enum(self, parent, key, allowed, where, required=True):
        value = self.get(parent, key, str, where, required)
        if value == "inconclusive":
            self.error("inconclusive-not-allowed", f"{where}.{key}", "a sign-off page is for finished work. An inconclusive check blocks sign-off: "
                       "run it, or defer it under 'deferred' with a reason, before generating this page.")
            return None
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

    def removed(self, parent, group, where):
        for (owner, field), why in REMOVED_FIELDS.items():
            if owner == group and field in parent:
                self.error("removed-field", f"{where}.{field}", f"'{field}' is not part of the sign-off page: {why}.")

    def media(self, item, where, viewport):
        """Check one {src, caption[, viewport]} item and that its file can be embedded."""
        self.get(item, "caption", str, where)
        if viewport:
            self.get(item, "viewport", str, where)
        src = self.get(item, "src", str, where)
        if src is None:
            return
        try:
            loaded = load_media(self.root, src)
        except MediaError as exc:
            self.error(exc.code, f"{where}.src", str(exc))
            return
        if loaded["problems"]:
            self.warn("svg-sanitized", f"{where}.src", f"{src}: {'; '.join(loaded['problems'][:3])}. These parts are stripped when the page is built.")


def check_work(c, data):
    work = c.get(data, "work", dict, "$")
    if work is None:
        return {}
    for key in ("slug", "title", "branch"):
        c.get(work, key, str, "work")
    c.enum(work, "verdict", VERDICTS, "work")
    repos, names = c.objects(work, "repos", "work"), set()
    if not repos:
        c.error("missing-field", "work.repos", "at least one repository is required.")
    for i, repo in repos:
        where = f"work.repos[{i}]"
        name = c.get(repo, "name", str, where)
        if name in names:
            c.error("duplicate-id", f"{where}.name", f"repository '{name}' appears more than once.")
        names.add(name)
        c.removed(repo, "repos", where)
        c.get(repo, "branch", str, where, required=False)
        c.get(repo, "summary", str, where)
        highlights = c.get(repo, "highlights", list, where, required=False)
        for j, text in enumerate(highlights or []):
            if not isinstance(text, str) or not text.strip():
                c.error("bad-shape", f"{where}.highlights[{j}]", f"must be a non-blank string, found {text!r:.60}.")
        tests = c.get(repo, "unit_tests", dict, where, required=False)
        if tests is not None:
            passed, total = tests.get("passed"), tests.get("total")
            ints = all(isinstance(n, int) and not isinstance(n, bool) for n in (passed, total))
            if not ints or passed < 0 or total < 1 or passed > total:
                c.error("bad-shape", f"{where}.unit_tests", f"needs integers 0 <= passed <= total and total >= 1, found {tests!r:.60}.")
            elif passed < total and work.get("verdict") == "ready":
                c.warn("ready-with-failing-tests", f"{where}.unit_tests", f"verdict is 'ready' but only {passed} of {total} unit tests pass.")
    c.removed(work, "work", "work")
    return work


def check_trace(c, trace, where):
    c.get(trace, "title", str, where, required=False)
    steps = c.objects(trace, "steps", where)
    if not steps:
        c.error("missing-field", f"{where}.steps", "a trace needs at least one step.")
    for j, step in steps:
        swhere = f"{where}.steps[{j}]"
        c.enum(step, "kind", STEP_KINDS, swhere)
        c.get(step, "label", str, swhere)
        c.get(step, "detail", str, swhere, required=False)
        for key in ("from", "to", "result"):
            c.get(step, key, str, swhere, required=False)
        c.get(step, "passed", bool, swhere, required=False)
        shot = c.get(step, "screenshot", dict, swhere, required=False)
        if shot is not None:
            c.media(shot, f"{swhere}.screenshot", viewport=True)
        if c.get(step, "pair", bool, swhere, required=False):
            before = dict(steps).get(j - 1, {}).get("kind")
            if step.get("kind") not in PAIRABLE or before not in OUTBOUND:
                c.error("bad-pair", f"{swhere}.pair", f"only a response or output step right after a request, call or command can pair with it, found '{step.get('kind')}' after '{before}'.")
    return len(steps)


def check_scenario(c, scenario, where):
    c.enum(scenario, "kind", SCENARIO_KINDS, where)
    c.get(scenario, "title", str, where)
    c.get(scenario, "narrative", str, where)
    evidence = 0
    for k, shot in c.objects(scenario, "screenshots", where, required=False):
        c.media(shot, f"{where}.screenshots[{k}]", viewport=True)
        evidence += 1
    diagram = c.get(scenario, "diagram", dict, where, required=False)
    if diagram is not None:
        c.media(diagram, f"{where}.diagram", viewport=False)
        evidence += 1
    trace = c.get(scenario, "trace", dict, where, required=False)
    if trace is not None:
        evidence += check_trace(c, trace, f"{where}.trace")
    if not evidence:
        c.error("no-evidence", where, "a scenario needs observable evidence: at least one screenshot, a flow diagram, or E2E trace steps.")


def check_use_cases(c, data):
    seen = set()
    for i, uc in c.objects(data, "use_cases", "$"):
        where = f"use_cases[{i}]"
        uc_id = c.get(uc, "id", str, where)
        if uc_id in seen:
            c.error("duplicate-id", where, f"use case id '{uc_id}' appears more than once. Ids must be unique.")
        seen.add(uc_id)
        c.removed(uc, "use_cases", where)
        for key in ("title", "summary"):
            c.get(uc, key, str, where)
        scenarios = c.objects(uc, "scenarios", where)
        if not scenarios:
            c.error("missing-field", f"{where}.scenarios", "every use case needs at least one scenario (good, bad or edge).")
        sids = set()
        for j, scenario in scenarios:
            swhere = f"{where}.scenarios[{j}]"
            sid = c.get(scenario, "id", str, swhere)
            if sid in sids:
                c.error("duplicate-id", f"{swhere}.id", f"scenario id '{sid}' appears more than once in {uc_id}.")
            sids.add(sid)
            check_scenario(c, scenario, swhere)


def check_deferred(c, data):
    for i, item in c.objects(data, "deferred", "$"):
        for key in ("item", "reason"):
            c.get(item, key, str, f"deferred[{i}]")
        c.get(item, "revisit", str, f"deferred[{i}]", required=False)


def check_skill_eval(c, data):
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


def read_signoff(path):
    """(data, raw_text) for signoff.json. A missing file, bad JSON or a non-object raise DataError (exit 2)."""
    path = Path(path)
    if not path.is_file():
        raise DataError(f"{path} does not exist. Pass the path to signoff.json.")
    return core.read_json(path), path.read_text(encoding="utf-8")


def validate_data(data, root, raw_text=""):
    """All findings for a parsed signoff.json. `root` is the workspace folder that relative links and media must stay inside."""
    c = Checker(root)
    if data.get("schema") != SCHEMA:
        c.error("bad-schema", "schema", f"must be '{SCHEMA}', found {data.get('schema')!r:.40}.")
    for section, why in REMOVED_SECTIONS.items():
        if section in data:
            c.error("removed-section", section, f"'{section}' is not part of the sign-off page: {why}.")
    c.get(data, "generated_at", str, "$")
    check_work(c, data)
    summary = c.get(data, "summary", dict, "$")
    if summary is not None:
        for key in ("goal", "outcome"):
            c.get(summary, key, str, "summary")
        c.removed(summary, "summary", "summary")
    check_use_cases(c, data)
    check_deferred(c, data)
    check_skill_eval(c, data)
    return c.findings


# --------------------------------------------------------------------------- translation (sibling <stem>.th.json)

def th_path(path):
    return Path(path).parent / f"{Path(path).stem}.th.json"


def build_entries(data):
    """{key: {dotted.path: english}}: the translatable prose, grouped so one edit makes one entry stale.
    Ids, names, statuses, verdicts, viewports, paths and trace payloads (`detail`) are never translated."""
    def collect(**fields):
        return {k: v for k, v in fields.items() if isinstance(v, str) and v.strip()}

    def objects(items):
        return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []

    def media_captions(items, prefix):
        return {f"{prefix}.{k}.caption": m.get("caption") for k, m in enumerate(objects(items))}

    entries = {}
    work = data.get("work") if isinstance(data.get("work"), dict) else {}
    entries["work"] = collect(title=work.get("title"))
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    entries["summary"] = collect(goal=summary.get("goal"), outcome=summary.get("outcome"))
    for repo in objects(work.get("repos")):
        fields = {"summary": repo.get("summary")}
        highlights = repo.get("highlights") if isinstance(repo.get("highlights"), list) else []
        fields.update({f"highlights.{j}": text for j, text in enumerate(highlights)})
        entries[f"repo.{repo.get('name')}"] = collect(**fields)
    for uc in objects(data.get("use_cases")):
        fields = {"title": uc.get("title"), "summary": uc.get("summary")}
        for j, sc in enumerate(objects(uc.get("scenarios"))):
            base = f"scenarios.{j}"
            fields.update({f"{base}.title": sc.get("title"), f"{base}.narrative": sc.get("narrative")})
            fields.update(media_captions(sc.get("screenshots"), f"{base}.screenshots"))
            if isinstance(sc.get("diagram"), dict):
                fields[f"{base}.diagram.caption"] = sc["diagram"].get("caption")
            trace = sc.get("trace") if isinstance(sc.get("trace"), dict) else {}
            fields[f"{base}.trace.title"] = trace.get("title")
            for m, s in enumerate(objects(trace.get("steps"))):
                fields[f"{base}.trace.steps.{m}.label"] = s.get("label")
                if isinstance(s.get("screenshot"), dict):
                    fields[f"{base}.trace.steps.{m}.screenshot.caption"] = s["screenshot"].get("caption")
        entries[f"uc.{uc.get('id')}"] = collect(**fields)
    entries["deferred"] = collect(**{f"{i}.{k}": item.get(k) for i, item in enumerate(objects(data.get("deferred"))) for k in ("item", "reason", "revisit")})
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

PILL_CLASS = {"pass": "pass", "ready": "pass", "changes-needed": "concern", "block": "block", "blocked": "block"}
PILL_LABEL = {"pass": "so_st_pass", "block": "so_st_block",
              "ready": "so_v_ready", "changes-needed": "so_v_changes_needed", "blocked": "so_v_blocked"}


class Signoff(_Renderer):
    def __init__(self, data, root, out_dir, th=None, totals=None, **kwargs):
        super().__init__(template_dirs=(TEMPLATES,), **kwargs)
        self.data, self.root, self.out_dir = data, Path(root), Path(out_dir)
        self.entries, self.th_text = build_entries(data), th or {}
        self.media_count, self.totals = 0, {} if totals is None else totals

    # --- small pieces
    def plain(self, value):
        return core.esc(str(value))

    def pill(self, status, big=False):
        return self.part("pill", cls=PILL_CLASS[status], size=" big" if big else "", label=self.ui(PILL_LABEL[status]))

    def ref(self, value, label=None, label_html=None):
        """A link only when it passes the same check as validation; otherwise plain escaped text.
        label_html is trusted markup (a translated label); label is plain text."""
        text = label_html or core.esc(label or value)
        link = classify_link(self.root, value)
        href = href_for(link, self.out_dir) if link else None
        return f'<a class="ref" href="{core.esc(href, quote=True)}">{text}</a>' if href else text

    def paragraphs(self, key, path):
        return f"<p>{self.tx(key, path)}</p>" if self.entries.get(key, {}).get(path) else ""

    def expand(self):
        return self.part("expand_button", label=core.esc(self.ui_plain("diagram.expand"), quote=True))

    def figure(self, item, key, path, viewport=False):
        """A screenshot or diagram: inline SVG (a raster is wrapped in one) so the shared viewer can zoom it; caption underneath."""
        loaded = load_media(self.root, item["src"])
        self.media_count += 1
        caption = item["caption"]
        if loaded["kind"] == "svg":
            svg = scope_svg(loaded["svg"], f"m{self.media_count}-", caption)
        else:
            uri = f"data:{loaded['mime']};base64,{base64.b64encode(loaded['data']).decode('ascii')}"
            w, h = loaded["width"], loaded["height"]
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img"><title>{core.esc(caption)}</title>'
                   f'<image href="{uri}" width="{w}" height="{h}"/></svg>')
        frame = self.part("diagram", maxw=int(min(loaded["width"], 1200)), svg=svg, expand=self.expand())
        badge = f'<span class="so-vp">{self.plain(item["viewport"])}</span>' if viewport and item.get("viewport") else ""
        return self.part("figure", figure=frame, badge=badge, caption=self.tx(key, path))

    def shots(self, items, key, prefix):
        figures = "".join(self.figure(shot, key, f"{prefix}.{k}.caption", viewport=True) for k, shot in enumerate(items))
        return f'<div class="so-shots">{figures}</div>' if figures else ""

    # --- overview
    def repo_cards(self):
        out = []
        for repo in self.data["work"]["repos"]:
            key = f"repo.{repo['name']}"
            highlights = repo.get("highlights") or []
            areas = (f'<div class="so-lbl">{self.ui("so_key_areas")}</div><ul class="so-areas">'
                     + "".join(f"<li>{self.tx(key, f'highlights.{j}')}</li>" for j in range(len(highlights))) + "</ul>") if highlights else ""
            tests = repo.get("unit_tests")
            if tests:
                ok = tests["passed"] == tests["total"]
                line = self.ui_fmt("so_unit_all" if ok else "so_unit_some", passed=tests["passed"], total=tests["total"])
                unit = f'<p class="so-unit{"" if ok else " warn"}">{line}</p>'
            else:
                unit = ""
            branch = f'<code class="so-branch">{self.plain(repo["branch"])}</code>' if repo.get("branch") else ""
            out.append(self.part("repo", name=self.plain(repo["name"]), branch=branch, summary=self.tx(key, "summary"), areas=areas, unit=unit))
        return "".join(out)

    def deferred(self):
        items = self.data["deferred"]
        if not items:
            return f'<p class="so-empty">{self.ui("so_none_deferred")}</p>'
        out = []
        for i, item in enumerate(items):
            revisit = f'<p class="so-sub"><strong>{self.ui("so_revisit")}:</strong> {self.tx("deferred", f"{i}.revisit")}</p>' if item.get("revisit") else ""
            out.append(self.part("deferred_item", item=self.tx("deferred", f"{i}.item"), reason=self.tx("deferred", f"{i}.reason"), revisit=revisit))
        return '<ul class="so-deferred">' + "".join(out) + "</ul>"

    def skill_eval(self):
        skill = self.data.get("skill_eval")
        if not skill:
            return ""
        arms = ", ".join(self.plain(a) if isinstance(a, str) else self.plain("; ".join(f"{k}: {v}" for k, v in a.items())) for a in skill["arms"]) or self.ui("so_none")
        note = f'<p><strong>{self.ui("so_fallback")}:</strong> {self.tx("skill_eval", "fallback_note")}</p>' if skill.get("fallback_note") else ""
        return self.part("skill_eval", gate=self.pill(skill["gate_verdict"]), skill_name=self.plain(skill["skill_name"]), mode=self.plain(skill["mode"]),
                         reference=self.plain(skill["reference"]), results=self.ref(skill["results_link"]), arms=arms, fallback=note)

    # --- use cases
    def trace(self, trace, key, base):
        """Split a trace into (steps_html, checks_html, raw_html):
        numbered walkthrough steps (each with its own optional screenshot and collapsed raw payload),
        verified checks below, and any assertion-level raw payloads."""
        rows, checks = [], []
        for m, step in enumerate(trace["steps"]):
            if step["kind"] == "assertion":
                checks.append((m, step))
            elif step.get("pair") and rows:
                rows[-1].append((m, step))
            else:
                rows.append([(m, step)])
        body = []
        for n, group in enumerate(rows, 1):
            result_val = next((s["result"] for _, s in reversed(group) if s.get("result")), "")
            result_html = f'<span class="so-result">{self.plain(result_val)}</span>' if result_val else ""
            step_shots = "".join(
                self.figure(s["screenshot"], key, f"{base}.steps.{m}.screenshot.caption", viewport=True)
                for m, s in group if s.get("screenshot")
            )
            step_raw = "".join(self.trace_raw_item(step, key, f"{base}.steps.{m}.label", n) for m, step in group)
            body.append(self.part(
                "walk_step", n=n, what=self.tx(key, f"{base}.steps.{group[0][0]}.label"),
                route=self.trace_route(group[0][1]), result=result_html,
                shots=f'<div class="so-shots">{step_shots}</div>' if step_shots else "",
                raw=self.part("trace_raw", items=step_raw) if step_raw else "",
            ))
        lines = "".join(self.part("trace_check", state="pass" if s.get("passed", True) else "fail", label=self.tx(key, f"{base}.steps.{m}.label")) for m, s in checks)
        checks_html = self.part("verified", checks=lines) if lines else ""
        check_raw = "".join(self.trace_raw_item(s, key, f"{base}.steps.{m}.label", None) for m, s in checks)
        title = f'<span class="so-walk-title">{self.tx(key, f"{base}.title")}</span>' if trace.get("title") else ""
        steps_html = self.part("walk", title=title, rows="".join(body)) if body else ""
        raw_html = self.part("trace_raw", items=check_raw) if check_raw else ""
        return steps_html, checks_html, raw_html

    def trace_route(self, step):
        if step.get("from") or step.get("to"):
            return f'{self.plain(step.get("from", ""))} &rarr; {self.plain(step.get("to", ""))}'
        direction = "out" if step["kind"] in OUTBOUND else "in" if step["kind"] in INBOUND else "note"
        return f'<span class="so-dir {direction}">{self.ui("so_step_" + step["kind"])}</span>'

    def trace_raw_item(self, step, key, label_path, n):
        if not step.get("detail"):
            return ""
        number = f"#{n} " if n else ""
        return self.part("trace_raw_item", head=f'{number}{self.ui("so_step_" + step["kind"])}: {self.tx(key, label_path)}', code=self.plain(step["detail"]))

    def scenario(self, uc, j, scenario):
        key, base = f"uc.{uc['id']}", f"scenarios.{j}"
        diagram = self.part("diag_disclosure", figure=self.figure(scenario["diagram"], key, f"{base}.diagram.caption")) if scenario.get("diagram") else ""
        steps, checks, raw_html = self.trace(scenario["trace"], key, f"{base}.trace") if scenario.get("trace") else ("", "", "")
        shots = self.part("scn_shots", body=self.shots(scenario["screenshots"], key, f"{base}.screenshots")) if scenario.get("screenshots") else ""
        extras = f'<div class="so-extras">{raw_html}</div>' if raw_html else ""
        return self.part("scenario", anchor=core.esc(f"scn-{uc['id']}-{scenario['id']}", quote=True), kind=scenario["kind"], kind_label=self.ui("so_kind_" + scenario["kind"]),
                         title=self.tx(key, f"{base}.title"), narrative=self.tx(key, f"{base}.narrative"), diagram=diagram, steps=steps, shots=shots, checks=checks, extras=extras)

    def use_cases(self):
        ucs = self.data["use_cases"]
        if not ucs:
            return f'<p class="so-empty">{self.ui("so_none")}</p>'
        side = "".join(self.part("side_link", id=core.esc(f"uc-{uc['id']}", quote=True), uid=self.plain(uc["id"]), title=self.tx(f"uc.{uc['id']}", "title")) for uc in ucs)
        body = []
        for uc in ucs:
            key = f"uc.{uc['id']}"
            kinds = "".join(f'<span class="so-tag {s["kind"]}">{self.ui("so_kind_" + s["kind"])}</span>' for s in uc["scenarios"])
            body.append(self.part("uc", anchor=core.esc(f"uc-{uc['id']}", quote=True), uid=self.plain(uc["id"]), title=self.tx(key, "title"), summary=self.tx(key, "summary"),
                                  kinds=kinds, scenarios="".join(self.scenario(uc, j, s) for j, s in enumerate(uc["scenarios"]))))
        return self.part("uc_layout", side=side, ucs="".join(body))

    # --- page
    def nav(self):
        tabs = [("overview", "1", "so_tab_overview"), ("usecases", "2", "so_tab_usecases")]
        return "".join(self.part("nav_link", tab=tab, num=num, label=self.ui(key)) for tab, num, key in tabs)

    def page(self):
        data, work = self.data, self.data["work"]
        content = self.template("signoff.html")
        sections = {
            "overview": self.fill(
                content.split("<!--tab:usecases-->")[0], title=self.tx("work", "title"), verdict=self.pill(work["verdict"], big=True), branch=self.plain(work["branch"]),
                generated_at=self.plain(data["generated_at"]), goal=self.tx("summary", "goal"), outcome=self.tx("summary", "outcome"),
                repos=self.repo_cards(), deferred=self.deferred(), skill_eval=self.skill_eval()),
            "usecases": self.fill(content.split("<!--tab:usecases-->")[1], use_cases=self.use_cases()),
        }
        tabs = "".join(self.part("tab_section", tab=tab, active=" active" if tab == "overview" else "", content=html + timing.section_line(self, self.totals, tab)) for tab, html in sections.items())
        labels = {f"label_{k}": core.esc(self.ui_plain(f"viewer.{k}"), quote=True) for k in ("zoom_in", "zoom_out", "fit", "close", "sync_zoom", "sync_pan", "layout", "layout_side", "layout_stack")}
        return self.fill(self.template("_page.html"), lang=self.lang, title=core.esc(f'{work["title"]} - sign-off'), project=self.tx("work", "title"), nav=self.nav(),
                         content=tabs, footer=" &middot; ".join(x for x in (self.ui("so_footer"), timing.total_line(self, self.totals, list(sections))) if x), theme_css=self.theme_css, base_css=self.base_css, base_js=self.base_js,
                         page_css=(TEMPLATES / "signoff.css").read_text(encoding="utf-8"), page_js=(TEMPLATES / "signoff.js").read_text(encoding="utf-8"), **labels)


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
            found += th_findings(data, path) + timing.check(path, ["overview", "usecases"], each=False)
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
        site = Signoff(data, path.resolve().parent, target.resolve().parent, th=th, totals=timing.page_totals(path), theme=args.theme, fonts=args.fonts)
        page = site.page()
    except (KeyError, ValueError, TypeError, AttributeError) as exc:  # DataError (a bad theme) propagates to main(): exit 2
        log.error("FAIL   %s: %s", target, exc)
        summary.failed += 1
        summary.report("render")
        return 1
    size = len(page.encode("utf-8"))
    if args.dry_run:
        log.info("would write %s (%d bytes, %d media embedded)", target, size, site.media_count)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
        log.info("wrote  %s (%d bytes, %d media embedded)", target, size, site.media_count)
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
            cmd.add_argument("--fonts", choices=FONT_MODES, default="local", help="local: inline the woff2 fonts into the one HTML file (default); google: load from Google Fonts")
            cmd.add_argument("--dry-run", action="store_true", help="log what would be written; write nothing")
    return parser


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    try:
        core.ensure()  # a missing shared/ is a DataError (exit 2), never a raw ImportError
        core.use_utf8()
        args = build_parser().parse_args(argv)
        return args.handler(args)
    except DataError as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
