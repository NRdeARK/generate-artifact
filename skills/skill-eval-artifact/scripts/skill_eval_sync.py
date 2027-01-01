#!/usr/bin/env python3
"""skill_eval_sync: validate and render a `skill-eval/2` result (written by dev-flow's skill-eval.py) as one standalone HTML page.

Stdlib only. Never touches the network. Contract: dev-flow/docs/skill-eval-contract.md.

    skill_eval_sync.py validate  <skill-eval.json> [--strict]
    skill_eval_sync.py render    <skill-eval.json> [-o OUT.html] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
    skill_eval_sync.py i18n-diff <skill-eval.json>        (compares with the sibling <stem>.th.json)

Exit codes: 0 ok, 1 validation errors (or warnings with --strict), 2 unreadable data or missing shared/.
"""
import argparse
import json
import logging
import re
import sys
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("skill_eval_sync needs Python 3.9 or newer. Run it with a newer interpreter.")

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
    from artifact_core import (DataError, Finding, DEFAULT_THEME, FONT_MODES, esc,  # noqa: F401
                               read_json, resolve_rel_path, source_hash, th_usable)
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

log = logging.getLogger("skill_eval_sync")

SCHEMA = "skill-eval/2"
MODES = ("new", "update")
DEFAULT_REFERENCE = {"new": "none", "update": "old"}
VARIANTS = ("full", "short", "thai_typo")
RUN_NUMBER = {"full": 1, "short": 2, "thai_typo": 3}
CELLS = ("pass", "fail", "error", "missing")
VERDICTS = ("pass", "block", "inconclusive")
BLOCKED_BY = ("variant_failed",)
RUN_STATUSES = ("graded", "error")
CELL_CHIP = {"pass": "st-pass", "fail": "st-block", "error": "st-concern", "missing": "st-inconclusive"}
OLD_CELL_CHIP = {"pass": "se-chip-old se-old-pass", "fail": "se-chip-old se-old-fail",
                 "error": "se-chip-old se-old-error", "missing": "se-chip-old se-old-missing"}
VERDICT_CHIP = {"pass": "st-pass", "block": "st-block", "inconclusive": "st-inconclusive"}
BUILTIN_ARM_TH = {"No skill": "ไม่มีสกิล", "Old version (snapshot)": "เวอร์ชันเก่า (สแนปช็อต)", "New version": "เวอร์ชันใหม่"}
ARM_SHORT_TH = {"old": "เก่า", "none": "ไม่มีสกิล", "new": "ใหม่"}
REF_ARM_TH = {"old": "เวอร์ชันเก่า", "none": "ไม่มีสกิล"}
VARIANT_TH = {"full": "แบบเต็ม", "short": "แบบสั้น", "thai_typo": "ไทยพิมพ์ผิด"}

_EVAL_ITEM_RE = re.compile(r"^eval (\d+) (full|short|thai_typo)$")
_GATE_FAILS_RE = re.compile(r"^new arm fails: (.+)$")
_GATE_NO_GRADED_RE = re.compile(r"^new arm has no graded run for: (.+) \(errored or not run\)$")
_GATE_INCOMPLETE_RE = re.compile(r"^(old|none) arm is incomplete, so new vs \1 cannot be checked$")
_GATE_PASS_RE = re.compile(r"^every new-arm variant passes \((\d+)/(\d+)\); (old|none) passes (\d+)$")
_GATE_FILTERED_RE = re.compile(r"^filtered run \((\d+) of (\d+) case x variant cells\): not a release gate; finish with one full run$")


# --------------------------------------------------------------------------- loading

def load_result(path):
    path = Path(path)
    if not path.is_file():
        raise DataError(f"{path} does not exist. Pass the skill-eval.json that dev-flow's skill-eval.py wrote into the eval workspace.")
    return read_json(path)


def th_path(path):
    path = Path(path)
    return path.with_name(f"{path.stem}.th.json")


def load_th(path):
    """Sibling <stem>.th.json as {key: {source_hash, text}}, or {} when absent."""
    return read_json(th_path(path))


def _s(value):
    return value if isinstance(value, str) else ""


def _list(value):
    return value if isinstance(value, list) else []


def _dict(value):
    return value if isinstance(value, dict) else {}


def builtin_arm_label_th(label):
    """Built-in Thai for the fixed arm labels written by dev-flow's skill-eval.py, or None for a custom label."""
    return BUILTIN_ARM_TH.get(label) if isinstance(label, str) else None


def _translate_eval_listing(listing):
    items = [part.strip() for part in listing.split(",")]
    if not items:
        return None
    out = []
    for item in items:
        m = _EVAL_ITEM_RE.match(item)
        if not m:
            return None
        out.append(f"เคส {m.group(1)} {VARIANT_TH[m.group(2)]}")
    return ", ".join(out)


def builtin_gate_reason_th(reason):
    """Built-in Thai for the standard gate reasons written by dev-flow's skill-eval.py, or None for an unknown reason."""
    if not isinstance(reason, str):
        return None
    m = _GATE_FAILS_RE.match(reason)
    if m:
        th_list = _translate_eval_listing(m.group(1))
        return f"ฝั่งเวอร์ชันใหม่ไม่ผ่าน: {th_list}" if th_list else None
    m = _GATE_NO_GRADED_RE.match(reason)
    if m:
        th_list = _translate_eval_listing(m.group(1))
        return f"ฝั่งเวอร์ชันใหม่ไม่มีผลการตรวจสำหรับ: {th_list} (เกิดข้อผิดพลาดหรือยังไม่ได้รัน)" if th_list else None
    m = _GATE_INCOMPLETE_RE.match(reason)
    if m:
        ref = REF_ARM_TH[m.group(1)]
        return f"ฝั่ง{ref}ไม่ครบ จึงเทียบเวอร์ชันใหม่กับ{ref}ไม่ได้"
    m = _GATE_PASS_RE.match(reason)
    if m:
        passed, total, ref_key, ref_passed = m.groups()
        return f"เวอร์ชันใหม่ผ่านทุกรูปแบบ ({passed}/{total}); {REF_ARM_TH[ref_key]}ผ่าน {ref_passed}"
    m = _GATE_FILTERED_RE.match(reason)
    if m:
        sel, total = m.groups()
        return f"รันแบบกรอง ({sel} จาก {total} เคส x รูปแบบ): ไม่ใช่ประตูตรวจสำหรับปล่อยงาน ต้องปิดท้ายด้วยการรันเต็ม 1 ครั้ง"
    return None


def collect_case_checks(data, root):
    """Unique non-blank assertion texts per case from readable grading files inside `root`, in deterministic order."""
    if root is None:
        return {}
    root = Path(root)
    arm_order = {a.get("arm"): i for i, a in enumerate(_list(data.get("arms"))) if isinstance(a, dict)}
    runs = [r for r in _list(data.get("runs")) if isinstance(r, dict)]
    out = {}
    for case in _list(data.get("evals")):
        if not isinstance(case, dict):
            continue
        cid = case.get("id")
        if not isinstance(cid, int) or isinstance(cid, bool):
            continue
        mine = sorted(
            (r for r in runs if r.get("eval_id") == cid),
            key=lambda r: (arm_order.get(r.get("arm"), 99), r.get("run") if isinstance(r.get("run"), int) else 99),
        )
        seen = {}
        for run in mine:
            items, notice = read_grading(root, run)
            if notice:
                continue
            for text, _passed, _evidence, _turn in items:
                if text.strip() and text not in seen:
                    seen[text] = True
        if seen:
            out[cid] = list(seen.keys())
    return out


