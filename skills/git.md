---
name: Git
version: 3.0.0
description: Run git through execute_command. Status, diff, log, add, commit, and branch.
tools:
  - execute_command
---

# Git

## Description

Run git through execute_command.

## Instructions

Use execute_command for git. Do not call a git_* tool.

- Status: `git status --short`
- Diff: `git diff` and `git diff --staged`
- Log: `git log --oneline -n 20`
- Stage and commit only the paths the user named: `git add <paths>` then `git commit -m "<message>"`
- Branch: `git branch` and `git switch <name>`
- Use paths from the repository root. Do not cd before git.
- Do not push --force to main or master, and do not run `git reset --hard`, unless the user asked for that exact command.

## Safety Rules

- Do not run git push --force against main or master
- Do not run git reset --hard unless the user asked
- Do not run git clean -fd unless the user asked
