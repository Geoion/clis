# CLIS

Local coding agent for Ollama, Strata, Unsloth, and llama.cpp.

[![Python Version](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green)](LICENSE)
[![Version](https://img.shields.io/badge/version-0.2.18-orange)](CHANGELOG.md)

CLIS runs against a local LLM on this machine: Ollama, Strata, Unsloth, or llama.cpp.

`clis` opens a Textual TUI. `clis -p "query"` runs one headless turn for scripts. `--resume` and `--continue` reopen a session. Git and Docker are markdown skills; the model runs them with a shell command.

---

## Install

Homebrew:

```bash
brew install geoion/tap/clis
clis update
```

The formula is [`clis`](https://github.com/Geoion/homebrew-tap) in the `geoion/tap` tap. The install builds the `clis_native` extension for this Mac. `clis update` taps that repo, runs `brew update`, then `brew upgrade geoion/tap/clis`. If the formula is missing, it runs `brew install geoion/tap/clis`. Set `CLIS_BREW_FORMULA` when the token is different.

A git checkout uses the debug installer. It creates `.venv`, runs `pip install -e ".[dev]"`, then builds the native extension. Rust (`cargo`) is required for that build. Without `cargo`, the script exits after the editable install.

```bash
git clone https://github.com/Geoion/clis.git
cd clis
scripts/dev-install.sh
.venv/bin/clis
```

## First run

```bash
# Looks for ollama, strata, unsloth, and llama-server on PATH.
# Lists models already loaded by a running server. Nothing is launched.
# If Ollama or llama.cpp is missing, init asks whether to install it.
clis init

clis init --provider ollama
clis init --provider strata
clis init --provider unsloth
clis init --provider llamacpp

clis
clis --continue
clis --resume <session_id>
clis -p "list Python files in src"
```

`clis run "…"` is a migration stub (exit 2). Use `clis -p "…"`. There is no `clis chat`.

## Usage

```bash
clis -p "show git status"
clis -p "commit the modified files"
clis -p "list running containers"
clis -p "find TODOs in Python files"
clis -p --max-seconds 120 --max-tokens 200000 "fix the failing test"
clis -p --permission workspace "run the unit tests"
clis -p --permission readonly "summarize this repository"
```

A headless turn still stops at 32 model steps. Wall-clock and token caps stay off unless `llm.yaml` `budget.max_wall_seconds` / `budget.max_total_tokens`, `CLIS_MAX_SECONDS` / `CLIS_MAX_TOKENS`, or the `-p` flags set a positive limit. The token cap counts prompt plus completion tokens. The wall clock starts after runtime load, when packing begins. Hitting the step cap, wall clock, or token cap prints an incomplete report, leaves the task note active, and `clis -p` exits 3. Exit 0 is success, 1 is an error, 2 is the `clis run` stub, and 130 is cancel. If the model finishes while todos remain open, the reply notes those todos and the turn still counts as completed.

`clis -p` defaults to `--permission full`, which keeps the current headless behavior: writes and shell commands run without a confirmation prompt. Scripts and scheduled tasks can opt into a tighter tier. `--permission workspace` allows writes inside the session directory and refuses writes outside it, plus obvious privilege, network, and redirect-out commands. `--permission readonly` refuses file writes and allows only inspected read-only commands. These shell checks are best-effort and are not a sandbox. `--permission`, `--max-seconds`, and `--max-tokens` can be combined on the same `clis -p` run.

### TUI

The composer stays on the agent. On open, CLIS is drawn one letter at a time, then the version. Runtime load starts as soon as the config is read, so it overlaps TUI startup. If the local runtime is still loading, the line above the composer shows that progress. After Enter, that line names the current wait after the file path: starting, loading the runtime, preparing runtime, packing, reading, thinking, writing, or the tool name. A spinner and elapsed seconds stay there while the wait continues. Drag across the transcript to select text, then copy with Cmd+C or Ctrl+C. On macOS the Dock shows a CLIS mark while the TUI is open. Type `/` to replace the composer with the command selector. Command results stay in the selector. The transcript only shows the conversation. The composer line starts with ❯, and an empty composer reads ❯ / for commands. A sent user message keeps a ❯ marker on a filled bar, so it stays separate from the assistant reply. Returning from another window or tab keeps keys on the composer, or on the selector when it is open. The background is transparent and defaults to `textual-ansi`, so it follows the terminal appearance.

| Action | How |
|--------|-----|
| Send | Enter |
| Newline | Alt+Enter / Ctrl+J |
| Open commands | Type `/` |
| Move in the selector | ↑↓ |
| Filter the selector | Type while it is open |
| Open the next option | Enter or Tab on a command that has options |
| Run the highlighted value | Enter |
| Back one level | Esc |
| Type a custom value | Choose `other`, type it, then Enter |
| Close the selector | Esc on the first level. The composer comes back empty |
| Cancel turn | Esc, once the selector is closed. Ctrl+C also cancels a running turn |
| Mention a file | Type `@`, then choose a path |
| Copy a selection | Drag in the transcript or composer, then Cmd+C or Ctrl+C |
| Clear the draft | Ctrl+C when no turn is running |
| Quit | Ctrl+D, or Ctrl+C again when the draft is empty. `/exit` |
| Hide thinking | Ctrl+T toggles `model.hide_thinking` |
| Thinking level | Shift+Tab cycles off / low / medium / high |
| Scroll the transcript | PageUp / PageDown. While a reply is writing, scrolling up holds that place. Scroll back to the bottom to follow again |
| Theme | Alt+T cycles `textual-ansi` / dark / light |

Slash commands:

| Command | What it does |
|---------|----------------|
| `/model` | Show or set the model name |
| `/runtime` | Switch `ollama`, `strata`, `unsloth`, or `llamacpp`. Also `install`, `upgrade`, `start`, `stop`, and `models` |
| `/context` | Set the context size, for example `256k`. Add `--restart` to relaunch Strata, Unsloth, or llama.cpp |
| `/kv` | Strata `--kv`: `q4_0`, `int8`, `k8v4`, `fp16` |
| `/load-mode` | llama.cpp or Unsloth `--load-mode`. Unset keeps the runtime default |
| `/cache-k`, `/cache-v` | llama.cpp or Unsloth KV cache type. Ollama `/cache-k` applies only when CLIS starts `ollama serve` |
| `/ple`, `/mtp` | Strata `--ple` and `--mtp`. Unset keeps the runtime default |
| `/port` | Local runtime port |
| `/apply` | Show or run the launch command. `--restart` relaunches |
| `/effort`, `/thinking` | Thinking level: `off`, `low`, `medium`, `high` |
| `/config` | `list`, `get <key>`, `set <key> <value>` on `~/.clis/config/llm.yaml` |
| `/settings` | Change runtime, model, thinking, temperature, context, KV, load mode, cache type, PLE, MTP, or port |
| `/tree` | Move to an earlier point in this session and keep the other branch |
| `/session`, `/new`, `/resume` | Current session, a new session, or resume by id |
| `/clear` | Clear the message view |
| `/compact` | Compact older history now |
| `/plan` | Plan mode: read only until you confirm the plan or run `/plan off` |
| `/doctor` | Runtime memory in the selector. `/doctor memory on` shows it, `/doctor memory off` hides it for this session |
| `/version`, `/help` | Version and command list |
| `/exit` | Quit |

Choosing `/model` or `/runtime` refreshes that list while the selector stays open. `/model` reads the current runtime's own model list. A failed refresh keeps the previous list. `/model`, `/context`, `/kv`, `/load-mode`, `/cache-k`, `/cache-v`, `/ple`, `/mtp`, and `/port` ask whether to relaunch when the runtime is Strata, Unsloth, or llama.cpp. A finished setting updates the line above the composer. `/help`, `/version`, `/session`, `/doctor`, `/config list`, and runtime actions show their text in the selector until Esc.

`/tree` marks the current path. Choosing a user message puts that text back in the composer, and the next send starts a new branch. Choosing an assistant message or a tool result continues from that point. The other branch stays in the session file.

`model.reasoning_effort` is the thinking switch. `model.hide_thinking` only hides the transcript.

Starship and Oh My Posh prompts come back after you leave the TUI. In Warp, turn on Mouse and Scroll Reporting for mouse and scroll. Keyboard shortcuts work without it.

## Commands

```bash
clis
clis -p "your query"
clis doctor
clis version
clis config show
clis config list
clis config get <key>
clis config set <key> <value>
clis runtime status
clis runtime plan
clis runtime apply --restart
clis runtime install
clis runtime upgrade
clis runtime start
clis runtime stop
clis runtime models
clis runtime pull <name>
clis runtime rm <name>
clis skill list
clis skill create "skill-name"
clis memory list
clis memory similar "query"
```

`clis skill` also has `edit`, `validate`, `test`, and `install`. `clis memory` also has `show`, `stats`, and `cleanup`.

Memory has five layers. The session transcript stays in `~/.clis/sessions/<id>.json`, and `~/.clis/sessions/index.json` lists id, cwd, title, and open todos so `--continue` and `/resume` do not parse every session file. Each session also keeps a short task state: goal, later constraints, todos, files written, and facts from tool results. The same state is written as a markdown note under `~/.clis/task_memory/`. Working memory keeps a short snapshot of recent files and facts on the session so `--resume` can restore it. An optional `.clis/MEMORY.md` in the workspace is loaded with `AGENTS.md`, `CLAUDE.md`, and `.cursorrules`, with its own character cap. Other sessions stay out of a new conversation unless the query asks to continue earlier work or clearly matches a recent goal in the same workspace; then at most two short records are injected.

Compaction and `--resume` put the short session state back into the prompt on the first step of that turn. Later tool steps in the same turn leave the cached user prefix unchanged. Ordinary later turns still rely on the session transcript. `clis memory list`, `search`, and `similar` read the live notes under `~/.clis/task_memory/`. `clis memory cleanup` archives completed notes after the retention period and keeps failed session notes for `--resume`. The old `.clis_memory` directory is imported when present and is no longer the live write location.

## Tools

The model sees seven tools:

- `read_file`
- `grep`
- `list_files`
- `edit_file`
- `write_file`
- `execute_command`
- `todo_write`

Git and Docker are not separate tools. If the query mentions them, the matching skill in `skills/git.md` or `skills/docker.md` is appended, and the model uses `execute_command`. Other markdown skills in the built-in folder or `~/.clis/skills` are appended when the query matches the skill name. `clis skill` can add more.

After a successful `edit_file` or `write_file` that changes a file, CLIS checks that file and appends only new findings to the same tool result. The default checks are Python syntax, JSON parsing, and error-level linter findings when a project linter is already installed. Style warnings stay out of the prompt. Tests do not run unless `.clis/sensor.yaml` sets `test_command` or `CLIS_SENSOR_TEST` is set. Set `CLIS_SENSOR=0`, or `enabled: false` in `.clis/sensor.yaml`, to turn the checker off. `CLIS_SENSOR_LINTER=0` keeps the cheap syntax checks and skips the linter.

The TUI asks before `write_file`, `edit_file`, and `execute_command`. The prompt shows the command or a short diff, and Allow once, Allow session, or Deny stay on screen. `/settings` can change `permission_mode` to `accept_edits`, `bypass`, or `plan`. Commands that match the blacklist in `~/.clis/config/safety.yaml` fail without asking. If the blacklist check itself fails, the command is refused. `clis -p` still runs without a confirmation prompt unless a tighter `--permission` tier is selected. Tool cards highlight shell commands and source, and keep spaces when a long line wraps.

`read_file` can reopen a compacted tool result with `artifact:<id>`. Relative paths resolve against the session directory.

## Configuration

```bash
ollama pull qwen4
clis init --provider ollama
```

Strata, Unsloth, and llama.cpp:

```bash
clis init --provider strata
clis init --provider unsloth
clis init --provider llamacpp
```

`clis runtime install` prints the install command and asks before running it. On macOS, Ollama and llama.cpp use Homebrew. An existing Ollama.app is left in place. Strata uses `strata install` and `strata update`. Unsloth is not installed by CLIS. `clis runtime stop` only stops a process CLIS started. Model names stay in each runtime's own form: an Ollama tag, a Strata id, or a llama.cpp `user/repo:quant`.

Context size is in `~/.clis/config/llm.yaml`, or `/context 256k` in the TUI. A launch-scoped change relaunches the server only after `--restart`.

```yaml
provider: ollama
model:
  name: qwen4
  context:
    window_size: 262144
    desired_window: 262144
```

Long sessions compact older history: tool output is shortened first, and older turns can be summarized when that is still over the window. The line above the composer shows runtime load, prompt-read progress, packed occupancy, and a short note when history is compacted. Load status names the stage, elapsed seconds, and the latest runtime log line. Launch stdout and stderr go to `~/.clis/logs/runtime/<provider>-launch.log`. A failed start prints the observed HTTP state, the last log lines, those paths, and `clis runtime status`, `clis runtime apply --restart`, or `clis doctor`. `clis -p` starts that load immediately and prints the same progress on stderr. Stdout gets the final answer. The turn keeps running until the session is saved. When a tool call starts, the wait status leaves reading. Relative tool paths resolve against the session directory. Ollama, Strata, Unsloth, and llama.cpp all use this early load. Ollama also loads the configured model before the first message. `/compact` runs that packing immediately. Context estimates use the running model's tokenizer when that tokenizer can be read, and the character estimate otherwise. `grep`, `list_files`, `read_file`, `edit_file`, `search_replace`, and that packing use the `clis_native` extension when it is installed. Repeated listings in one process reuse the last walk until a directory changes. Definition and reference searches skip the same hidden and gitignored paths. `CLIS_NATIVE=0` keeps the Python path. `clis doctor` prints which one is active. It also prints an observe-only runtime memory section: RAM, compressed memory, swap, and each runtime's pid list, RSS, and physical footprint. CLIS does not limit those processes.

`clis --debug` or `CLIS_TIMING=1` prints startup time and per-turn pack, model, and tool time.

Each turn also appends a JSONL run log to `~/.clis/logs/runs/<session_id>.jsonl`. Lines record turn start and end, model calls (prompt and completion tokens, duration, attempt), model retries, tool results, permission decisions, steers, and compaction. File bodies are not written; a command is stored as length plus the first word. `CLIS_RUN_LOG=0` turns the log off. A write error does not stop the turn. The log stays on disk and is not added to the prompt.

## License

Apache License 2.0. See [LICENSE](LICENSE).

## Links

- Issues: https://github.com/Geoion/clis/issues
- Changelog: [CHANGELOG.md](CHANGELOG.md)
- Documentation: https://github.com/Geoion/clis#readme
