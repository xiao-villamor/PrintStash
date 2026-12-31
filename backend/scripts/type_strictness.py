"""How strictly a Pyright configuration checks the files it covers.

A rule that a configuration leaves out takes the level its mode gives it, so a
change of mode and a change of rule can only be judged together. The levels come
from the installed Pyright, which publishes them nowhere but in its own bundle.
"""

import re
from importlib.metadata import version
from importlib.resources import files

from type_selection import SelectionError

MODES = ("off", "basic", "standard", "strict")
LEVELS = ("none", "information", "warning", "error")
STRICT_WHEN_TRUE = (
    "analyzeUnannotatedFunctions",
    "disableBytesTypePromotions",
    "strictParameterNoneValue",
)


def mode_of(name: str, settings: dict) -> str:
    mode = settings.get("typeCheckingMode", "standard")
    if mode not in MODES:
        raise SelectionError(f"{name}: typeCheckingMode cannot be {mode!r}")
    return mode


def mode_levels(mode: str) -> dict[str, str]:
    """The level a mode gives each rule of the installed Pyright."""
    bundle = files("pyright") / "dist/dist/pyright-internal.js"
    unreadable = SelectionError(
        f"cannot read the {mode} rules of Pyright {version('pyright')}: "
        "adapt mode_levels in scripts/type_strictness.py"
    )
    try:
        source = bundle.read_text(encoding="utf-8")
    except OSError as error:
        raise unreadable from error
    exported = re.search(rf"\.get{mode.title()}DiagnosticRuleSet=([\w$]+)[,;]", source)
    defined = exported and re.compile(
        rf"function {re.escape(exported[1])}\(\){{return{{(.*?)}}}}"
    ).search(source, exported.end())
    levels = dict(re.findall(r'(report\w+):"(\w+)"', defined[1])) if defined else {}
    if not levels or not set(levels.values()) <= set(LEVELS):
        raise unreadable
    return levels


def level_of(name: str, settings: dict, rule: str, defaults: dict[str, str]) -> str:
    level = settings.get(rule, defaults[rule])
    if isinstance(level, bool):
        return "error" if level else "none"
    if level not in LEVELS:
        raise SelectionError(f"{name}: {rule} cannot be {level!r}")
    return level


def lowered(name: str, before: dict, after: dict) -> list[str]:
    """Each setting that ``after`` holds below ``before``."""
    if before == after:
        return []
    old_mode, new_mode = mode_of(name, before), mode_of(name, after)
    old_defaults, new_defaults = mode_levels(old_mode), mode_levels(new_mode)
    changes = []
    if MODES.index(new_mode) < MODES.index(old_mode):
        changes.append(f"typeCheckingMode from {old_mode} to {new_mode}")
    for rule in sorted((before.keys() | after.keys()) & old_defaults.keys()):
        old = level_of(name, before, rule, old_defaults)
        new = level_of(name, after, rule, new_defaults)
        if LEVELS.index(new) < LEVELS.index(old):
            changes.append(f"{rule} from {old} to {new}")
    for setting in STRICT_WHEN_TRUE:
        if before.get(setting, True) and not after.get(setting, True):
            changes.append(f"{setting} from true to false")
    return changes
