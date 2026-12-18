"""
CLIS Textual application — Oh My Pi / OpenCode–inspired coding agent TUI.

Layout (top → bottom):
  StatusBar → MessageList → PromptTags → CommandSuggest → Composer

The composer stays in agent mode. Typing / opens the command list.

IMPORTANT: use ``_turn_active`` for agent/shell busy state — never ``_running``,
which collides with Textual App internals.
"""

from __future__ import annotations

import os
from typing import Optional

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding

from clis.agent.session_agent import AgentEvent, SessionAgent
from clis.config import ConfigManager
from clis.session.manager import SessionManager
from clis.session.models import Session
from clis.tui.commands import (
    SlashContext,
    list_help,
    merge_model_probe,
    parse_slash,
    resolve,
    search_commands,
)
from clis.tui.theme import preferred_textual_theme
from clis.tui.styles import APP_CSS
from clis.tui.terminal import detect_terminal, warp_hint_message
from clis.tui.widgets import InputPanel, MessageList, StatusBar
from clis.tui.widgets.command_suggest import CommandSuggest
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import PromptTags
from clis import __version__ as CLIS_VERSION


def probe_provider_models(provider: str, base_url: str) -> tuple:
    """Return ``(running, names, ok)`` using the runtime's existing probe."""
    from clis.agent.runtime_ctl import _candidate_urls, _probe_server

    if provider not in ("ollama", "strata", "unsloth"):
        return False, [], False
    urls: list[str] = []
    if base_url:
        urls.append(base_url)
    for url in _candidate_urls(provider):
        if url not in urls:
            urls.append(url)
    saw_running = False
    try:
        for url in urls:
            running, names = _probe_server(provider, url)
            if running and names:
                return True, list(names), True
            if running:
                saw_running = True
        return saw_running, [], True
    except Exception:
        return False, [], False


