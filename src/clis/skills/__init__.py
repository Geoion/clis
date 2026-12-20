"""Skill management for CLIS."""

from __future__ import annotations

import re
from pathlib import Path

from clis.skills.parser import Skill, SkillParser
from clis.skills.validator import SkillValidator
from clis.utils.platform import get_clis_dir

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
_MAX_NOTES = 2


def builtin_skills_dir() -> Path:
    """Directory of skills shipped with the repository."""
    return Path(__file__).resolve().parents[3] / "skills"


def user_skills_dir() -> Path:
    """User skill directory."""
    return get_clis_dir() / "skills"


def note_for_query(query: str) -> str:
    """Short skill notes for this turn. Empty when nothing matches."""
    notes: list[str] = []
    seen = set()
    stems = []
    if _mentions(query, _GIT_WORDS):
        stems.append("git")
    if _mentions(query, _DOCKER_WORDS):
        stems.append("docker")
    parser = SkillParser()
    for stem in stems:
        path = builtin_skills_dir() / f"{stem}.md"
        note = _note_from_path(parser, path, builtin=True)
        if note:
            notes.append(note)
            seen.add(stem)
        if len(notes) >= _MAX_NOTES:
            return "\n\n".join(notes)

    for directory, builtin in ((builtin_skills_dir(), True), (user_skills_dir(), False)):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            stem = path.stem.lower()
            if stem in seen:
                continue
            try:
                skill = parser.parse_file(path)
            except Exception:
                continue
            keywords = _skill_keywords(skill)
            if not keywords or not _mentions(query, keywords):
                continue
            note = _format_skill(skill, builtin=builtin)
            if not note:
                continue
            notes.append(note)
            seen.add(stem)
            if len(notes) >= _MAX_NOTES:
                return "\n\n".join(notes)
    return "\n\n".join(notes)


def _note_from_path(parser: SkillParser, path: Path, *, builtin: bool) -> str:
    if not path.is_file():
        return ""
    try:
        skill = parser.parse_file(path)
    except Exception:
        return ""
    return _format_skill(skill, builtin=builtin)


def _format_skill(skill: Skill, *, builtin: bool) -> str:
    body = (skill.instructions or "").strip()
    if len(body) > _SKILL_CHARS:
        body = body[:_SKILL_CHARS].rstrip()
    if not body:
        return ""
    label = "Built-in skill" if builtin else "Skill"
    return f"{label} ({skill.name}):\n{body}"


def _skill_keywords(skill: Skill) -> tuple:
    words = [skill.name.replace("-", " ").replace("_", " "), skill.file_path.stem.replace("-", " ")]
    tokens = []
    for chunk in words:
        tokens.extend(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", chunk.lower()))
    return tuple(dict.fromkeys(tokens))


def _mentions(query: str, words: tuple) -> bool:
    lowered = query.lower()
    return any(re.search(r"\b" + re.escape(word) + r"\b", lowered) for word in words)