def entries_of(data, root=None):
    """Translatable English text as {key: {path: english}}. Built-in arm labels and standard gate reasons are skipped;
    prompts, transcripts, tool calls, run errors and grader evidence stay as written."""
    out = {}
    if _s(data.get("goal")).strip():
        out["goal"] = {"goal": data["goal"]}
    if _s(data.get("reference_reason")).strip():
        out["reference_reason"] = {"text": data["reference_reason"]}
    for arm in _list(data.get("arms")):
        if isinstance(arm, dict) and _s(arm.get("arm")) and _s(arm.get("label")).strip():
            if builtin_arm_label_th(arm["label"]) is None:
                out[f"arm.{arm['arm']}"] = {"label": arm["label"]}
    for case in _list(data.get("evals")):
        if isinstance(case, dict) and _s(case.get("behavior")).strip():
            out[f"eval.{case.get('id')}"] = {"behavior": case["behavior"]}
    for cid, texts in collect_case_checks(data, root).items():
        out[f"eval.{cid}.checks"] = {str(i): t for i, t in enumerate(texts)}
    reasons = {
        str(i): r
        for i, r in enumerate(_list(_dict(data.get("gate")).get("reasons")))
        if isinstance(r, str) and r.strip() and builtin_gate_reason_th(r) is None
    }
    if reasons:
        out["gate"] = reasons
    notes = {str(i): n for i, n in enumerate(_list(data.get("notes"))) if isinstance(n, str) and n.strip()}
    if notes:
        out["notes"] = notes
    return out


def th_status(data, th, root=None):
    return core.i18n_diff(entries_of(data, root), th)


# --------------------------------------------------------------------------- validation

def validate_result(data, root, th=None, th_exists=True):
    """Findings for a skill-eval/2 dict. `root` is the eval workspace (the folder holding skill-eval.json)."""
    out = []

    def err(code, where, msg):
        out.append(Finding("error", code, where, msg))

    def warn(code, where, msg):
        out.append(Finding("warning", code, where, msg))

    if data.get("schema") != SCHEMA:
        err("schema", "schema", f"expected '{SCHEMA}', found {data.get('schema')!r}. Re-run dev-flow's skill-eval.py or fix the id.")
    for key in ("generated_at", "goal"):
        if not _s(data.get(key)).strip():
            err("missing-field", key, f"'{key}' must be a non-empty string.")

    skill = _dict(data.get("skill"))
    mode = skill.get("mode")
    if not _s(skill.get("name")).strip():
        err("missing-field", "skill.name", "'skill.name' must be a non-empty string.")
    if mode not in MODES:
        err("skill-mode", "skill.mode", f"must be one of {', '.join(MODES)}, found {mode!r}.")

    reference = data.get("reference")
    if reference not in ("none", "old"):
        err("reference", "reference", f"must be 'none' or 'old', found {reference!r}.")
    elif mode in MODES and reference != DEFAULT_REFERENCE[mode] and not _s(data.get("reference_reason")).strip():
        err("reference-reason", "reference_reason",
            f"reference '{reference}' differs from the default '{DEFAULT_REFERENCE[mode]}' for mode '{mode}'. Add a one-line reference_reason.")
    reason = data.get("reference_reason")
    if reason is not None and not isinstance(reason, str):
        err("reference-reason", "reference_reason", "must be a string or null.")

    models = _dict(data.get("models"))
    for key in ("runner", "grader"):
        if not _s(models.get(key)).strip():
            err("missing-field", f"models.{key}", f"'models.{key}' must be a non-empty string.")

    for key in ("arms", "evals", "runs"):  # containers must be lists of objects; never silently drop a bad entry
        value = data.get(key)
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            err("shape", key, f"'{key}' must be a list of objects, found {type(value).__name__}"
                + (" with a non-object entry" if isinstance(value, list) else "") + ".")

    # arms: exactly the reference arm, then new
    raw_arms = _list(data.get("arms"))
    arms = [a for a in raw_arms if isinstance(a, dict)]
    arm_names = [a.get("arm") if isinstance(a, dict) else None for a in raw_arms]
    arm_names = [n if isinstance(n, str) else repr(n) for n in arm_names]  # hashable, so they can key dicts safely
    if reference in ("none", "old") and arm_names != [reference, "new"]:
        err("arm-order", "arms", f"arms must be exactly [{reference!r}, 'new'] in that order, found {arm_names!r}.")
    for i, arm in enumerate(arms):
        where = f"arms[{i}]"
        for key in ("graded_runs", "errored_runs", "variants_passed", "variants_total"):
            if not isinstance(arm.get(key), int) or isinstance(arm.get(key), bool) or arm[key] < 0:
                err("arm-field", f"{where}.{key}", f"'{key}' must be a non-negative integer.")
        for key in ("pass_rate", "time_seconds", "tokens"):
            if not isinstance(arm.get(key), dict):
                err("arm-field", f"{where}.{key}", f"'{key}' must be an object with mean, stddev, min, max.")
        if not _s(arm.get("label")).strip():
            err("arm-field", f"{where}.label", "'label' must be a non-empty string.")

    # cases
    cases = [c for c in _list(data.get("evals")) if isinstance(c, dict)]
    if not cases:
        err("evals", "evals", "needs at least one case.")
    ids = [c.get("id") for c in cases]
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        err("evals", "evals", f"case ids must be integers, found {ids!r}.")
        ids = [i if isinstance(i, int) and not isinstance(i, bool) else repr(i) for i in ids]
    if len(set(ids)) != len(ids):
        err("evals", "evals", f"case ids must be unique, found {ids!r}.")
    for case in cases:
        where = f"evals[{case.get('id')}]"
        if not _s(case.get("behavior")).strip():
            err("missing-field", f"{where}.behavior", "'behavior' must be a non-empty string.")
        cell_map = _dict(case.get("variants"))
        for variant in VARIANTS:
            row = _dict(cell_map.get(variant))
            for arm_name in arm_names:
                if row.get(arm_name) not in CELLS:
                    err("variant-cell", f"{where}.variants.{variant}.{arm_name}",
                        f"must be one of {', '.join(CELLS)}, found {row.get(arm_name)!r}.")
    if mode == "update" and cases and not any(c.get("regression") is True for c in cases):
        warn("regression-case", "evals", "mode 'update' needs at least one regression case.")

    # gate: shown as supplied, never recomputed
    gate = _dict(data.get("gate"))
    verdict = gate.get("verdict")
    if verdict not in VERDICTS:
        err("gate-verdict", "gate.verdict", f"must be one of {', '.join(VERDICTS)}, found {verdict!r}.")
    blocked_by = gate.get("blocked_by")
    if not isinstance(blocked_by, list) or not all(isinstance(b, str) for b in blocked_by):
        err("gate-field", "gate.blocked_by", "must be a list of strings.")
    else:
        for item in blocked_by:
            if item not in BLOCKED_BY:
                warn("gate-blocked-by", "gate.blocked_by", f"unknown value {item!r}; the contract allows {', '.join(BLOCKED_BY)}.")
    if not isinstance(gate.get("reasons"), list) or not all(isinstance(r, str) for r in gate.get("reasons", [])):
        err("gate-field", "gate.reasons", "must be a list of strings.")
    if verdict == "pass":
        bad = [f"eval {c.get('id')} {v}" for c in cases for v in VARIANTS if _dict(_dict(c.get("variants")).get(v)).get("new") != "pass"]
        if bad:
            warn("gate-inconsistent", "gate.verdict", f"verdict is 'pass' but the new arm does not pass: {', '.join(bad)}.")

    # runs
    runs = [r for r in _list(data.get("runs")) if isinstance(r, dict)]
    errored = {}
    for i, run in enumerate(runs):
        where = f"runs[{i}]"
        if run.get("eval_id") not in ids:
            err("run-ref", f"{where}.eval_id", f"unknown case id {run.get('eval_id')!r}.")
        if run.get("arm") not in arm_names:
            err("run-ref", f"{where}.arm", f"arm {run.get('arm')!r} is not in arms[].")
        if run.get("variant") not in VARIANTS:
            err("run-ref", f"{where}.variant", f"must be one of {', '.join(VARIANTS)}, found {run.get('variant')!r}.")
        elif run.get("run") != RUN_NUMBER[run["variant"]]:
            err("run-ref", f"{where}.run", f"variant '{run['variant']}' is run {RUN_NUMBER[run['variant']]}, found {run.get('run')!r}.")
        if run.get("status") not in RUN_STATUSES:
            err("run-status", f"{where}.status", f"must be one of {', '.join(RUN_STATUSES)}, found {run.get('status')!r}.")
        is_error = run.get("status") == "error" or run.get("error") is not None
        if is_error:
            errored[str(run.get("arm"))] = errored.get(str(run.get("arm")), 0) + 1
            if not _s(run.get("error")).strip():
                warn("run-error", f"{where}.error", "an errored run should say why in 'error'.")
        for key in ("transcript", "grading"):
            value = run.get(key)
            if value is not None and resolve_rel_path(root, value) is None:
                err("path-unsafe", f"{where}.{key}", f"{value!r} is not a safe path inside the workspace "
                    "(no '..', absolute paths, backslashes, URL schemes or symlinks that leave it). It is never linked or read.")
    for arm in arms:
        if isinstance(arm.get("errored_runs"), int) and arm["errored_runs"] != errored.get(str(arm.get("arm")), 0):
            warn("errored-count", f"arms[{arm.get('arm')}].errored_runs",
                 f"arm says {arm['errored_runs']} errored run(s) but runs[] has {errored.get(str(arm.get('arm')), 0)}.")

    # Thai
    if not th_exists:
        warn("th-missing-file", "i18n", f"no {th_path(root / 'skill-eval.json').name}: the Thai view falls back to English.")
    elif th is not None:
        for key, status, _text in th_status(data, th, root=root):
            warn(f"th-{status}", f"i18n.{key}", f"Thai is {status}. Run i18n-diff and update the .th.json.")
    return out


