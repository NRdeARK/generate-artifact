#!/usr/bin/env python3
"""timing: record how long each section of an artifact took. Used by every generate-artifact skill.

The clock is the script, never the agent: each command appends one timestamped event to `timing.json`
(or `<stem>.timing.json` next to a single data file such as signoff.json). Nothing is estimated.

    timing.py start <artifact_dir | data.json> <section>   begin or resume work (closes any other open section)
    timing.py wait  <artifact_dir | data.json> <section>   work is done, waiting for the user
    timing.py stop  <artifact_dir | data.json> <section>   approved, finished or parked
    timing.py show  <artifact_dir | data.json>             print work and waiting time per section
    timing.py hide <artifact_dir | data.json>              leave the times off the page (still recorded); unhide puts them back

Exit codes: 0 ok; 2 bad timing file or a command that does not fit the current state.
"""
import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from artifact_core import DataError, Finding, bi, esc, read_json, use_utf8  # noqa: E402

log = logging.getLogger("timing")

SCHEMA = "timing/1"
STATES = {"start": "work", "wait": "wait", "stop": None}
SINGLE_FILES = ("page.json", "signoff.json", "skill-eval.json")  # pages made from one data file keep their times beside it
FOLDER_FILES = ("timing.json", "artifacts.json", "intent.md", "registry.json", "goal.json", "progress.json")  # marks a folder that is an artifact itself
LONG_WORK_SECONDS = 4 * 3600  # one unbroken work stretch longer than this is probably a session left open


def path_for(target):
    """timing.json inside an artifact folder, or <stem>.timing.json beside a single data file."""
    target = Path(target)
    single = next((name for name in SINGLE_FILES if (target / name).is_file()), None)
    if single and not any((target / name).is_file() for name in FOLDER_FILES):
        raise DataError(f"{target} holds {single}: pass that file, not the folder, or the page will not find the times.")
    return target / "timing.json" if target.is_dir() else target.with_name(f"{target.stem}.timing.json")


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


class Totals(dict):
    """The summary of one page, plus whether its times are left off the page."""
    hidden = False


def read(target):
    """The checked timing file; an empty one when nothing was ever recorded. A damaged file raises DataError."""
    path = path_for(target)
    if not path.is_file():
        return {"schema": SCHEMA, "events": []}
    data = read_json(path, ("events",))
    if data.get("schema") != SCHEMA:
        raise DataError(f"{path}: schema must be '{SCHEMA}', found {data.get('schema')!r:.40}.")
    last = None
    for index, event in enumerate(data["events"]):
        at = parse_time(event.get("at"))
        section = event.get("section")
        if not isinstance(event.get("event"), str) or event["event"] not in STATES or not isinstance(section, str) or not section or at is None:
            raise DataError(f"{path}: events[{index}] needs event ({', '.join(STATES)}), section and a time with a zone.")
        if last and at < last:
            raise DataError(f"{path}: events[{index}] is earlier than the event before it. Do not edit times by hand.")
        last = at
    if not isinstance(data.get("hidden", False), bool):
        raise DataError(f"{path}: hidden must be true or false. Use 'timing.py hide' or 'unhide'.")
    return data


def load(target):
    """The checked list of events."""
    return read(target)["events"]


def page_totals(target):
    """What a page needs to show its times: the summary, and the hide setting."""
    totals = Totals(summarize(load(target)))
    totals.hidden = read(target).get("hidden", False)
    return totals


def check(target, sections, severity="warning", each=True):
    """Findings for `sections` (ids) that were never timed. Nothing timed at all gets `severity`; some missing is a warning (each=False: silent).
    Times that the user asked to leave off the page are not asked for."""
    data = read(target)
    timed = {event["section"] for event in data["events"]}
    missing = [section for section in sections if section not in timed]
    if data.get("hidden") or not missing or (len(missing) < len(sections) and not each):
        return []
    level = severity if len(missing) == len(sections) else "warning"
    return [Finding(level, "not-timed", path_for(target).name, f"no time recorded for: {', '.join(missing)}. Run 'timing.py start <target> {missing[0]}' "
                    "now and keep working; the time before that is lost and is never filled in by hand.")]


def save(target, data):
    """Write beside the file and swap it in: these times cannot be rebuilt, so a stop halfway must not cut the old file."""
    path = path_for(target)
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(draft, path)


def set_hidden(target, hidden):
    data = read(target)
    data.pop("hidden", None)
    save(target, {**data, "hidden": True} if hidden else data)
    log.info("times are %s on the page from the next render", "hidden" if hidden else "shown")


def summarize(events, now=None):
    """{section: {work, wait, open, longest}} in seconds. An open stretch counts up to `now` and is flagged in `open`."""
    now = now or datetime.now(timezone.utc)
    out, current = {}, {}

    def close(section, at):
        state, since = current.pop(section)
        seconds = max(0, (at - since).total_seconds())
        out[section][state] += seconds
        if state == "work":
            out[section]["longest"] = max(out[section]["longest"], seconds)

    for event in events:
        section, at = event["section"], parse_time(event["at"])
        out.setdefault(section, {"work": 0, "wait": 0, "open": None, "longest": 0})
        if section in current:
            close(section, at)
        if STATES[event["event"]]:
            current[section] = (STATES[event["event"]], at)
    for section, (state, _) in list(current.items()):
        close(section, now)
        out[section]["open"] = state
    return out


