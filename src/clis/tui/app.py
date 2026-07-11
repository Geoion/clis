"""CLIS Textual application — oh-my-pi inspired coding agent TUI."""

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
from clis.tui.commands import list_help, parse_slash, resolve, search_commands
from clis.tui.theme import preferred_textual_theme
from clis.tui.styles import APP_CSS
from clis.tui.terminal import detect_terminal, warp_hint_message
from clis.tui.widgets import InputPanel, MessageList, StatusBar
from clis.tui.widgets.command_suggest import CommandSuggest
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import PromptTags
from clis import __version__ as CLIS_VERSION


class ClisApp(App):
    """Root Textual app for interactive CLIS sessions."""

    TITLE = "CLIS"
    # Transparent screen + ANSI theme so terminal dark/light (and opacity) show through
    CSS = APP_CSS
    BINDINGS = [
        # App-level fallbacks (composer also forwards these when input focused)
        Binding("ctrl+c", "quit_app", "Quit", show=False, priority=True),
        Binding("escape", "cancel_turn", "Cancel", show=False, priority=True),
        Binding("ctrl+d", "quit_app", "Quit", show=False, priority=True),
        Binding("ctrl+p", "show_help", "Commands", show=False),
        Binding("ctrl+t", "toggle_appearance", "Theme", show=False),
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
        self._turn_active = False
        self._model_name = self._resolve_model_name()
        self._appearance_override: Optional[str] = None

    def _resolve_model_name(self) -> str:
        try:
            cfg = self.config_manager.load_llm_config()
            return getattr(cfg.model, "name", None) or "model"
        except Exception:
            return "model"

    def compose(self) -> ComposeResult:
        yield StatusBar(id="status")
        yield MessageList(id="messages")
        yield InputPanel(id="input-panel")

    def _refresh_prompt_tags(self) -> None:
        cwd = self.session.cwd or os.getcwd()
        self.query_one("#prompt-tags", PromptTags).refresh_tags(
            cwd=cwd,
            model=self._model_name,
            session_id=self.session.id,
        )

    def on_mount(self) -> None:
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
                role = msg.role if msg.role in ("user", "assistant", "tool", "system") else "system"
                messages.add_message(role, msg.content)

        info = detect_terminal()
        if info.is_warp:
            messages.add_message("system", warp_hint_message())

        self.query_one("#composer", Composer).focus_input()

    def action_toggle_appearance(self) -> None:
        """Cycle textual-ansi → textual-dark → textual-light (Ctrl+T)."""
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
        text = event.value.strip()
        if not text or self._turn_active:
            return
        if event.mode == "command":
            self._run_builtin_command(text)
            return
        parsed = parse_slash(text)
        if parsed is not None and resolve(parsed[0]) is not None:
            self._handle_slash(parsed[0], parsed[1])
            return
        if event.mode == "shell":
            self._run_shell(text)
        else:
            self._start_turn(text)

    def on_composer_command_query_changed(self, event: Composer.CommandQueryChanged) -> None:
        suggest = self.query_one("#command-suggest", CommandSuggest)
        composer = self.query_one("#composer", Composer)
        if composer.mode != "command":
            suggest.hide_panel()
            return
        suggest.show_query(event.query)

    def on_composer_mode_changed(self, event: Composer.ModeChanged) -> None:
        suggest = self.query_one("#command-suggest", CommandSuggest)
        if event.mode == "command":
            suggest.show_query("")
        else:
            suggest.hide_panel()
        self.query_one("#status", StatusBar).update_status(state=f"mode:{event.mode}")

    def on_composer_cancel_requested(self, event: Composer.CancelRequested) -> None:
        event.stop()
        self.action_cancel_turn()

    def on_composer_quit_requested(self, event: Composer.QuitRequested) -> None:
        event.stop()
        self.action_quit_app()

    def action_quit_app(self) -> None:
        """Exit the TUI (Ctrl+C / Ctrl+D)."""
        if self._turn_active:
            self.agent.cancel()
        self.exit()

    def action_cancel_turn(self) -> None:
        if self._turn_active:
            self.agent.cancel()
            self.query_one("#messages", MessageList).add_message(
                "system", "Cancelling current turn…"
            )
            return
        composer = self.query_one("#composer", Composer)
        if composer.input.text.strip():
            composer.clear_input()
            self.query_one("#messages", MessageList).add_message(
                "system", "Input cleared."
            )
        elif composer.mode == "command":
            composer.leave_command_mode()
        else:
            self.query_one("#messages", MessageList).add_message(
                "system", "Nothing to cancel. Ctrl+C to quit."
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
        elif key == "model":
            if arg.strip():
                messages.add_message(
                    "system",
                    f"Model switch to {arg.strip()!r} is not wired yet.\n"
                    f"Current model: {self._model_name}\n"
                    "Edit ~/.clis/config/llm.yaml for now.",
                )
            else:
                messages.add_message("system", f"Current model: {self._model_name}")
        elif key == "config":
            try:
                cfg = self.config_manager.load_llm_config()
                provider = getattr(getattr(cfg, "api", None), "provider", "?")
                messages.add_message(
                    "system",
                    f"Provider: {provider}\nModel: {self._model_name}\n"
                    f"Session: {self.session.id}\nCwd: {self.session.cwd or os.getcwd()}",
                )
            except Exception as exc:
                messages.add_message("error", f"Failed to load config: {exc}")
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
                role = msg.role if msg.role in ("user", "assistant", "tool", "system") else "system"
                messages.add_message(role, msg.content)
            messages.add_message("system", f"Resumed session {self.session.id}")
            self.query_one("#status", StatusBar).update_status(
                session_id=self.session.id, state="idle"
            )
            self._refresh_prompt_tags()

    def _run_shell(self, command: str) -> None:
        """Execute via user shell profile (shell mode — no LLM)."""
        messages = self.query_one("#messages", MessageList)
        messages.add_message("shell", command, classes="msg-user msg-shell")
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
        header = f"$ {result.command}  [{result.shell}]  exit {result.exit_code}"
        body = result.output
        if result.ok:
            messages.add_message("shell", f"{header}\n{body}", classes="msg-shell")
        else:
            messages.add_message("error", f"{header}\n{body}")
        # Persist lightly on session for context when switching to agent later
        self.session.add_message("user", f"[shell] {result.command}")
        self.session.add_message(
            "assistant",
            f"[shell exit {result.exit_code}]\n{body[:2000]}",
        )
        self.session_manager.save(self.session)
        self._turn_finished()

    def _start_turn(self, text: str) -> None:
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
        if event.type == "thinking":
            return
        if event.type == "tool_start":
            tool = event.meta.get("tool", "tool")
            messages.add_message("tool", f"→ {tool}: {event.content}")
        elif event.type == "tool_result":
            ok = event.meta.get("success", True)
            prefix = "✓" if ok else "✗"
            messages.add_message("tool", f"{prefix} {event.content}")
        elif event.type == "done":
            messages.add_message("assistant", event.content)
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

    def action_show_help(self) -> None:
        self.query_one("#messages", MessageList).add_message("system", list_help())

    def action_quit(self) -> None:
        # Keep Textual's default action_quit name working
        self.action_quit_app()
