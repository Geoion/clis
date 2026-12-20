"""``clis runtime`` — inspect, install, start, and manage local models."""

from __future__ import annotations

import click

from clis.config import ConfigManager


def _config():
    manager = ConfigManager()
    try:
        return manager, manager.load_llm_config()
    except ValueError:
        from clis.config.models import LLMConfig

        return manager, LLMConfig()


@click.group(name="runtime")
def runtime_cli():
    """Inspect or manage the local model runtime."""


@runtime_cli.command(name="status")
def runtime_status() -> None:
    """Show every local runtime: install, server, and models."""
    from clis.agent.runtime_manager import format_status

    _manager, config = _config()
    click.echo(format_status(config))


@runtime_cli.command(name="plan")
def runtime_plan() -> None:
    """Print the launch command without starting anything."""
    from clis.agent.runtime_ctl import handle_runtime_command

    result = handle_runtime_command(ConfigManager(), "apply", "")
    click.echo(result.message)


@runtime_cli.command(name="apply")
@click.option("--restart", is_flag=True, help="Relaunch the current runtime with the saved flags")
def runtime_apply(restart: bool) -> None:
    """Relaunch only when --restart is passed."""
    from clis.agent.runtime_ctl import handle_runtime_command

    arg = "--restart" if restart else ""
    result = handle_runtime_command(ConfigManager(), "apply", arg)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)


def _install_or_upgrade(provider: str, upgrade: bool, yes: bool) -> None:
    from clis.agent.runtime_manager import install_plan, install_runtime

    _manager, config = _config()
    chosen = provider or config.provider
    plan = install_plan(chosen, upgrade=upgrade)
    click.echo(plan.message)
    if not plan.ok or not plan.argv:
        raise SystemExit(1)
    if not yes and not click.confirm("Run this command?", default=False):
        click.echo("Cancelled.")
        raise SystemExit(1)
    result = install_runtime(chosen, upgrade=upgrade)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)


@runtime_cli.command(name="install")
@click.argument("provider", required=False)
@click.option("--yes", is_flag=True, help="Run the install command without asking")
def runtime_install(provider: str, yes: bool) -> None:
    """Install a runtime. Prints the command and asks first."""
    _install_or_upgrade(provider or "", False, yes)


@runtime_cli.command(name="upgrade")
@click.argument("provider", required=False)
@click.option("--yes", is_flag=True, help="Run the upgrade command without asking")
def runtime_upgrade(provider: str, yes: bool) -> None:
    """Upgrade an installed runtime. Prints the command and asks first."""
    _install_or_upgrade(provider or "", True, yes)


@runtime_cli.command(name="start")
def runtime_start() -> None:
    """Start the configured runtime when its server is not running."""
    from clis.agent.runtime_manager import start_runtime

    _manager, config = _config()
    result = start_runtime(config)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)


@runtime_cli.command(name="stop")
@click.argument("provider", required=False)
def runtime_stop(provider: str) -> None:
    """Stop a runtime process that CLIS started."""
    from clis.agent.runtime_manager import stop_runtime

    _manager, config = _config()
    result = stop_runtime(provider or config.provider)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)


@runtime_cli.command(name="models")
@click.argument("provider", required=False)
def runtime_models(provider: str) -> None:
    """List models from the runtime's own model manager."""
    from clis.agent.runtime_manager import format_models, list_models

    _manager, config = _config()
    click.echo(format_models(list_models(config, provider or config.provider)))


@runtime_cli.command(name="pull")
@click.argument("name")
def runtime_pull(name: str) -> None:
    """Pull a model with the current runtime's own command."""
    from clis.agent.runtime_manager import pull_model

    manager, config = _config()
    result = pull_model(config, name, echo=True)
    if result.ok:
        manager.save_llm_config(config)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)


@runtime_cli.command(name="rm")
@click.argument("name")
def runtime_rm(name: str) -> None:
    """Remove a model with the current runtime's own command."""
    from clis.agent.runtime_manager import remove_model

    manager, config = _config()
    result = remove_model(config, name)
    if result.ok and config.provider == "llamacpp":
        manager.save_llm_config(config)
    click.echo(result.message)
    if not result.ok:
        raise SystemExit(1)
