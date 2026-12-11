# CLIS - AI-Powered Terminal Assistant

<div align="center">

**Local coding agent for Ollama, Strata, and Unsloth**

[![Python Version](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green)](LICENSE)
[![Version](https://img.shields.io/badge/version-0.2.0-orange)](CHANGELOG.md)

[Quick Start](#-quick-start) • [Usage](#-usage) • [Commands](#-commands) • [Documentation](#-documentation)

</div>

---

## 🎯 What is CLIS?

**CLIS** (Command Line Intelligence System) is a terminal coding agent for a local model on this machine. Cloud APIs stay with Pi and Oh My Pi. CLIS talks to Ollama, Strata, or Unsloth.

- ✅ **Interactive TUI** - Run `clis` to open a full-screen chat UI (Textual)
- ✅ **Headless mode** - `clis -p "query"` for scripts and CI
- ✅ **Session resume** - `--resume` / `--continue` and `/resume` in the TUI
- ✅ **Local runtimes** - `/runtime ollama|strata|unsloth`, `/context 256k`
- ✅ **Native tool calls** - one short system prompt, tool results kept as titled blocks
- ✅ **42 tools** - Editing, search, analysis, git, docker, system
- ✅ **Open Skills System** - Customizable domain knowledge
- ✅ **Cross-platform** - Windows/macOS/Linux (Warp / Starship / Oh My Posh compatible)

---

## 🚀 Quick Start

### Installation

```bash
# Clone repository
git clone https://github.com/Geoion/clis.git
cd clis

# Install (all dependencies will be installed automatically)
pip install -e .
```

### Initialize

```bash
# Looks for ollama, strata, and unsloth on PATH, and lists models
# already loaded by a running server. Nothing is launched.
clis init

# Or choose the local runtime (default is Ollama)
clis init --provider ollama
clis init --provider strata
clis init --provider unsloth
```

### First Command

```bash
# Interactive TUI (default)
clis

# Resume sessions
clis --continue
clis --resume <session_id>

# Headless one-shot (scripts / CI)
clis -p "list all Python files"
clis -p "show my git changes"
```

**Migration:** `clis run "…"` → `clis -p "…"`; there is no `clis chat` — just run `clis`.

---

## 💡 Usage

Open the TUI with `clis`, then type natural language (or use `-p` for one-shot):

### Git Workflow

```bash
clis -p "show git status"
clis -p "show my changes"
clis -p "commit modified files by directory"
clis -p "push to remote"
```

### Docker Management

```bash
clis -p "list running containers"
clis -p "show logs of web-app"
clis -p "show container stats"
```

### Code Editing & Analysis

```bash
clis -p "find all TODOs in Python files"
clis -p "replace print with logger in main.py"
clis -p "check linter errors in src/"
```

### System & Background Tasks

```bash
clis -p "show system info"
clis -p "is port 8000 open?"
clis -p "start dev server in background"
```

### TUI keys & slash commands

Oh My Pi–style editor with Warp-style context tags above the input.

The composer stays on the agent. On open, the word CLIS draws in the transcript one letter at a time, then the version sits under it. Type `/` to open built-in commands. `/effort` (also `/thinking`) sets the thinking level: `off`, `low`, `medium`, `high`. `/config list`, `/config get <key>`, and `/config set <key> <value>` read and write `~/.clis/config/llm.yaml`. `model.reasoning_effort` is the switch; `model.hide_thinking` only hides the transcript.

| Action | How |
|--------|-----|
| Send | Enter |
| Newline | Alt+Enter / Ctrl+J |
| Open commands | Type `/` |
| Move in the list | ↑↓ |
| Complete the highlighted command | Tab |
| Run the highlighted command | Enter |
| Cancel turn / close the list | Esc |
| Quit | Ctrl+C / Ctrl+D / `/exit` |
| Theme | Ctrl+T cycles `textual-ansi` (transparent) / dark / light |

The TUI screen background is **transparent** and defaults to Textual's `textual-ansi` theme so it follows your terminal dark/light appearance (including Warp/iTerm transparency).


### Terminal notes

- **Starship / Oh My Posh**: shell prompts restore after you exit the TUI.
- **Warp**: enable *Mouse and Scroll Reporting* for mouse/scroll; keyboard shortcuts work without it.

---

## 🧠 Intelligent Memory System (New Feature)

### Automatic Historical Learning ⭐
AI **automatically references** similar historical task experience:

```bash
# First time doing something
clis -p "configure Docker container"
# → AI learns from scratch

# Second time doing something similar
clis -p "deploy Docker service"
# → AI automatically finds previous Docker tasks
# → Automatically references historical experience and solutions
```

### Manual History Search
```bash
# Search for similar tasks
clis memory similar "Docker configuration"

# View details
clis memory show <task_id>

# View subtasks
clis memory subtasks <task_id>

# Manage memory
clis memory list
clis memory stats
clis memory cleanup
```

---

## 📋 Commands

### Core Commands

```bash
# Interactive TUI
clis
clis --continue
clis --resume <session_id>

# Headless one-shot
clis -p "your query"
clis -p "your query" --verbose

# Create custom skill
clis skill create "skill-name"
clis skill create "description" --auto  # AI-generated

# List all skills
clis skill list

# View configuration
clis config show

# Check health
clis doctor
```

---

## 🛠️ Available Tools (40)

### Filesystem (20)
**Basic Operations** (6):
- `list_files`, `read_file`, `write_file`, `delete_file`, `get_file_info`, `file_tree`

**Search Functions** (3):
- `search_files` - File content search
- `grep` - Enhanced search (regex) ⭐
- `codebase_search` - Semantic search ⭐

**Code Editing** (4):
- `edit_file` - Precise editing (diff mode) ⭐
- `search_replace` - Batch replacement (regex) ⭐
- `insert_code` - Line-level insertion ⭐
- `delete_lines` - Line range deletion ⭐

**Code Analysis** (4):
- `find_definition` - Find definitions ⭐
- `find_references` - Find references ⭐
- `get_symbols` - Extract symbols ⭐
- `read_lints` - Linter integration ⭐

**Others** (3):
- Various utility tools

### Git (8) - Complete Workflow
- `git_status` - Repository status
- `git_add` - Stage files
- `git_commit` - Commit changes
- `git_push` - 🆕 Push to remote (with upstream support)
- `git_pull` - 🆕 Pull from remote (with rebase support)
- `git_branch` - 🆕 Branch management (list/create/delete/rename)
- `git_checkout` - 🆕 Switch branches or restore files
- `git_diff` - View changes
- `git_log` - Commit history

### Docker (4)
- `docker_ps` - List containers
- `docker_logs` - Container logs
- `docker_inspect` - Container details
- `docker_stats` - Resource usage

### System (5)
- `system_info` - OS, CPU, memory
- `check_command` - Verify command availability
- `get_env` - Environment variables
- `list_processes` - Running processes
- `run_terminal_cmd` - 🆕 Execute commands (with background support)

### Network (2)
- `http_request` - HTTP requests
- `check_port` - Port availability

### General (2)
- `execute_command` - Execute shell commands
- `git_status` - Quick git status (built-in)

---

## 🔧 Configuration

### Provider Setup

**Ollama**
```bash
ollama pull qwen4
clis init --provider ollama
```

**Strata or Unsloth**
```bash
clis init --provider strata
clis init --provider unsloth
# Context changes relaunch the server only after confirmation:
# /context 256k --restart
```

### Context Window Configuration

Edit `~/.clis/config/llm.yaml`, or run `/context 256k` in the TUI:

```yaml
provider: ollama
model:
  name: qwen4
  context:
    window_size: 262144
    desired_window: 262144
```

## 🌟 Key Features

### Open Skills System
Unlike Claude Code's closed skills, CLIS uses **open, customizable Skills**:
- 📝 Markdown format - Easy to read and edit
- 🔧 User-definable - Create skills for any domain
- 🤝 Community-driven - Share and collaborate
- 🎯 Fine-grained control - Safety rules, platform compatibility

See `skills/` directory for examples (Docker, Git, etc.)

### Enhanced Code Editing
- **edit_file**: Precise editing with diff preview and dry-run mode
- **grep**: Regex search with context lines
- **read_lints**: Automatic linter integration

### Complete Git Workflow
Full git operations from status to push, including branch management

### Background Process Support
Run long-running tasks (dev servers, builds) in background with process management

## 🛡️ Safety

Three-layer protection system ensures safe command execution:

1. **Blacklist Protection** - Blocks dangerous patterns
   - Destructive commands (`rm -rf /`, `dd`, `mkfs`)
   - System modifications without confirmation
   - Fork bombs and malicious patterns

2. **Risk Scoring (0-100)** - Automatic risk assessment
   - **Low (0-30)**: Read-only operations - Auto-execute
   - **Medium (31-60)**: Write operations - Require confirmation
   - **High (61-90)**: Destructive operations - Require confirmation
   - **Critical (91-100)**: System-level operations - Blocked
   
   Examples:
   - `ls -la` → 10 (low) → Auto-execute
   - `git add .` → 50 (medium) → Confirm
   - `git push` → 70 (high) → Confirm
   - `git push --force` → 95 (critical) → Blocked
   - `rm -rf dir` → 85 (high) → Confirm
   - `sudo apt install` → 95 (critical) → Blocked

3. **User Confirmation** - Interactive approval for risky operations
   - All high-risk tools require explicit approval
   - Risk score and level displayed for transparency
   - File modifications, git operations, deletions always confirmed

All tools have explicit risk scores and confirmation requirements. Configure behavior in `~/.clis/config/safety.yaml`.

---

## 📝 Changelog

### v0.2.0 (2026-12-12)

- **Local only** — Ollama, Strata, and Unsloth. Cloud providers are no longer called.
- **Interactive TUI** — `clis` opens a Textual chat UI (sessions, slash commands, cancel)
- **Headless `-p/--print`** — replaces `clis run` for scripts/CI
- **Removed** — `clis run` as a product command (migration stub remains)

### v0.1.1 (2026-04-30)

- **DeepSeek V4 support** — Added `deepseek-v4-flash` and `deepseek-v4-pro` (1M context, up to 384K output); legacy model ids remain supported for backward compatibility
- **`thinking_mode` parameter** — Explicit toggle for DeepSeek V4 Flash reasoning mode; defaults to legacy name-based detection
- **Updated pricing** — `estimate_cost()` now uses per-model rates: V4 Flash ¥1+2 / V4 Pro ¥3+6 per million tokens
- **PEVL default models** — All PEVL phases now default to `deepseek-v4-flash`
- **Auto context scaling** — `ContextManager` automatically scales observation limits proportional to the model's context window (e.g., 1M window → max 60 observations vs 10 for 64K)

### v0.1.0

- Initial release

---

## 🤝 Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

---

## 📄 License

Apache License 2.0 - see [LICENSE](LICENSE) file for details.

---

## 🔗 Links

- **Issues**: https://github.com/Geoion/clis/issues
- **Documentation**: https://github.com/Geoion/clis#readme
