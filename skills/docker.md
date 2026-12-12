---
name: Docker
version: 2.0.0
description: Run docker through execute_command. List containers, logs, images, and named cleanup.
tools:
  - execute_command
---

# Docker

## Description

Run docker through execute_command.

## Instructions

Use execute_command for docker. Do not call a docker_* tool.

- List: `docker ps -a`
- Logs: `docker logs --tail 100 <name>`
- Inspect: `docker inspect <name>`
- Images: `docker images`
- Use a container or image name that came from command output. Do not invent names.
- If the daemon is not running, say so and stop.
- Do not `docker rm`, `docker rmi`, or `docker system prune` unless the user asked, and never against every container or image.

## Safety Rules

- Do not delete every container or image
- Do not run docker system prune unless the user asked