class Summary:
    def __init__(self):
        self.errors = self.warnings = 0

    def add(self, findings):
        for f in findings:
            log.log(logging.ERROR if f.severity == "error" else logging.WARNING, "%s", f)
            self.errors += f.severity == "error"
            self.warnings += f.severity == "warning"


def check(path, strict):
    """(data, findings, exit_code)"""
    data = load_result(path)
    root = Path(path).resolve().parent
    exists = th_path(path).is_file()
    findings = validate_result(data, root, load_th(path) if exists else None, th_exists=exists)
    if not any(f.severity == "error" for f in findings):
        findings += timing.check(path, ["page"], each=False)
    summary = Summary()
    summary.add(findings)
    failed = summary.errors or (strict and summary.warnings)
    log.info("validate: %d error(s), %d warning(s)%s", summary.errors, summary.warnings, " (strict)" if strict else "")
    return data, findings, (1 if failed else 0)


# --------------------------------------------------------------------------- run files: transcript.md and grading.json

LONG_CHARS, LONG_LINES, SNIPPET = 400, 8, 100  # longer chat text is collapsed behind its first line
SECTION = re.compile(r"^## (Prompt|Assistant|Final result|Tool call: .+|Tool result)[ \t]*$")
FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def read_workspace_file(root, rel):
    """(text, notice) for a file named by a run. notice is None, 'absent', 'unsafe' or 'unreadable:<reason>'.
    Never raises, and never reads outside the workspace: a bad file cannot stop the page."""
    if rel is None:
        return None, "absent"
    path = resolve_rel_path(root, rel)
    if path is None:
        return None, "unsafe"
    if not path.is_file():
        return None, "absent"
    try:
        return path.read_text(encoding="utf-8"), None
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        return None, f"unreadable:{type(exc).__name__}: {exc}"[:200]


def read_grading(root, run):
    """([(text, passed, evidence, turn)], notice). turn is the optional 1-based chat turn an assertion belongs to, else None."""
    text, notice = read_workspace_file(root, run.get("grading"))
    if notice:
        return [], notice
    try:
        expectations = json.loads(text)["expectations"]
        if not isinstance(expectations, list):
            raise ValueError("'expectations' is not a list")
    except (ValueError, KeyError, TypeError) as exc:
        return [], f"unreadable:{type(exc).__name__}: {exc}"[:200]
    items = []
    for e in expectations:
        if isinstance(e, dict):
            turn = e.get("turn") if isinstance(e.get("turn"), int) and not isinstance(e.get("turn"), bool) else None
            items.append((str(e.get("text", "")), e.get("passed") is True, str(e.get("evidence", "")), turn))
    return items, None


def _unfence(body):
    lines = body.split("\n")
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
    return "\n".join(lines)


def parse_transcript(text):
    """Chat turns from a dev-flow transcript.md: [{'role': 'user'|'assistant', 'text'} | {'role': 'tool', 'name', 'args', 'result'}].
    A tool call takes the Tool result that follows it; a Final result that repeats the last assistant turn is dropped.
    Section headings inside fenced code blocks are ignored so read files cannot forge turns.
    Raises ValueError when the file has no recognisable section."""
    sections, fence = [], None
    for line in text.replace("\r\n", "\n").split("\n"):
        if fence is not None:
            ch, width = fence
            if re.match(rf"^ {{0,3}}{re.escape(ch)}{{{width},}}[ \t]*$", line):
                fence = None
            if sections:
                sections[-1][1].append(line)
            continue
        m_sec = SECTION.match(line)
        if m_sec:
            sections.append((m_sec.group(1), []))
            continue
        m_fence = FENCE_OPEN.match(line)
        if m_fence and not (m_fence.group(1)[0] == "`" and "`" in m_fence.group(2)):
            fence = (m_fence.group(1)[0], len(m_fence.group(1)))
        if sections:
            sections[-1][1].append(line)
    if not sections:
        raise ValueError("no '## Prompt', '## Assistant' or '## Tool call' section found")
    turns, final = [], None
    for head, lines in sections:
        body = "\n".join(lines).strip()
        if head == "Prompt":
            turns.append({"role": "user", "text": body})
        elif head == "Assistant":
            turns.append({"role": "assistant", "text": body})
        elif head == "Final result":
            final = body
        elif head.startswith("Tool call: "):
            turns.append({"role": "tool", "name": head[len("Tool call: "):].strip(), "args": _unfence(body), "result": None})
        elif turns and turns[-1]["role"] == "tool" and turns[-1]["result"] is None:
            turns[-1]["result"] = _unfence(body)
        else:
            turns.append({"role": "tool", "name": "", "args": "", "result": _unfence(body)})
    last = next((t for t in reversed(turns) if t["role"] == "assistant"), None)
    if final and not (last and last["text"] == final):
        turns.append({"role": "assistant", "text": final})
    return turns


