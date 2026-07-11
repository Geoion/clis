"""
CLI command definitions using Click.
"""

import sys
from typing import Any, List, Optional, Tuple

import click
import requests

from clis import __version__
from clis.agent import Agent
from clis.config import ConfigManager
from clis.config.models import APIConfig, LLMConfig, ModelConfig
from clis.executor import CommandExecutor
from clis.output.formatter import OutputFormatter
from clis.router import SkillMatcher, SkillRouter
from clis.safety import SafetyMiddleware
from clis.utils.platform import get_clis_dir, get_platform


def _match_skills_by_keywords(query: str, skills) -> list:
    """
    Simple keyword-based skill matching.
    
    Args:
        query: User query
        skills: List of available skills
        
    Returns:
        List of matched skills
    """
    query_lower = query.lower()
    
    # Define keywords for each skill (partial matching)
    skill_patterns = {
        "FAST_MODE": ["flask", "express", "service", "server", "port", "web", "api", "django", "fastapi"],
        "EDIT_FILE": ["edit", "modify", "change", "update", "file", "code", "write"],
        "VERIFIER": ["test", "verify", "check", "validate", "ensure"]
    }
    
    matched = []
    for skill in skills:
        # Normalize skill name: uppercase, replace spaces/hyphens with underscores
        skill_name = skill.name.upper().replace(" ", "_").replace("-", "_")
        
        # Check if skill name contains any of our patterns
        for pattern, keywords in skill_patterns.items():
            if pattern in skill_name:
                # Match if any keyword is in query
                if any(keyword in query_lower for keyword in keywords):
                    matched.append(skill)
                    break  # Don't match the same skill multiple times
    
    return matched


