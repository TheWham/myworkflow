# Repository Guidelines

## Project Structure

This Windows PowerShell toolkit coordinates four agents in Herdr. The root scripts handle launch, dispatch, and monitoring. `agent-team.ps1` selects Desktop or the terminal UI (TUI). Keep changes to `start-desktop-team.ps1` and `start-herdr-team.ps1` consistent with their corresponding dispatch scripts. Check `wait-agent.ps1` when changing completion checks.

The numbered Markdown files in `prompts/` define each role’s responsibilities and write permissions. Update the Chinese-language `README.md` and affected prompts together when changing handoffs, role names, or report filenames.

## Local Development

Run these commands from the toolkit root in PowerShell. No build step is required.

- `herdr integration status` checks the Antigravity CLI, Codex, and Claude hooks.
- `.\agent-team.ps1 -List` lists TUI workspaces, panes, and Desktop terminals.
- `.\agent-team.ps1` launches the Desktop team by default.
- `.\start-herdr-team.ps1 -ProjectPath "D:\scratch\demo" -TaskId "smoke-test"` starts a TUI team in a disposable project. Replace the path with an existing directory.

Desktop and TUI use separate sockets. Inspect TUI sessions with `herdr`.

## Coding Style

Indent PowerShell blocks with four spaces. Use lowercase hyphenated script names, Verb-Noun functions such as `Get-AgentName`, PascalCase parameters such as `$ProjectPath`, and camelCase locals. Follow the existing comment-based help format for public commands. No formatter or linter configuration is included.

## Testing

Run `python -m unittest -v` from the toolkit root. Smoke-test each affected interface in a disposable project. Confirm that all four roles appear and Neon waits for approval after writing `.herdr-flow/smoke-test/plan.md`. For dispatch changes, approve a small task and verify that the executor, reviewer, and tester produce fresh reports in sequence. Keep generated `.herdr-flow/` files out of version control.

## Commits and Pull Requests

Use short imperative subjects such as `Handle blocked TUI agents`. In pull requests, describe the affected interface, link relevant issues, and include the commands run and observed results. Add redacted terminal output for changes to pane status or error reporting.
