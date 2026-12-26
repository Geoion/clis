"""Headless one-shot runner for ``clis -p/--print`` (no TUI)."""

from __future__ import annotations

from typing import Optional

import click

from clis.agent.session_agent import SessionAgent
from clis.config import ConfigManager
from clis.session.manager import SessionManager


def _thinking_hidden(config_manager: ConfigManager) -> bool:
    try:
        return bool(config_manager.load_llm_config().model.hide_thinking)
    except Exception:
        return False


def run_print(
    query: str,
    config_manager: Optional[ConfigManager] = None,
    verbose: bool = False,
    max_wall_seconds: Optional[float] = None,
    max_total_tokens: Optional[int] = None,
    permission: str = "full",
) -> int:
    """
    Run a single headless turn and print the final result to stdout.

    Returns:
        Exit code 0 on success, 1 on error, 3 when the turn is incomplete,
        130 on cancel
    """
    from clis.utils.timing import log_startup, mark

    mark("print_ready")
    log_startup()
    config_manager = config_manager or ConfigManager()
    if not config_manager.config_exists():
        click.echo("Error: Configuration not found. Please run 'clis init' first.", err=True)
        return 1

    try:
        from clis.agent.runtime_manager import begin_runtime_preload

        begin_runtime_preload(config_manager.load_llm_config())
    except (ValueError, OSError):
        pass

    from clis.agent.headless_policy import normalize_headless_permission

    tier = normalize_headless_permission(permission)
    if not tier:
        click.echo(
            "Error: --permission must be full, workspace, or readonly.",
            err=True,
        )
        return 1

    session_manager = SessionManager()
    session = session_manager.create()
    agent = SessionAgent(
        session=session,
        config_manager=config_manager,
        session_manager=session_manager,
        auto_approve=True,
        mode="print",
        max_wall_seconds=max_wall_seconds,
        max_total_tokens=max_total_tokens,
        headless_permission=tier,
    )

    code = 0
    final = ""
    outcome = "completed"
    finished = False
    last_status = ""
    pending_nl = False

    def _end_stream_line() -> None:
        nonlocal pending_nl
        if pending_nl:
            click.echo(err=True)
            pending_nl = False

    try:
        for event in agent.run_turn(query):
            # Keep draining after done/error/cancel so the session save runs.
            if finished:
                continue
            if event.type == "text" and event.meta.get("stream") == "delta":
                if verbose and event.content:
                    click.echo(event.content, nl=False, err=True)
                    pending_nl = not event.content.endswith("\n")
                continue
            if event.type == "done":
                final = event.content or ""
                outcome = str(event.meta.get("outcome") or "completed")
                timing = event.meta.get("timing")
                if timing:
                    click.echo(str(timing), err=True)
                if outcome != "completed":
                    from clis.agent.budget import EXIT_INCOMPLETE, INCOMPLETE_OUTCOMES

                    if outcome in INCOMPLETE_OUTCOMES:
                        code = EXIT_INCOMPLETE
                        if final:
                            click.echo(final, err=True)
                finished = True
                continue
            if event.type == "error":
                click.echo(event.content, err=True)
                code = 1
                finished = True
                continue
            if event.type == "cancelled":
                click.echo(event.content, err=True)
                code = 130
                finished = True
                continue
            if event.type == "warning" and event.content:
                _end_stream_line()
                click.echo(event.content, err=True)
                continue
            if event.type == "status" and event.content and event.meta.get("phase") == "loading":
                if event.content != last_status:
                    last_status = event.content
                    _end_stream_line()
                    click.echo(event.content, err=True)
                continue
            if not verbose:
                continue
            if event.type in ("status", "notice") and event.content:
                if event.content != last_status:
                    last_status = event.content
                    _end_stream_line()
                    click.echo(event.content, err=True)
                continue
            if event.type == "stats" and event.content:
                _end_stream_line()
                click.echo(f"[stats] {event.content}", err=True)
            elif (
                event.type == "thinking"
                and event.meta.get("stream") == "delta"
                and not _thinking_hidden(config_manager)
            ):
                click.echo(event.content, nl=False, err=True)
                pending_nl = not event.content.endswith("\n")
            elif event.type == "tool_start":
                _end_stream_line()
                click.echo(f"[tool] {event.content}", err=True)
            elif event.type == "tool_result":
                _end_stream_line()
                preview = event.content[:200].replace("\n", " ")
                click.echo(f"[result] {preview}", err=True)
        _end_stream_line()
        try:
            from clis.agent.task_memory import complete_session, persist_session_memory

            persist_session_memory(session)
            if code == 0 and outcome == "completed":
                complete_session(session)
            session_manager.save(session)
        except Exception:
            pass
        if final and (code == 0 or code == 3):
            click.echo(final)
        return code
    except KeyboardInterrupt:
        agent.cancel()
        click.echo("Cancelled", err=True)
        return 130
    except Exception as exc:
        click.echo(f"Error: {exc}", err=True)
        return 1