def execute_query_pevl(query: str, verbose: bool = False, minimal: bool = False, debug: bool = False, user_mode: str = "auto") -> None:
    """
    Execute a query in PEVL mode (Plan-Execute-Verify Loop with self-healing).
    
    Args:
        query: User's natural language query
        verbose: Enable verbose output
        minimal: Enable minimal output
        debug: Enable debug output
        user_mode: User mode override ('auto' for R1 decision)
    """
    try:
        from rich.console import Console
        from rich.panel import Panel
        from rich.text import Text
        from rich.markdown import Markdown
        from rich import box
        
        console = Console()
        config_manager = ConfigManager()
        
        # Check config
        if not config_manager.config_exists():
            click.echo("Warning: Configuration not found. Please run 'clis init' first.", err=True)
            sys.exit(1)
        
        # Build tools
        from clis.agent.pevl_agent import PEVLAgent
        from clis.tools.registry import get_all_tools
        from clis.tools.vector_search import ToolVectorSearch
        
        all_tools = get_all_tools()
        
        # Use vector search to select relevant tools
        tool_search = ToolVectorSearch(all_tools)
        
        # Always include these essential tools
        always_include = ['read_file', 'write_file', 'execute_command', 'list_files']
        
        # Search for relevant tools based on task
        relevant_tools = tool_search.search_relevant_tools(
            query,
            top_k=20,  # Increased from 15 to 20 for better coverage
            min_similarity=0.20,  # Lowered from 0.25 to 0.20 for more inclusive matching
            always_include=always_include
        )
        
        # Display tool selection in debug mode
        if debug:
            stats = tool_search.get_tool_stats()
            console.print(f"\n[bold cyan]🔧 Tool Selection:[/bold cyan]")
            console.print(f"  • Selected {len(relevant_tools)} from {stats['total_tools']} total tools")
            if stats['embeddings_available']:
                console.print(f"  • Top tools: {', '.join([t.name for t in relevant_tools[:5]])}")
            else:
                console.print(f"  • [yellow]Vector search unavailable, using all tools[/yellow]")
            console.print()
        
        # Search for relevant skills
        from clis.router import SkillRouter
        from clis.skills.parser import Skill
        from clis.skills.vector_search import SkillVectorSearch
        from typing import List
        
        router = SkillRouter()
        all_skills = router.scan_skills()
        
        # Use vector search for skill matching
        skill_search = SkillVectorSearch(all_skills)
        relevant_skills = skill_search.search_relevant_skills(
            query,
            top_k=3,
            min_similarity=0.30
        )
        
        # Display matched skills in debug mode
        if relevant_skills and debug:
            console.print("[bold cyan]📚 Relevant Skills Found:[/bold cyan]")
            for skill in relevant_skills:
                console.print(f"  • [green]{skill.name}[/green]")
            console.print()
        
        # Initialize PEVL agent with selected tools and skills
        agent = PEVLAgent(
            config_manager=config_manager,
            tools=relevant_tools,  # Use selected tools instead of all tools
            relevant_skills=relevant_skills
        )
        
        # Display header
        console.print(Panel(
            Text(query, style="bold cyan"),
            title="[bold blue]Task[/bold blue]",
            title_align="left",
            border_style="blue",
            box=box.ROUNDED
        ))
        console.print()
        
        # Execute with PEVL loop (enable streaming in debug mode)
        for step in agent.execute(
            query,
            user_mode_override=user_mode if user_mode != "auto" else None,
            stream_thinking=debug
        ):
            step_type = step.get('type')
            
            if step_type == "phase":
                phase_name = step.get('phase', '')
                # Format phase name: first letter uppercase, rest lowercase (e.g., "Fast verification")
                formatted_phase = phase_name.replace('_', ' ').capitalize() if phase_name else "Phase"
                console.print()
                console.print(Panel(
                    Text(step['content'], style="bold magenta"),
                    title=f"[bold magenta]{formatted_phase}[/bold magenta]",
                    title_align="left",
                    border_style="magenta",
                    box=box.ROUNDED
                ))
            
            elif step_type == "thinking_start":
                if debug:
                    console.print(f"\n[dim italic]{step['content']}[/dim italic]")
            
            elif step_type == "thinking_chunk":
                if debug:
                    # Use style parameter, not markup
                    console.print(step['content'], end="", style="dim cyan")
            
            elif step_type == "thinking_end":
                if debug:
                    console.print()  # Newline
            
            elif step_type == "analysis_result":
                console.print()
                console.print(Panel(
                    Text(step['content'], style="cyan"),
                    title="[bold cyan]Analysis Result[/bold cyan]",
                    title_align="left",
                    border_style="cyan",
                    box=box.ROUNDED
                ))
                analysis = step.get('analysis')
                if analysis and verbose:
                    console.print(f"\n[dim]Reasoning: {analysis.reasoning[:200]}...[/dim]")
            
            # Removed: round_start event (internal detail, no need to display)
            
            elif step_type == "plan":
                try:
                    console.print(Panel(
                        Markdown(step['content']),
                        title="[bold green]Execution Plan[/bold green]",
                        title_align="left",
                        border_style="green",
                        box=box.ROUNDED
                    ))
                except Exception as e:
                    console.print(f"\n[bold green]Execution Plan:[/bold green]\n")
                    console.print(step['content'])
            
            elif step_type == "step_start":
                console.print(f"\n[bold cyan]{step['content']}[/bold cyan]")
                if debug:
                    tool = step.get('tool', 'unknown')
                    params = step.get('params', {})
                    console.print(f"[dim]  Tool: {tool}[/dim]")
                    console.print(f"[dim]  Params: {params}[/dim]")
            
            elif step_type == "step_result":
                if step.get('success'):
                    preview = step['content'][:150] if not debug else step['content'][:500]
                    console.print(f"  [green]Success[/green] [dim]{preview}[/dim]")
                    if debug and len(step['content']) > 150:
                        console.print(f"[dim cyan]Full output: {step['content']}[/dim cyan]")
                else:
                    console.print(f"  [red]Failed[/red]")
                    if debug:
                        console.print(f"[dim red]Error: {step.get('content', 'No error message')}[/dim red]")
            
            elif step_type == "execution_stopped":
                console.print(f"\n[bold yellow]{step['content']}[/bold yellow]")
                if debug:
                    console.print(f"[dim]Failed at step: {step.get('failed_step', 'unknown')}[/dim]")
            
            elif step_type == "execution_failed":
                console.print(f"\n[cyan]{step['content']}[/cyan]")
                if debug and step.get('failure_info'):
                    info = step['failure_info']
                    console.print(f"[dim]Root cause: {info.get('root_cause', '')[:200]}[/dim]")
            
            elif step_type == "verification_result":
                verification = step.get('verification')
                # Check if verification is a Verification object or dict
                if verification:
                    success = verification.success if hasattr(verification, 'success') else verification.get('success', False)
                else:
                    success = 'Success' in step.get('content', '')
                
                if success:
                    console.print(f"\n[bold green]{step['content']}[/bold green]")
                else:
                    console.print(f"\n[bold yellow]{step['content']}[/bold yellow]")
                    # Show diagnosis even without verbose flag for failed verifications
                    if verification:
                        diagnosis = verification.diagnosis if hasattr(verification, 'diagnosis') else verification.get('diagnosis', {})
                        if isinstance(diagnosis, dict) and diagnosis:
                            root_cause = diagnosis.get('root_cause', '')
                            if root_cause:
                                console.print(f"[dim yellow]💡 Reason: {root_cause[:200]}[/dim yellow]")
                            if verbose:
                                # Show full details in verbose mode
                                for key, value in diagnosis.items():
                                    if key != 'root_cause':
                                        console.print(f"[dim]  {key}: {value}[/dim]")
            
            elif step_type == "replan_decision":
                console.print(f"\n[cyan]{step['content']}[/cyan]")
                if verbose:
                    decision = step.get('decision')
                    if decision:
                        console.print(f"[dim]Reason: {decision.reasoning[:200]}...[/dim]")
            
            # Removed: replan event (no longer emitted)
            
            elif step_type == "complete":
                rounds = step.get('rounds', 1)
                summary = step.get('summary', '')
                
                console.print()
                console.print(Panel(
                    Text(step['content'], style="bold green"),
                    title=f"[bold green]✓ Completed (Round {rounds})[/bold green]",
                    title_align="left",
                    border_style="green",
                    box=box.ROUNDED
                ))
                
                # Display intelligent summary
                if summary:
                    console.print()
                    console.print(Panel(
                        Text(summary, style="cyan"),
                        title="[bold cyan]📝 Summary[/bold cyan]",
                        title_align="left",
                        border_style="cyan",
                        box=box.ROUNDED
                    ))
                
                if verbose:
                    stats = step.get('stats', {})
                    console.print(f"\n[dim]Stats: {stats}[/dim]")
            
            elif step_type == "failed":
                rounds = step.get('rounds', 1)
                console.print()
                console.print(Panel(
                    Text(step['content'], style="bold red"),
                    title=f"[bold red]✗ Failed (After {rounds} rounds)[/bold red]",
                    title_align="left",
                    border_style="red",
                    box=box.ROUNDED
                ))
            
            elif step_type == "error":
                console.print(f"\n[red]Error: {step['content']}[/red]")
            
            elif step_type == "debug":
                # Display debug info (only in debug mode)
                if debug:
                    console.print(f"   [dim cyan]{step['content']}[/dim cyan]")
        
    except KeyboardInterrupt:
        console.print("\n\n[yellow]Task cancelled[/yellow]")
        sys.exit(130)
    except Exception as e:
        console.print(f"\n[red]Error: {e}[/red]")
        if debug:
            import traceback
            traceback.print_exc()
        sys.exit(1)


