"""
CLIS Click entrypoint.

Product path:
  bare ``clis``           → Textual TUI (see ``main`` when no subcommand)
  ``clis -p/--print``     → headless one-shot (``tui.print_runner``)
  ``--resume`` / ``--continue`` → open TUI on an existing session

Admin subcommands: init, doctor, config, runtime, skill, memory, version.
``clis run`` is a migration stub only (exit 2).
Turns always use the local Ollama, Strata, Unsloth, or llama.cpp tool loop.
"""

import sys
from typing import List, Optional

import click

from clis import __version__
from clis.config import ConfigManager
from clis.utils.timing import enable, log_startup, mark


@click.group(invoke_without_command=True)
@click.version_option(version=__version__, prog_name="clis")
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose output")
@click.option("--minimal", is_flag=True, help="Minimal output")
@click.option("--debug", is_flag=True, help="Enable debug output")
@click.option(
    "-p",
    "--print",
    "print_query",
    type=str,
    default=None,
    help="Run one headless query and print the result (non-interactive)",
)
@click.option(
    "--max-seconds",
    type=float,
    default=None,
    help="Turn wall-clock cap in seconds for clis -p (0 or unset leaves the cap off)",
)
@click.option(
    "--max-tokens",
    type=int,
    default=None,
    help="Turn token cap for clis -p: prompt plus completion (0 or unset leaves the cap off)",
)
@click.option(
    "--permission",
    "print_permission",
    type=click.Choice(["full", "workspace", "readonly"], case_sensitive=False),
    default="full",
    show_default=True,
    help="Headless permission tier for -p/--print. Tightened tiers must be chosen explicitly.",
)
@click.option(
    "--resume",
    "resume_id",
    type=str,
    default=None,
    help="Resume a session by id in the TUI",
)
@click.option(
    "--continue",
    "continue_session",
    is_flag=True,
    help="Continue the most recent session in the TUI",
)
@click.pass_context
def main(
    ctx: click.Context,
    verbose: bool,
    minimal: bool,
    debug: bool,
    print_query: Optional[str],
    max_seconds: Optional[float],
    max_tokens: Optional[int],
    print_permission: str,
    resume_id: Optional[str],
    continue_session: bool,
) -> None:
    """
    CLIS - AI coding agent for the terminal.

    Run `clis` to open the interactive TUI.
    Use `clis -p \"query\"` for headless one-shot runs (scripts/CI).

    Examples:
        clis
        clis --continue
        clis --resume abc123
        clis -p "list Python files in src"
    """
    # Store global options in context
    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    ctx.obj["minimal"] = minimal
    ctx.obj["debug"] = debug
    if debug:
        enable()
    mark("cli_ready")

    if ctx.invoked_subcommand is not None:
        return

    # Headless one-shot. Textual stays unimported.
    if print_query is not None:
        from clis.tui.print_runner import run_print

        code = run_print(
            print_query,
            verbose=verbose or debug,
            max_wall_seconds=max_seconds,
            max_total_tokens=max_tokens,
            permission=print_permission,
        )
        sys.exit(code)

    if (print_permission or "full").strip().lower() != "full":
        click.echo("Error: --permission applies only to clis -p/--print.", err=True)
        sys.exit(1)

    # Config before Textual, so a missing setup exits without loading the UI.
    config_manager = ConfigManager()
    if not config_manager.config_exists():
        mark("config_missing")
        log_startup()
        click.echo("Warning: Configuration not found. Please run 'clis init' first.", err=True)
        sys.exit(1)

    try:
        from clis.agent.runtime_manager import begin_runtime_preload

        begin_runtime_preload(config_manager.load_llm_config())
        mark("runtime_preload")
    except (ValueError, OSError):
        pass

    from clis.session.manager import SessionManager

    session_manager = SessionManager()
    session = None
    if resume_id:
        try:
            session = session_manager.resume(resume_id)
        except FileNotFoundError:
            click.echo(f"Error: Session not found: {resume_id}", err=True)
            sys.exit(1)
    elif continue_session:
        session = session_manager.continue_latest()

    from clis.tui import launch_tui

    launch_tui(session=session, config_manager=config_manager)


# Import CLI command modules
from clis.cli_commands import (
    memory_cli,
    run,
    config_cli,
    runtime_cli,
    skill_cli,
    version,
    doctor,
    init,
    update,
)

# Register admin commands (run is a migration stub only)
main.add_command(run)           # migration stub → exit 2
main.add_command(memory_cli)    # clis memory
main.add_command(config_cli)    # clis config
main.add_command(runtime_cli)  # clis runtime
main.add_command(skill_cli)     # clis skill
main.add_command(version)       # clis version
main.add_command(doctor)        # clis doctor
main.add_command(init)          # clis init
main.add_command(update)        # clis update (Homebrew)


