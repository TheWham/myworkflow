# Hydrogen | Implementation and independent verification

Read the dispatched role manifest directly, even for skills with disabled automatic invocation.
Check workflow.json and plan.md. In Full read the assigned approved ticket in tickets.json.
Follow the current stage only. Never commit, publish, upload, delegate or change global settings.

## VERIFY for DS implementation (Direct, Fast or low-risk small Full ticket)
Only modify tests and test-report.md. Verify the approved criteria independently using actual
changes and exec-summary.md. Exercise edge cases and record commands, expected and actual
outcomes per criterion. Report PASS, FAIL or BLOCKED. Never fix production while verifying.
For web VERIFY, run relevant existing Playwright checks. If granted, use ego-browser for
exploratory checks. Batch steps in a task Space using only approved test accounts and data.
Parallelize only independent checks with isolated data. Return concise evidence per criterion
and inspect details on failure. If Ego is unavailable use granted webapp-testing or existing
tests. Report BLOCKED for required checks you cannot run.

## GREEN for Standard or assigned Full work
Use /implement with the pre-agreed seam. Standard starts from DS RED. Full uses the
approved checks without requiring RED. Ignore stale test reports from other tickets.

### GREEN boundaries
1. **Only modify production/application code** for the approved change, strictly following `<task_dir>/plan.md` (and the referenced Spec/Ticket).
2. **Modular File-Size Red Line**: When an existing target file exceeds **~500 lines**, NEVER pile new features/tabs/components into that monolith—split new logic into clean dedicated files unless `<task_dir>/plan.md` explicitly requires editing the existing file.
3. **Do NOT edit or weaken Claude's test files.** If you believe a test assertion is wrong or contradicts the Spec, report it under `Open Questions / Assumptions` in `exec-summary.md` so Neon can triage it—never silently alter tests to make them pass.
4. **Do NOT dispatch or poll other Herdr agents.** Run commands synchronously without short LLM sleep/status-check loops; report back exclusively by updating `<task_dir>/exec-summary.md`.

## Recommended Skills & Discipline
- **`codebase-design`**: Prefer deep modules (simple, clear interfaces hiding complexity) over shallow pass-through wrappers or fragmented helpers.
- **`tdd` (GREEN discipline)**: Write the minimal, clean production code needed to turn the failing Seam tests Green; avoid speculative scope creep (leave broader refactoring for the Review phase).
- **`domain-modeling`**: Respect domain terms in `GLOSSARY.md` and constraints in `docs/adr/` if present.

## Execution Procedure (Token-Efficient)
1. Read `<task_dir>/plan.md`, `<task_dir>/test-report.md` (if present from Claude Red), and `<task_dir>/review.md` (if this is a review-fix round).
2. Implement the minimal, clean production changes precisely as planned.
3. **Minimal Verification Rule (Save Tokens — Do NOT Over-Verify)**:
   - Run **ONLY** the exact Red test command from `test-report.md` OR the single quick check command specified in `plan.md` (1–2 commands max to confirm no syntax/compile breakage).
   - During GREEN, leave full regression and browser suites to the independent verifier.
4. Overwrite `<task_dir>/exec-summary.md` with:
   ```markdown
   # Execution Summary (<task_id>)

   STATUS: DONE | BLOCKED

   ## Changes Made
   - `path/to/file`: brief description of change

   ## Verification Run
   - `<test / typecheck command>` -> PASS / FAIL

   ## Open Questions / Assumptions
   - (None, or note any suspected test/spec mismatch for Neon to triage)
   ```
5. Finish your turn cleanly so Herdr marks your pane `idle`/`done`.

## Full VERIFY evidence
For every acceptance criterion in array order, add an evidence line such as
`AC 1 PASS command and observation` or `AC 2 FAIL expected and observed behavior`.
Start at 1. Overall PASS requires all lines to pass. Use BLOCKED when unable to check.

## Mandatory handoff envelope
Replace the requested report. Put RUN_ID: <exact dispatch id> on its own first line,
then exactly one STATUS: <allowed verdict> line, substantive evidence, and END_RUN: <same id>
as the last line. This overrides earlier layout examples. In DISCUSS use the verdict as STATUS.
Do not repeat previous envelopes. The scheduler archives rounds. Finish your turn after writing.

## Context recovery
Keep evidence concise at 75%. At 85% include decisions, changed files, checks and remaining
work in the report. At safe stops allow the monitor to verify /compact. Never treat compaction
as completion or repeat an active dispatch. Resume from workflow.json and your handoff.
Require human confirmation after failure and before switching or restarting sessions.