def execute_query_two_phase(query: str, verbose: bool = False, minimal: bool = False, debug: bool = False) -> None:
    """
    Execute a query in two-phase mode (Plan → Execute).
    
    Args:
        query: User's natural language query
        verbose: Enable verbose output
        minimal: Enable minimal output
        debug: Enable debug output
    """
    try:
        from rich.console import Console
        from rich.panel import Panel
        from rich.text import Text
        from rich.markdown import Markdown
        from rich import box
        
        console = Console()
        config_manager = ConfigManager()
        
        # Check config
        if not config_manager.config_exists():
            click.echo("Warning: Configuration not found. Please run 'clis init' first.", err=True)
            sys.exit(1)
        
        # Build tools (same as interactive mode)
        from clis.agent.two_phase_agent import TwoPhaseAgent
        from clis.tools import (
            ListFilesTool, ReadFileTool, ExecuteCommandTool, WriteFileTool, EditFileTool,
            SearchReplaceTool, InsertCodeTool, DeleteLinesTool, DeleteFileTool,
            GrepTool, SearchFilesTool, FileTreeTool, GetFileInfoTool, ReadLintsTool,
            CodebaseSearchTool, FindDefinitionTool, FindReferencesTool, GetSymbolsTool,
            GitStatusTool, GitAddTool, GitCommitTool, GitLogTool, GitDiffTool,
            GitPullTool, GitPushTool, GitBranchTool, GitCheckoutTool,
            DockerPsTool, DockerLogsTool, DockerInspectTool, DockerStatsTool,
            DockerImagesTool, DockerRmiTool,
            SystemInfoTool, CheckCommandTool, GetEnvTool, ListProcessesTool,
            RunTerminalCmdTool, StartServiceTool, HttpRequestTool, CheckPortTool
        )
        
        tools = [
            ListFilesTool(), ReadFileTool(), ExecuteCommandTool(), WriteFileTool(), EditFileTool(),
            SearchReplaceTool(), InsertCodeTool(), DeleteLinesTool(), DeleteFileTool(),
            GrepTool(), SearchFilesTool(), FileTreeTool(), GetFileInfoTool(), ReadLintsTool(),
            CodebaseSearchTool(), FindDefinitionTool(), FindReferencesTool(), GetSymbolsTool(),
            GitStatusTool(), GitAddTool(), GitCommitTool(), GitLogTool(), GitDiffTool(),
            GitPullTool(), GitPushTool(), GitBranchTool(), GitCheckoutTool(),
            DockerPsTool(), DockerLogsTool(), DockerInspectTool(), DockerStatsTool(),
            DockerImagesTool(), DockerRmiTool(),
            SystemInfoTool(), CheckCommandTool(), GetEnvTool(), ListProcessesTool(),
            RunTerminalCmdTool(), StartServiceTool(), HttpRequestTool(), CheckPortTool()
        ]
        
        # Initialize two-phase agent
        agent = TwoPhaseAgent(config_manager=config_manager, tools=tools)
        
        # Display header
        console.print(Panel(
            Text(query, style="bold cyan"),
            title="[bold blue]Task[/bold blue]",
            title_align="left",
            border_style="blue",
            box=box.ROUNDED
        ))
        console.print()
        
        # Execute with streaming
        plan_content = None
        for step in agent.execute(query, auto_approve_plan=False):
            step_type = step.get('type')
            
            if step_type == "complexity_assessment":
                console.print(f"[dim]{step['content']}[/dim]")
            
            elif step_type == "phase":
                phase = step.get('phase', '')
                console.print(f"\n[bold magenta]{'='*60}[/bold magenta]")
                console.print(f"[bold magenta]{step['content']}[/bold magenta]")
                console.print(f"[bold magenta]{'='*60}[/bold magenta]\n")
            
            elif step_type == "plan":
                plan_content = step['content']
                try:
                    console.print(Panel(
                        Markdown(plan_content),
                        title="[bold green]Execution Plan[/bold green]",
                        title_align="left",
                        border_style="green",
                        box=box.ROUNDED
                    ))
                except Exception as e:
                    # If Markdown rendering fails, display as plain text
                    console.print(f"\n[bold green]Execution Plan:[/bold green]\n")
                    console.print(plan_content)
                    console.print(f"\n[dim]Warning: Markdown rendering failed: {e}[/dim]\n")
            
            elif step_type == "plan_approval_needed":
                console.print(f"\n[yellow]{step['content']}[/yellow]")
                # TODO: Wait for user approval
                console.print("[dim](Currently auto-approved)[/dim]\n")
            
            elif step_type == "step_start":
                console.print(f"\n[bold cyan]▶ {step['content']}[/bold cyan]")
            
            elif step_type == "tool_call":
                tool_name = step.get('tool', '')
                console.print(f"  🔧 Calling: {tool_name}")
            
            elif step_type == "tool_result":
                if step.get('success'):
                    preview = step['content'][:150]
                    console.print(f"  [green]OK[/green] [dim]{preview}[/dim]")
                else:
                    console.print(f"  [red]X Failed[/red]")
            
            elif step_type == "verification_start":
                console.print(f"  [cyan]{step['content']}[/cyan]")
            
            elif step_type == "verification_result":
                if step.get('success'):
                    console.print(f"  [green]{step['content']}[/green]")
                else:
                    console.print(f"  [yellow]{step['content']}[/yellow]")
            
            elif step_type == "complete":
                console.print()
                console.print(Panel(
                    Text(step['content'], style="bold green"),
                    title="[bold green]✓ Completed[/bold green]",
                    title_align="left",
                    border_style="green",
                    box=box.ROUNDED
                ))
        
    except KeyboardInterrupt:
        console.print("\n\n[yellow]Warning: Task cancelled[/yellow]")
        sys.exit(130)
    except Exception as e:
        console.print(f"\n[red]Error: {e}[/red]")
        if debug:
            import traceback
            traceback.print_exc()
        sys.exit(1)