class ClisApp(App):
    """Root Textual app: session UI, mode routing, and background workers."""

    TITLE = "CLIS"
    # Transparent screen + ANSI theme so terminal dark/light (and opacity) show through
    CSS = APP_CSS
    # Ctrl+P is omp's model cycle. CLIS has one model name, so leave the key unused.
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        # High-priority so these work even when ComposerInput is focused.
        # This replaces Textual's default Ctrl+C quit.
        Binding("ctrl+c", "ctrl_c", "Clear or quit", show=False, priority=True),
        Binding("escape", "cancel_turn", "Cancel", show=False, priority=True),
        Binding("ctrl+d", "quit_app", "Quit", show=False, priority=True),
        Binding("ctrl+t", "toggle_thinking_visibility", "Thinking", show=False, priority=True),
        Binding("shift+tab", "cycle_thinking", "Effort", show=False, priority=True),
        Binding("alt+t", "toggle_appearance", "Theme", show=False, priority=True),
        Binding("pageup", "scroll_transcript_up", "Page up", show=False, priority=True),
        Binding("pagedown", "scroll_transcript_down", "Page down", show=False, priority=True),
        Binding("ctrl+o", "toggle_shell_output", "Expand shell", show=False, priority=True),
    ]

    def __init__(
        self,
        session: Optional[Session] = None,
        config_manager: Optional[ConfigManager] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.config_manager = config_manager or ConfigManager()
        self.session_manager = SessionManager()
        self.session = session or self.session_manager.create()
        self.agent = SessionAgent(
            session=self.session,
            config_manager=self.config_manager,
            session_manager=self.session_manager,
            auto_approve=True,
        )
        # Do NOT name this `_running` — Textual App already uses that attribute.
        self._turn_active = False
        # Empty-draft Ctrl+C arms this; the next Ctrl+C quits.
        self._ctrl_c_quit_armed = False
        self._model_name = self._resolve_model_name()
        self._appearance_override: Optional[str] = None
        # Sequential id for shell card footers (⟦Artifact: N⟧)
        self._shell_artifact = 0
        self._pending_shell_card = None
        self._token_rate = ""
        # Slash palette live catalogs. Probes run only while that level is open.
        self._live_kind = ""
        self._live_timer = None
        self._probe_inflight = False
        self._probe_gen = 0
        self._slash_static_sent = False

    def _apply_runtime_command(self, name: str, arg: str) -> str:
        """Persist a runtime setting and optionally relaunch. Returns user-facing text."""
        from clis.agent.runtime_ctl import handle_runtime_command

        # Drop the cached config so a previous load cannot hide this write.
        self.config_manager._llm_config = None
        try:
            result = handle_runtime_command(self.config_manager, name, arg)
        except (ValueError, OSError) as exc:
            return f"Error: {exc}"
        if not result.ok:
            return result.message
        return result.message

    def _resolve_model_name(self) -> str:
        """Read configured LLM model id for status / prompt tags."""
        try:
            cfg = self.config_manager.load_llm_config()
            return getattr(cfg.model, "name", None) or "model"
        except Exception:
            return "model"

    def _thinking_hidden(self) -> bool:
        try:
            return bool(self.config_manager.load_llm_config().model.hide_thinking)
        except Exception:
            return False

    def _set_thinking(self, arg: str) -> str:
        """/effort and /thinking. No argument prints the current level."""
        from clis.config.profiles import save_thinking_level, thinking_level_label

        try:
            cfg = self.config_manager.load_llm_config()
        except Exception as exc:
            return f"Error: {exc}"
        if not arg.strip():
            label = thinking_level_label(cfg.model.reasoning_effort or "high")
            shown = "hidden" if cfg.model.hide_thinking else "shown"
            return (
                f"Thinking: {label} ({shown})\n"
                "Set it with /effort off|low|medium|high\n"
                "Hide the text with /config set model.hide_thinking true"
            )
        try:
            label = save_thinking_level(self.config_manager, arg)
        except ValueError as exc:
            return str(exc)
        return f"Thinking: {label}"

    def _config_command(self, arg: str) -> str:
        """/config list, /config get <key>, /config set <key> <value>."""
        from clis.config.profiles import save_thinking_level, thinking_level_label

        parts = arg.split()
        action = parts[0].lower() if parts else "list"
        if action == "list":
            cfg = self.config_manager.load_llm_config()
            effort = thinking_level_label(cfg.model.reasoning_effort or "high")
            rows = (
                ("provider", cfg.provider),
                ("model.name", cfg.model.name),
                ("model.reasoning_effort", effort),
                ("model.hide_thinking", str(cfg.model.hide_thinking).lower()),
                ("model.temperature", cfg.model.temperature),
            )
            lines = ["Settings", ""]
            for key, value in rows:
                lines.append(f"  {key:<24} {value}")
            lines.append("")
            lines.append("/config get <key>    /config set <key> <value>")
            return "\n".join(lines)
        if action == "get":
            if len(parts) < 2:
                return "Usage: /config get <key>"
            value = self.config_manager.get_config_value(parts[1])
            if parts[1].endswith("reasoning_effort"):
                value = thinking_level_label(str(value or "high"))
            return f"{parts[1]} = {value}"
        if action == "set":
            if len(parts) < 3:
                return "Usage: /config set <key> <value>"
            key = parts[1]
            value = " ".join(parts[2:])
            if key.endswith("reasoning_effort"):
                label = save_thinking_level(self.config_manager, value)
                return f"Set {key} = {label}"
            if key == "provider":
                return self._apply_runtime_command("runtime", value)
            if key == "model.name":
                text = self._apply_runtime_command("model", value)
                self._model_name = self._resolve_model_name()
                self._refresh_prompt_tags()
                return text
            self.config_manager.set_config_value(key, value)
            return f"Set {key} = {value}"
        return "Usage: /config list | /config get <key> | /config set <key> <value>"

    def compose(self) -> ComposeResult:
        yield StatusBar(id="status")
        yield MessageList(id="messages")
        yield InputPanel(id="input-panel")

    def _refresh_prompt_tags(self) -> None:
        """Recompute Warp-style context pills (branch, path, env, …)."""
        cwd = self.session.cwd or os.getcwd()
        self.query_one("#prompt-tags", PromptTags).refresh_tags(
            cwd=cwd,
            model=self._model_name,
            session_id=self.session.id,
            rate=self._token_rate,
        )

    def on_mount(self) -> None:
        from clis.utils.timing import log_startup, mark

        mark("tui_ready")
        log_startup()
        # Apply ANSI theme first so backgrounds stay transparent / terminal-native
        try:
            self.theme = preferred_textual_theme()
        except Exception:
            self.ansi_color = True

        cwd = self.session.cwd or os.getcwd()
        status = self.query_one("#status", StatusBar)
        status.update_status(
            model=self._model_name,
            session_id=self.session.id,
            cwd=cwd,
            state="idle",
        )
        self._refresh_prompt_tags()
        messages = self.query_one("#messages", MessageList)
        if self.session.messages:
            messages.clear_messages()
            for msg in self.session.messages:
                if msg.meta.get("steer"):
                    continue
                role = msg.role if msg.role in ("user", "assistant", "tool", "system") else "system"
                messages.add_message(role, msg.content, meta=msg.meta)

        info = detect_terminal()
        if info.is_warp:
            messages.add_message("system", warp_hint_message())

        self.query_one("#composer", Composer).focus_input()
        self._sync_composer_cwd()

    def _sync_composer_cwd(self) -> None:
        """Keep shell path completions rooted at the session cwd."""
        composer = self.query_one("#composer", Composer)
        composer.shell_cwd = self.session.cwd or os.getcwd()

    def action_toggle_thinking_visibility(self) -> None:
        """Ctrl+T — persist model.hide_thinking and report the new state."""
        messages = self.query_one("#messages", MessageList)
        try:
            cfg = self.config_manager.load_llm_config()
            hidden = not bool(cfg.model.hide_thinking)
            self.config_manager.set_config_value("model.hide_thinking", hidden)
        except Exception as exc:
            messages.add_message("error", f"Failed to update config: {exc}")
            return
        state = "hidden" if hidden else "shown"
        messages.add_message("system", f"Thinking text {state}.")

    def action_cycle_thinking(self) -> None:
        """Shift+Tab — cycle reasoning effort and persist it."""
        from clis.config.profiles import save_thinking_level, thinking_level_label

        messages = self.query_one("#messages", MessageList)
        order = ("off", "low", "medium", "high")
        try:
            cfg = self.config_manager.load_llm_config()
            label = thinking_level_label(cfg.model.reasoning_effort or "high")
            if label not in order:
                label = "high"
            nxt = order[(order.index(label) + 1) % len(order)]
            saved = save_thinking_level(self.config_manager, nxt)
        except Exception as exc:
            messages.add_message("error", f"Failed to update config: {exc}")
            return
        messages.add_message("system", f"Thinking: {saved}")

    def action_scroll_transcript_up(self) -> None:
        """PageUp — scroll the transcript while the composer stays focused."""
        self.query_one("#messages", MessageList).scroll_page_up(animate=False)

    def action_scroll_transcript_down(self) -> None:
        """PageDown — scroll the transcript while the composer stays focused."""
        self.query_one("#messages", MessageList).scroll_page_down(animate=False)

    def action_toggle_appearance(self) -> None:
        """Cycle textual-ansi → textual-dark → textual-light (Alt+T)."""
        order = ["textual-ansi", "textual-dark", "textual-light"]
        current = getattr(self, "theme", None) or "textual-ansi"
        try:
            idx = order.index(current)
        except ValueError:
            idx = 0
        nxt = order[(idx + 1) % len(order)]
        try:
            self.theme = nxt
            self.query_one("#messages", MessageList).add_message(
                "system", f"Theme: {nxt}"
            )
        except Exception:
            self.ansi_color = not self.ansi_color
            self.query_one("#messages", MessageList).add_message(
                "system", f"ansi_color={self.ansi_color}"
            )

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        """A single-line /command runs locally. Anything else is an agent turn."""
        text = event.value.strip()
        if not text or self._turn_active:
            return
        if event.mode == "command" or ("\n" not in text and text.startswith("/")):
            self._run_builtin_command(text)
            return
        self._start_turn(text)

    def on_composer_command_query_changed(self, event: Composer.CommandQueryChanged) -> None:
        """Show the slash palette and refresh third-party lists while it is open."""
        suggest = self.query_one("#command-suggest", CommandSuggest)
        if not event.visible:
            suggest.hide_panel()
            self._sync_live_catalog("", visible=False)
            return
        if event.option_lines is not None:
            suggest.show_panel(event.title, event.question, event.option_lines, event.footer)
        elif event.lines is not None:
            suggest.show_lines(event.lines)
        else:
            suggest.show_query(event.query, selected=event.index)
        self._sync_live_catalog(event.live, visible=True)

    def _sync_live_catalog(self, live: str, *, visible: bool) -> None:
        """Load current settings once per open menu, and poll only live levels."""
        if visible and not self._slash_static_sent:
            self._slash_static_sent = True
            self._push_static_context()
        if not visible:
            self._stop_live_refresh()
            self._live_kind = ""
            self._slash_static_sent = False
            return
        if live == self._live_kind:
            return
        self._stop_live_refresh()
        self._live_kind = live
        if not live:
            return
        if live == "sessions":
            self._load_slash_sessions()
            return
        self._kick_live_probe()
        self._live_timer = self.set_interval(2.0, self._kick_live_probe)

    def _stop_live_refresh(self) -> None:
        """Drop an in-flight probe and stop the timer."""
        self._probe_gen += 1
        self._probe_inflight = False
        if self._live_timer is not None:
            self._live_timer.stop()
            self._live_timer = None

    def _push_static_context(self) -> None:
        fresh = self._slash_context_from_config()
        composer = self.query_one("#composer", Composer)
        old = composer.slash_context
        fresh.models = old.models
        fresh.models_state = old.models_state
        fresh.refresh_note = old.refresh_note
        fresh.runtime_status = dict(old.runtime_status)
        fresh.sessions = old.sessions
        fresh.sessions_loaded = old.sessions_loaded
        composer.set_slash_context(fresh)

    def _slash_context_from_config(self) -> SlashContext:
        """Read llm.yaml once for current-value marks. Does not hit the network."""
        from urllib.parse import urlparse

        from clis.agent.runtime_ctl import desired_context_token
        from clis.config.context_size import format_context_size
        from clis.config.profiles import thinking_level_label

        ctx = SlashContext(session_id=self.session.id)
        try:
            cfg = self.config_manager.load_llm_config()
        except Exception:
            return ctx
        ctx.effort = thinking_level_label(cfg.model.reasoning_effort or "high")
        ctx.provider = cfg.provider or ""
        ctx.model = cfg.model.name or ""
        ctx.kv = cfg.runtime.kv or ""
        try:
            ctx.context = format_context_size(desired_context_token(cfg))
        except Exception:
            ctx.context = cfg.runtime.context or ""
        ctx.hide_thinking = "true" if cfg.model.hide_thinking else "false"
        ctx.temperature = str(cfg.model.temperature)
        if cfg.runtime.port:
            ctx.port = str(cfg.runtime.port)
        else:
            parsed = urlparse(cfg.api.base_url or "")
            if parsed.port:
                ctx.port = str(parsed.port)
        return ctx

    def _load_slash_sessions(self) -> None:
        rows = []
        try:
            for item in self.session_manager.list_sessions():
                title = item.title or "untitled"
                when = (item.updated_at or "")[:19].replace("T", " ")
                rows.append((item.id, f"{title}  {when}".strip()))
        except Exception:
            rows = []
        self.query_one("#composer", Composer).update_slash_live(
            sessions=tuple(rows),
            sessions_loaded=True,
        )

    def _read_probe_target(self) -> tuple:
        provider = "ollama"
        base_url = ""
        try:
            cfg = self.config_manager.load_llm_config()
            provider = cfg.provider or "ollama"
            base_url = cfg.api.base_url or ""
        except Exception:
            pass
        return provider, base_url

    def _kick_live_probe(self) -> None:
        if self._probe_inflight or self._live_kind not in ("models", "runtime"):
            return
        self._probe_inflight = True
        gen = self._probe_gen
        kind = self._live_kind
        provider, base_url = self._read_probe_target()
        self._mark_probe_refresh()
        self._probe_live_catalog(gen, kind, provider, base_url)

    def _mark_probe_refresh(self) -> None:
        composer = self.query_one("#composer", Composer)
        changes: dict = {"refresh_note": "Refreshing…"}
        if self._live_kind == "models" and not composer.slash_context.models:
            changes["models_state"] = "loading"
        composer.update_slash_live(**changes)

    @work(thread=True)
    def _probe_live_catalog(self, gen: int, kind: str, provider: str, base_url: str) -> None:
        try:
            if kind == "runtime":
                from clis.agent.runtime_ctl import detect_local_runtimes

                presences = detect_local_runtimes()
                status = {
                    item.provider: ("running" if item.running else "stopped")
                    for item in presences
                }
                self.call_from_thread(self._apply_runtime_probe, gen, status, True)
                return
            running, names, ok = probe_provider_models(provider, base_url)
            self.call_from_thread(self._apply_model_probe, gen, provider, running, names, ok)
        except Exception:
            if kind == "runtime":
                self.call_from_thread(self._apply_runtime_probe, gen, {}, False)
            else:
                self.call_from_thread(self._apply_model_probe, gen, provider, False, [], False)

    def _apply_model_probe(
        self,
        gen: int,
        provider: str,
        running: bool,
        names: list,
        ok: bool,
    ) -> None:
        self._probe_inflight = False
        if gen != self._probe_gen or self._live_kind != "models":
            return
        composer = self.query_one("#composer", Composer)
        merged, state, note = merge_model_probe(
            composer.slash_context.models,
            ok=ok,
            running=running,
            models=names,
        )
        status = dict(composer.slash_context.runtime_status)
        if ok:
            status[provider] = "running" if running else "stopped"
        composer.update_slash_live(
            models=merged,
            models_state=state,
            refresh_note=note,
            runtime_status=status,
        )

    def _apply_runtime_probe(self, gen: int, status: dict, ok: bool) -> None:
        self._probe_inflight = False
        if gen != self._probe_gen or self._live_kind != "runtime":
            return
        composer = self.query_one("#composer", Composer)
        if not ok:
            composer.update_slash_live(refresh_note="Refresh failed")
            return
        composer.update_slash_live(
            runtime_status=dict(status),
            refresh_note="Updated just now",
        )

    def on_composer_mode_changed(self, event: Composer.ModeChanged) -> None:
        """Show/hide command suggest and mirror mode into the status line."""
        suggest = self.query_one("#command-suggest", CommandSuggest)
        composer = self.query_one("#composer", Composer)
        self._sync_composer_cwd()
        if event.mode == "command":
            suggest.show_query("")
        else:
            suggest.hide_panel()
        if event.mode != "shell":
            composer.clear_shell_ghost()
        self.query_one("#status", StatusBar).update_status(state=f"mode:{event.mode}")

    def on_composer_cancel_requested(self, event: Composer.CancelRequested) -> None:
        event.stop()
        self.action_cancel_turn()

    def on_composer_quit_requested(self, event: Composer.QuitRequested) -> None:
        """Ctrl+C from the composer: clear a draft, or quit on the next press."""
        event.stop()
        self.action_ctrl_c()

    def action_ctrl_c(self) -> None:
        """Clear a non-empty draft. Quit only when the next press finds it empty."""
        composer = self.query_one("#composer", Composer)
        messages = self.query_one("#messages", MessageList)
        if composer.input.text:
            composer.clear_input()
            self._ctrl_c_quit_armed = False
            messages.add_message("system", "Input cleared.")
            return
        if not self._ctrl_c_quit_armed:
            self._ctrl_c_quit_armed = True
            messages.add_message("system", "Press Ctrl+C again to quit.")
            return
        self.action_quit_app()

    def action_quit_app(self) -> None:
        """Exit the TUI (Ctrl+D, or Ctrl+C again on an empty draft)."""
        if self._turn_active:
            self.agent.cancel()
        self.exit()

    def action_cancel_turn(self) -> None:
        """Esc: cancel a turn, step back in the slash palette, or clear the draft."""
        if self._turn_active:
            self.agent.cancel()
            self.query_one("#messages", MessageList).add_message(
                "system", "Cancelling current turn…"
            )
            return
        composer = self.query_one("#composer", Composer)
        if composer._ghost_full:
            composer.clear_shell_ghost()
            return
        # App priority bindings run before the composer's, so Esc steps back here.
        if composer.slash_open or composer._slash_custom:
            composer._pop_slash()
            return
        if composer.input.text.strip():
            composer.clear_input()
            self.query_one("#messages", MessageList).add_message(
                "system", "Input cleared."
            )
        elif composer.mode == "command":
            composer.leave_command_mode()
        else:
            self.query_one("#messages", MessageList).add_message(
                "system", "Nothing to cancel. Ctrl+D to quit."
            )

    def _run_builtin_command(self, text: str) -> None:
        """Run a built-in command from command mode (with search fallback)."""
        messages = self.query_one("#messages", MessageList)
        messages.add_message("command", text, classes="msg-user msg-command")
        parsed = parse_slash(text)
        if parsed is None:
            matches = search_commands(text)
            if len(matches) == 1:
                self._handle_slash(matches[0].name, "")
                return
            if matches:
                lines = ["Matching commands:", ""]
                for cmd in matches:
                    lines.append(f"  /{cmd.name:<10} {cmd.description}")
                messages.add_message("system", "\n".join(lines))
                return
            messages.add_message("system", f"Unknown command: {text!r}. Try /help")
            return
        name, arg = parsed
        if resolve(name) is None:
            matches = search_commands(name)
            if len(matches) == 1:
                self._handle_slash(matches[0].name, arg)
                return
            if matches:
                lines = [f"No exact match for {name!r}. Did you mean:", ""]
                for cmd in matches:
                    lines.append(f"  /{cmd.name:<10} {cmd.description}")
                messages.add_message("system", "\n".join(lines))
                return
            messages.add_message("system", f"Unknown command: /{name}. Try /help")
            return
        self._handle_slash(name, arg)

    def _handle_slash(self, name: str, arg: str) -> None:
        """Dispatch a resolved built-in (handler_key from ``tui.commands``)."""
        messages = self.query_one("#messages", MessageList)
        cmd = resolve(name)
        if cmd is None:
            messages.add_message("system", f"Unknown command: /{name}. Try /help")
            return
        key = cmd.handler_key
        if key == "help":
            messages.add_message("system", list_help())
        elif key in ("exit", "quit"):
            self.exit()
        elif key == "clear":
            messages.clear_messages()
            messages.show_welcome()
        elif key == "effort":
            messages.add_message("system", self._set_thinking(arg))
        elif key in ("model", "runtime", "context", "kv", "port", "apply"):
            text = self._apply_runtime_command(key, arg)
            messages.add_message("system", text)
            self._model_name = self._resolve_model_name()
            self._refresh_prompt_tags()
            try:
                self.query_one("#status", StatusBar).update_status(model=self._model_name)
            except Exception:
                pass
        elif key == "config":
            try:
                messages.add_message("system", self._config_command(arg))
            except Exception as exc:
                messages.add_message("error", f"Failed to update config: {exc}")
        elif key == "version":
            messages.add_message("system", f"CLIS {CLIS_VERSION}")
        elif key == "doctor":
            messages.add_message(
                "system",
                "Run `clis doctor` in a normal terminal for full checks.\n"
                f"Config present: {self.config_manager.config_exists()}\n"
                f"Model: {self._model_name}",
            )
        elif key == "session":
            messages.add_message(
                "system",
                f"Session {self.session.id}\n"
                f"cwd: {self.session.cwd}\n"
                f"messages: {len(self.session.messages)}\n"
                f"updated: {self.session.updated_at}",
            )
        elif key == "new":
            self.session = self.session_manager.create()
            self.agent = SessionAgent(
                session=self.session,
                config_manager=self.config_manager,
                session_manager=self.session_manager,
                auto_approve=True,
            )
            messages.clear_messages()
            messages.show_welcome()
            messages.add_message("system", f"New session {self.session.id}")
            self.query_one("#status", StatusBar).update_status(
                session_id=self.session.id, state="idle"
            )
            self._refresh_prompt_tags()
        elif key == "resume":
            if not arg.strip():
                messages.add_message("system", "Usage: resume <session_id>")
                return
            try:
                self.session = self.session_manager.resume(arg.strip())
            except FileNotFoundError:
                messages.add_message("system", f"Session not found: {arg.strip()}")
                return
            self.agent = SessionAgent(
                session=self.session,
                config_manager=self.config_manager,
                session_manager=self.session_manager,
                auto_approve=True,
            )
            messages.clear_messages()
            for msg in self.session.messages:
                if msg.meta.get("steer"):
                    continue
                role = msg.role if msg.role in ("user", "assistant", "tool", "system") else "system"
                messages.add_message(role, msg.content, meta=msg.meta)
            messages.add_message("system", f"Resumed session {self.session.id}")
            self.query_one("#status", StatusBar).update_status(
                session_id=self.session.id, state="idle"
            )
            self._refresh_prompt_tags()

    def action_toggle_shell_output(self) -> None:
        """Ctrl+O — expand/collapse Oh My Pi–style shell output cards."""
        messages = self.query_one("#messages", MessageList)
        state = messages.toggle_shell_cards()
        if state is None:
            return
        # Brief status nudge only when cards exist
        self.query_one("#status", StatusBar).update_status(
            state="shell:expanded" if state else "shell:collapsed"
        )

    def _run_shell(self, command: str) -> None:
        """Execute via user shell profile (shell mode — no LLM)."""
        messages = self.query_one("#messages", MessageList)
        self._shell_artifact += 1
        # One Oh My Pi–style card (command + output); no duplicate plain bubble
        self._pending_shell_card = messages.add_shell_pending(
            command, artifact=self._shell_artifact
        )
        self.query_one("#status", StatusBar).update_status(state="running")
        composer = self.query_one("#composer", Composer)
        composer.busy = True
        self._turn_active = True
        self.run_shell_command(command)

    @work(thread=True)
    def run_shell_command(self, command: str) -> None:
        from clis.tui.shell_runner import run_in_user_shell

        cwd = self.session.cwd or os.getcwd()
        result = run_in_user_shell(command, cwd=cwd)
        self.call_from_thread(self._apply_shell_result, result)

    def _apply_shell_result(self, result) -> None:
        messages = self.query_one("#messages", MessageList)
        card = self._pending_shell_card
        self._pending_shell_card = None
        if card is not None and card.is_mounted:
            card.apply_result(result)
        else:
            messages.add_shell_result(result, artifact=self._shell_artifact or 1)
        messages.scroll_end(animate=False)
        # Persist lightly on session for context when switching to agent later
        body = result.output
        self.session.add_message("user", f"[shell] {result.command}")
        self.session.add_message(
            "assistant",
            f"[shell exit {result.exit_code} wall={result.wall_s:.2f}s]\n{body[:2000]}",
        )
        self.session_manager.save(self.session)
        self._turn_finished()

    def _start_turn(self, text: str) -> None:
        """Start an LLM agent turn from agent mode (or slash-routed agent path)."""
        messages = self.query_one("#messages", MessageList)
        messages.add_message("user", text)
        self.query_one("#status", StatusBar).update_status(state="running")
        composer = self.query_one("#composer", Composer)
        composer.busy = True
        self._turn_active = True
        self.run_agent_turn(text)

    @work(thread=True)
    def run_agent_turn(self, text: str) -> None:
        """Run SessionAgent in a worker thread; marshal events to the UI."""
        try:
            for event in self.agent.run_turn(text):
                self.call_from_thread(self._apply_event, event)
        except Exception as exc:
            self.call_from_thread(
                self._apply_event,
                AgentEvent(type="error", content=str(exc)),
            )
        finally:
            self.call_from_thread(self._turn_finished)

    def _apply_event(self, event: AgentEvent) -> None:
        messages = self.query_one("#messages", MessageList)
        if event.meta.get("stream") == "seal":
            messages.seal_stream()
            return
        if event.type == "stats":
            self._token_rate = event.content
            self._refresh_prompt_tags()
            return
        if event.type == "thinking":
            if event.meta.get("prompt_tokens") or self._thinking_hidden():
                return
            if event.meta.get("stream") == "delta":
                messages.append_stream("thinking", event.content)
                return
            text = (event.content or "").strip()
            if text:
                messages.add_message("thinking", text)
            return
        if event.type == "text" and event.meta.get("stream") == "delta":
            messages.append_stream("assistant", event.content)
            return
        if event.type == "tool_start":
            messages.seal_stream()
            params = event.meta.get("params")
            messages.begin_tool(
                str(event.meta.get("tool") or "tool"),
                params if isinstance(params, dict) else {},
            )
        elif event.type == "tool_result":
            messages.finish_tool(event.content, bool(event.meta.get("success", True)))
        elif event.type == "done":
            messages.finish_stream("assistant", event.content)
            timing = event.meta.get("timing")
            if timing:
                self.query_one("#status", StatusBar).update_status(timing=str(timing))
        elif event.type == "error":
            messages.add_message("error", event.content)
        elif event.type == "cancelled":
            messages.add_message("system", event.content)
        elif event.type == "warning":
            messages.add_message("system", event.content)
        elif event.type == "text" and event.meta.get("role") != "user":
            messages.add_message("assistant", event.content)

    def _turn_finished(self) -> None:
        self._turn_active = False
        self.query_one("#status", StatusBar).update_status(state="idle")
        # Refresh tags in case cwd/branch changed during the turn
        self._refresh_prompt_tags()
        composer = self.query_one("#composer", Composer)
        composer.busy = False
        composer.focus_input()

    def action_quit(self) -> None:
        # Keep Textual's default action_quit name working
        self.action_quit_app()
