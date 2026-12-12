"""Skill management for CLIS."""

import re
from pathlib import Path

from clis.skills.parser import Skill, SkillParser
from clis.skills.validator import SkillValidator

__all__ = [
    "Skill",
    "SkillParser",
    "SkillValidator",
    "builtin_skills_dir",
    "note_for_query",
]

_GIT_WORDS = ("git", "commit", "rebase", "branch")
_DOCKER_WORDS = ("docker", "container", "dockerfile")
_SKILL_CHARS = 1200


def builtin_skills_dir() -> Path:
    """Directory of skills shipped with the repository."""
    return Path(__file__).resolve().parents[3] / "skills"


def note_for_query(query: str) -> str:
    """Short git or docker reminder for this turn. Empty when neither applies."""
    stems = []
    if _mentions(query, _GIT_WORDS):
        stems.append("git")
    if _mentions(query, _DOCKER_WORDS):
        stems.append("docker")
    notes = []
    parser = SkillParser()
    for stem in stems:
        path = builtin_skills_dir() / f"{stem}.md"
        if not path.is_file():
            continue
        skill = parser.parse_file(path)
        body = (skill.instructions or "").strip()
        if len(body) > _SKILL_CHARS:
            body = body[:_SKILL_CHARS].rstrip()
        if body:
            notes.append(f"Built-in skill ({skill.name}):\n{body}")
    return "\n\n".join(notes)


def _mentions(query: str, words: tuple) -> bool:
    lowered = query.lower()
    return any(re.search(r"\b" + re.escape(word) + r"\b", lowered) for word in words)