def execute_query_interactive(query: str, verbose: bool = False, minimal: bool = False, debug: bool = False) -> None:
    """
    Execute a query in interactive mode (step-by-step execution).
    
    Args:
        query: User's natural language query
        verbose: Enable verbose output
        minimal: Enable minimal output
        debug: Enable debug output
    """
    try:
        # Initialize components
        config_manager = ConfigManager()
        
        # Check if config exists
        if not config_manager.config_exists():
            click.echo("Warning: Configuration not found. Please run 'clis init' first.", err=True)
            sys.exit(1)
        
        # Set output level
        if debug:
            config_manager.set_config_value("output.level", "debug")
        elif verbose:
            config_manager.set_config_value("output.level", "verbose")
        elif minimal:
            config_manager.set_config_value("output.level", "minimal")
        
        formatter = OutputFormatter(config_manager)
        
        # Step 1: Load and match skills (like Claude Code Skills)
        from clis.router import SkillRouter, SkillMatcher
        from clis.agent import Agent
        
        router = SkillRouter()
        skills = router.scan_skills()
        
        matched_skill = None
        skill_instructions = None
        
        if skills:
            # Try to match a skill for this query
            llm_agent = Agent(config_manager)
            matcher = SkillMatcher(llm_agent)
            match_result = matcher.match(query, skills)
            
            if match_result:
                matched_skill, confidence = match_result
                skill_instructions = matched_skill.instructions
                
                if verbose or debug:
                    click.echo(f"OK Matched skill: {matched_skill.name} (confidence: {confidence:.2f})")
                    if hasattr(matched_skill, 'required_tools') and matched_skill.required_tools:
                        click.echo(f"  Required tools: {', '.join(matched_skill.required_tools)}")
        
        # Step 2: Initialize tools (dynamically based on skill if matched)
        from clis.agent.interactive_agent import InteractiveAgent
        from clis.tools import (
            ListFilesTool, ReadFileTool, ExecuteCommandTool, GitStatusTool, DockerPsTool,
            DeleteFileTool, EditFileTool, SearchReplaceTool, InsertCodeTool, DeleteLinesTool,
            GrepTool, ReadLintsTool, SearchFilesTool, CodebaseSearchTool, FindDefinitionTool, FindReferencesTool, GetSymbolsTool,
            FileTreeTool, WriteFileTool, GetFileInfoTool,
            GitAddTool, GitBranchTool, GitCheckoutTool, GitCommitTool, GitDiffTool, GitLogTool, GitPullTool, GitPushTool,
            DockerLogsTool, DockerInspectTool, DockerStatsTool, DockerImagesTool, DockerRmiTool,
            SystemInfoTool, CheckCommandTool, GetEnvTool, ListProcessesTool, RunTerminalCmdTool, StartServiceTool,
            HttpRequestTool, CheckPortTool
        )
        from clis.tools.registry import ToolRegistry
        
        # ============ Intelligent tool filtering ============
        # Intelligently select relevant tools based on query content, reduce cognitive load
        query_lower = query.lower()
        
        # Core tools (always included, 13 tools)
        core_tools_list = [
            ListFilesTool(), ReadFileTool(), WriteFileTool(), EditFileTool(),
            FileTreeTool(), SearchFilesTool(), GrepTool(), GetFileInfoTool(),
            ExecuteCommandTool(), SystemInfoTool(), StartServiceTool(),
            HttpRequestTool(), CheckPortTool()
        ]
        
        # Add specific tools based on keywords
        conditional_tools = []
        
        # Git related (8 tools)
        if any(k in query_lower for k in ['git', 'commit', 'repository', 'branch']):
            conditional_tools.extend([
                GitStatusTool(), GitAddTool(), GitCommitTool(), GitLogTool(),
                GitDiffTool(), GitPullTool(), GitPushTool(), GitBranchTool(), GitCheckoutTool()
            ])
        
        # Docker related (5 tools)
        if any(k in query_lower for k in ['docker', 'container', 'image']):
            conditional_tools.extend([
                DockerPsTool(), DockerLogsTool(), DockerInspectTool(),
                DockerStatsTool(), DockerImagesTool(), DockerRmiTool()
            ])
        
        # Code analysis related (4 tools)
        if any(k in query_lower for k in ['search', 'find', 'definition', 'reference', 'symbol']):
            conditional_tools.extend([
                CodebaseSearchTool(), FindDefinitionTool(),
                FindReferencesTool(), GetSymbolsTool()
            ])
        
        # Batch editing related (3 tools)
        if any(k in query_lower for k in ['replace', 'batch', 'insert', 'delete']):
            conditional_tools.extend([
                SearchReplaceTool(), InsertCodeTool(), DeleteLinesTool(), DeleteFileTool()
            ])
        
        # System/process related (3 tools)
        if any(k in query_lower for k in ['process', 'check', 'command']):
            conditional_tools.extend([
                ListProcessesTool(), CheckCommandTool(), GetEnvTool(), RunTerminalCmdTool()
            ])
        
        # Other tools
        if any(k in query_lower for k in ['lint', 'error']):
            conditional_tools.append(ReadLintsTool())
        
        # Merge tool lists and deduplicate
        tools = core_tools_list + conditional_tools
        # Deduplicate (based on tool name)
        seen = set()
        unique_tools = []
        for t in tools:
            if t.name not in seen:
                seen.add(t.name)
                unique_tools.append(t)
        
        tools = unique_tools
        
        if verbose or debug:
            click.echo(f"Tools after intelligent filtering: {len(tools)} (reduced from 40)")
        
        # Build tool list based on matched skill
        # Note: If skill matched and has specific tool requirements, use skill's tools
        use_skill_tools = (
            matched_skill and 
            hasattr(matched_skill, 'required_tools') and 
            matched_skill.required_tools and
            len(matched_skill.required_tools) >= 10  # Only limit if at least 10 tools required
        )
        
        if use_skill_tools:
            # Create a mapping of tool names to tool instances
            all_available_tools = {
                'list_files': ListFilesTool(),
                'read_file': ReadFileTool(),
                'execute_command': ExecuteCommandTool(),
                'git_status': GitStatusTool(),
                'docker_ps': DockerPsTool(),
                'delete_file': DeleteFileTool(),
                'edit_file': EditFileTool(),
                'grep': GrepTool(),
                'read_lints': ReadLintsTool(),
                'search_files': SearchFilesTool(),
                'file_tree': FileTreeTool(),
                'write_file': WriteFileTool(),
                'get_file_info': GetFileInfoTool(),
                'git_add': GitAddTool(),
                'git_branch': GitBranchTool(),
                'git_checkout': GitCheckoutTool(),
                'git_commit': GitCommitTool(),
                'git_diff': GitDiffTool(),
                'git_log': GitLogTool(),
                'git_pull': GitPullTool(),
                'git_push': GitPushTool(),
                'docker_logs': DockerLogsTool(),
                'docker_inspect': DockerInspectTool(),
                'docker_stats': DockerStatsTool(),
                'docker_images': DockerImagesTool(),
                'docker_rmi': DockerRmiTool(),
                'system_info': SystemInfoTool(),
                'check_command': CheckCommandTool(),
                'get_env': GetEnvTool(),
                'list_processes': ListProcessesTool(),
                'run_terminal_cmd': RunTerminalCmdTool(),
                'http_request': HttpRequestTool(),
                'check_port': CheckPortTool(),
            }
            
            # Load only the tools required by the skill
            tools = []
            for tool_name in matched_skill.required_tools:
                tool = all_available_tools.get(tool_name)
                if tool:
                    tools.append(tool)
                else:
                    if verbose or debug:
                        click.echo(f"  Warning: Tool '{tool_name}' not found")
            
            # Always include essential tools
            if not any(t.name == 'execute_command' for t in tools):
                tools.append(ExecuteCommandTool())
            
            if verbose or debug:
                click.echo(f"  Loaded {len(tools)} tools for skill '{matched_skill.name}'")
        else:
            # No skill matched, use all available tools
            tools = [
                ListFilesTool(), ReadFileTool(), ExecuteCommandTool(), GitStatusTool(), DockerPsTool(),
                DeleteFileTool(), EditFileTool(), SearchReplaceTool(), InsertCodeTool(), DeleteLinesTool(),
                GrepTool(), ReadLintsTool(), SearchFilesTool(), CodebaseSearchTool(), FindDefinitionTool(), FindReferencesTool(), GetSymbolsTool(),
                FileTreeTool(), WriteFileTool(), GetFileInfoTool(),
                GitAddTool(), GitBranchTool(), GitCheckoutTool(), GitCommitTool(), GitDiffTool(), GitLogTool(), GitPullTool(), GitPushTool(),
                DockerLogsTool(), DockerInspectTool(), DockerStatsTool(), DockerImagesTool(), DockerRmiTool(),
                SystemInfoTool(), CheckCommandTool(), GetEnvTool(), ListProcessesTool(), RunTerminalCmdTool(), StartServiceTool(),
                HttpRequestTool(), CheckPortTool()
            ]
        
        # Configure file chunker for ReadFileTool
        llm_config = config_manager.load_llm_config()
        if llm_config.model.context.auto_chunk:
            from clis.tools.filesystem.file_chunker import FileChunker
            chunker = FileChunker.from_config(llm_config.model.context)
            for tool in tools:
                if isinstance(tool, ReadFileTool):
                    tool.set_chunker(chunker)
                    break
        
        # Debug: Print available tools (optional debugging)
        tool_names = [t.name for t in tools]
        if verbose or debug:
            click.echo(f"Matched skill: {matched_skill.name if matched_skill else 'None'}")
            click.echo(f"Available tools ({len(tools)}): {', '.join(tool_names[:15])}...")
        
        # Step 3: Initialize interactive agent with skill context
        agent = InteractiveAgent(
            config_manager=config_manager,
            tools=tools,
            skill_instructions=skill_instructions  # Pass skill instructions
        )
        
        # Display header with rich
        from rich.console import Console
        from rich.panel import Panel
        from rich.text import Text
        from rich import box
        
        console = Console()
        
        # Header - simple and clean
        console.print(Panel(
            Text(query, style="bold cyan"),
            title="[bold blue]Task[/bold blue]",
            title_align="left",
            border_style="blue",
            box=box.ROUNDED
        ))
        console.print()
        
        # Execute interactively (ReAct: Reason → Act → Observe loop)
        step_number = 0
        iteration_number = 0
        thinking_buffer = ""  # Buffer to collect thinking content
        
        # Enable streaming thinking only in verbose/debug mode
        stream_thinking = verbose or debug
        
        try:
            for step in agent.execute(query, stream_thinking=stream_thinking):
                step_type = step.get("type")
                
                # Display step based on type
                if step_type == "iteration_start":
                    iteration_number = step.get("iteration", iteration_number + 1)
                    # Don't display anything, just track the count
                
                elif step_type == "thinking_start":
                    # Reset thinking buffer
                    thinking_buffer = ""
                    # Show thinking indicator only in verbose/debug mode
                    if verbose or debug:
                        console.print(f"\n[dim italic]Reasoning (Iteration {iteration_number})...[/dim italic]")
                
                elif step_type == "thinking_chunk":
                    # Collect thinking content
                    chunk = step.get("content", "")
                    thinking_buffer += chunk
                    # Stream in verbose/debug mode only
                    if verbose or debug:
                        console.print(chunk, end="", style="dim cyan")
                
                elif step_type == "thinking_end":
                    # Show thinking end only in verbose/debug mode
                    if verbose or debug:
                        console.print()  # New line after streaming
                        # Optionally show a nice panel with the reasoning
                        if thinking_buffer.strip():
                            from rich.panel import Panel
                            from rich.markdown import Markdown
                            import re
                            
                            # Format the reasoning buffer for better display
                            formatted_reasoning = thinking_buffer.strip()
                            
                            # Try to extract and format JSON action blocks
                            action_match = re.search(r'```action\s*\n(\{.*?\})\s*\n```', formatted_reasoning, re.DOTALL)
                            if action_match:
                                import json
                                try:
                                    import builtins
                                    action_json = json.loads(action_match.group(1))
                                    # Convert JSON to readable format
                                    action_md = "\nAction:\n"
                                    for key, value in action_json.items():
                                        if isinstance(value, str):
                                            # For long strings, add line breaks
                                            if len(value) > 80:
                                                action_md += f"- {key}:\n  {value}\n"
                                            else:
                                                action_md += f"- {key}: {value}\n"
                                        elif isinstance(value, (builtins.list, builtins.tuple)):
                                            # Handle lists and tuples using builtins
                                            action_md += f"- {key}: {', '.join([str(v) for v in value])}\n"
                                        elif hasattr(value, 'items'):
                                            # Handle dict-like objects
                                            action_md += f"- {key}:\n"
                                            for k, v in value.items():
                                                action_md += f"  - {k}: {v}\n"
                                        else:
                                            action_md += f"- {key}: {value}\n"
                                    
                                    # Replace original JSON with formatted markdown
                                    formatted_reasoning = formatted_reasoning[:action_match.start()] + action_md + formatted_reasoning[action_match.end():]
                                except (json.JSONDecodeError, KeyError, AttributeError):
                                    pass  # Keep original format if parsing fails
                            
                            console.print(Panel(
                                formatted_reasoning,
                                title="[dim]Complete reasoning[/dim]",
                                title_align="left",
                                border_style="dim cyan",
                                box=box.ROUNDED
                            ))
                
                elif step_type == "tool_call":
                    step_number += 1
                    tool_name = step.get('tool')
                    console.print(f"\n[bold blue]🔧 Step {step_number}:[/bold blue] [cyan]{tool_name}[/cyan]")
                    params = step.get('params', {})
                    if params:
                        console.print(f"   [dim]Parameters:[/dim] [yellow]{params}[/yellow]")
                    
                    # Display risk score if available
                    risk_score = step.get('risk_score')
                    risk_level = step.get('risk_level')
                    if risk_score is not None and risk_level:
                        risk_color = {"low": "green", "medium": "yellow", "high": "red", "critical": "bold red"}.get(risk_level, "white")
                        console.print(f"   [dim]Risk:[/dim] [{risk_color}]{risk_level}[/{risk_color}] [dim]({risk_score}/100)[/dim]")
                    
                    # Check if tool requires confirmation
                    if step.get('requires_confirmation'):
                        # Check auto-approve configuration
                        safety_config = config_manager.load_safety_config()
                        auto_approve_config = safety_config.auto_approve
                        
                        # Determine if we should auto-approve
                        should_auto_approve = False
                        if auto_approve_config.enabled:
                            risk_level = step.get('risk_level', 'high')
                            risk_levels = {'low': 1, 'medium': 2, 'high': 3, 'critical': 4}
                            max_level = risk_levels.get(auto_approve_config.max_risk_level, 1)
                            current_level = risk_levels.get(risk_level, 4)
                            
                            # Check if readonly_only constraint is satisfied
                            is_readonly = getattr(tool, 'readonly', False) if tool else False
                            if not auto_approve_config.readonly_only or is_readonly:
                                should_auto_approve = current_level <= max_level
                        
                        if should_auto_approve:
                            console.print(f"   [green]OK Auto-approved[/green] [dim](risk: {step.get('risk_level', 'unknown')})[/dim]")
                            approved = True
                        else:
                            console.print(f"   [yellow]Warning: This operation requires confirmation[/yellow]")
                            response = click.prompt(
                                "   Approve? [y/N]",
                                type=str,
                                default="N"
                            ).lower().strip()
                            approved = response in ['y', 'yes']
                        
                        if not approved:
                            # Record rejection and display
                            result = agent.execute_tool(tool_name, params, approved=False)
                            console.print(f"   [yellow]Warning: {result['content']}[/yellow]")
                            # Agent will continue with next iteration automatically
                        else:
                            # Execute after approval
                            result = agent.execute_tool(tool_name, params, approved=True)
                            if result['success']:
                                result_preview = result['content'][:200]
                                if len(result['content']) > 200:
                                    result_preview += "..."
                                console.print(f"   [green]OK[/green] [dim]{result_preview}[/dim]")
                            else:
                                error_msg = result.get('content', 'Unknown error')
                                console.print(f"   [red]X Failed:[/red] [red]{error_msg}[/red]")
                
                elif step_type == "tool_result":
                    # Display result based on success flag
                    content = step.get('content', '')
                    success = step.get('success', False)
                    
                    if success:
                        result_preview = content[:200] if content else "Success"
                        if len(content) > 200:
                            result_preview += "..."
                        console.print(f"   [green]OK[/green] [dim]{result_preview}[/dim]")
                    else:
                        error_msg = content if content else "Unknown error"
                        console.print(f"   [red]X Failed:[/red] [red]{error_msg}[/red]")
                
                elif step_type == "command":
                    step_number += 1
                    console.print(f"\n[bold magenta]Step {step_number}:[/bold magenta] [yellow]Execute command[/yellow]")
                    console.print(f"   [dim]Command:[/dim] [white]{step['content']}[/white]")
                    
                    risk = step['risk']
                    risk_score = step.get('risk_score', 0)
                    risk_color = {"low": "green", "medium": "yellow", "high": "red", "critical": "bold red"}.get(risk, "white")
                    console.print(f"   [dim]Risk:[/dim] [{risk_color}]{risk}[/{risk_color}] [dim]({risk_score}/100)[/dim]")
                    
                    if step.get('needs_confirmation'):
                        # Check auto-approve configuration
                        safety_config = config_manager.load_safety_config()
                        auto_approve_config = safety_config.auto_approve
                        
                        # Determine if we should auto-approve
                        should_auto_approve = False
                        if auto_approve_config.enabled:
                            risk_level = risk
                            risk_levels = {'low': 1, 'medium': 2, 'high': 3, 'critical': 4}
                            max_level = risk_levels.get(auto_approve_config.max_risk_level, 1)
                            current_level = risk_levels.get(risk_level, 4)
                            
                            # Commands are not readonly, so check readonly_only
                            if not auto_approve_config.readonly_only:
                                should_auto_approve = current_level <= max_level
                        
                        if should_auto_approve:
                            console.print(f"\n   [green]OK Auto-approved[/green] [dim](risk: {risk})[/dim]")
                            approved = True
                        else:
                            # Ask for confirmation
                            response = click.prompt(
                                "\n    Approve? [y/N]",
                                type=str,
                                default="N"
                            ).lower().strip()
                            approved = response in ['y', 'yes']
                        
                        if not approved:
                            # Record rejection and continue (don't exit)
                            result = agent.execute_command(step['content'], approved=False)
                            console.print(f"\n[yellow]Warning: {result['content']}[/yellow]")
                            # Continue to next iteration instead of exiting
                            continue
                        
                        # Execute after approval
                        result = agent.execute_command(step['content'], approved=True)
                        if result['success']:
                            result_preview = result['content'][:200]
                            if len(result['content']) > 200:
                                result_preview += "..."
                            console.print(f"   [green]OK[/green] [dim]{result_preview}[/dim]")
                        else:
                            console.print(f"   [red]X Failed[/red]")
                
                elif step_type == "command_result":
                    if step['success']:
                        content = step['content']
                        # Check if contains cache warning
                        if "Warning: This command has been executed" in content:
                            # Cache warning - special display
                            parts = content.split("=== Command still executed, output below ===")
                            if len(parts) == 2:
                                warning_part = parts[0].strip()
                                output_part = parts[1].strip()
                                # Display warning
                                console.print(f"\n   [yellow]{warning_part}[/yellow]")
                                # Display actual output (shortened)
                                result_preview = output_part[:150]
                                if len(output_part) > 150:
                                    result_preview += "..."
                                console.print(f"   [green]OK[/green] [dim]{result_preview}[/dim]")
                            else:
                                console.print(f"   [green]OK[/green] [dim]{content[:200]}[/dim]")
                        else:
                            # Normal result
                            result_preview = content[:200]
                            if len(content) > 200:
                                result_preview += "..."
                            console.print(f"   [green]OK[/green] [dim]{result_preview}[/dim]")
                    else:
                        console.print(f"   [red]X Failed[/red]")
                
                elif step_type == "complete":
                    console.print()
                    console.print(Panel(
                        Text(step['content'], style="bold green"),
                        title="[bold green]✓ Completed[/bold green]",
                        title_align="left",
                        border_style="green",
                        box=box.ROUNDED
                    ))
                
                elif step_type == "warning":
                    # Display warning message
                    console.print(f"\n   [yellow]Warning: {step['content']}[/yellow]")
                
                elif step_type == "debug":
                    # Display debug info (only in debug mode)
                    if debug:
                        console.print(f"   [dim cyan]{step['content']}[/dim cyan]")
                
                elif step_type == "error":
                    console.print()
                    console.print(Panel(
                        Text(step['content'], style="bold red"),
                        title="[bold red]Error[/bold red]",
                        title_align="left",
                        border_style="red",
                        box=box.ROUNDED
                    ))
            
            # Summary
            console.print()
            summary = Text()
            summary.append("Completed: ", style="bold green")
            summary.append(f"{step_number} actions", style="cyan")
            summary.append(" in ", style="dim")
            summary.append(f"{iteration_number} iterations", style="cyan")
            console.print(summary)
        
        except Exception as e:
            formatter.show_error(f"\nError during execution: {e}")
            if debug:
                import traceback
                traceback.print_exc()
            sys.exit(1)
        
    except KeyboardInterrupt:
        click.echo("\nWarning: Interrupted by user", err=True)
        sys.exit(130)
    except Exception as e:
        click.echo(f"\nError: {e}", err=True)
        if debug:
            import traceback
            traceback.print_exc()
        sys.exit(1)


