"""
Config commands - Configuration management.
"""

from typing import Optional

import click

from clis.config import ConfigManager


@click.group(name="config")
def config_cli():
    """Configuration management"""
    pass


@config_cli.command(name="show")
def show_config() -> None:
    """Show all configuration values"""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    config_manager = ConfigManager()

    # Load all configs
    try:
        llm_config = config_manager.load_llm_config()
        safety_config = config_manager.load_safety_config()

        # LLM Configuration
        console.print("\n[bold cyan]🤖 LLM Configuration[/bold cyan]")
        llm_table = Table(show_header=True, header_style="bold magenta")
        llm_table.add_column("Key", style="cyan")
        llm_table.add_column("Value", style="green")

        from clis.config.profiles import thinking_level_label

        llm_table.add_row("Provider", llm_config.provider)
        llm_table.add_row("Model", llm_config.model.name)
        llm_table.add_row(
            "Thinking",
            thinking_level_label(llm_config.model.reasoning_effort or "high"),
        )
        llm_table.add_row("Hide thinking", str(llm_config.model.hide_thinking).lower())
        llm_table.add_row("Temperature", str(llm_config.model.temperature))
        llm_table.add_row("Max Tokens", str(llm_config.model.max_tokens))
        llm_table.add_row("Context Window", str(llm_config.model.context.window_size))

        console.print(llm_table)

        # Safety Configuration
        console.print("\n[bold cyan]🛡️  Safety Configuration[/bold cyan]")
        safety_table = Table(show_header=True, header_style="bold magenta")
        safety_table.add_column("Key", style="cyan")
        safety_table.add_column("Value", style="green")

        safety_table.add_row("Blacklist Enabled", str(safety_config.blacklist.enabled))
        safety_table.add_row("Dry Run", str(safety_config.dry_run.enabled))
        safety_table.add_row("Risk Scoring", str(safety_config.risk.enabled))
        safety_table.add_row("Max Iterations", str(safety_config.agent.max_iterations))

        console.print(safety_table)

    except Exception as e:
        console.print(f"[red]Error loading configuration: {e}[/red]")


@config_cli.command(name="list")
def list_config() -> None:
    """List the settings used by /config and /effort."""
    from clis.config.profiles import thinking_level_label

    cfg = ConfigManager().load_llm_config()
    rows = (
        ("provider", cfg.provider),
        ("model.name", cfg.model.name),
        ("model.reasoning_effort", thinking_level_label(cfg.model.reasoning_effort or "high")),
        ("model.hide_thinking", str(cfg.model.hide_thinking).lower()),
        ("model.temperature", cfg.model.temperature),
    )
    for key, value in rows:
        click.echo(f"{key:<24} {value}")


@config_cli.command(name="get")
@click.argument("key")
def get_config(key: str) -> None:
    """Get a configuration value

    Examples:
        clis config get llm.provider
        clis config get safety.max_iterations
    """
    from clis.config.profiles import thinking_level_label

    config_manager = ConfigManager()
    try:
        value = config_manager.get_config_value(key)
        if key.endswith("reasoning_effort"):
            value = thinking_level_label(str(value or "high"))
        click.echo(f"{key} = {value}")
    except KeyError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1)
    except Exception as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1)


@config_cli.command(name="set")
@click.argument("key")
@click.argument("value")
@click.option(
    "--restart", is_flag=True, help="Relaunch Strata or Unsloth when the setting is launch-scoped"
)
def set_config(key: str, value: str, restart: bool) -> None:
    """Set a configuration value and write ~/.clis/config.

    Examples:
        clis config set llm.model.temperature 1.0
        clis config set llm.model.reasoning_effort off
        clis config set llm.provider strata
        clis config set llm.runtime.context 256k --restart
    """
    from clis.agent.runtime_ctl import handle_runtime_command

    config_manager = ConfigManager()
    normalized = key[4:] if key.startswith("llm.") else key
    launch_keys = {
        "provider": "runtime",
        "runtime.context": "context",
        "runtime.model": "model",
        "runtime.kv": "kv",
        "runtime.load_mode": "load-mode",
        "runtime.cache_type_k": "cache-k",
        "runtime.cache_type_v": "cache-v",
        "runtime.ple": "ple",
        "runtime.mtp": "mtp",
        "runtime.port": "port",
        "model.name": "model",
        "model.context.desired_window": "context",
    }
    try:
        if normalized in launch_keys and normalized != "provider":
            command = launch_keys[normalized]
            arg = value if not restart else f"{value} --restart"
            result = handle_runtime_command(config_manager, command, arg)
            click.echo(result.message)
            if not result.ok:
                raise SystemExit(1)
            return
        if normalized.endswith("reasoning_effort"):
            from clis.config.profiles import save_thinking_level

            label = save_thinking_level(config_manager, value)
            click.echo(f"Set {key} = {label}")
            return
        if normalized == "provider":
            if value not in {"ollama", "strata", "unsloth", "llamacpp"}:
                click.echo(
                    "Error: CLIS only runs ollama, strata, unsloth, or llamacpp.",
                    err=True,
                )
                raise SystemExit(1)
            result = handle_runtime_command(config_manager, "runtime", value)
            click.echo(result.message)
            return
        config_manager.set_config_value(key, value)
        click.echo(f"Set {key} = {value}")
    except (KeyError, ValueError, TypeError) as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1)


@config_cli.command(name="reset")
@click.option("--confirm", is_flag=True, help="Skip confirmation")
def reset_config(confirm: bool) -> None:
    """Reset configuration to default values"""
    if not confirm:
        if not click.confirm("Are you sure you want to reset all configuration?"):
            click.echo("Cancelled.")
            return

    config_manager = ConfigManager()

    try:
        # Recreate default configs
        config_manager.initialize()
        click.echo("[green]✅ Configuration reset to defaults[/green]")
    except Exception as e:
        click.echo(f"[red]Error: {e}[/red]")


@config_cli.command(name="path")
def show_config_path() -> None:
    """Show configuration directory path"""
    from clis.utils.platform import get_clis_dir

    config_dir = get_clis_dir() / "config"
    click.echo(f"Configuration directory: {config_dir}")

    # List config files
    if config_dir.exists():
        click.echo("\nConfig files:")
        for config_file in sorted(config_dir.glob("*.yaml")):
            click.echo(f"  • {config_file.name}")
