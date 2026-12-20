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
) -> int:
    """
    Run a single headless turn and print the final result to stdout.

    Returns:
        Exit code 0 on success, 1 on error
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

    session_manager = SessionManager()
    session = session_manager.create()
    agent = SessionAgent(
        session=session,
        config_manager=config_manager,
        session_manager=session_manager,
        auto_approve=True,
    )

    streamed = False
    try:
        for event in agent.run_turn(query):
            if event.type == "text" and event.meta.get("stream") == "delta":
                click.echo(event.content, nl=False)
                streamed = True
                continue
            if event.type == "done":
                if streamed:
                    click.echo()
                elif event.content:
                    click.echo(event.content)
                timing = event.meta.get("timing")
                if timing:
                    click.echo(str(timing), err=True)
                return 0
            if event.type == "error":
                click.echo(event.content, err=True)
                return 1
            if event.type == "cancelled":
                click.echo(event.content, err=True)
                return 130
            if event.type == "warning" and event.content:
                click.echo(event.content, err=True)
                continue
            if event.type == "status" and event.content and event.meta.get("phase") == "loading":
                click.echo(event.content, err=True)
                continue
            if not verbose:
                continue
            if event.type in ("status", "notice") and event.content:
                click.echo(event.content, err=True)
                continue
            if event.type == "stats" and event.content:
                click.echo(f"\n[stats] {event.content}", err=True)
            elif (
                event.type == "thinking"
                and event.meta.get("stream") == "delta"
                and not _thinking_hidden(config_manager)
            ):
                click.echo(event.content, nl=False, err=True)
            elif event.type == "tool_start":
                click.echo(f"\n[tool] {event.content}", err=True)
            elif event.type == "tool_result":
                preview = event.content[:200].replace("\n", " ")
                click.echo(f"\n[result] {preview}", err=True)
        return 0
    except KeyboardInterrupt:
        agent.cancel()
        click.echo("Cancelled", err=True)
        return 130
    except Exception as exc:
        click.echo(f"Error: {exc}", err=True)
        return 1