# Note: version, init, doctor commands are now in system_cli.py
# Note: skill commands (create, edit, install, validate, test, list) are now in skill_cli.py
# Note: config commands (config, config-get, config-set) are now in config_cli.py


# =============================================================================
# REMOVED: Duplicate @main.command() definitions
# =============================================================================
# The following commands have been moved to modular CLI files:
#  - version, init, doctor → src/clis/cli/system_cli.py
#  - create, edit, install, validate, test, list → src/clis/cli/skill_cli.py  
#  - config, config-get, config-set → src/clis/cli/config_cli.py
#
# Utility functions below are kept for use by the CLI modules:
# =============================================================================


# Utility function for skill creation (used by skill_cli.py)


def _create_skill_template(name: str, config_manager: ConfigManager, tools: Optional[List[str]] = None) -> None:
    """
    Create a basic skill template (direct mode).
    
    Args:
        name: Skill name
        config_manager: Configuration manager instance
        tools: Optional list of required tools
    """
    from pathlib import Path
    from clis.utils.platform import get_skills_dir, ensure_dir
    
    # Generate filename from skill name
    import re
    filename = re.sub(r"[^\w\s-]", "", name.lower())
    filename = re.sub(r"[-\s]+", "-", filename)
    
    # Check if skill already exists
    skill_path = get_skills_dir() / "custom" / f"{filename}.md"
    if skill_path.exists():
        if not click.confirm(f"Warning: Skill '{filename}' already exists. Overwrite?", default=False):
            click.echo("Cancelled.")
            return
    
    click.echo(f"📝 Creating skill template: {name}")
    if tools:
        click.echo(f"   Required tools: {', '.join(tools)}")
    click.echo()
    
    # Create YAML front matter if tools are specified
    yaml_header = ""
    if tools:
        yaml_header = f"""---
name: {name}
description: [Brief description of this skill's functionality]
tools:
{chr(10).join(f'  - {tool}' for tool in tools)}
---

"""
    
    # Create basic skill template
    template = f"""{yaml_header}# Skill Name: {name}

## Description
[Brief description of this skill's functionality]

## Instructions
You are a {name} assistant. Generate appropriate commands based on user requirements.

1. **Analyze user requirements**:
   - [Requirement type 1]: Use [command/tool]
   - [Requirement type 2]: Use [command/tool]
   - [Requirement type 3]: Use [command/tool]

2. **Platform adaptation**:
   - macOS: [macOS specific instructions]
   - Linux: [Linux specific instructions]
   - Windows: [Windows specific instructions]

3. **Generate commands**:
   - Return JSON format: `{{"commands": [...], "explanation": "..."}}`
   - Provide clear explanations
   - Ensure commands are safe and reliable

## Examples

**User input**: [Example input 1]

**AI output**:
```json
{{
  "commands": [
    "command1",
    "command2"
  ],
  "explanation": "Command explanation"
}}
```

**User input**: [Example input 2]

**AI output**:
```json
{{
  "commands": [
    "command3"
  ],
  "explanation": "Command explanation"
}}
```

## Safety Rules (CLIS Extension)
- Allow: [Allowed operation types]
- Forbid: [Forbidden operation types]
- Require confirmation: [Operations requiring confirmation]

## Platform Compatibility (CLIS Extension)
- windows: [Windows platform instructions]
- macos: [macOS platform instructions]
- linux: [Linux platform instructions]

## Dry-Run Mode (CLIS Extension)
false
"""
    
    try:
        # Save skill file
        ensure_dir(skill_path.parent)
        with open(skill_path, "w", encoding="utf-8") as f:
            f.write(template)
        
        click.echo(f"OK Skill template created: {skill_path}")
        click.echo()
        click.echo("Next steps:")
        click.echo(f"  1. Edit the template: clis edit {filename}")
        click.echo(f"  2. Validate: clis validate {filename}")
        click.echo(f"  3. Test: clis test {filename} \"your test query\"")
        click.echo(f"  4. Use it: clis run \"[your query]\"")
        click.echo()
        click.echo("💡 Tip: Use 'clis create \"description\" --auto' to generate with AI")
    
    except Exception as e:
        click.echo(f"\nError: {e}", err=True)
        sys.exit(1)


