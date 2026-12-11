"""Headless one-shot runner for ``clis -p/--print`` (no TUI)."""

from __future__ import annotations

import sys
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
    config_manager = config_manager or ConfigManager()
    if not config_manager.config_exists():
        click.echo("Error: Configuration not found. Please run 'clis init' first.", err=True)
        return 1

    session_manager = SessionManager()
    session = session_manager.create()
    agent = SessionAgent(
        session=session,
        config_manager=config_manager,
        session_manager=session_manager,
        auto_approve=True,
    )

    try:
        if verbose:
            for event in agent.run_turn(query):
                if event.type == "stats" and event.content:
                    click.echo(f"[stats] {event.content}", err=True)
                elif (
                    event.type == "thinking"
                    and not event.meta.get("prompt_tokens")
                    and not _thinking_hidden(config_manager)
                ):
                    text = (event.content or "").strip()
                    if text:
                        click.echo(f"[thinking]\n{text}\n", err=True)
                elif event.type == "tool_start":
                    click.echo(f"[tool] {event.content}", err=True)
                elif event.type == "tool_result":
                    preview = event.content[:200].replace("\n", " ")
                    click.echo(f"[result] {preview}", err=True)
                elif event.type == "done":
                    click.echo(event.content)
                    return 0
                elif event.type == "error":
                    click.echo(event.content, err=True)
                    return 1
                elif event.type == "cancelled":
                    click.echo(event.content, err=True)
                    return 130
            return 0

        result = agent.run_turn_collect(query)
        if result.startswith("Error:"):
            click.echo(result, err=True)
            return 1
        click.echo(result)
        return 0
    except KeyboardInterrupt:
        agent.cancel()
        click.echo("Cancelled", err=True)
        return 130
    except Exception as exc:
        click.echo(f"Error: {exc}", err=True)
        return 1