def open_states(events):
    state = {}
    for event in events:
        state[event["section"]] = STATES[event["event"]]
    return {section: value for section, value in state.items() if value}


def record(target, command, section, now=None):
    """Append the event (and a stop for any other open section on `start`). Returns the events written."""
    if not section.strip():
        raise DataError("the section is empty. Give the tab or page id, e.g. goal.")
    data, now = read(target), (now or datetime.now(timezone.utc)).replace(microsecond=0)
    events = data["events"]
    last = parse_time(events[-1]["at"]) if events else now
    if now < last:  # the computer clock moved back; an earlier time would make the file unreadable
        log.warning("the clock is %d s behind the last recorded time, so that time is used", (last - now).total_seconds())
        now = last
    states, stamp = open_states(events), now.isoformat(timespec="seconds")
    if states.get(section) == STATES[command]:
        log.info("skip   %s: already %s", section, STATES[command] or "stopped")
        return []
    if command == "wait" and states.get(section) != "work":
        raise DataError(f"cannot wait on '{section}': it was not started. Run 'start' first.")
    added = [{"at": stamp, "section": other, "event": "stop"} for other in states if other != section] if command == "start" else []
    added.append({"at": stamp, "section": section, "event": command})
    save(target, {**data, "events": events + added})
    for event in added:
        log.info("%-6s %s at %s", event["event"], event["section"], stamp)
    return added


# --------------------------------------------------------------------------- display

def duration(seconds, exact=False):
    """Both languages, e.g. '1 h 5 min' / '1 ชม. 5 นาที'. exact=True keeps the seconds, so two short runs can be compared."""
    seconds = int(round(seconds))
    if exact and 60 <= seconds < 3600 and seconds % 60:
        return bi(f"{seconds // 60} min {seconds % 60} s", f"{seconds // 60} นาที {seconds % 60} วินาที")
    if seconds < 60:
        return bi(f"{seconds} s", f"{seconds} วินาที")
    minutes = int(round(seconds / 60))
    hours, rest = divmod(minutes, 60)
    if not hours:
        return bi(f"{minutes} min", f"{minutes} นาที")
    return bi(f"{hours} h {rest} min" if rest else f"{hours} h", f"{hours} ชม. {rest} นาที" if rest else f"{hours} ชม.")


def section_line(renderer, totals, section):
    """One quiet line for the end of a section. A section that was never timed says so; nothing is guessed."""
    if getattr(totals, "hidden", False):
        return ""
    entry = (totals or {}).get(section)
    if not entry:
        body = renderer.ui("tm_none")
    else:
        body = f'{renderer.ui("tm_work")} <strong>{duration(entry["work"])}</strong> &middot; {renderer.ui("tm_wait")} <strong>{duration(entry["wait"])}</strong>'
        if entry["open"]:
            body += f' &middot; {renderer.ui("tm_open_" + entry["open"])}'
        if entry["longest"] > LONG_WORK_SECONDS:
            body += f' &middot; {renderer.ui("tm_long")} ({duration(entry["longest"])})'
    return f'<p class="time-line" data-time-section="{esc(section, quote=True)}"><span class="lbl">{renderer.ui("tm_title")}</span> {body}</p>'


def total_line(renderer, totals, sections=()):
    """Total for the page footer; empty when nothing was timed. Says so when only some of the page's `sections` (ids) were timed."""
    if not totals or getattr(totals, "hidden", False):
        return ""
    work, wait = (sum(entry[key] for entry in totals.values()) for key in ("work", "wait"))
    timed = sum(1 for section in sections if section in totals)
    part = f' ({renderer.ui("tm_timed")} {timed}/{len(sections)})' if timed < len(sections) else ""
    return f'<span class="time-total">{renderer.ui("tm_total")}{part}: {renderer.ui("tm_work")} {duration(work)} &middot; {renderer.ui("tm_wait")} {duration(wait)}</span>'


def main(argv=None):
    use_utf8()
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in (*STATES, "show", "hide", "unhide"):
        cmd = sub.add_parser(name)
        cmd.add_argument("target", help="the artifact folder, or the single data file")
        if name in STATES:
            cmd.add_argument("section", help="tab or page id, e.g. goal, tab2, overview")
    args = parser.parse_args(argv)
    try:
        if not Path(args.target).exists():
            raise DataError(f"{args.target} does not exist. Create the artifact folder or data file first.")
        if args.command in ("hide", "unhide"):
            set_hidden(args.target, args.command == "hide")
            return 0
        if args.command != "show":
            record(args.target, args.command, args.section)
            return 0
        totals = summarize(load(args.target))
        for section, entry in totals.items():
            print(f"{section:<14} work {entry['work'] / 60:7.1f} min   waiting {entry['wait'] / 60:7.1f} min{'   (open: ' + entry['open'] + ')' if entry['open'] else ''}")
            if entry["longest"] > LONG_WORK_SECONDS:
                print(f"{'':<14} note: one work stretch is over {LONG_WORK_SECONDS // 3600} h; the session may have been left open")
        if not totals:
            print("no time recorded")
        return 0
    except DataError as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