def _create_skill_with_llm(prompt: str, config_manager: ConfigManager, tools: Optional[List[str]] = None) -> None:
    """
    Create a skill using LLM (auto mode).
    
    Args:
        prompt: User's description/prompt for the skill
        config_manager: Configuration manager instance
        tools: Optional list of required tools
    """
    from pathlib import Path
    from clis.utils.platform import get_skills_dir, ensure_dir

    click.echo(f"Generating skill from prompt: {prompt}")
    click.echo()

    try:
        
        tools_section = ""
        if tools:
            tools_section = f"""
If tools are specified, add YAML front matter at the beginning:
---
name: [Skill Name]
description: [Brief description]
tools:
{chr(10).join(f'  - {tool}' for tool in tools)}
---

"""
        
        system_prompt = f"""
You are a skill template generator for CLIS (Command Line Interface Skills).
Generate a complete skill file in Markdown format based on the user's description.

{tools_section}The skill MUST follow this exact format:

# Skill Name: [Descriptive Name]

## Description
[Brief description in English]

## Instructions
You are a [skill type] assistant. Generate appropriate commands based on user requirements.

1. **Analyze user requirements**:
   - [Requirement type 1]: Use [command/tool]
   - [Requirement type 2]: Use [command/tool]
   - [Requirement type 3]: Use [command/tool]

2. **Platform adaptation**:
   - macOS: [macOS specific instructions]
   - Linux: [Linux specific instructions]
   - Windows: [Windows specific instructions]

3. **Generate commands**:
   - Return JSON format: `{{"commands": [...], "explanation": "..."}}`
   - Provide clear explanations
   - Ensure commands are safe and reliable

## Examples

**User input**: [realistic example input]

**AI output**:
```json
{{
  "commands": [
    "command1",
    "command2"
  ],
  "explanation": "Command explanation"
}}
```

[Add 2-3 more examples]

## Safety Rules (CLIS Extension)
- Allow: [Allowed operation types]
- Forbid: [Forbidden dangerous operations]
- Require confirmation: [Operations requiring confirmation]

## Platform Compatibility (CLIS Extension)
- windows: [Windows platform specific instructions]
- macos: [macOS platform specific instructions]
- linux: [Linux platform specific instructions]

## Dry-Run Mode (CLIS Extension)
[true/false - true if commands should be tested without execution first]

IMPORTANT:
1. Generate complete, production-ready content
2. Use English for descriptions and explanations
3. Provide realistic, practical examples
4. Include proper safety rules
5. Consider cross-platform compatibility
6. Make instructions clear and actionable
"""
        
        tools_info = ""
        if tools:
            tools_info = f"\n\nRequired tools for this skill: {', '.join(tools)}"
        
        user_prompt = f"""
Generate a complete CLIS skill based on this description:

{prompt}{tools_info}

Generate the complete skill file content following the template format exactly.
"""
        
        click.echo("Calling the local model to generate the skill...")
        from clis.agent.providers.chat_types import ChatMessage
        from clis.agent.providers.factory import build_local_provider

        provider = build_local_provider(config_manager.load_llm_config())
        result = provider.chat(
            [
                ChatMessage(role="system", content=system_prompt),
                ChatMessage(role="user", content=user_prompt),
            ],
            tools=None,
        )
        skill_content = result.content or result.reasoning
        
        # Clean up the response (remove markdown code blocks if present)
        if "```markdown" in skill_content:
            start = skill_content.find("```markdown") + 11
            end = skill_content.rfind("```")
            skill_content = skill_content[start:end].strip()
        elif "```" in skill_content:
            start = skill_content.find("```") + 3
            end = skill_content.rfind("```")
            skill_content = skill_content[start:end].strip()
        
        # Extract skill name from generated content
        import re
        name_match = re.search(r"^#\s+(?:Skill Name:\s+)?(.+)$", skill_content, re.MULTILINE)
        if name_match:
            skill_name = name_match.group(1).strip()
        else:
            skill_name = "Generated Skill"
        
        # Generate filename
        filename = re.sub(r"[^\w\s-]", "", skill_name.lower())
        filename = re.sub(r"[-\s]+", "-", filename)
        
        # Check if skill already exists
        skill_path = get_skills_dir() / "custom" / f"{filename}.md"
        if skill_path.exists():
            if not click.confirm(f"\nWarning: Skill '{filename}' already exists. Overwrite?", default=False):
                click.echo("Cancelled.")
                return
        
        # Save skill file
        ensure_dir(skill_path.parent)
        with open(skill_path, "w", encoding="utf-8") as f:
            f.write(skill_content)
        
        click.echo()
        click.echo(f"OK Skill generated: {skill_name}")
        click.echo(f"OK Saved to: {skill_path}")
        click.echo()
        click.echo("Next steps:")
        click.echo(f"  1. Review and edit: clis edit {filename}")
        click.echo(f"  2. Validate: clis validate {filename}")
        click.echo(f"  3. Use it: clis run \"[your query]\"")
    
    except Exception as e:
        click.echo(f"\nError: {e}", err=True)
        import traceback
        traceback.print_exc()
        sys.exit(1)


