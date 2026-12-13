# Changelog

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