def execute_query(query: str, verbose: bool = False, minimal: bool = False, debug: bool = False, tool_calling: bool = False) -> None:
    """
    Execute a natural language query.
    
    Args:
        query: User's natural language query
        verbose: Enable verbose output
        minimal: Enable minimal output
        debug: Enable debug output
        tool_calling: Enable tool calling mode
    """
    try:
        # Initialize components
        config_manager = ConfigManager()
        
        # Check if config exists
        if not config_manager.config_exists():
            click.echo("Warning: Configuration not found. Please run 'clis init' first.", err=True)
            sys.exit(1)
        
        # Set output level based on flags
        if debug:
            config_manager.set_config_value("output.level", "debug")
        elif verbose:
            config_manager.set_config_value("output.level", "verbose")
        elif minimal:
            config_manager.set_config_value("output.level", "minimal")
        
        formatter = OutputFormatter(config_manager)
        router = SkillRouter()
        agent = Agent(config_manager)
        matcher = SkillMatcher(agent)
        safety = SafetyMiddleware(config_manager)
        executor = CommandExecutor(config_manager)
        
        # Step 1: Load skills
        formatter.show_info("Analyzing your request...")
        skills = router.scan_skills()
        
        if not skills:
            formatter.show_error("No skills found. Please add skills to ~/.clis/skills/")
            sys.exit(1)
        
        # Step 2: Match skill
        match_result = matcher.match(query, skills)
        
        if not match_result:
            formatter.show_error("Could not find a suitable skill for your request.")
            formatter.show_info("Try: clis list  # to see available skills")
            sys.exit(1)
        
        skill, confidence = match_result
        formatter.show_skill_match(skill.name, confidence)
        
        # Step 3: Generate commands using LLM
        if tool_calling:
            # Use tool calling mode
            formatter.show_info("🔧 Tool calling mode enabled...")
            commands, explanation = _execute_with_tool_calling(
                query, skill, config_manager, formatter, verbose or debug
            )
        else:
            # Use standard mode
            formatter.show_info("🤖 Generating commands...")
            
            system_prompt = f"""
You are executing the "{skill.name}" skill.

{skill.instructions}

Generate commands based on the user's request.
You MUST respond in JSON format:
{{
    "commands": ["command1", "command2"],
    "explanation": "Brief explanation of what these commands do"
}}
"""
            
            response = agent.generate_json(query, system_prompt)
            
            commands = response.get("commands", [])
            explanation = response.get("explanation", "")
        
        if not commands:
            formatter.show_error("No commands generated")
            sys.exit(1)
        
        # Step 4: Safety check
        is_safe, safety_msg, risk_level = safety.check_commands(commands, skill)
        
        if not is_safe:
            formatter.show_error(f"Safety check failed: {safety_msg}")
            sys.exit(1)
        
        # Step 5: Show commands
        formatter.show_commands(commands, explanation, risk_level)
        
        # Step 6: Execute
        action = safety.get_required_action(risk_level)
        
        if action == "block":
            formatter.show_error("Command blocked due to high risk")
            sys.exit(1)
        
        require_confirmation = action in ["confirm", "dry_run"]
        success, output = executor.execute(commands, require_confirmation)
        
        if not success:
            sys.exit(1)
        
        # Show API usage info
        if verbose or debug:
            prompt_text = system_prompt + "\n\n" + query
            cost = agent.estimate_cost(prompt_text, str(response))
            formatter.show_api_call(
                provider=config_manager.load_llm_config().provider,
                model=config_manager.load_llm_config().model.name,
                tokens={"input": agent.provider.count_tokens(prompt_text), "output": agent.provider.count_tokens(str(response))},
                cost=cost,
            )
    
    except KeyboardInterrupt:
        click.echo("\n\nWarning: Interrupted by user")
        sys.exit(130)
    except Exception as e:
        click.echo(f"\nError: {e}", err=True)
        if debug:
            import traceback
            traceback.print_exc()
        sys.exit(1)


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

    if ctx.invoked_subcommand is not None:
        return

    # Headless one-shot
    if print_query is not None:
        from clis.tui.print_runner import run_print

        code = run_print(print_query, verbose=verbose or debug)
        sys.exit(code)

    # Interactive TUI
    from clis.session.manager import SessionManager
    from clis.tui import launch_tui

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

    config_manager = ConfigManager()
    if not config_manager.config_exists():
        click.echo("Warning: Configuration not found. Please run 'clis init' first.", err=True)
        sys.exit(1)

    launch_tui(session=session, config_manager=config_manager)


