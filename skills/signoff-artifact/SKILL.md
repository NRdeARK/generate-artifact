---
name: signoff-artifact
description: Validate and render a dev-flow sign-off (`signoff.json`, schema `signoff/1`) into one self-contained EN/TH HTML page with three tabs - Overview (what changed in each repo, in plain words, plus deferred items), Use cases & E2E walkthroughs (every scenario with screenshots, flow diagrams and request/response traces) and the five review lenses as sub-tabs. For finished work only. Use only when asked for a sign-off page/artifact, or when the dev-flow Sign-off stage needs `signoff.json` checked or rendered, or on /signoff-artifact. Not for solution or intent pages (use solution-artifact).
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

1. Read `signoff.md` for the schema, the enums and the rules.
2. Write `signoff.json` from the evidence you have. Do not invent results. Explain each repo in plain language (what it can do now), not as commits. Walk every use case through its scenarios (good, bad, edge) and show what the user saw (screenshots for UI) and what flowed behind the scenes (a flow diagram and a step-by-step trace for API / MCP / CLI work).
3. Put the screenshots and diagrams next to `signoff.json` (workspace-relative `.png`, `.jpg`, `.webp`, `.svg`; 3 MB each).
4. `validate --strict`. Fix every error. Read every warning; ship a warning only on purpose, and log why.
5. Thai (optional): run `i18n-diff`, write the Thai into `<stem>.th.json` as `{key: {source_hash, text}}`, run `validate` again. English-only gives one `th-missing` warning.
6. `render`, then open the HTML and look at it (all three tabs, all five lenses, both languages).

## Files

- `signoff.md`: schema and rules.
- `templates/`: `_page.html` (shell with the tab bar and the image viewer), `signoff.html` (tab content and parts), `signoff.css`, `signoff.js` (lens sub-tabs).
- `examples/sample-signoff/`: a valid fixture with Thai and real media (`signoff.json`, `signoff.th.json`, `media/`).
- UI strings are the `so_*` keys in `shared/i18n/{en,th}.json`.
