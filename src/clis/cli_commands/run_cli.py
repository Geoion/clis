"""
Deprecated: `clis run` has been removed.

Use `clis` for the interactive TUI, or `clis -p \"query\"` for headless runs.
"""

import click
import sys


@click.command(name="run")
@click.argument("query", required=False, nargs=-1)
@click.pass_context
def run(ctx: click.Context, query) -> None:
    """Removed. Use `clis` or `clis -p \"query\"` instead."""
    joined = " ".join(query).strip() if query else ""
    click.echo(
        "Error: `clis run` has been removed.\n"
        "  Interactive:  clis\n"
        "  Headless:     clis -p \"your query\"\n"
        + (f"  Example:      clis -p \"{joined}\"\n" if joined else ""),
        err=True,
    )
    sys.exit(2)
