"""
System commands - System info, version, doctor, etc.
"""

import click


@click.command(name="update")
def update() -> None:
    """Install or upgrade CLIS from Homebrew."""
    import shutil
    import subprocess
    import sys

    from clis.install import brew_formula, brew_keg_name, brew_update_commands

    if shutil.which("brew") is None:
        click.echo(
            "Homebrew is not on PATH. Install it from https://brew.sh "
            "then run: brew install geoion/tap/clis",
            err=True,
        )
        sys.exit(1)

    formula = brew_formula()
    listed = subprocess.run(
        ["brew", "list", "--formula", brew_keg_name(formula)],
        capture_output=True,
        text=True,
    )
    for cmd in brew_update_commands(listed.returncode == 0, formula):
        click.echo("+ " + " ".join(cmd))
        result = subprocess.run(cmd)
        if result.returncode != 0:
            sys.exit(result.returncode)


@click.command(name="version")
def version() -> None:
    """Show version information"""
    from clis import __version__
    from clis.utils.platform import get_platform, get_clis_dir

    click.echo(f"CLIS version {__version__}")
    click.echo(f"Platform: {get_platform()}")
    click.echo(f"Config directory: {get_clis_dir()}")


@click.command(name="doctor")
def doctor() -> None:
    """Check CLIS environment and configuration"""
    import platform
    import sys
    from pathlib import Path
    from rich.console import Console
    from rich.table import Table

    from clis import __version__
    from clis.config import ConfigManager
    from clis.utils.platform import get_clis_dir, get_platform

    console = Console()
    console.print("\n[bold cyan]🏥 CLIS Doctor - Environment Check[/bold cyan]\n")

    # System Info
    console.print("[bold]System Information:[/bold]")
    sys_table = Table(show_header=False)
    sys_table.add_column("Key", style="cyan")
    sys_table.add_column("Value", style="green")

    sys_table.add_row("CLIS Version", __version__)
    sys_table.add_row(
        "Python Version",
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    )
    from clis.native import native_status

    sys_table.add_row("Native module", native_status())
    sys_table.add_row("Platform", get_platform())
    sys_table.add_row("OS", f"{platform.system()} {platform.release()}")
    sys_table.add_row("Architecture", platform.machine())

    console.print(sys_table)

    # Configuration
    console.print("\n[bold]Configuration:[/bold]")
    config_manager = ConfigManager()
    config_dir = get_clis_dir() / "config"

    config_table = Table(show_header=False)
    config_table.add_column("Item", style="cyan")
    config_table.add_column("Status", style="green")

    # Check config directory
    if config_dir.exists():
        config_table.add_row("Config Directory", f"✅ {config_dir}")
    else:
        config_table.add_row("Config Directory", f"❌ Not found: {config_dir}")

    # Check config files
    required_configs = ["llm.yaml", "safety.yaml", "base.yaml"]
    for config_file in required_configs:
        config_path = config_dir / config_file
        if config_path.exists():
            config_table.add_row(f"  {config_file}", "✅ Found")
        else:
            config_table.add_row(f"  {config_file}", "❌ Missing")

    console.print(config_table)

    # LLM Configuration
    console.print("\n[bold]LLM Configuration:[/bold]")
    llm_config = None
    try:
        llm_config = config_manager.load_llm_config()
        llm_table = Table(show_header=False)
        llm_table.add_column("Key", style="cyan")
        llm_table.add_column("Value", style="green")

        llm_table.add_row("Provider", llm_config.provider)
        llm_table.add_row("Model", llm_config.model.name)

        if llm_config.provider == "unsloth":
            import os

            if llm_config.api.key or os.environ.get("UNSLOTH_API_KEY"):
                llm_table.add_row("API Key", "set")
            else:
                llm_table.add_row("API Key", "missing (UNSLOTH_API_KEY)")

        console.print(llm_table)

    except Exception as e:
        llm_config = None
        console.print(f"[red]❌ Error loading LLM config: {e}[/red]")

    console.print("\n[bold]Local runtimes:[/bold]")
    try:
        from clis.agent.runtime_manager import format_status

        console.print(format_status(llm_config), markup=False, highlight=False)
    except Exception as e:
        console.print(f"[red]  Error checking runtimes: {e}[/red]")

    console.print("\n[bold]Runtime memory:[/bold]")
    try:
        from clis.agent.runtime_memory import format_memory_report

        console.print(
            format_memory_report(config=llm_config, include_full_checks=False),
            markup=False,
            highlight=False,
        )
    except Exception as e:
        console.print(f"[red]  Error reading runtime memory: {e}[/red]")

    # Skills
    console.print("\n[bold]Skills:[/bold]")
    try:
        from clis.router import SkillRouter

        router = SkillRouter()
        skills = router.list_skills()

        console.print(f"  Found {len(skills)} skill(s)")
        if skills:
            for skill in skills[:5]:  # Show first 5
                console.print(f"    • {skill}")
            if len(skills) > 5:
                console.print(f"    ... and {len(skills) - 5} more")
    except Exception as e:
        console.print(f"[red]  Error loading skills: {e}[/red]")

    # Dependencies
    console.print("\n[bold]Dependencies:[/bold]")
    deps_table = Table(show_header=False)
    deps_table.add_column("Package", style="cyan")
    deps_table.add_column("Status", style="green")

    required_deps = ["click", "rich", "pydantic", "yaml"]
    for dep in required_deps:
        try:
            __import__(dep)
            deps_table.add_row(dep, "✅ Installed")
        except ImportError:
            deps_table.add_row(dep, "❌ Missing")

    console.print(deps_table)

    # Summary
    console.print("\n[bold green]✅ Environment check complete![/bold green]")
    console.print("\n💡 Tips:")
    console.print("  • Run [cyan]clis init[/cyan] to initialize configuration")
    console.print("  • Run [cyan]clis update[/cyan] to install or upgrade from Homebrew")
    console.print("  • Run [cyan]clis skill list[/cyan] to see available skills")
    console.print("  • Run [cyan]clis config show[/cyan] to view configuration")


