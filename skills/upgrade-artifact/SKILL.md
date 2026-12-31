---
name: upgrade-artifact
description: Build ONE living EN/TH HTML page for goal-first work on something that already exists - upgrades, migrations, version bumps, making a system, tool, process or cost better. Six tabs - goal, current state (deep, evidence-checked architecture and surroundings), what changes, work, rehearsals (many comparable rounds with timings), deploy plan (before / during / after, rollback). Use when the user asks for an upgrade artifact, upgrade page, migration plan page or rehearsal results page, wants to go from a current state to a goal where the result is not a new app feature, or invokes /upgrade-artifact. For designing app features use solution-artifact; for a report or dashboard use page-artifact.
---

# upgrade-artifact

One page, same look as the solution artifact. Field reference: `upgrade.md` next to this file; read it before drafting. Working example: `examples/sample-upgrade/docs/upgrade/postgres-17/`.

Script: `scripts/upgrade_sync.py` (`validate`, `render`, `approve`, `stamp`, `i18n-diff`). Clock: `../solution-artifact/shared/timing.py`. Both paths are relative to this file; you work in the user's project, so call them by their full path. Python 3.9+, stdlib only, no network.

## Where data lives
`docs/upgrade/<slug>/` in the project repo: `goal.json`, `current.json`, `gap.json`, `work.json`, `rehearsals/plan.json`, `rehearsals/NN.json` (one per round), `deploy.json`, `diagrams/*.svg`, `i18n/th.json`, `progress.json`, `timing.json`, `artifacts.json`.

## Stage loop
Stages, in order: `goal`, `current`, `gap`, `work`, `rehearsal`, `deploy`. One at a time, and stop for the user after each. Run all without pausing only when the user explicitly asks; then set `"mode": "auto"` in `progress.json`, still pausing if a critical fact is unverified.

1. `timing.py start <dir> <stage>` before any work on it, reading included. `validate` and `render` refuse a page with no time recorded (`not-timed`).
2. Investigate, then write the stage's English data file. A goal that is not an amount uses a `state` or `level` measure (`upgrade.md`), never a made-up number. Diagrams come from the `diagram-design` skill; never hand-draw a placeholder.
3. `i18n-diff`, translate only what it lists into `i18n/th.json`. Write the Thai the way a colleague would say it out loud, not word for word: each title must make sense on its own to someone who has not read the rest.
4. `validate`. Fix every ERROR by finding out the answer, never by inventing one. Tell the user about warnings you leave.
5. Commit the stage data, `render`, publish with an adapter from `../solution-artifact/adapters/` (use its publish steps with this skill's `render`; `--fonts google` for claude-ai) and record it in `artifacts.json`.
6. `timing.py wait <dir> <stage>`. Reply with the link and a short summary, then stop.
7. When the user approves in chat: `upgrade_sync.py approve <dir> <stage>` (this also stops the clock) and commit it. If they ask for changes: `timing.py start` again and go back to 2.

Resume: the next stage is the first one not in `progress.json` `approved`. If its data exists, finish its loop; do not redraft.

## Current state: the stage that must not be wrong
Every later page builds on it, so the format forces the work and the page shows what was not checked.

1. **List the parts**: everything that takes part in the goal, including tools, processes and people. Follow each connection outwards until you reach something the goal cannot affect.
2. **Look at every area of every part**: version, config, capacity, data, interfaces, access, operations, cost. For each, record a fact, record an `unknown` with how to find out, or mark it `not_applicable` with a reason. `validate` rejects silence.
3. **Go and look**: run the command, open the file, read the console. Paste the output as evidence. A document or a person can be out of date, so those facts stay `assumed` until checked against the real thing.
4. **Mark as `critical`** each fact that would change the plan if it were wrong: versions, sizes, compatibility, backups, who depends on it.
5. **Check the nine surroundings**, even when the answer is "looked, nothing applies" (say where you looked).
6. **Open the arrows that matter.** For each connection where a mistake would break the plan, mark it `critical` and list each thing that goes through it by name, when it happens, what it depends on and what happens when it fails (`depends_on` in `upgrade.md`). If it sends several different things to people or other systems, that is usually one of them. Give every other connection one sentence; more detail there only hides the important ones. Then place every part on the clickable `map` and write each critical fact in everyday words (`plain`): the reader picks a box or an arrow and reads about it right under the map, so nobody has to scroll or guess where it sits. The architecture diagram stays above it as the overview.
7. **Try to prove yourself wrong** before showing it: compare config with the running system, look for callers nobody mentioned, and check one level past each edge of the diagram.
8. Tell the user in chat which facts are assumed or unknown, critical ones first. Only the user can accept a critical unverified fact; record their words in `accepted`.

No totals such as "31 of 32 checked", on the page or in chat: they only count what someone thought to look at, and nobody acts on them. Name the open points instead.

The page shows no approval status: a later tab being there already says the earlier ones are settled. Approval lives in `progress.json` and the chat.

If an approved page changes later, show the user the change and get it approved again; later stages cannot be approved until then.

Never mark a fact `verified` without having run the check yourself in this work. Never write evidence from memory. Replace secrets with `***`.

## Rehearsals
- Each round is a new file. Never edit or overwrite an earlier round, including failed ones.
- Use the deploy step ids, so before the first round write `deploy.json` with `"draft": true` and just the steps (`id`, `do`, `command`), including the rollback steps you will rehearse. Remove `draft` when you write the full plan in the deploy stage.
- Right after each round run `upgrade_sync.py stamp <dir> NN.json`. It ties the results to the plan as it was run; if a step is edited later the page says so and it must be rehearsed again. Never stamp a round after changing the plan.
- Record measured seconds only. Leave `seconds` out when it was not timed.
- The page works out readiness itself: every step passed a `full` round as written now, every rollback step passed a `rollback` round, no open problems. There is no field to declare it.
- Rehearse going back too (`kind: rollback`).
- A rehearsal that touches a shared or paid environment needs the user's go-ahead first.

## After the upgrade
Measure every goal again with the `after` steps and tell the user the result against the target.

## Sharing
The page holds versions, configuration and access details. Before the user shares it, remind them to check for secrets and internal names. Never change sharing settings.
