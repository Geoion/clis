# Changelog

## 0.2.18 (2026-12-29)

- Runtime load no longer waits the full 600s when Strata never becomes ready. A launch that exits, a live server with an empty `/v1/models` list, or a stopped engine fails with the observed HTTP state instead of a bare timeout. CLIS tries `POST /load` once after an engine stop.
- Launch stdout and stderr go to `~/.clis/logs/runtime/<provider>-launch.log`. The TUI and `clis -p` show the load stage, elapsed seconds, and the latest log line. A failed start prints those log paths and `clis runtime status`, `clis runtime apply --restart`, or `clis doctor`.
- The native walk cache also checks directory entry names, so a newly created file is listed even when the directory mtime does not change.

## 0.2.17 (2026-12-26)

- Each turn appends a JSONL run log under `~/.clis/logs/runs/<session_id>.jsonl` with model tokens, duration, tool results, retries, permission decisions, and the turn outcome. `CLIS_RUN_LOG=0` disables it. Log write failures do not stop the turn.
- Optional wall-clock and token caps stop an unfinished turn. `done.meta.outcome` is `completed`, `step_cap`, `wall_clock`, or `token_budget`. `clis -p` exits 3 when the turn is incomplete.
- `clis -p --permission full|workspace|readonly` sets the headless permission tier. The default stays `full`. A failed blacklist check now refuses the command.
- After a successful `edit_file` or `write_file` that changes a file, CLIS appends new syntax, JSON, and error-level linter findings to that same tool result. Tests stay off unless `.clis/sensor.yaml` or `CLIS_SENSOR_TEST` sets a command. `CLIS_SENSOR=0` turns the checker off.

## 0.2.16 (2026-12-24)

- `clis doctor` and TUI `/doctor` print an observe-only runtime memory section: RAM, compressed memory, swap, and each runtime's pid list, RSS, and physical footprint. `/doctor memory off` hides that section for the current TUI session. CLIS does not limit those processes.
- Optional launch settings stay unset by default: `/load-mode`, `/cache-k`, `/cache-v`, `/ple`, and `/mtp`. Saving writes `llm.yaml`. `--restart` relaunches only the runtime.

## 0.2.15 (2026-12-23)

- The top status bar is gone. Wait progress, the spinner, and elapsed seconds stay on the line above the composer, after the file path.
- While a reply is writing, scrolling up holds that place in the transcript. Scroll back to the bottom to follow the live end again.

## 0.2.14 (2026-12-23)

- The status bar is two rows tall, so the wait phrase paints above the bottom rule. On a narrow terminal the path shrinks first and the wait stays visible. The same wait phrase also appears after the file path above the composer.
- Drag across the transcript to select text, then copy with Cmd+C or Ctrl+C. A composer selection copies the same way. Wide characters use terminal cell columns.
- On macOS the TUI sets the Dock icon to a CLIS mark, because Homebrew and python.org launch `clis` through `Python.app`.

## 0.2.13 (2026-12-23)

- Sessions keep a short task state: goal, later constraints, todos, files written, and facts from tool results. Compaction and `--resume` put that state back into the prompt. `clis memory` reads the live notes under `~/.clis/task_memory/`.

## 0.2.12 (2026-12-22)

- After Enter, the status bar names the current wait: starting, loading the runtime, preparing runtime, packing, reading, thinking, writing, or the tool name. A spinner and elapsed seconds stay on that line while the wait continues.

## 0.2.11 (2026-12-22)

- The composer line starts with ❯, and an empty composer reads ❯ / for commands. The slash selector draft uses the same marker.
- A sent user message keeps a ❯ marker on a filled bar, so it stays separate from the assistant reply.

## 0.2.10 (2026-12-22)

- Returning to the TUI from another window or tab keeps keys on the composer, or on the selector when it is open. Clicking the transcript leaves that focus in place.

## 0.2.9 (2026-12-22)

- Tool cards highlight shell commands and source, keep spaces when wrapping, and number `read_file` output.
- Permission prompts show a compact diff or the highlighted command, and Allow and Deny stay on screen.

## 0.2.8 (2026-12-22)