def _choose_detected_model(models, explicit_provider: bool):
    """Pick a model the running server already listed."""
    if not models:
        return None
    if len(models) == 1 or explicit_provider:
        return models[0]
    click.echo("Loaded models:")
    for index, name in enumerate(models, start=1):
        click.echo(f"  {index}. {name}")
    pick = click.prompt(
        "Select model",
        type=click.Choice([str(number) for number in range(1, len(models) + 1)]),
        default="1",
    )
    return models[int(pick) - 1]


@click.command(name="init")
@click.option(
    "--provider",
    type=click.Choice(["ollama", "strata", "unsloth", "llamacpp"]),
    help="Local runtime to use",
)
def init(provider: str = None) -> None:
    """Initialize CLIS configuration for a local runtime.

    This writes configuration files in ~/.clis/config/.
    """
    from clis.config import ConfigManager

    click.echo("Welcome to CLIS.")
    click.echo()

    config_manager = ConfigManager()

    if config_manager.config_exists():
        if not click.confirm("Configuration already exists. Overwrite?", default=False):
            click.echo("Initialization cancelled.")
            return

    from clis.agent.runtime_ctl import (
        detect_local_runtimes,
        format_runtime_scan,
        preferred_runtime_index,
    )

    explicit = provider is not None
    presences = detect_local_runtimes()
    click.echo(format_runtime_scan(presences))
    click.echo()

    if provider is None:
        default_index = preferred_runtime_index(presences)
        choice = click.prompt(
            "Select runtime",
            type=click.Choice([str(index) for index in range(1, len(presences) + 1)]),
            default=str(default_index + 1),
        )
        provider = presences[int(choice) - 1].provider

    selected = next(item for item in presences if item.provider == provider)
    click.echo(f"\nSelected runtime: {provider}")
    if not selected.installed and not selected.running:
        click.echo(
            f"{provider} is not on PATH and its default server is not running. "
            "The config will still be written."
        )
    if provider in ("ollama", "llamacpp") and not selected.installed:
        from clis.agent.runtime_manager import install_plan, install_runtime

        plan = install_plan(provider, upgrade=False)
        click.echo(plan.message)
        if plan.ok and plan.argv and click.confirm(f"Install {provider} now?", default=False):
            result = install_runtime(provider)
            click.echo(result.message)

    model = _choose_detected_model(selected.models, explicit_provider=explicit)
    if model:
        click.echo(f"Using model {model}")
    else:
        click.echo("No loaded model was reported. llm.yaml keeps the name qwen4 until /model.")

    api_key = None
    if provider == "unsloth":
        click.echo("\nUnsloth requests need an API key (sk-unsloth-...).")
        if click.confirm("Enter the API key now?", default=False):
            api_key = click.prompt("API key", hide_input=True)
        else:
            click.echo("Set UNSLOTH_API_KEY or put the key in llm.yaml before the first request.")

    click.echo("\nCreating configuration files...")
    try:
        config_manager.initialize(
            provider,
            api_key=api_key,
            model=model,
            base_url=selected.base_url if selected.running else None,
        )
        click.echo("Configuration files created.")

        from clis.utils.platform import get_clis_dir

        config_dir = get_clis_dir() / "config"
        click.echo(f"\n📁 Configuration directory: {config_dir}")
        click.echo("\nYou can edit these files to customize your settings:")
        click.echo("  • llm.yaml - LLM provider and model settings")
        click.echo("  • safety.yaml - Safety and security settings")
        click.echo("  • base.yaml - General settings")

        click.echo("\n🎉 CLIS is ready to use!")
        click.echo("\nNext steps:")
        click.echo("  • Run [cyan]clis doctor[/cyan] to verify installation")
        click.echo("  • Run [cyan]clis skill list[/cyan] to see available skills")
        click.echo("  • Run clis to open the TUI")

    except Exception as e:
        click.echo(f"\n❌ Error: {e}")
        click.echo("Please check the error message and try again.")
