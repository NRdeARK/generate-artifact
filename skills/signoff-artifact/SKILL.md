---
name: signoff-artifact
description: Validate and render a dev-flow sign-off (`signoff.json`, schema `signoff/1`) into one self-contained EN/TH HTML page with two tabs - Overview (what changed in each repo in plain words, unit-test line, deferred items/concerns, optional skill-eval) and Use cases & E2E walkthroughs (every scenario with screenshots, flow diagrams and compact traces). For finished work only. Use only when asked for a sign-off page/artifact, or when the dev-flow Sign-off stage needs `signoff.json` checked or rendered, or on /signoff-artifact. Not for solution or intent pages (use solution-artifact).
---

# signoff-artifact

Reads one `signoff.json`, checks it, and writes `<stem>.html`. Stdlib only, no network. It needs the plugin-root `shared/` folder (a missing one exits 2 with a clear message). If you symlink the skill, keep the plugin layout so `shared/` stays next to `skills/`.

A sign-off page is for **finished** work. It has no review rounds and no "inconclusive" section: a check that could not run blocks sign-off before this page exists (run it, or defer it on purpose under `deferred`). The validator rejects `inconclusive` everywhere.

## Commands

Run from the plugin root. Set `PYTHONIOENCODING=utf-8` on Windows.

```sh
python skills/signoff-artifact/scripts/signoff_sync.py validate  <signoff.json> [--strict]
python skills/signoff-artifact/scripts/signoff_sync.py render    <signoff.json> [-o <out.html>] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
python skills/signoff-artifact/scripts/signoff_sync.py i18n-diff <signoff.json>
```

- `validate`: exit 0 ok; 1 errors (or warnings with `--strict`); 2 bad JSON, missing file, missing `shared/`.
- `render`: runs validation first and refuses on errors. Warnings are logged and the page is still written. Screenshots and diagrams are embedded into the page (data URIs / inline SVG), so the HTML is one file; fonts are copied to `fonts/` next to it. Use `--dry-run` to see what would be written.
- `i18n-diff`: lists the entries whose Thai in the sibling `<stem>.th.json` is missing or stale, as JSON `{key, status, source_hash, text}`.

## Workflow

0. Time the work: `python <plugin root>/shared/timing.py start|wait|stop <signoff.json> overview|usecases` (create the file first). Each tab and the footer show it; never edit times by hand.
1. Read `signoff.md` for the schema, the enums and the rules.
2. Write `signoff.json` from the evidence you have. Do not invent results. Explain each repo in plain language (what it can do now), not as commits. Walk every use case through its scenarios (good, bad, edge) and show what the user saw (screenshots for UI) and what flowed behind the scenes (a flow diagram and a step-by-step trace for API / MCP / CLI work).
3. Put the screenshots and diagrams next to `signoff.json` (workspace-relative, 3 MB each).
   - **Screenshots: prefer `.webp`** (smaller base64 in the one-file HTML; lossy quality ~90 for UI, lossless for flat or text-heavy captures). `.png` and `.jpg` are still accepted. Capture **desktop screenshots by default**; skip phone/mobile layout screenshots unless the user explicitly asks for them.
   - **Diagrams: always use the `diagram-design` skill** (`diagram-design:diagram-design` in Claude Code) for every flow, sequence or architecture diagram. Never hand-draw or hand-write placeholder SVGs. Pick the diagram type by what the scenario proves: use a **flow diagram** when branching, conditions, or data transformations are the point; use a **sequence diagram** when time-ordered handshakes across 3+ actors/services (async jobs, webhooks, auth, retries) are the point; **skip the diagram** on simple 1–2 hop cases where the step-by-step walkthrough already tells the whole story. Export a self-contained SVG (viewBox, no scripts, no external references; the same rule as `skills/solution-artifact/SKILL.md`), use the Anthropic warm palette (paper `#FAF9F5`), keep text at 11px or more, and label every arrow. Check it with `validate`: a diagram that needs sanitizing is a warning to fix, not to ship.
4. `validate --strict`. Fix every error. Read every warning; ship a warning only on purpose, and log why.
5. Thai (optional): run `i18n-diff`, write the Thai into `<stem>.th.json` as `{key: {source_hash, text}}`, run `validate` again. English-only gives one `th-missing` warning.
6. `render`, then open the HTML and look at it (both tabs, both languages).

## Files

- `signoff.md`: schema and rules.
- `templates/`: `_page.html` (shell with the tab bar and the image viewer), `signoff.html` (tab content and parts), `signoff.css`, `signoff.js` (print disclosure expansion).
- `examples/sample-signoff/`: a valid fixture with Thai and real media (`signoff.json`, `signoff.th.json`, `media/`).
- UI strings are the `so_*` keys in `shared/i18n/{en,th}.json`.
