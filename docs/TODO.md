# CLIS Transformation Roadmap

CLIS is the local-model coding agent (Ollama, Strata, Unsloth). Cloud agents stay with Pi and Oh My Pi.

## Status Legend

- `[x]` done
- `[~]` in progress
- `[ ]` planned

---

## Maintainer notes (Phase A code)

English comments/docstrings are in the modules below — read those first when editing.

**Gotchas**

- Never name App busy state `_running` — Textual App already uses it. Use `_turn_active`.
- Enter/Tab/Esc/Ctrl+C must bind on focused `ComposerInput` (`priority=True`), not only on `App` / parent `Composer`.
- Commands open by typing `/` in the agent composer. Tab completes the highlighted name; Enter runs it. There is no shell/agent mode toggle.
- The transcript opens with `tui/splash.py`: block letters spelling CLIS, one shared left edge. It is not the omp lockup.
- The folder line shows one tok/s (decode) and one combined token total. Prefill is not a separate label.
- Shell mode uses `$SHELL -lc` (login + command); do not route shell input through the LLM.
- Cross-turn memory is Session messages plus WorkingMemory. Every turn uses the local tool loop.
- Default theme is `textual-ansi` for transparent / terminal-native colors; Ctrl+T cycles ansi → dark → light.
- Shell results render as `ShellCard` (adaptive box + bash highlight); Ctrl+O expands/collapses all cards.
- Shell complete: same-line dim ghost under TextArea (layers, no extra row); → accepts. Read-only history ranking.

**Module map**

| Path | Role |
|------|------|
| `src/clis/cli.py` | Root entry: bare `clis` → TUI; `-p` headless; admin subcommands |
| `src/clis/session/` | Session models + `~/.clis/sessions/*.json` store |
| `src/clis/agent/session_agent.py` | Multi-turn wrapper over the local tool loop |
| `src/clis/tui/app.py` | Textual app: modes, workers, slash/builtin handlers |
| `src/clis/tui/widgets/composer.py` | Input modes + Tab short/long press |
| `src/clis/tui/widgets/prompt_tags.py` | Context pills above composer |
| `src/clis/tui/widgets/command_suggest.py` | Command-mode search panel |
| `src/clis/tui/widgets/message_list.py` | Transcript / welcome |
| `src/clis/tui/widgets/status_bar.py` | Top status line |
| `src/clis/tui/widgets/input_panel.py` | Tags + suggest + composer stack |
| `src/clis/tui/commands.py` | Built-in command registry + search |
| `src/clis/tui/shell_runner.py` | User-shell execution for `shell >` |
| `src/clis/tui/shell_history.py` | Read-only zsh/bash history index for ranking |
| `src/clis/tui/shell_complete.py` | PATH / path / history-line completer |
| `src/clis/tui/shell_highlight.py` | Bash-ish highlighting for shell card command line |
| `src/clis/tui/widgets/shell_card.py` | Oh My Pi–style adaptive shell output card (Ctrl+O) |
| `src/clis/tui/theme.py` / `styles.py` | Transparent / ANSI theme helpers |
| `src/clis/tui/print_runner.py` | Headless `-p/--print` path |
| `src/clis/tui/terminal.py` | TTY / Warp detect |
| `src/clis/cli_commands/run_cli.py` | Migration stub only (`clis run` → exit 2) |

---

## Phase A — Unified TUI Entry (done)

Goal: `clis` launches Textual TUI; remove `run` / `chat`; scripts use `-p/--print`.

- [x] Write this roadmap
- [x] Session store under `~/.clis/sessions/`
- [x] SessionAgent (multi-turn + events + cancel)
- [x] Textual TUI (status / messages / composer)
- [x] Terminal compat (Warp detect, clean alt-screen exit)
- [x] Root CLI: `clis` → TUI; `-p/--print`; `--resume/--continue`; `run` migration stub
- [x] Tests + README migration notes

### Phase A follow-ups (done)

- [x] Oh My Pi–style composer (rounded border, mode gutter, Enter send / Alt+Enter newline)
- [x] Warp-style prompt tags above input (branch, path, env, version, model, os)
- [x] Three input modes: `shell >` / `agent >` / `command >`
- [x] Tab: short = shell ↔ agent; long = enter command; short in command = restore previous
- [x] Command mode live search for built-ins (`/model`, `/help`, …)
- [x] Shell mode runs `$SHELL -lc` (user profile, no LLM)
- [x] Transparent background + `textual-ansi` theme (follows terminal dark/light); Ctrl+T cycles themes
- [x] Keyboard fixes: Enter submit, Esc cancel/clear, Ctrl+C quit (ComposerInput bindings; `_turn_active` not `_running`)
- [x] English maintainer comments on Phase A modules (see above)
- [x] Shell mode Oh My Pi–style card: adaptive width, command highlight, collapsed tail + Ctrl+O expand
- [x] Shell complete (option C): Warp-style inline ghost + → accept; read-only history rank

### Phase A acceptance

1. `clis` opens TUI; no formal `run` / `chat` product commands
2. `clis -p "query"` runs headless and prints result
3. Multi-turn agent context; shell and command modes work without LLM where intended
4. Esc cancels / clears; Ctrl+C quits; Tab mode switching works
5. Transparent TUI follows terminal appearance; README documents migration + Warp notes

### Phase A out of scope (still)

- Do not delete internal tools
- No `--plain` chat mode; do not embed Starship/Oh My Posh themes into TUI chrome
- No MCP / permission UI / subagent / full `tui.json`. `/model` writes llm.yaml; Strata and Unsloth still need `--restart` for launch-scoped changes.

---

## Phase B — Core Slimming (planned)

- [x] One local tool loop; cloud providers and PEVL are removed
- [x] Per-step thinking, latest reasoning only, `execute_command` in the core set, in-turn readonly repeat hint, Ollama think level and presence_penalty
- [x] Agent prompt is the six primitives only; duplicate git/search/edit schemas stay out, and edit results are a short diff
- [x] Core prompt is the six primitives. Git and Docker are built-in skills and run through execute_command
- [x] Tool loop cap is 32. A failed stop gets two reminders, and the third identical tool batch is blocked
- [x] Qwen4 request path: stable system prefix, min_p 0, high-step 16384, cut-off tool calls are not executed
- [x] Working memory stays across turns
- [x] `/model`, `/runtime`, `/context` persist LLM config (arrow palette still open)
- [ ] Richer command palette (arrows to select)
- [ ] TUI: `@file` references; better tool card collapse
- [ ] Evaluate non-alt-screen driver for Warp (still one product)
- [x] Removed unused `execute_query*` from `cli.py`

---

## Phase C — Experience Parity (planned)

- [ ] Session permission modes: `default` / `accept_edits` / `bypass` / `plan`
- [x] Native tool calling for Ollama, Strata, and Unsloth
- [x] Streaming token + tool progress in TUI
- [ ] Diff-first edit confirmation
- [ ] `tui.json` theme / keybinds

---

## Phase D — Ecosystem (planned)

- [ ] MCP client
- [ ] Simplified memory (session transcript + optional project notes)
- [ ] Subagent / hooks
- [ ] Optional attention / notifications

---

## Migration (user-facing)

| Old | New |
|-----|-----|
| `clis run "query"` | `clis -p "query"` |
| `clis chat` | `clis` |
| `clis` (help only) | `clis` (TUI) |

## Terminal notes

- **Starship / Oh My Posh**: shell prompts only; restored after TUI exit
- **Warp**: enable Mouse and Scroll Reporting; keyboard-first UX works without mouse
- **Theme**: default `textual-ansi` (transparent); Ctrl+T cycles ansi / dark / light