# Import CLI command modules
from clis.cli_commands import (
    memory_cli,
    run,
    config_cli,
    skill_cli,
    version,
    doctor,
    init,
)

# Register admin commands (run is a migration stub only)
main.add_command(run)           # migration stub → exit 2
main.add_command(memory_cli)    # clis memory
main.add_command(config_cli)    # clis config
main.add_command(skill_cli)     # clis skill
main.add_command(version)       # clis version
main.add_command(doctor)        # clis doctor
main.add_command(init)          # clis init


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
    from clis.agent import Agent
    from clis.utils.platform import get_skills_dir, ensure_dir
    
    click.echo(f"🤖 Generating skill from prompt: {prompt}")
    click.echo()
    
    # Generate skill template using LLM
    try:
        agent = Agent(config_manager)
        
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
        
        click.echo("⏳ Calling LLM to generate skill...")
        skill_content = agent.generate(user_prompt, system_prompt, inject_context=False)
        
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


def _execute_with_tool_calling(
    query: str,
    skill: Any,
    config_manager: ConfigManager,
    formatter: Any,
    show_tool_calls: bool = False
) -> Tuple[List[str], str]:
    """
    Execute query with tool calling mode.
    
    Args:
        query: User query
        skill: Matched skill
        config_manager: Configuration manager
        formatter: Output formatter
        show_tool_calls: Whether to show tool call details
        
    Returns:
        Tuple of (commands, explanation)
    """
    from clis.agent.tool_calling import ToolCallingAgent
    from clis.tools import (
        # Phase 0: Built-in
        ListFilesTool,
        ReadFileTool,
        GitStatusTool,
        DockerPsTool,
        # Phase 1: Core Tools
        SearchFilesTool,
        GitDiffTool,
        FileTreeTool,
        HttpRequestTool,
        DockerLogsTool,
        # Phase 2: Important Tools
        WriteFileTool,
        SystemInfoTool,
        GitLogTool,
        CheckCommandTool,
        # Phase 3: Enhanced Tools
        GetEnvTool,
        ListProcessesTool,
        CheckPortTool,
        DockerInspectTool,
        DockerStatsTool,
        GetFileInfoTool,
        # ExecuteCommandTool is risky, not included by default
    )
    
    # Initialize tools
    tools = [
        # Phase 0: Built-in (basic file and status tools)
        ListFilesTool(),
        ReadFileTool(),
        GitStatusTool(),
        DockerPsTool(),
        # Phase 1: Core Tools (high value, low risk)
        SearchFilesTool(),
        GitDiffTool(),
        FileTreeTool(),
        HttpRequestTool(),
        DockerLogsTool(),
        # Phase 2: Important Tools
        SystemInfoTool(),
        GitLogTool(),
        CheckCommandTool(),
        # Phase 3: Enhanced Tools (read-only, safe)
        GetEnvTool(),
        ListProcessesTool(),
        CheckPortTool(),
        DockerInspectTool(),
        DockerStatsTool(),
        GetFileInfoTool(),
        # WriteFileTool() is excluded by default (needs user confirmation)
        # ExecuteCommandTool() is excluded by default (risky)
    ]
    
    # Create tool calling agent
    tool_agent = ToolCallingAgent(
        config_manager=config_manager,
        tools=tools,
        max_iterations=10
    )
    
    # Build system prompt
    system_prompt = f"""
You are executing the "{skill.name}" skill.

{skill.instructions}

Generate commands based on the user's request.
"""
    
    # Execute with tools
    formatter.show_info("🔧 Calling tools to gather information...")
    
    commands, explanation, tool_calls_history = tool_agent.execute_with_tools(
        query=query,
        system_prompt=system_prompt,
        skill_name=skill.name
    )
    
    # Show tool calls if requested
    if show_tool_calls and tool_calls_history:
        formatter.show_info(f"\nTool calls made: {len(tool_calls_history)}")
        for i, call in enumerate(tool_calls_history, 1):
            status = "OK" if call["success"] else "X"
            formatter.show_info(f"  {status} {i}. {call['tool']}({call['parameters']})")
            if show_tool_calls:
                if call["success"]:
                    output_preview = call["output"][:100] + "..." if len(call["output"]) > 100 else call["output"]
                    formatter.show_info(f"     Output: {output_preview}")
                else:
                    formatter.show_info(f"     Error: {call['error']}")
    
    return commands, explanation


if __name__ == "__main__":
    main()
