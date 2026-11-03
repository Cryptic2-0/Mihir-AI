"""`Settings` is the only place a setting's default lives.

A `getattr(settings, "x", default)` is a second default that nothing keeps in step
with the field: on 2026-11-02 eleven of them disagreed with `Settings` (the judge,
near-copy and pipeline-state switches read False in code and True in the field), and
the only thing hiding it was that production's object is always a real `Settings`
and so never takes the fallback. A test double that lacks the field then "passes"
by taking the code's default, and proves nothing about the configured one.

These tests read the source, not the running app, so a new fallback fails here
before it ships.
"""
import ast
from pathlib import Path

from app.config import Settings

APP = Path(__file__).resolve().parents[1] / "app"

# What a settings object is called in this codebase. The match is on the last name
# of the expression, so `self.settings`, `self._settings` and a bare `settings` are
# the same thing, as is a fresh `get_settings()` or a module's own `_settings()`
# helper (costing, image_quality, intake_model, same_building, tamper_check).
_SETTINGS_NAMES = {"settings", "_settings", "resolved"}
_SETTINGS_HELPERS = {"get_settings", "_settings"}
# verdict_rules.py names a rule set's dict `settings` too; its methods are not fields.
_DICT_METHODS = {"get", "items", "keys", "values"}


def _is_settings(node: ast.AST) -> bool:
    if isinstance(node, ast.BoolOp):  # `settings or get_settings()`
        return any(_is_settings(value) for value in node.values)
    if isinstance(node, ast.Call):
        func = node.func
        return (isinstance(func, ast.Name) and func.id in _SETTINGS_HELPERS) or (
            isinstance(func, ast.Attribute) and func.attr in _SETTINGS_HELPERS)
    if isinstance(node, ast.Attribute):
        return node.attr in _SETTINGS_NAMES
    return isinstance(node, ast.Name) and node.id in _SETTINGS_NAMES


def _scanned_files():
    for path in sorted(APP.rglob("*.py")):
        relative = "app/" + path.relative_to(APP).as_posix()
        yield relative, ast.parse(path.read_text(encoding="utf-8"), filename=relative)


def test_every_settings_read_is_a_field():
    """No `getattr(settings, "x", default)`: read the field, `Settings` holds the default."""
    found = []
    for relative, tree in _scanned_files():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr" and len(node.args) >= 3
                    and _is_settings(node.args[0])):
                found.append(f"{relative}:{node.lineno}  {ast.unparse(node)}")
    assert not found, "a default outside Settings:\n" + "\n".join(found)


def test_the_scan_sees_every_way_a_module_reaches_settings():
    """A scan that silently skips a spelling is worse than none, so the spellings are pinned.

    Five modules reach `Settings` through their own `_settings()` helper instead of
    `get_settings()`; a `getattr` default on one of those would have slipped past.
    """
    def call(source):
        return ast.parse(source, mode="eval").body

    for spelling in ("settings", "self.settings", "self._settings", "get_settings()",
                     "_settings()", "self._settings()", "settings or get_settings()"):
        assert _is_settings(call(spelling)), spelling
    for spelling in ("rule_set", "self.cache", "load()", "rules.settings_of()"):
        assert not _is_settings(call(spelling)), spelling


def test_a_settings_attribute_that_is_read_exists():
    """The other half of the rule: `settings.x` must name a field, or it dies at runtime.

    With the fallback gone a misspelt name is an AttributeError on the first request
    that reaches it, so the scan checks every `settings.<name>` in the tree.
    """
    known = set(Settings.model_fields) | {name for name in dir(Settings) if not name.startswith("_")}
    unknown = []
    for relative, tree in _scanned_files():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                    and _is_settings(node.value) and node.attr not in known | _DICT_METHODS):
                unknown.append(f"{relative}:{node.lineno}  {ast.unparse(node)}")
    assert not unknown, "not a Settings field:\n" + "\n".join(unknown)



def test_a_setting_named_in_a_table_is_a_field():
    """The reads the scan cannot see: `getattr(settings, rule.setting)` takes its name from a table.

    With no default behind them a name that is not a field is an AttributeError,
    so each table is held to the fields here instead.
    """
    from app.core.comparison import BANDS
    from app.core.intake_model import REUPLOAD_RULES
    from app.core.tamper_check import CHECKS, _SHAPE_SETTING

    named = ({rule.setting for rule in REUPLOAD_RULES if rule.setting}
             | {check["setting"] for check in CHECKS}
             | {_SHAPE_SETTING}
             | {setting for _name, setting in BANDS})
    assert named, "the tables came back empty"
    assert named <= set(Settings.model_fields), sorted(named - set(Settings.model_fields))