- Context packing counts a whole conversation with one native tokenizer batch when that tokenizer is loaded.
- `read_file`, `edit_file`, and `search_replace` use the native extension for large reads, whitespace-aligned matches, and ignore-aware replacements. `CLIS_NATIVE=0` keeps the Python path.
- Definition, reference, codebase, and LSP fallback searches walk files with the same hidden and gitignore rules as `grep` and `list_files`.

## 0.2.7 (2026-12-21)

- Relative filesystem tool paths resolve against the session directory.
- `clis -p` prints the final answer on stdout, keeps draining until the session is saved, and leaves the reading status when a tool call starts.

## 0.2.6 (2026-12-21)

- Opening the TUI or running `clis -p` starts the configured runtime immediately and shows load progress. Ollama also loads the configured model before the first message.
- The TUI status bar and prompt tags keep the model, path, and current state. Version and session id stay on `/version` and `/session`.

## 0.2.5 (2026-12-21)

- llama.cpp is a local provider on port 9931. `clis runtime` can install, upgrade, start, and stop Ollama, Strata, llama.cpp, and Unsloth, and it lists, pulls, and removes models with each runtime's own commands.
- The TUI shows prompt-read progress, asks before writes and shell commands, accepts `@` file mentions, and can cancel a running turn. `/plan` keeps the turn read-only until the plan is confirmed.
- `todo_write` records the current task list. Relative tool paths resolve against the session directory.

## 0.2.4 (2026-12-21)

- Homebrew installs build `clis_native` for this Mac. `clis doctor` reports the native module as loaded. `CLIS_NATIVE=0` still keeps the Python path.
- Repeated `grep` and `list_files` calls in one process reuse the last native walk until a directory modification time changes.
- Context estimates use the running model's tokenizer when that tokenizer can be read. The character estimate remains the fallback.

## 0.2.3 (2026-12-21)

- Strata chat uses the id the server reports. Launch keeps the family and the short model size, and the saved context window is the one Strata starts with.
- Native packing accepts the dict messages CLIS already sends.
- `list_files` and `grep` skip hidden paths, gitignore rules, symlinks, and dependency directories. Long listings are capped. The Python fallback follows the same rules when the native module is absent.

## 0.2.2 (2026-12-20)

- Typing `/` replaces the composer with a selector. Filter, arrows, Enter, and Esc stay in the selector. Command results stay there too, and the transcript only shows the conversation.
- `/settings` changes the runtime, model, thinking level, thinking visibility, temperature, context size, Strata KV type, and port.
- `/tree` moves within the current session. Choosing a user message puts that text back in the composer, and the next send starts a new branch. The other branch stays in the session file. Older sessions that stored one message list still open.

## 0.2.1 (2026-12-19)

- Slash commands open nested options. `/model` and `/runtime` refresh while the list stays open. `/model`, `/context`, `/kv`, and `/port` can relaunch Strata or Unsloth.
- Keys: Ctrl+C clears the draft, then quits. Ctrl+D quits. Ctrl+T hides thinking. Shift+Tab cycles effort. Alt+T cycles the theme. PageUp and PageDown scroll the transcript.
- Reasoning effort stays at the configured level for a whole turn, so Qwen does not rewrite the prompt start between tool steps. Strata pins the tool prefix. Later steps no longer rewrite the first user message or drop older thinking traces.

## 0.2.0 (2026-12-12)

- Local models only: Ollama, Strata, and Unsloth. Cloud providers are no longer called.
- `clis` opens the Textual TUI. `clis -p` is the headless path. `clis run` remains a migration stub.
- The agent uses six tools: `read_file`, `grep`, `list_files`, `edit_file`, `write_file`, `execute_command`. Git and Docker are skills.
- Native search and context packing (`clis_native`), with a Python fallback. `clis update` installs or upgrades from Homebrew.

Releases before 0.2.0 called cloud APIs (including DeepSeek) and used PEVL. That path is gone.

## 0.1.1 (2026-04-30)

- DeepSeek V4 model ids, `thinking_mode`, and per-model cost estimates.
- PEVL phases defaulted to `deepseek-v4-flash`.
- Context observation limits scaled with the model window.

## 0.1.0

- Initial release.
