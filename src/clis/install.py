"""Homebrew install/update commands for CLIS.

The public package is the ``clis`` formula in https://github.com/Geoion/homebrew-tap.
A git checkout uses ``scripts/dev-install.sh`` instead of ``clis update``.
"""

from __future__ import annotations

import os

DEFAULT_TAP = "geoion/tap"
DEFAULT_FORMULA = "clis"
TAP_ENV = "CLIS_BREW_TAP"
FORMULA_ENV = "CLIS_BREW_FORMULA"


def brew_formula() -> str:
    """Fully qualified formula. ``CLIS_BREW_FORMULA`` overrides ``geoion/tap/clis``."""
    name = os.environ.get(FORMULA_ENV, "").strip()
    return name or f"{DEFAULT_TAP}/{DEFAULT_FORMULA}"


def brew_tap_name(formula: str | None = None) -> str | None:
    """Tap to refresh before install. ``CLIS_BREW_TAP`` overrides the formula prefix."""
    override = os.environ.get(TAP_ENV, "").strip()
    if override:
        return override
    parts = (formula or brew_formula()).split("/")
    if len(parts) >= 3:
        return "/".join(parts[:2])
    return None


def brew_keg_name(formula: str | None = None) -> str:
    """Short name used by ``brew list --formula``."""
    return (formula or brew_formula()).rsplit("/", 1)[-1]


def brew_update_commands(formula_installed: bool, formula: str | None = None) -> list[list[str]]:
    """Tap the formula's tap, ``brew update``, then upgrade or install it."""
    name = formula or brew_formula()
    commands: list[list[str]] = []
    tap = brew_tap_name(name)
    if tap:
        commands.append(["brew", "tap", tap])
    commands.append(["brew", "update"])
    action = "upgrade" if formula_installed else "install"
    commands.append(["brew", action, name])
    return commands