def short_args(args):
    """One line for a tool call: `key=value, ...` for a JSON object, else the text itself, cut at 100 characters."""
    try:
        data = json.loads(args)
    except ValueError:
        data = None
    if isinstance(data, dict):
        args = ", ".join(f"{k}={v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in data.items())
    args = " ".join(args.split())
    return args if len(args) <= SNIPPET else args[:SNIPPET - 3] + "..."


_PROMPT_PREFIX_LINES = {
    "Before starting, read skill/SKILL.md and follow it for this task.",
}
_PROMPT_SUFFIX_LINES = {
    "Input files are in the folder inputs/.",
    "Save every output file to the folder outputs/.",
    "When finished, reply with a short summary of what you produced.",
}


def split_eval_prompt(text):
    """Separate the real task text from the fixed boilerplate lines skill-eval.py wraps around it."""
    lines = text.strip().split("\n")
    lead, trail = [], []
    while lines and lines[0].strip() in _PROMPT_PREFIX_LINES:
        lead.append(lines.pop(0).strip())
    while lines and lines[-1].strip() in _PROMPT_SUFFIX_LINES:
        trail.insert(0, lines.pop().strip())
    middle = "\n".join(lines).strip()
    if middle.startswith("Task: ") and (lead or trail):
        return middle[len("Task: "):].strip(), lead + trail
    return text.strip(), []


_MCP_RE = re.compile(r"^mcp(?:__|[:/])([^_:/]+?)(?:__|[:/])(.+)$")


def _basename(path):
    """File name only, without any folder path (handles both / and \\)."""
    if not isinstance(path, str) or not path.strip():
        return ""
    parts = [p for p in re.split(r"[\\/]+", path.strip()) if p]
    return parts[-1] if parts else ""


def _parse_tool_args(args):
    try:
        data = json.loads(args)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _extract_arg(args, data, *keys):
    """Get a string field from parsed JSON `data`, falling back to raw `args` text when JSON is truncated."""
    for k in keys:
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return v
    if isinstance(args, str) and args:
        for k in keys:
            m = re.search(rf'"{re.escape(k)}"\s*:\s*"((?:\\.|[^"\\])*)"', args)
            if m:
                raw_val = m.group(1)
                try:
                    val = json.loads(f'"{raw_val}"')
                except ValueError:
                    val = raw_val
                if isinstance(val, str) and val.strip():
                    return val
    return ""


_WIN_ABS_PATH_RE = re.compile(r"""[A-Za-z]:[\\/][^\s"'`]+""")
_POSIX_ABS_PATH_RE = re.compile(r"""(?<![\w:.-])/(?:[^\s"'`/]+/)+[^\s"'`/]+""")
_DRIVE_RE = re.compile(r"^[A-Za-z]:$")


def _clean_glob_pattern(pat):
    """Strip folder prefixes from a glob/path pattern, keeping only the filename or final parent/wildcard."""
    parts = [p for p in re.split(r"[\\/]+", str(pat).strip()) if p and not _DRIVE_RE.match(p)]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    last, prev = parts[-1], parts[-2]
    if any(ch in last for ch in "*?[") or prev == "**":
        return f"{prev}/{last}"
    return last


def _strip_embedded_paths(text):
    """Replace any embedded absolute Windows or POSIX paths in a summary line with their filename/pattern."""
    text = _WIN_ABS_PATH_RE.sub(lambda m: _clean_glob_pattern(m.group(0)), str(text))
    return _POSIX_ABS_PATH_RE.sub(lambda m: _clean_glob_pattern(m.group(0)), text)


def tool_category(name):
    """(key, en_label, th_label) for grouping consecutive tool calls."""
    raw = (name or "").strip()
    low = raw.lower()
    if low == "read":
        return "read", "read", "อ่านไฟล์"
    if low == "write":
        return "write", "write", "เขียนไฟล์"
    if low in ("edit", "multiedit", "notebookedit"):
        return "edit", "edit", "แก้ไฟล์"
    if low in ("glob", "grep"):
        return "search", "search", "ค้นหา"
    if low == "bash":
        return "cmd", "command", "รันคำสั่ง"
    if low in ("websearch", "webfetch"):
        return "web", "web", "ค้นเว็บ"
    if _MCP_RE.match(raw):
        return "mcp", "MCP", "MCP"
    return f"other:{low or 'tool'}", raw or "tool", raw or "เครื่องมือ"


def _clip(text, limit=60):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def tool_plain_label(name, args):
    """(en_label, th_label) in plain words: description if present, else MCP server+tool, else verb + file name."""
    raw = (name or "").strip()
    data = _parse_tool_args(args)
    desc = _extract_arg(args, data, "description")
    if desc:
        short = _clip(_strip_embedded_paths(desc.strip()), 100)
        return short, short
    m = _MCP_RE.match(raw)
    if m:
        label = f"MCP {m.group(1)}: {m.group(2)}"
        return label, label
    low = raw.lower()
    if low == "read":
        fname = _basename(_extract_arg(args, data, "file_path", "path"))
        return (f"Read {fname}", f"อ่านไฟล์ {fname}") if fname else ("Read file", "อ่านไฟล์")
    if low == "write":
        fname = _basename(_extract_arg(args, data, "file_path", "path"))
        return (f"Write {fname}", f"เขียนไฟล์ {fname}") if fname else ("Write file", "เขียนไฟล์")
    if low in ("edit", "multiedit", "notebookedit"):
        fname = _basename(_extract_arg(args, data, "file_path", "path"))
        return (f"Edit {fname}", f"แก้ไฟล์ {fname}") if fname else ("Edit file", "แก้ไฟล์")
    if low == "glob":
        pat = _extract_arg(args, data, "pattern")
        if pat:
            short = _clip(_clean_glob_pattern(pat), 50)
            return f"Find files ({short})", f"ค้นหาไฟล์ ({short})"
        return "Find files", "ค้นหาไฟล์"
    if low == "grep":
        pat = _extract_arg(args, data, "pattern")
        if pat:
            short = _clip(_strip_embedded_paths(pat.strip()), 50)
            return f'Search "{short}"', f'ค้นหา "{short}"'
        return "Search text", "ค้นหาข้อความ"
    if low == "bash":
        cmd = _extract_arg(args, data, "command")
        if cmd:
            short = _clip(_strip_embedded_paths(cmd.strip()), 60)
            return f"Run: {short}", f"รันคำสั่ง: {short}"
        return "Run command", "รันคำสั่ง"
    if low in ("websearch", "webfetch"):
        q = _extract_arg(args, data, "query", "url")
        if q:
            short = _clip(_strip_embedded_paths(q.strip()), 60)
            return f"Web: {short}", f"ค้นเว็บ: {short}"
        return "Web lookup", "ค้นเว็บ"
    if raw:
        return raw, raw
    return None, None


def tool_group_summary(turns):
    """(en_summary, th_summary) for a contiguous run of tool calls."""
    counts, labels = {}, {}
    for t in turns:
        key, en_l, th_l = tool_category(t.get("name"))
        counts[key] = counts.get(key, 0) + 1
        labels[key] = (en_l, th_l)
    total = len(turns)
    en_head = f"Used {total} tool" if total == 1 else f"Used {total} tools"
    th_head = f"ใช้เครื่องมือ {total} ครั้ง"
    en_parts = [f"{labels[k][0]} {c}" for k, c in counts.items()]
    th_parts = [f"{labels[k][1]} {c}" for k, c in counts.items()]
    return " · ".join([en_head] + en_parts), " · ".join([th_head] + th_parts)


# --------------------------------------------------------------------------- rendering

def fmt_pct(stat):
    mean = _dict(stat).get("mean")
    sd = _dict(stat).get("stddev")
    if not isinstance(mean, (int, float)):
        return "–"
    return f"{mean * 100:.0f}%" + (f" (±{sd * 100:.0f})" if isinstance(sd, (int, float)) else "")


def fmt_num(stat, unit="", digits=1):
    mean = _dict(stat).get("mean")
    if not isinstance(mean, (int, float)):
        return "–"
    return f"{mean:,.{digits}f}{unit}"


class SkillEvalSite(_Renderer):
    def __init__(self, data, th, root, theme=DEFAULT_THEME, fonts="local", totals=None):
        super().__init__(template_dirs=(TEMPLATES,), theme=theme, fonts=fonts)
        self.data, self.root, self.totals = data, Path(root), {} if totals is None else totals
        self.entries, self.th_text = entries_of(data, self.root), th
        self.check_index = {
            (cid, text): str(i)
            for cid, texts in collect_case_checks(data, self.root).items()
            for i, text in enumerate(texts)
        }
        self.arms = [a for a in _list(data.get("arms")) if isinstance(a, dict)]
        self.cases = [c for c in _list(data.get("evals")) if isinstance(c, dict)]
        self.runs = [r for r in _list(data.get("runs")) if isinstance(r, dict)]

    # --- small pieces
    def chip(self, css, label_key, extra=""):
        return f'<span class="badge {css}{extra}">{self.ui(label_key)}</span>'

    def cell_chip(self, state, muted=False):
        key = state if state in CELLS else "missing"
        css = OLD_CELL_CHIP[key] if muted else CELL_CHIP[key]
        return self.chip(css, f"se_cell_{key}")

    def before_tag(self):
        return f'<span class="badge se-before-tag">{self.bi("before the change", "ก่อนแก้")}</span>'

    def arm_label(self, arm):
        raw = _s(arm.get("label"))
        built = builtin_arm_label_th(raw)
        if built is not None:
            return self.bi(raw, built)
        return self.tx(f"arm.{arm.get('arm')}", "label") or esc(raw)

    def notice(self, kind, rel, absent_key, bad_key, quiet_absent=False):
        """A short muted line for a transcript or grading file that cannot be shown; nothing when there is nothing to show."""
        if rel is None or kind is None or (kind == "absent" and quiet_absent):
            return ""
        if kind == "absent":
            text = self.ui(absent_key)
        elif kind == "unsafe":
            text = self.ui("se_unsafe_path")
        else:
            text = self.ui_fmt(bad_key, reason=kind.split(":", 1)[1].replace("{", "(").replace("}", ")"))
        return f'<p class="muted">{text}</p>'

    def text_block(self, text):
        """Chat text, escaped and kept as written; a long one sits behind its first line."""
        text = text.strip()
        if len(text) <= LONG_CHARS and text.count("\n") < LONG_LINES:
            return f'<div class="se-text">{esc(text)}</div>'
        snippet = " ".join(text.split("\n", 1)[0].split())[:SNIPPET]
        return self.part("long", snippet=esc(snippet), body=esc(text))

    # --- header and gate: one block
    def _arm_counts(self, arm_name):
        total = len(self.cases) * len(VARIANTS)
        if total:
            passed = sum(1 for c in self.cases for v in VARIANTS
                         if _dict(_dict(c.get("variants")).get(v)).get(arm_name) == "pass")
            return passed, total
        arm = next((a for a in self.arms if a.get("arm") == arm_name), {})
        return arm.get("variants_passed", 0), arm.get("variants_total", 0)

    def _verdict_targets(self, verdict):
        if verdict == "block":
            wanted = ("fail",)
        elif verdict == "inconclusive":
            wanted = ("error", "missing")
        else:
            return []
        hits = [(c.get("id"), v) for c in self.cases for v in VARIANTS
                if _dict(_dict(c.get("variants")).get(v)).get("new") in wanted]
        if verdict == "block" and not hits:
            hits = [(c.get("id"), v) for c in self.cases for v in VARIANTS
                    if _dict(_dict(c.get("variants")).get(v)).get("new") != "pass"]
        return hits

    def _case_cap_badges(self, case, reference):
        cell_map = _dict(case.get("variants"))
        new_states = [_dict(cell_map.get(v)).get("new") for v in VARIANTS]
        ref_states = [_dict(cell_map.get(v)).get(reference) for v in VARIANTS]
        n_var = len(VARIANTS)
        new_incomplete = any(s not in ("pass", "fail") for s in new_states)
        ref_incomplete = any(s not in ("pass", "fail") for s in ref_states)
        new_p = sum(s == "pass" for s in new_states)
        ref_p = sum(s == "pass" for s in ref_states)
        if new_incomplete:
            now_badge = f'<span class="badge se-cap-badge se-cap-inconclusive">{self.bi("? Inconclusive", "? ยังสรุปไม่ได้")}</span>'
            can_do = False
        elif new_p == n_var:
            now_badge = f'<span class="badge se-cap-badge se-cap-pass">{self.bi("✓ Can do", "✓ ทำได้")}</span>'
            can_do = True
        elif new_p > 0:
            now_badge = f'<span class="badge se-cap-badge se-cap-partial">{self.bi(f"△ Not every time ({new_p} of {n_var})", f"△ ได้ {new_p} จาก {n_var} ครั้ง")}</span>'
            can_do = False
        else:
            now_badge = f'<span class="badge se-cap-badge se-cap-fail">{self.bi("✗ Cannot do", "✗ ยังทำไม่ได้")}</span>'
            can_do = False

        if new_incomplete or ref_incomplete:
            cmp_badge = f'<span class="badge se-cap-badge se-cmp-inconclusive">{self.bi("? Cannot compare", "? เทียบไม่ได้")}</span>'
        elif ref_p == 0 and new_p > 0:
            if new_p == n_var:
                cmp_badge = f'<span class="badge se-cap-badge se-cmp-good">{self.bi("+ New", "+ ทำได้เพิ่ม")}</span>'
            else:
                cmp_badge = f'<span class="badge se-cap-badge se-cmp-mixed">{self.bi("△ New, not every time", "△ ทำได้เพิ่ม แต่ยังไม่ครบ")}</span>'
        elif new_p > ref_p:
            cmp_badge = f'<span class="badge se-cap-badge se-cmp-good">{self.bi("↑ Better", "↑ ดีขึ้น")}</span>'
        elif new_p == ref_p:
            cmp_badge = f'<span class="badge se-cap-badge se-cmp-same">{self.bi("= Same", "= เท่าเดิม")}</span>'
        else:
            cmp_badge = f'<span class="badge se-cap-badge se-cmp-worse">{self.bi("↓ Worse", "↓ แย่ลง")}</span>'
        return can_do, now_badge, cmp_badge

    def capability_overview(self, reference):
        cmp_key = "se_cap_vs_old" if reference == "old" else "se_cap_vs_none"
        cmp_head = self.ui(cmp_key)
        can_count, rows = 0, []
        for case in self.cases:
            can_do, now_badge, cmp_badge = self._case_cap_badges(case, reference)
            can_count += int(can_do)
            behavior = self.tx(f"eval.{case.get('id')}", "behavior") or esc(_s(case.get("behavior")))
            rows.append(self.part("cap_row", id=esc(str(case.get("id"))), behavior=behavior,
                                  now_badge=now_badge, cmp_badge=cmp_badge, cmp_head=cmp_head))
        total = len(self.cases)
        noun = "thing" if total == 1 else "things"
        headline = self.bi(f"The AI can now do {can_count} of {total} {noun}", f"ตอนนี้ AI ทำได้ {can_count} จาก {total} เรื่อง")
        table = self.part("cap_table", cmp_head=cmp_head, rows="".join(rows)) if rows else ""
        return headline, table

    def _case_behavior_pair(self, case):
        en = _s(case.get("behavior"))
        key = f"eval.{case.get('id')}"
        entry = self.th_text.get(key)
        text = entry.get("text") if isinstance(entry, dict) else None
        thai = text.get("behavior") if isinstance(text, dict) else None
        return esc(en), esc(thai if th_usable(thai) else en)

    def _case_link(self, case, label_html):
        cid = esc(str(case.get("id")))
        return f'<a class="se-cap-link" href="#case-{cid}">{label_html}</a>'

    def _variants_en(self, vs):
        names = {"full": "full", "short": "short", "thai_typo": "Thai with typos"}
        if len(vs) == 1:
            return f"the {names.get(vs[0], vs[0])} prompt"
        return ", ".join(names.get(v, v) for v in vs) + " prompts"

    def _variants_th(self, vs):
        return ", ".join(VARIANT_TH.get(v, v) for v in vs)

    def _grouped_hits(self, arm_name, wanted):
        out = []
        for case in self.cases:
            cell_map = _dict(case.get("variants"))
            vs = [v for v in VARIANTS if _dict(cell_map.get(v)).get(arm_name) in wanted]
            if vs:
                out.append((case, vs))
        return out

    def verdict_line(self):
        d, gate = self.data, _dict(self.data.get("gate"))
        raw_verdict = gate.get("verdict")
        verdict = raw_verdict if raw_verdict in VERDICTS else "inconclusive"
        reference = d.get("reference") if d.get("reference") in ("none", "old") else "none"
        raw_reasons = [r for r in _list(gate.get("reasons")) if isinstance(r, str)]
        filtered_match = next((_GATE_FILTERED_RE.match(r) for r in raw_reasons if _GATE_FILTERED_RE.match(r)), None)

        if raw_verdict == "partial" or filtered_match is not None:
            if filtered_match is not None:
                sel, total = filtered_match.groups()
                en_html = f"<strong>Partial run</strong> — only {sel} of {total} checks were run, so this cannot clear a release; finish with one full run."
                th_html = f"<strong>รันเพียงบางส่วน</strong> — ทดสอบไปแค่ {sel} จาก {total} รายการ จึงยังใช้ตัดสินปล่อยงานไม่ได้ ต้องรันครบทั้งชุด 1 ครั้ง"
            else:
                en_html = "<strong>Partial run</strong> — only part of the set was run, so this cannot clear a release."
                th_html = "<strong>รันเพียงบางส่วน</strong> — ทดสอบเพียงบางส่วนของชุด จึงยังใช้ตัดสินปล่อยงานไม่ได้"
        elif verdict == "pass":
            en_html = "<strong>Ready to ship</strong> — all cases pass."
            th_html = "<strong>ปล่อยใช้ได้</strong> ทำได้ครบทุกเรื่อง"
        elif verdict == "block":
            failed = self._grouped_hits("new", ("fail",))
            if not failed:
                failed = self._grouped_hits("new", ("fail", "error", "missing"))
            if len(failed) == 1:
                case, vs = failed[0]
                en_b, th_b = self._case_behavior_pair(case)
                en_html = f"<strong>Not ready to ship</strong> because '{self._case_link(case, en_b)}' failed on {self._variants_en(vs)}."
                th_html = f"<strong>ยังปล่อยใช้ไม่ได้</strong> เพราะเรื่อง '{self._case_link(case, th_b)}' พลาดตอนสั่ง{self._variants_th(vs)}"
            elif len(failed) > 1:
                en_lis = "".join(f"<li>'{self._case_link(c, self._case_behavior_pair(c)[0])}' ({self._variants_en(vs)})</li>" for c, vs in failed)
                th_lis = "".join(f"<li>'{self._case_link(c, self._case_behavior_pair(c)[1])}' (พลาดตอนสั่ง{self._variants_th(vs)})</li>" for c, vs in failed)
                en_html = f"<strong>Not ready to ship</strong> because these cases failed:<ul class=\"se-verdict-list\">{en_lis}</ul>"
                th_html = f"<strong>ยังปล่อยใช้ไม่ได้</strong> เพราะเรื่องเหล่านี้ยังไม่ผ่าน:<ul class=\"se-verdict-list\">{th_lis}</ul>"
            else:
                en_html = "<strong>Not ready to ship</strong> because a required check failed."
                th_html = "<strong>ยังปล่อยใช้ไม่ได้</strong> เพราะมีเงื่อนไขที่ยังไม่ผ่าน"
        else:
            new_missing = self._grouped_hits("new", ("error", "missing"))
            ref_missing = self._grouped_hits(reference, ("error", "missing"))
            if new_missing:
                if len(new_missing) == 1:
                    case, vs = new_missing[0]
                    en_b, th_b = self._case_behavior_pair(case)
                    en_html = f"<strong>Cannot decide yet</strong> because the new-version run for '{self._case_link(case, en_b)}' did not finish ({self._variants_en(vs)})."
                    th_html = f"<strong>ยังสรุปไม่ได้</strong> เพราะการรันของเวอร์ชันใหม่ในเรื่อง '{self._case_link(case, th_b)}' ยังไม่สมบูรณ์ ({self._variants_th(vs)})"
                else:
                    en_lis = "".join(f"<li>'{self._case_link(c, self._case_behavior_pair(c)[0])}' ({self._variants_en(vs)})</li>" for c, vs in new_missing)
                    th_lis = "".join(f"<li>'{self._case_link(c, self._case_behavior_pair(c)[1])}' ({self._variants_th(vs)})</li>" for c, vs in new_missing)
                    en_html = f"<strong>Cannot decide yet</strong> because some new-version runs did not finish:<ul class=\"se-verdict-list\">{en_lis}</ul>"
                    th_html = f"<strong>ยังสรุปไม่ได้</strong> เพราะบางการรันของเวอร์ชันใหม่ยังไม่สมบูรณ์:<ul class=\"se-verdict-list\">{th_lis}</ul>"
            elif ref_missing or any(_GATE_INCOMPLETE_RE.match(r) for r in raw_reasons):
                if reference == "old":
                    en_html = "<strong>Cannot decide yet</strong> because some old-version runs are missing, so it cannot be compared yet."
                    th_html = "<strong>ยังสรุปไม่ได้</strong> เพราะการรันของเวอร์ชันเก่ายังไม่ครบ จึงยังเทียบไม่ได้"
                else:
                    en_html = "<strong>Cannot decide yet</strong> because some baseline (no-skill) runs are missing, so it cannot be compared yet."
                    th_html = "<strong>ยังสรุปไม่ได้</strong> เพราะการรันแบบไม่มีสกิลยังไม่ครบ จึงยังเทียบไม่ได้"
            else:
                en_html = "<strong>Cannot decide yet</strong> because some required runs are missing or did not finish."
                th_html = "<strong>ยังสรุปไม่ได้</strong> เพราะยังขาดผลการรันที่ต้องใช้ตรวจ"

        body = f'<div data-l="en">{en_html}</div><div data-l="th">{th_html}</div>'
        return self.part("verdict_line", verdict=verdict, chip=VERDICT_CHIP[verdict],
                         label=self.ui(f"se_verdict_{verdict}"), body=body)

    def head_card(self):
        d, skill, gate = self.data, _dict(self.data.get("skill")), _dict(self.data.get("gate"))
        mode = skill.get("mode") if skill.get("mode") in MODES else "update"
        reference = d.get("reference") if d.get("reference") in ("none", "old") else "none"
        reason = self.tx("reference_reason", "text") if _s(d.get("reference_reason")).strip() else ""
        models = _dict(d.get("models"))
        verdict = gate.get("verdict") if gate.get("verdict") in VERDICTS else "inconclusive"
        headline, cap_table = self.capability_overview(reference)
        extra_blocked = [b for b in _list(gate.get("blocked_by")) if not (verdict == "block" and b == "variant_failed")]
        blocked = "".join(f"<li>{self.ui('se_blocked_' + b) if b in BLOCKED_BY else esc(_s(b))}</li>" for b in extra_blocked)
        extra_reasons = [(i, r) for i, r in enumerate(_list(gate.get("reasons"))) if isinstance(r, str) and r.strip() and builtin_gate_reason_th(r) is None]
        reasons = "".join(f"<li>{self.tx('gate', str(i), fmt=esc) or esc(r)}</li>" for i, r in extra_reasons)
        return self.part("head", verdict=verdict, headline=headline, cap_table=cap_table,
                         verdict_line=self.verdict_line(),
                         name=esc(_s(skill.get("name"))), mode=self.chip("", f"se_mode_{mode}"), goal=self.tx("goal", "goal", block=True),
                         reference=self.ui(f"se_ref_{reference}"), reason=self.part("reason", reason=reason) if reason else "",
                         runner=esc(_s(models.get("runner"))), grader=esc(_s(models.get("grader"))), generated=esc(_s(d.get("generated_at"))),
                         blocked=self.part("gate_list", title=self.ui("se_blocked_by"), items=blocked) if blocked else "",
                         reasons=self.part("gate_list", title=self.ui("se_reasons"), items=reasons) if reasons else "")

    # --- results: arms, matrix, errored runs
    def errored_runs(self):
        bad = [r for r in self.runs if r.get("status") == "error" or r.get("error") is not None]
        if not bad:
            return ""
        arm_label = {a.get("arm"): self.arm_label(a) for a in self.arms}
        rows = "".join(self.part("error_row", case=esc(str(r.get("eval_id"))), arm=arm_label.get(r.get("arm"), esc(_s(r.get("arm")))),
                                 variant=self.ui(f"se_var_{r['variant']}") if r.get("variant") in VARIANTS else esc(_s(r.get("variant"))),
                                 error=esc(_s(r.get("error")) or "–")) for r in bad)
        return self.part("errored", count=len(bad), rows=rows)

    def arms_table(self):
        columns = ["se_col_arm", "se_col_variants", "se_col_graded", "se_col_errored", "se_col_pass_rate", "se_col_time", "se_col_tokens"]
        rows = []
        for arm in self.arms:
            is_old = arm.get("arm") == "old"
            errored = arm.get("errored_runs") if isinstance(arm.get("errored_runs"), int) else 0
            err_html = f'<span class="badge st-concern">{errored}</span>' if errored else "0"
            vals = [("se_col_variants", f"{arm.get('variants_passed', '–')}/{arm.get('variants_total', '–')}"),
                    ("se_col_graded", esc(str(arm.get("graded_runs", "–")))), ("se_col_errored", err_html),
                    ("se_col_pass_rate", esc(fmt_pct(arm.get("pass_rate")))), ("se_col_time", esc(fmt_num(arm.get("time_seconds"), "s"))),
                    ("se_col_tokens", esc(fmt_num(arm.get("tokens"), "", 0)))]
            label = self.arm_label(arm)
            label_html = f"{label} {self.before_tag()}" if is_old else label
            row_cls = "se-row-old" if is_old else ""
            cells = [(label_html, row_cls)] + [(v, row_cls) for _, v in vals] if row_cls else [label_html] + [v for _, v in vals]
            rows.append({"cells": cells, "title": label, "meta": self.before_tag() if is_old else "",
                         "badge": esc(f"{arm.get('variants_passed', '–')}/{arm.get('variants_total', '–')}"),
                         "body": [(k, v, row_cls) if row_cls else (k, v) for k, v in vals[1:]],
                         "flip": [(k, v, row_cls) if row_cls else (k, v) for k, v in vals]})
        return self.table_set("se-arms", columns, rows)

    def matrix(self):
        names = [a.get("arm") for a in self.arms]
        columns = ["se_col_case", "se_var_full", "se_var_short", "se_var_thai_typo"]
        rows = []
        for case in self.cases:
            behavior = self.tx(f"eval.{case.get('id')}", "behavior") or esc(_s(case.get("behavior")))
            meta = self.chip("st-concern", "se_regression") if case.get("regression") else ""
            cell_map = _dict(case.get("variants"))

            def pair(variant):
                row = _dict(cell_map.get(variant))
                parts = []
                for n in names:
                    is_old = n == "old"
                    cls = "se-pair se-pair-old" if is_old else "se-pair"
                    arm_short = self.bi(n, ARM_SHORT_TH[n]) if n in ARM_SHORT_TH else esc(_s(n))
                    parts.append(f'<span class="{cls}"><span class="se-arm">{arm_short}</span>{self.cell_chip(row.get(n), muted=is_old)}</span>')
                return '<div class="se-pairs">' + "".join(parts) + "</div>"

            head = f'<strong>#{esc(str(case.get("id")))}</strong> {behavior}'
            rows.append({"cells": [(head + (" " + meta if meta else ""), "se-case")] + [pair(v) for v in VARIANTS], "title": f"#{esc(str(case.get('id')))}",
                         "meta": meta, "badge": "", "body": [(None, behavior)] + [(f"se_var_{v}", pair(v)) for v in VARIANTS],
                         "flip": [(f"se_var_{v}", pair(v)) for v in VARIANTS]})
        return self.table_set("se-matrix", columns, rows)

    def results_card(self):
        matrix_note = (f'<p class="se-matrix-note">{self.bi("old = before the change (muted; an old fail means the old version lacked the rule)", "old = ก่อนแก้ (สีอ่อน; ไม่ผ่านในฝั่งเก่าหมายถึงเวอร์ชันเก่ายังไม่มีกฎนี้)")}</p>'
                       if self.data.get("reference") == "old" else "")
        return self.part("results", arms=self.arms_table(), matrix_note=matrix_note, matrix=self.matrix(), errored=self.errored_runs())

    # --- cases: each run as a conversation with its grading
    def tool_item(self, turn):
        en_label, th_label = tool_plain_label(turn.get("name"), turn.get("args", ""))
        label = self.bi(en_label, th_label) if en_label is not None else self.ui("se_tool")
        result = self.part("tool_result", result=esc(turn["result"])) if turn["result"] else ""
        return self.part("tool", label=label, full=esc(turn["args"]), result=result)

    def tool_group(self, turns):
        en_sum, th_sum = tool_group_summary(turns)
        items = "".join(self.tool_item(t) for t in turns)
        return self.part("tools", summary=self.bi(en_sum, th_sum), items=items)

    def chat_turn(self, turn):
        if turn["role"] == "tool":
            return self.tool_group([turn])
        if turn["role"] == "user":
            task_text, wrapper = split_eval_prompt(turn["text"])
            body = self.text_block(task_text)
            if wrapper:
                body += self.part("prompt_wrap", body=esc("\n".join(wrapper)))
            return self.part("msg", role="user", who=self.ui("se_chat_user"), body=body)
        return self.part("msg", role=turn["role"], who=self.ui(f"se_chat_{turn['role']}"), body=self.text_block(turn["text"]))

    def grade_item(self, case_id, item, muted=False):
        text, passed, evidence, _turn = item
        idx = self.check_index.get((case_id, text))
        label = self.tx(f"eval.{case_id}.checks", idx) if idx is not None else esc(text)
        chip = self.cell_chip("pass" if passed else "fail", muted=muted)
        if not evidence.strip():
            return self.part("grade_item_plain", chip=chip, text=label)
        open_attr = "" if passed else " open"
        return self.part("grade_item", open_attr=open_attr, chip=chip, text=label, reason=f'<div class="se-text">{esc(evidence.strip())}</div>')

    def chat(self, case_id, turns, items, muted=False):
        """Render the conversation panel and a separate grading panel below it (turn-attached assertions stay under their turn)."""
        by_turn = {}
        for item in items:
            by_turn.setdefault(item[3] if isinstance(item[3], int) and 1 <= item[3] <= len(turns) else None, []).append(item)
        chat_parts, pending_tools = [], []

        def flush_tools():
            if pending_tools:
                chat_parts.append(self.tool_group(pending_tools))
                pending_tools.clear()

        for n, turn in enumerate(turns, 1):
            if turn["role"] == "tool":
                pending_tools.append(turn)
                if by_turn.get(n):
                    flush_tools()
                    chat_parts += [self.grade_item(case_id, i, muted=muted) for i in by_turn[n]]
            else:
                flush_tools()
                chat_parts.append(self.chat_turn(turn))
                chat_parts += [self.grade_item(case_id, i, muted=muted) for i in by_turn.get(n, [])]
        flush_tools()
        chat_html = self.part("chat", turns="".join(chat_parts)) if chat_parts else ""
        grade_html = self.part("grade_block", title=self.ui("se_grading"), items="".join(self.grade_item(case_id, i, muted=muted) for i in by_turn[None])) if by_turn.get(None) else ""
        return chat_html + grade_html

    def run_item(self, run, muted=False):
        items, g_notice = read_grading(self.root, run)
        is_error = run.get("status") == "error" or run.get("error") is not None
        text, t_notice = read_workspace_file(self.root, run.get("transcript"))
        turns = []
        if text is not None:
            try:
                turns = parse_transcript(text)
            except ValueError as exc:
                t_notice = f"unreadable:{type(exc).__name__}: {exc}"
        variant = run.get("variant")
        state = "error" if is_error else None
        if state is None:
            total, passed = run.get("total"), run.get("passed")
            state = "pass" if isinstance(total, int) and total > 0 and passed == total else "fail"
        detail = f'<p class="se-err"><strong>{self.ui("se_error_label")}:</strong> {esc(_s(run.get("error")) or "–")}</p>' if is_error else ""
        detail += self.notice(t_notice, run.get("transcript"), "se_no_transcript", "se_bad_transcript", quiet_absent=is_error)
        detail += self.notice(g_notice, run.get("grading"), "se_no_grading", "se_bad_grading")
        score = f'{esc(str(run.get("passed", "–")))}/{esc(str(run.get("total", "–")))}' if not is_error else "–"
        open_attr = "" if (state == "pass" or (muted and state != "error")) else " open"
        return self.part("run", open_attr=open_attr, variant=self.ui(f"se_var_{variant}") if variant in VARIANTS else esc(_s(variant)),
                         chip=self.cell_chip(state, muted=muted), score=score,
                         detail=detail + self.chat(run.get("eval_id"), turns, items, muted=muted)), state

    def runs_section(self):
        has_old = self.data.get("reference") == "old"
        out = []
        for case in self.cases:
            behavior = self.tx(f"eval.{case.get('id')}", "behavior") or esc(_s(case.get("behavior")))
            meta = self.chip("st-concern", "se_regression") if case.get("regression") else ""
            groups, states, active_states = [], [], []
            for arm in self.arms:
                is_old = arm.get("arm") == "old"
                mine = sorted((r for r in self.runs if r.get("eval_id") == case.get("id") and r.get("arm") == arm.get("arm")),
                              key=lambda r: r.get("run") if isinstance(r.get("run"), int) else 99)
                if mine:
                    rendered = [self.run_item(r, muted=is_old) for r in mine]
                    arm_states = [s for _, s in rendered]
                    states += arm_states
                    active_states += ([s for s in arm_states if s == "error"] if is_old else arm_states)
                    arm_head = f"{self.arm_label(arm)} {self.before_tag()}" if is_old else self.arm_label(arm)
                    groups.append(self.part("run_group", cls=" se-group-old" if is_old else "", arm=arm_head, runs="".join(h for h, _ in rendered)))
            check_states = active_states if has_old else states
            all_pass = bool(check_states) and all(s == "pass" for s in check_states)
            status = self.cell_chip("pass") if all_pass else ""
            out.append(self.part("case", id=esc(str(case.get("id"))), open_attr="" if all_pass else " open", behavior=behavior, meta=meta, status=status,
                                 groups="".join(groups) or f'<p class="muted">{self.ui("se_runs_none")}</p>'))
        return "".join(out)

    def notes_card(self):
        notes = [i for i, n in enumerate(_list(self.data.get("notes"))) if isinstance(n, str) and n.strip()]
        if not notes:
            return ""
        lis = "".join(f"<li>{self.tx('notes', str(i)) or esc(self.data['notes'][i])}</li>" for i in notes)
        return self.part("notes", items=lis)

    def side_links(self):
        links = [
            self.part("side_link", id="se-head", label=self.ui("se_gate")),
            self.part("side_link", id="se-results", label=self.ui("se_results_title")),
        ]
        for case in self.cases:
            cid = esc(str(case.get("id")))
            behavior = self.tx(f"eval.{case.get('id')}", "behavior") or esc(_s(case.get("behavior")))
            links.append(self.part("side_link", id=f"case-{cid}", label=f"<strong>#{cid}</strong> {behavior}"))
        if any(isinstance(n, str) and n.strip() for n in _list(self.data.get("notes"))):
            links.append(self.part("side_link", id="se-notes", label=self.ui("se_notes_title")))
        return "".join(links)

    def render(self):
        skill = _dict(self.data.get("skill"))
        log_note = f'<p class="muted se-log-note" data-l="th">{esc(self.ui_th["se_original_log_note"])}</p>'
        content = self.fill(self.template("skill_eval.html"), side=self.side_links(), head=self.head_card(), results=self.results_card(), log_note=log_note, runs=self.runs_section(), notes=self.notes_card())
        name = _s(skill.get("name")) or "skill"
        return self.standalone_page(title=f"{self.ui_en['se_page_title']}: {name}", heading_html=f"{self.ui('se_page_title')}: {core.esc(name)}",
                                    subtitle=_s(self.data.get("generated_at")), content=content + timing.section_line(self, self.totals, "page"),
                                    footer=" &middot; ".join(x for x in (self.ui("se_footer"), timing.total_line(self, self.totals, ["page"])) if x))


# --------------------------------------------------------------------------- commands

def cmd_validate(args):
    return check(args.skill_eval, args.strict)[2]


def cmd_render(args):
    data, _findings, code = check(args.skill_eval, strict=False)
    if code:
        log.error("render refused: fix the errors above first.")
        return code
    src = Path(args.skill_eval)
    out = Path(args.output) if args.output else src.with_name(f"{src.stem}.html")
    th = load_th(src)
    site = SkillEvalSite(data, th, src.resolve().parent, theme=args.theme, fonts=args.fonts, totals=timing.page_totals(src))
    page = site.render()
    if args.dry_run:
        log.info("would write %s (%d bytes)", out, len(page.encode("utf-8")))
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page, encoding="utf-8")
        log.info("wrote %s (%d bytes)", out, len(page.encode("utf-8")))
    log.info("render: 1 page, %s", datetime_now())
    return 0


def datetime_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_i18n_diff(args):
    data = load_result(args.skill_eval)
    root = Path(args.skill_eval).resolve().parent
    th = load_th(args.skill_eval)
    todo = [{"key": key, "status": status, "source_hash": source_hash(text), "text": text} for key, status, text in th_status(data, th, root=root)]
    for item in todo:
        log.info("%-8s %s (%d fields)", item["status"], item["key"], len(item["text"]))
    log.info("%d entries need Thai. Write them to %s as {key: {source_hash, text}}.", len(todo), th_path(args.skill_eval).name)
    print(json.dumps(todo, ensure_ascii=False, indent=2))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler, helptext in [("validate", cmd_validate, "schema, arm order, gate and path checks"),
                                    ("render", cmd_render, "render the standalone HTML page"),
                                    ("i18n-diff", cmd_i18n_diff, "list missing or stale Thai")]:
        cmd = sub.add_parser(name, help=helptext)
        cmd.add_argument("skill_eval", help="path to skill-eval.json")
        cmd.set_defaults(handler=handler)
        if name == "validate":
            cmd.add_argument("--strict", action="store_true", help="treat warnings as errors")
        if name == "render":
            cmd.add_argument("-o", "--output", help="output HTML (default: <stem>.html next to the input)")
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
