---
name: skill-eval-artifact
description: Render a dev-flow `skill-eval.json` (schema skill-eval/2) as ONE compact standalone HTML results page with an EN/TH toggle - combined header + gate card, combined results card (arms, case x variant matrix, errored runs), inline chat transcripts with tool calls and grading, and concise notes. Use when dev-flow's skill-eval stage has written skill-eval.json and the Owner needs a page to review it, or when the user asks to validate or render a skill-eval result. Not for intent/solution pages (solution-artifact) or sign-off pages.
---

# skill-eval-artifact

Turns the `skill-eval.json` that `dev-flow`'s `skill-eval.py` writes into a single readable page. The data contract is `dev-flow/docs/skill-eval-contract.md`; this skill never recomputes anything. The gate verdict is shown exactly as supplied.

## Commands

Paths here are relative to this file; you work in the user's project, so call the scripts by their full path (it needs the `solution-artifact` skill next to it, which holds `shared/`).

```sh
python scripts/skill_eval_sync.py validate  <skill-eval.json> [--strict]
python scripts/skill_eval_sync.py render    <skill-eval.json> [-o out.html] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
python scripts/skill_eval_sync.py i18n-diff <skill-eval.json>
```

- `validate`: exit 0 clean, 1 on errors (or warnings with `--strict`), 2 on unreadable data or missing `shared/`.
- `render`: refuses invalid data (exit 1). Default output is `<stem>.html` next to the input; fonts are inside the page.
- `i18n-diff`: prints the entries whose Thai in the sibling `<stem>.th.json` is missing or stale, as JSON.

## Steps

1. `validate` the file. Fix errors. A missing `.th.json` is a warning only.
2. If Thai is wanted, run `i18n-diff`, translate the listed entries into `<stem>.th.json` as `{key: {source_hash, text: {path: thai}}}`, run `i18n-diff` again until it prints `[]`.
3. Time the work, from before step 1, with `python ../solution-artifact/shared/timing.py start|wait|stop <skill-eval.json> page` (writes `<stem>.timing.json`; the total shows in the footer).
4. `render`, then give the user the HTML path. Transcripts and grading files are read and inlined into the page, so the rendered HTML is self-contained.

## What the page shows (and rules)

- Header + gate (one card): skill, mode, a plain-language capability headline ("The AI can now do X of Y things" / "ตอนนี้ AI ทำได้ X จาก Y เรื่อง"), a 3-column capability table (what the AI can do, now, compared with before / no skill; each row opens its case below and works with the keyboard), `gate.verdict` as supplied with `blocked_by` and `reasons`, and goal, reference with `reference_reason`, runner and grader models, and time in small type below. Chips carry a marker and border style, not only color.
- Results (one card): arms in the order the file gives them (reference, then new), the case by variant matrix with reference and new side by side, errored runs (shown whenever any run has `status == "error"` or a non-null `error`, whatever the verdict), and a one-line explanation of `fail` vs `error`.
- Cases: runs grouped by case and arm, rendered inline as a chat view (user bubbles show the real task text first with `skill-eval.py` wrapper lines behind a click; consecutive tool calls fold into one closed summary line that expands to plain-words call lines without folder paths, and each call expands to its full recorded input/result; long text collapsed by default) with one-line grading checks (pass evidence collapsed behind a click, fail evidence open by default) attached to their turn or listed at the end of the chat. No transcript/grading file links and no per-run token/time stats (arm summary already covers them).
- Paths in `transcript` and `grading` must stay inside the workspace. Anything else (`..`, absolute, drive letters, backslashes, URL schemes, escaping symlinks) is a validation error and is never read. Missing or unreadable files show a short notice instead of crashing.
- Notes (optional card, omitted when empty): only insights, caveats, or follow-ups that are not already visible elsewhere on the page. Do not repeat the gate verdict, pass counts, scores, errored-run counts, or token/time totals.
- Only the fields listed in `skill-eval.md` (including unique check text per case under `eval.<id>.checks`) are translatable via `<stem>.th.json`; standard arm names and gate reasons have built-in Thai. Prompts, chat transcripts, tool calls, grader evidence, and run errors stay as recorded, with a short Thai note in the Thai view.
