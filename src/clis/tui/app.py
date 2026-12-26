"""
CLIS Textual application — Oh My Pi / OpenCode–inspired coding agent TUI.

Layout (top → bottom):
  MessageList → PromptTags → SlashSelector → Composer

The composer stays in agent mode. Typing / replaces it with the selector.

IMPORTANT: use ``_turn_active`` for agent/shell busy state — never ``_running``,
which collides with Textual App internals.
"""

from __future__ import annotations

import os
from typing import Optional

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.events import Click
from textual.widget import Widget

from clis.agent.permissions import is_plan_confirmation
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
)
from clis.tui.theme import preferred_textual_theme
from clis.tui.styles import APP_CSS
from clis.tui.terminal import detect_terminal, warp_hint_message
from clis.tui.widgets import InputPanel, MessageList
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import PromptTags
from clis.tui.widgets.slash_selector import SlashSelector
from clis import __version__ as CLIS_VERSION


def probe_provider_models(provider: str, base_url: str) -> tuple:
    """Return ``(running, names, ok)`` using the runtime's existing probe."""
    from clis.agent.runtime_ctl import _candidate_urls, _probe_server

    if provider not in ("ollama", "strata", "unsloth", "llamacpp"):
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
        Binding("super+c", "copy_selection", "Copy", show=False, priority=True),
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
            auto_approve=False,
            mode="tui",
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
        self._composer_restore: Optional[str] = None
        self._token_rate = ""
        self._selector_kind = ""
        self._pending_permission = False
        self._mention_prefix = ""
        # Slash palette live catalogs. Probes run only while that level is open.
        self._live_kind = ""
        self._live_timer = None
        self._probe_inflight = False
        self._probe_gen = 0
        self._slash_static_sent = False
        self._runtime_loading = False
        # TUI /doctor memory section. Session-only; not written to llm.yaml.
        self._doctor_show_memory = True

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
            return ""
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
                return ""
            value = self.config_manager.get_config_value(parts[1])
            if parts[1].endswith("reasoning_effort"):
                value = thinking_level_label(str(value or "high"))
            return f"{parts[1]} = {value}"
        if action == "set":
            if len(parts) < 3:
                return ""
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
        return ""

    def compose(self) -> ComposeResult:
        yield MessageList(id="messages")
        yield InputPanel(id="input-panel")

    def _prompt_status(self) -> PromptTags:
        return self.query_one("#prompt-tags", PromptTags)

    def _refresh_prompt_tags(self) -> None:
        """Recompute Warp-style context pills (branch, path, model)."""
        cwd = self.session.cwd or os.getcwd()
        self.query_one("#prompt-tags", PromptTags).refresh_tags(
            cwd=cwd,
            model=self._model_name,
            rate=self._token_rate,
            todos=sum(1 for item in (self.session.todos or []) if item.get("status") != "done"),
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
        self._refresh_prompt_tags()
        self._prompt_status().update_status(
            model=self._model_name,
            cwd=cwd,
            state="idle",
        )
        from clis.tui.macos_icon import apply_clis_dock_icon

        apply_clis_dock_icon()
        if self.session.messages:
            self._replay_session()

        info = detect_terminal()
        if info.is_warp:
            self.query_one("#messages", MessageList).add_message("system", warp_hint_message())

        self._restore_keyboard_focus()
        self._sync_composer_cwd()
        self._ensure_runtime()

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
        """PageUp — scroll the selector when it is open, otherwise the transcript."""
        selector = self._selector()
        if selector.is_open:
            selector.action_page_up()
            return
        self.query_one("#messages", MessageList).scroll_page_up(animate=False)

    def action_scroll_transcript_down(self) -> None:
        """PageDown — scroll the selector when it is open, otherwise the transcript."""
        selector = self._selector()
        if selector.is_open:
            selector.action_page_down()
            return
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
            messages = self.query_one("#messages", MessageList)
            messages.refresh_user_backgrounds()
            messages.add_message("system", f"Theme: {nxt}")
        except Exception:
            self.ansi_color = not self.ansi_color
            self.query_one("#messages", MessageList).add_message(
                "system", f"ansi_color={self.ansi_color}"
            )

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        """A single-line /command opens the selector. Anything else is an agent turn."""
        text = event.value.strip()
        if not text:
            return
        if self._turn_active:
            self.agent.enqueue_followup(text)
            self.query_one("#messages", MessageList).add_message(
                "system", "Follow-up queued until the current tool batch finishes."
            )
            return
        if event.mode == "command" or ("\n" not in text and text.startswith("/")):
            self._open_selector(text)
            return
        if self.session.permission_mode == "plan" and is_plan_confirmation(text):
            self.session.permission_mode = "default"
            self.session_manager.save(self.session)
            self.query_one("#messages", MessageList).add_message(
                "system", "Plan confirmed. Writes and commands ask again."
            )
        self._start_turn(text)

    def on_composer_slash_requested(self, event: Composer.SlashRequested) -> None:
        """Typing / replaces the composer with the selector."""
        event.stop()
        if self._turn_active:
            return
        self._open_selector(event.draft)

    def on_composer_mention_requested(self, event: Composer.MentionRequested) -> None:
        """Typing @ opens a file list from the session cwd."""
        event.stop()
        if self._turn_active or self._selector().is_open:
            return
        self._open_mentions(event.prefix)

    def on_slash_selector_live_changed(self, event: SlashSelector.LiveChanged) -> None:
        event.stop()
        self._sync_live_catalog(event.live, visible=event.visible)

    def on_slash_selector_closed(self, event: SlashSelector.Closed) -> None:
        event.stop()
        kind = self._selector_kind
        self._selector_kind = ""
        if kind == "permission" and self._pending_permission:
            self._pending_permission = False
            self.agent.decide_permission("deny")
        text = self._composer_restore or ""
        self._composer_restore = None
        self._show_composer(text)

    def on_slash_selector_ran(self, event: SlashSelector.Ran) -> None:
        event.stop()
        if self._selector_kind == "permission":
            self._selector_kind = ""
            self._pending_permission = False
            self.agent.decide_permission(event.text)
            if self._selector().is_open:
                self._selector().close()
            return
        if self._selector_kind == "mention" or event.pick and self._selector_kind == "mention":
            self._selector_kind = ""
            composer = self.query_one("#composer", Composer)
            composer.replace_mention(event.text)
            if self._selector().is_open:
                self._selector().close()
            return
        if event.pick:
            self._pick_tree_entry(event.text)
            return
        self._run_builtin_command(event.text)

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
        selector = self._selector()
        old = selector.slash_context
        fresh.models = old.models
        fresh.models_state = old.models_state
        fresh.refresh_note = old.refresh_note
        fresh.runtime_status = dict(old.runtime_status)
        fresh.sessions = old.sessions
        fresh.sessions_loaded = old.sessions_loaded
        fresh.tree = self._tree_catalog()
        selector.set_context(fresh)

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
        ctx.load_mode = cfg.runtime.load_mode or ""
        ctx.cache_k = cfg.runtime.cache_type_k or ""
        ctx.cache_v = cfg.runtime.cache_type_v or ""
        ctx.ple = cfg.runtime.ple or ""
        ctx.mtp = cfg.runtime.mtp or ""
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
        ctx.tree = self._tree_catalog()
        ctx.permission_mode = self.session.permission_mode or "default"
        ctx.doctor_memory = "on" if self._doctor_show_memory else "off"
        return ctx

    def _tree_catalog(self) -> tuple:
        rows = []
        for depth, message, on_path in self.session.tree_rows():
            preview = " ".join((message.content or "").split())
            if len(preview) > 42:
                preview = preview[:42] + "…"
            mark = "current" if on_path else "branch"
            label = f"{message.role}: {preview}" if preview else message.role
            rows.append((message.id, label, f"{'  ' * depth}{mark}"))
        return tuple(rows)

    def _load_slash_sessions(self) -> None:
        rows = []
        try:
            for item in self.session_manager.store.list_index():
                title = item.get("title") or "untitled"
                when = str(item.get("updated_at") or "")[:19].replace("T", " ")
                rows.append((str(item.get("id") or ""), f"{title}  {when}".strip()))
        except Exception:
            rows = []
        self._selector().update_live(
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
        selector = self._selector()
        changes: dict = {"refresh_note": "Refreshing…"}
        if self._live_kind == "models" and not selector.slash_context.models:
            changes["models_state"] = "loading"
        selector.update_live(**changes)

    @work(thread=True)
    def _probe_live_catalog(self, gen: int, kind: str, provider: str, base_url: str) -> None:
        try:
            if kind == "runtime":
                from clis.agent.runtime_ctl import detect_local_runtimes

                presences = detect_local_runtimes()
                status = {
                    item.provider: ("running" if item.running else "stopped") for item in presences
                }
                self.call_from_thread(self._apply_runtime_probe, gen, status, True)
                return
            try:
                config = self.config_manager.load_llm_config()
                from clis.agent.runtime_manager import list_models

                records = list_models(config, provider)
                names = [item.ref for item in records]
                running, _served, ok = probe_provider_models(provider, base_url)
                if records:
                    ok = True
            except Exception:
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
        selector = self._selector()
        merged, state, note = merge_model_probe(
            selector.slash_context.models,
            ok=ok,
            running=running,
            models=names,
        )
        status = dict(selector.slash_context.runtime_status)
        if ok:
            status[provider] = "running" if running else "stopped"
        selector.update_live(
            models=merged,
            models_state=state,
            refresh_note=note,
            runtime_status=status,
        )

    def _apply_runtime_probe(self, gen: int, status: dict, ok: bool) -> None:
        self._probe_inflight = False
        if gen != self._probe_gen or self._live_kind != "runtime":
            return
        selector = self._selector()
        if not ok:
            selector.update_live(refresh_note="Refresh failed")
            return
        selector.update_live(
            runtime_status=dict(status),
            refresh_note="Updated just now",
        )

    def on_composer_mode_changed(self, event: Composer.ModeChanged) -> None:
        """Mirror the composer mode into the status line."""
        composer = self.query_one("#composer", Composer)
        self._sync_composer_cwd()
        if event.mode != "shell":
            composer.clear_shell_ghost()
        self._prompt_status().update_status(state=f"mode:{event.mode}")

    def on_composer_cancel_requested(self, event: Composer.CancelRequested) -> None:
        event.stop()
        self.action_cancel_turn()

    def on_composer_quit_requested(self, event: Composer.QuitRequested) -> None:
        """Ctrl+C from the composer: clear a draft, or quit on the next press."""
        event.stop()
        self.action_ctrl_c()

    def action_copy_selection(self) -> None:
        """Copy the current composer or transcript selection."""
        self._copy_current_selection()

    def _copy_current_selection(self) -> bool:
        from clis.tui.clipboard import copy_text

        composer = self.query_one("#composer", Composer)
        selected = composer.input.selected_text
        if not selected:
            selected = self.query_one("#messages", MessageList).selected_text()
        if not selected:
            return False
        copy_text(selected, self)
        self._ctrl_c_quit_armed = False
        return True

    def action_ctrl_c(self) -> None:
        """Copy a selection, otherwise clear a draft or quit on the next press."""
        selector = self._selector()
        if selector.is_open:
            selector.close()
            self._ctrl_c_quit_armed = False
            return
        if self._copy_current_selection():
            return
        composer = self.query_one("#composer", Composer)
        messages = self.query_one("#messages", MessageList)
        if self._turn_active:
            self.agent.cancel()
            messages.add_message("system", "Cancelling current turn…")
            return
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
        try:
            from clis.agent.task_memory import complete_session, persist_session_memory

            persist_session_memory(self.session)
            if self.session.messages and not self._turn_active:
                complete_session(self.session)
            self.session_manager.save(self.session)
        except Exception:
            pass
        self.exit()

    def action_cancel_turn(self) -> None:
        """Esc: cancel a turn, step back in the slash palette, or clear the draft."""
        if self._turn_active:
            self.agent.cancel()
            self.query_one("#messages", MessageList).add_message(
                "system", "Cancelling current turn…"
            )
            return
        selector = self._selector()
        if selector.is_open:
            selector.back()
            return
        composer = self.query_one("#composer", Composer)
        if composer._ghost_full:
            composer.clear_shell_ghost()
            return
        if composer.input.text.strip():
            composer.clear_input()
            self.query_one("#messages", MessageList).add_message("system", "Input cleared.")
        elif composer.mode == "command":
            composer.leave_command_mode()
        else:
            self.query_one("#messages", MessageList).add_message(
                "system", "Nothing to cancel. Ctrl+D to quit."
            )

    def _selector(self) -> SlashSelector:
        return self.query_one("#slash-selector", SlashSelector)

    def _keyboard_target(self) -> Widget:
        """Widget that should own keys: the open selector, otherwise the composer."""
        selector = self._selector()
        if selector.is_open:
            return selector
        return self.query_one("#composer", Composer).input

    def _restore_keyboard_focus(self) -> None:
        """Put keys back on the composer or the open selector."""
        try:
            target = self._keyboard_target()
        except Exception:
            return
        if self.screen.focused is not target:
            target.focus()

    def on_app_focus(self) -> None:
        """Switching back from another window or tab restores the input focus."""
        self.call_after_refresh(self._restore_keyboard_focus)

    def on_click(self, event: Click) -> None:
        """A click that reactivates the window must not leave keys on the transcript."""
        try:
            target = self._keyboard_target()
        except Exception:
            return
        clicked = event.widget
        if clicked is not None and (clicked is target or target in clicked.ancestors):
            return
        self.call_after_refresh(self._restore_keyboard_focus)

    def _open_mentions(self, prefix: str) -> None:
        """Replace the composer with a file list for an @ mention."""
        from clis.native import list_files as native_list_files
        from clis.tools.filesystem.walk import LIST_FILE_LIMIT, list_relative
        from clis.tui.commands import SlashCompletion

        cwd = self.session.cwd or os.getcwd()
        files: list[str] = []
        native = native_list_files(cwd, pattern="*", recursive=True, max_files=LIST_FILE_LIMIT)
        if native is not None and not native.get("error"):
            files = [str(item) for item in (native.get("files") or [])]
        else:
            files, _total, _truncated = list_relative(
                __import__("pathlib").Path(cwd), "*", True, LIST_FILE_LIMIT
            )
        needle = (prefix or "").lower()
        rows = []
        for path in files:
            if needle and needle not in path.lower():
                continue
            rows.append(SlashCompletion(path, path, "Insert this path", path, "run"))
            if len(rows) >= 40:
                break
        if not rows:
            rows.append(
                SlashCompletion(prefix or ".", prefix or ".", "No matching file", prefix, "run")
            )
        self._selector_kind = "mention"
        self._mention_prefix = prefix
        self.query_one("#input-panel", InputPanel).show_selector()
        self._selector().open_choices("@ files", "Choose a file", rows, kind="mention")

    def _open_permission(self, event: AgentEvent) -> None:
        """Ask before a write or a command."""
        from clis.tui.commands import SlashCompletion

        tool = str(event.meta.get("tool") or "")
        params = event.meta.get("params")
        arguments = params if isinstance(params, dict) else {}
        preview = str(event.meta.get("preview") or "")
        preview_command = False
        if tool == "execute_command":
            preview = str(arguments.get("command") or "").strip() or "(empty command)"
            preview_command = True
        rows = [
            SlashCompletion("allow_once", "Allow once", "Run this call", "allow_once", "run"),
            SlashCompletion(
                "allow_session",
                "Allow session",
                "Allow this tool for the session",
                "allow_session",
                "run",
            ),
            SlashCompletion("deny", "Deny", "Refuse this call", "deny", "run"),
        ]
        self._selector_kind = "permission"
        self._pending_permission = True
        self.query_one("#input-panel", InputPanel).show_selector()
        self._selector().open_choices(
            event.content or "Confirm",
            "",
            rows,
            kind="permission",
            preview=preview,
            preview_command=preview_command,
        )
        self._prompt_status().update_status(state="confirm")

    def _compact_now(self) -> str:
        """Pack the current session and report what changed."""
        from clis.agent.context_pack import ArtifactStore, PackReport, prepare_conversation
        from clis.agent.local_loop import _task_text
        from clis.agent.session_agent import user_text
        from clis.config.profiles import resolve_actual_window, resolve_desired_window

        config = self.config_manager.load_llm_config()
        actual = resolve_actual_window(config, None) or resolve_desired_window(config)
        store = ArtifactStore(self.session_manager.store.base_dir, self.session.id)
        report = PackReport()
        prepare_conversation(
            self.session.messages,
            actual,
            _task_text(self.session, user_text(self.session) or "compact"),
            store,
            summarize=None,
            report=report,
        )
        self.session.adopt_active_path()
        if report.zero_call or report.full_compact:
            self.session.task_state.compacted = True
            self.session.task_state.inject_state = True
        self.session_manager.save(self.session)
        notes = report.notices()
        return "\n".join(notes) if notes else "History is already within the window."

    def _open_selector(self, draft: str) -> None:
        """Replace the composer with the selector for this slash draft."""
        composer = self.query_one("#composer", Composer)
        composer.clear_input()
        self.query_one("#input-panel", InputPanel).show_selector()
        context = self._slash_context_from_config()
        old = self._selector().slash_context
        context.models = old.models
        context.models_state = old.models_state
        context.refresh_note = old.refresh_note
        context.runtime_status = dict(old.runtime_status)
        context.sessions = old.sessions
        context.sessions_loaded = old.sessions_loaded
        self._selector().open_with(draft, context)

    def _show_composer(self, text: str = "") -> None:
        """Close path back to an empty composer, or a restored draft."""
        panel = self.query_one("#input-panel", InputPanel)
        panel.show_composer()
        composer = self.query_one("#composer", Composer)
        composer.clear_input()
        if text:
            composer.input.load_text(text)
            try:
                composer.input.cursor_location = (0, len(text))
            except Exception:
                pass
            composer._sync_placeholder()
        composer.focus_input()

    def _replay_session(self) -> None:
        """Redraw the transcript from the active path."""
        messages = self.query_one("#messages", MessageList)
        messages.clear_messages()
        if not self.session.messages:
            messages.show_welcome()
            return
        pending_calls: list = []
        for msg in self.session.messages:
            if msg.meta.get("steer"):
                continue
            if msg.role == "assistant":
                reasoning = str(msg.meta.get("reasoning") or "").strip()
                if reasoning and not self._thinking_hidden():
                    messages.add_message("thinking", reasoning)
                pending_calls = list(msg.meta.get("tool_calls") or [])
                messages.add_message("assistant", msg.content, meta=msg.meta)
                continue
            if msg.role == "tool":
                meta = dict(msg.meta)
                call_id = str(meta.get("tool_call_id") or "")
                for call in pending_calls:
                    if not isinstance(call, dict):
                        continue
                    if call_id and str(call.get("id") or "") != call_id:
                        continue
                    arguments = call.get("arguments")
                    if isinstance(arguments, dict):
                        meta["arguments"] = arguments
                    if call.get("name") and not meta.get("tool"):
                        meta["tool"] = call.get("name")
                    break
                messages.add_message("tool", msg.content, meta=meta)
                continue
            role = msg.role if msg.role in ("user", "assistant", "tool", "system") else "system"
            messages.add_message(role, msg.content, meta=msg.meta)

    def _refresh_model_chrome(self) -> None:
        self._model_name = self._resolve_model_name()
        self._refresh_prompt_tags()
        try:
            self._prompt_status().update_status(model=self._model_name)
        except Exception:
            pass

    def _settings_command(self, arg: str) -> str:
        """Apply one /settings row. The caller opens the list when the value is missing."""
        parts = arg.split()
        if len(parts) < 2:
            return ""
        key = parts[0]
        value = parts[1]
        restart = "--restart" in parts[2:]
        suffix = f"{value} --restart" if restart else value
        if key == "provider":
            return self._apply_runtime_command("runtime", value)
        if key == "model.name":
            return self._apply_runtime_command("model", suffix)
        if key == "model.reasoning_effort":
            return self._set_thinking(value)
        if key in ("model.hide_thinking", "model.temperature"):
            self.config_manager.set_config_value(key, value)
            return f"Set {key} = {value}"
        if key == "permission_mode":
            if value not in ("default", "accept_edits", "bypass", "plan"):
                return f"Unknown permission mode: {value}"
            self.session.permission_mode = value
            self.session_manager.save(self.session)
            return f"Set permission_mode = {value}"
        if key in ("context", "kv", "port"):
            return self._apply_runtime_command(key, suffix)
        resource_keys = {
            "load_mode": "load-mode",
            "cache_k": "cache-k",
            "cache_v": "cache-v",
            "ple": "ple",
            "mtp": "mtp",
        }
        if key in resource_keys:
            return self._apply_runtime_command(resource_keys[key], suffix)
        return f"Unknown setting: {key}"

    def _needs_selector(self, name: str, arg: str) -> Optional[str]:
        """Return the draft to open when a command still needs a choice."""
        token = arg.strip()
        if name == "plan" and not arg.strip():
            return "/plan "
        if name in (
            "effort",
            "thinking",
            "model",
            "runtime",
            "context",
            "kv",
            "load-mode",
            "cache-k",
            "cache-v",
            "ple",
            "mtp",
            "port",
            "resume",
        ):
            if not token:
                return f"/{name} "
            return None
        if name == "apply" and not token:
            return "/apply "
        if name == "doctor":
            parts = token.split()
            if not parts:
                return "/doctor "
            if parts[0] == "memory" and len(parts) < 2:
                return "/doctor memory "
            return None
        if name == "tree":
            return "/tree "
        if name == "settings":
            parts = token.split()
            if len(parts) < 2:
                return "/settings " if not parts else f"/settings {parts[0]} "
            return None
        if name == "config":
            parts = token.split()
            if not parts:
                return "/config "
            action = parts[0].lower()
            if action == "get" and len(parts) < 2:
                return "/config get "
            if action == "set" and len(parts) < 3:
                if len(parts) == 1:
                    return "/config set "
                return f"/config set {parts[1]} "
            if action not in ("list", "get", "set"):
                return "/config "
        return None

    def _run_builtin_command(self, text: str) -> None:
        """Run a built-in command. Results stay in the selector."""
        parsed = parse_slash(text)
        selector = self._selector()
        if parsed is None:
            if not selector.is_open:
                self._open_selector("/")
            selector.set_note(f"Unknown command: {text!r}. Try /help")
            return
        name, arg = parsed
        if resolve(name) is None:
            if not selector.is_open:
                self._open_selector(text if text.startswith("/") else f"/{text}")
            selector.set_note(f"Unknown command: /{name}. Try /help")
            return
        draft = self._needs_selector(name, arg)
        if draft is not None:
            if selector.is_open:
                selector.return_to(draft)
            else:
                self._open_selector(draft)
            return
        self._handle_slash(name, arg)

    def _handle_slash(self, name: str, arg: str) -> None:
        """Dispatch a resolved built-in. Nothing from this path enters the transcript."""
        selector = self._selector()
        cmd = resolve(name)
        if cmd is None:
            if not selector.is_open:
                self._open_selector("/")
            selector.set_note(f"Unknown command: /{name}. Try /help")
            return
        key = cmd.handler_key
        if key in ("exit", "quit"):
            self.action_quit_app()
            return
        if key == "compact":
            if self._turn_active:
                selector.set_note("Wait until the current turn finishes.")
                return
            note = self._compact_now()
            self._show_selector_view("/compact", note)
            return
        if key == "plan":
            token = arg.strip().lower()
            if token in ("", "on"):
                self.session.permission_mode = "plan"
            elif token == "off":
                self.session.permission_mode = "default"
            else:
                selector.set_note("Use /plan on or /plan off")
                return
            self.session_manager.save(self.session)
            self._show_selector_view("/plan", f"Plan mode: {self.session.permission_mode}")
            return
        if key == "clear":
            messages = self.query_one("#messages", MessageList)
            messages.clear_messages()
            messages.show_welcome()
            if selector.is_open:
                selector.close()
            return
        if key == "new":
            from clis.agent.task_memory import complete_session

            complete_session(self.session)
            self.session_manager.save(self.session)
            self.session = self.session_manager.create()
            self.agent = SessionAgent(
                session=self.session,
                config_manager=self.config_manager,
                session_manager=self.session_manager,
                auto_approve=False,
                mode="tui",
            )
            self._replay_session()
            self._prompt_status().update_status(state="idle")
            self._refresh_prompt_tags()
            self._sync_composer_cwd()
            if selector.is_open:
                selector.close()
            return
        if key == "resume":
            try:
                self.session = self.session_manager.resume(arg.strip())
            except FileNotFoundError:
                if not selector.is_open:
                    self._open_selector("/resume ")
                selector.set_note(f"Session not found: {arg.strip()}")
                return
            self.agent = SessionAgent(
                session=self.session,
                config_manager=self.config_manager,
                session_manager=self.session_manager,
                auto_approve=False,
                mode="tui",
            )
            self._replay_session()
            self._prompt_status().update_status(state="idle")
            self._refresh_prompt_tags()
            self._sync_composer_cwd()
            if selector.is_open:
                selector.close()
            return
        if key == "help":
            self._show_selector_view("/help", list_help())
            return
        if key == "version":
            self._show_selector_view("/version", f"CLIS {CLIS_VERSION}")
            return
        if key == "doctor":
            self._show_selector_view("/doctor", self._doctor_command(arg))
            return
        if key == "session":
            self._show_selector_view(
                "/session",
                f"Session {self.session.id}\n"
                f"cwd: {self.session.cwd}\n"
                f"messages: {len(self.session.messages)}\n"
                f"updated: {self.session.updated_at}",
            )
            return
        if key == "config":
            parts = arg.split()
            action = parts[0].lower() if parts else "list"
            if action in ("list", "get"):
                try:
                    body = self._config_command(arg or "list")
                except Exception as exc:
                    if not selector.is_open:
                        self._open_selector("/config ")
                    selector.set_note(f"Failed: {exc}")
                    return
                self._show_selector_view("/config", body)
                return
        if (
            key == "runtime"
            and arg.split()[:1]
            and arg.split()[0]
            in (
                "install",
                "upgrade",
                "start",
                "stop",
                "models",
                "pull",
                "rm",
            )
        ):
            text = self._apply_slash("runtime", arg)
            self._show_selector_view("/runtime", text)
            return
        if key == "apply" and "--restart" not in arg.split() and arg.strip() not in ("restart",):
            text = self._apply_runtime_command("apply", "")
            self._show_selector_view("/apply", text)
            return
        try:
            note = self._apply_slash(key, arg)
        except Exception as exc:
            if not selector.is_open:
                self._open_selector(f"/{name} ")
            selector.set_note(f"Failed: {exc}")
            return
        if note.startswith("Error:") or note.startswith("Unknown") or note.startswith("Failed"):
            if not selector.is_open:
                self._open_selector(f"/{name} ")
            selector.set_note(note)
            return
        self._refresh_model_chrome()
        if "--restart" in arg.split() or key == "apply":
            if selector.is_open:
                selector.close()
            return
        if not selector.is_open:
            self._open_selector("/settings " if key == "settings" else f"/{name} ")
            selector = self._selector()
        if key == "settings":
            selector.return_to("/settings ")
        self._push_static_context()
        selector.set_note(note)

    def _apply_slash(self, key: str, arg: str) -> str:
        if key == "effort":
            return self._set_thinking(arg)
        if key == "runtime":
            token = (arg.split() or [""])[0]
            from clis.agent.runtime_manager import is_runtime_action, run_runtime_action

            if is_runtime_action(token):
                rest = arg.split(None, 1)[1] if len(arg.split()) > 1 else ""
                try:
                    config = self.config_manager.load_llm_config()
                except Exception as exc:
                    return f"Error: {exc}"
                result = run_runtime_action(
                    config,
                    token,
                    rest,
                    echo=False,
                    config_manager=self.config_manager,
                )
                return result.message
        if key in (
            "model",
            "runtime",
            "context",
            "kv",
            "load-mode",
            "cache-k",
            "cache-v",
            "ple",
            "mtp",
            "port",
            "apply",
        ):
            return self._apply_runtime_command(key, arg)
        if key == "config":
            return self._config_command(arg)
        if key == "settings":
            return self._settings_command(arg)
        return f"Unknown command: /{key}"

    def _doctor_command(self, arg: str) -> str:
        """Toggle or print the observe-only runtime memory report."""
        parts = arg.split()
        if parts[:1] == ["memory"]:
            value = parts[1].lower() if len(parts) > 1 else ""
            if value not in ("on", "off"):
                return "Use /doctor memory on or /doctor memory off"
            self._doctor_show_memory = value == "on"
        try:
            config = self.config_manager.load_llm_config()
        except Exception:
            config = None
        from clis.agent.runtime_memory import format_memory_report

        header = (
            f"Config present: {self.config_manager.config_exists()}\n"
            f"Model: {self._model_name}\n"
        )
        return header + format_memory_report(
            config=config,
            include_memory=self._doctor_show_memory,
        )

    def _show_selector_view(self, title: str, body: str) -> None:
        selector = self._selector()
        if not selector.is_open:
            self._open_selector("/")
        selector.show_view(title, body)

    def _pick_tree_entry(self, message_id: str) -> None:
        """Move the active leaf. A user entry returns to the composer for a new branch."""
        message = self.session.entry(message_id)
        selector = self._selector()
        if message is None:
            selector.set_note("That entry is no longer in this session")
            return
        if message.role == "user":
            restored = self.session.rewind_before(message_id)
            self.session_manager.save(self.session)
            self._replay_session()
            self._composer_restore = restored.content
            if selector.is_open:
                selector.close()
            else:
                self._show_composer(restored.content)
            return
        self.session.move_leaf(message_id)
        self.session_manager.save(self.session)
        self._replay_session()
        self._composer_restore = ""
        if selector.is_open:
            selector.close()
        else:
            self._show_composer()

    def action_toggle_shell_output(self) -> None:
        """Ctrl+O — expand/collapse Oh My Pi–style shell output cards."""
        messages = self.query_one("#messages", MessageList)
        state = messages.toggle_shell_cards()
        if state is None:
            return
        # Brief status nudge only when cards exist
        self._prompt_status().update_status(state="shell:expanded" if state else "shell:collapsed")

    def _run_shell(self, command: str) -> None:
        """Execute via user shell profile (shell mode — no LLM)."""
        messages = self.query_one("#messages", MessageList)
        self._shell_artifact += 1
        # One Oh My Pi–style card (command + output); no duplicate plain bubble
        self._pending_shell_card = messages.add_shell_pending(
            command, artifact=self._shell_artifact
        )
        self._prompt_status().update_status(state="running command")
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
        messages.scroll_if_following()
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
        status = self._prompt_status()
        if self._runtime_loading and (
            status._state.startswith("loading") or status._state in ("loading", "starting")
        ):
            status.update_status(state=status._state or "loading")
        else:
            status.update_status(state="starting")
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
        if event.type == "status":
            status = self._prompt_status()
            content = event.content or "starting"
            current = status._state or ""
            if content == "starting" and (current.startswith("loading") or current == "loading"):
                return
            status.update_status(state=content)
            occupancy = event.meta.get("occupancy")
            packed = event.meta.get("packed_tokens")
            window = event.meta.get("window")
            if not occupancy and packed is not None and window:
                from clis.agent.prefill_progress import format_occupancy

                occupancy = format_occupancy(int(packed), int(window))
            if occupancy and occupancy not in (event.content or ""):
                self._prompt_status().update_status(
                    state=f"{event.content} · {occupancy}" if event.content else str(occupancy)
                )
            return
        if event.type == "stats":
            self._token_rate = event.content
            self._refresh_prompt_tags()
            packed = event.meta.get("packed_tokens")
            window = event.meta.get("window")
            occupancy = event.meta.get("occupancy")
            if occupancy:
                self._prompt_status().update_status(state=str(occupancy))
            elif packed is not None and window:
                from clis.agent.prefill_progress import format_occupancy

                self._prompt_status().update_status(
                    state=format_occupancy(int(packed), int(window))
                )
            return
        if event.type == "notice":
            messages.add_message("system", event.content)
            return
        if event.type == "permission":
            self._open_permission(event)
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
            shown = dict(params) if isinstance(params, dict) else {}
            preview = event.meta.get("preview")
            if preview:
                shown["_preview"] = preview
            messages.begin_tool(
                str(event.meta.get("tool") or "tool"),
                shown,
            )
            self._prompt_status().update_status(state=f"tool {event.meta.get('tool') or 'tool'}")
        elif event.type == "tool_result":
            messages.finish_tool(event.content, bool(event.meta.get("success", True)))
            if event.meta.get("tool") == "todo_write":
                self._refresh_prompt_tags()
        elif event.type == "done":
            messages.finish_stream("assistant", event.content)
            timing = event.meta.get("timing")
            if timing:
                self._prompt_status().update_status(timing=str(timing))
        elif event.type == "error":
            messages.add_message("error", event.content)
        elif event.type == "cancelled":
            messages.add_message("system", event.content)
            leftover = []
            while True:
                try:
                    leftover.append(self.agent.followups.get_nowait())
                except Exception:
                    break
            if leftover:
                messages.add_message("system", "Dropped a queued follow-up.")
        elif event.type == "warning":
            messages.add_message("system", event.content)
        elif event.type == "text" and event.meta.get("role") == "user":
            messages.add_message("user", event.content)
        elif event.type == "text" and event.meta.get("role") != "user":
            messages.add_message("assistant", event.content)

    def _show_load_status(self, text: str) -> None:
        self._runtime_loading = True
        status = self._prompt_status()
        phrase = text or "loading"
        if self._turn_active:
            current = status._state or ""
            if current in ("starting", "loading", "running") or current.startswith("loading"):
                status.update_status(state=phrase)
            return
        status.update_status(state=phrase)

    def _finish_runtime_load(self, ok: bool, message: str) -> None:
        self._runtime_loading = False
        if self._turn_active:
            return
        if ok:
            self._prompt_status().update_status(state="idle")
            return
        self._prompt_status().update_status(state="load failed")
        if message:
            self.query_one("#messages", MessageList).add_message("error", message)

    @work(thread=True)
    def _ensure_runtime(self) -> None:
        """Start or wait for the configured runtime and show load progress."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        if not self.config_manager.llm_config_path.exists():
            return
        try:
            config = self.config_manager.load_llm_config()
        except (ValueError, OSError):
            return
        from clis.agent.runtime_manager import begin_runtime_preload, wait_runtime_preload
        from clis.config.profiles import is_local_provider

        if not is_local_provider(config.provider):
            return
        begin_runtime_preload(config)
        result = wait_runtime_preload(
            config,
            on_progress=lambda text: self.call_from_thread(self._show_load_status, text),
        )
        self.call_from_thread(self._finish_runtime_load, result.ok, result.message)

    def _turn_finished(self) -> None:
        self._turn_active = False
        if self._runtime_loading:
            return
        self._prompt_status().update_status(state="idle")
        # Refresh tags in case cwd/branch changed during the turn
        self._refresh_prompt_tags()
        composer = self.query_one("#composer", Composer)
        composer.busy = False
        composer.focus_input()

    def action_quit(self) -> None:
        # Keep Textual's default action_quit name working
        self.action_quit_app()
