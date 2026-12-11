"""``clis runtime`` — show or relaunch the local model server."""

from __future__ import annotations

import click

from clis.config import ConfigManager


@click.group(name="runtime")
def runtime_cli():
    """Inspect or relaunch the local model runtime."""


@runtime_cli.command(name="status")
def runtime_status() -> None:
    """Show the configured runtime and the equivalent CLI."""
    from clis.agent.runtime_ctl import handle_runtime_command

    result = handle_runtime_command(ConfigManager(), "runtime", "")
    click.echo(result.message)
    if result.argv:
        click.echo(" ".join(result.argv))


@runtime_cli.command(name="plan")
def runtime_plan() -> None:
    """Print the launch command without starting anything."""
    from clis.agent.runtime_ctl import handle_runtime_command

    result = handle_runtime_command(ConfigManager(), "apply", "")
    click.echo(result.message)


@runtime_cli.command(name="apply")
@click.option("--restart", is_flag=True, help="Relaunch Strata or Unsloth with the saved flags")
def runtime_apply(restart: bool) -> None:
    """Relaunch only when --restart is passed."""
    from clis.agent.runtime_ctl import handle_runtime_command

    arg = "--restart" if restart else ""
    result = handle_runtime_command(ConfigManager(), "apply", arg)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)
