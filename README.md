# CLIS

Local coding agent for Ollama, Strata, and Unsloth.

[![Python Version](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green)](LICENSE)
[![Version](https://img.shields.io/badge/version-0.2.4-orange)](CHANGELOG.md)

CLIS runs against a local LLM on this machine: Ollama, Strata, or Unsloth.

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
# Looks for ollama, strata, and unsloth on PATH.
# Lists models already loaded by a running server. Nothing is launched.
clis init

clis init --provider ollama
clis init --provider strata
clis init --provider unsloth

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
```

### TUI

The composer stays on the agent. On open, CLIS is drawn one letter at a time, then the version. Type `/` to replace the composer with the command selector. Command results stay in the selector. The transcript only shows the conversation. The background is transparent and defaults to `textual-ansi`, so it follows the terminal appearance.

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
| Cancel turn | Esc, once the selector is closed |
| Clear the draft | Ctrl+C |
| Quit | Ctrl+D, or Ctrl+C again when the draft is empty. `/exit` |
| Hide thinking | Ctrl+T toggles `model.hide_thinking` |
| Thinking level | Shift+Tab cycles off / low / medium / high |
| Scroll the transcript | PageUp / PageDown |
| Theme | Alt+T cycles `textual-ansi` / dark / light |

Slash commands:

| Command | What it does |
|---------|----------------|
| `/model` | Show or set the model name |
| `/runtime` | `ollama`, `strata`, or `unsloth` |
| `/context` | Set the context size, for example `256k`. Add `--restart` to relaunch Strata or Unsloth |
| `/kv` | Strata `--kv`: `q4_0`, `int8`, `k8v4`, `fp16` |
| `/port` | Local runtime port |
| `/apply` | Show or run the launch command. `--restart` relaunches |
| `/effort`, `/thinking` | Thinking level: `off`, `low`, `medium`, `high` |
| `/config` | `list`, `get <key>`, `set <key> <value>` on `~/.clis/config/llm.yaml` |
| `/settings` | Change runtime, model, thinking, temperature, context, KV, or port |
| `/tree` | Move to an earlier point in this session and keep the other branch |
| `/session`, `/new`, `/resume` | Current session, a new session, or resume by id |
| `/clear` | Clear the message view |
| `/doctor`, `/version`, `/help` | Health check, version, command list |
| `/exit` | Quit |

Choosing `/model` or `/runtime` refreshes that list while the selector stays open. Ollama, Strata, and Unsloth are read from the server that is already running. A failed refresh keeps the previous list. `/model`, `/context`, `/kv`, and `/port` ask whether to relaunch when the runtime is Strata or Unsloth. A finished setting updates the status bar. `/help`, `/version`, `/session`, `/doctor`, and `/config list` show their text in the selector until Esc.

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
clis skill list
clis skill create "skill-name"
clis memory list
clis memory similar "query"
```

`clis skill` also has `edit`, `validate`, `test`, and `install`. `clis memory` also has `show`, `stats`, and `cleanup`.

Sessions are stored under `~/.clis/sessions/`. Each session keeps a task note that is sent with later turns in that session. `clis memory` searches older task records. It does not replace the session transcript.

## Tools

The model sees six tools:

- `read_file`
- `grep`
- `list_files`
- `edit_file`
- `write_file`
- `execute_command`

Git and Docker are not separate tools. If the query mentions them, the matching skill in `skills/git.md` or `skills/docker.md` is appended, and the model uses `execute_command`. Other markdown skills can be added with `clis skill`.

`execute_command` runs the shell command directly. The TUI does not ask for confirmation, and the blacklist / risk score in `~/.clis/config/safety.yaml` is not applied on this path. Read the command in the transcript before you rely on the result.

## Configuration

```bash
ollama pull qwen4
clis init --provider ollama
```

Strata and Unsloth:

```bash
clis init --provider strata
clis init --provider unsloth
```

Context size is in `~/.clis/config/llm.yaml`, or `/context 256k` in the TUI. A launch-scoped change relaunches the server only after `--restart`.

```yaml
provider: ollama
model:
  name: qwen4
  context:
    window_size: 262144
    desired_window: 262144
```

Long sessions compact older history: tool output is shortened first, and older turns can be summarized when that is still over the window. Context estimates use the running model's tokenizer when that tokenizer can be read, and the character estimate otherwise. `grep`, `list_files`, and that packing use the `clis_native` extension when it is installed. Repeated listings in one process reuse the last walk until a directory changes. `CLIS_NATIVE=0` keeps the Python path. `clis doctor` prints which one is active.

`clis --debug` or `CLIS_TIMING=1` prints startup time and per-turn pack, model, and tool time.

## License

Apache License 2.0. See [LICENSE](LICENSE).

## Links

- Issues: https://github.com/Geoion/clis/issues
- Changelog: [CHANGELOG.md](CHANGELOG.md)
- Documentation: https://github.com/Geoion/clis#readme
