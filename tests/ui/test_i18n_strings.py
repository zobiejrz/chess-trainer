"""Every user-facing text goes through `tr()`, and every key exists in en.json (SPEC.md §8.1).

`user_facing_literals` flags string literals in UI modules that look like prose. Technical
strings are exempt: docstrings, object names, style sheets, property names and values (single
lower-case tokens), colours, logging, exception messages, enum values, and the arguments of
`tr()` / `tr_key()` / `Texts.bind()` (message keys).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import chess_puzzle_trainer
from chess_puzzle_trainer.endgames import load_endgame, load_index
from chess_puzzle_trainer.i18n import DEFAULT_LANGUAGE, Translator

PACKAGE = Path(chess_puzzle_trainer.__file__).parent
UI_MODULES = [*sorted((PACKAGE / "ui").rglob("*.py")), PACKAGE / "app.py"]
ALL_MODULES = sorted(PACKAGE.rglob("*.py"))

TECHNICAL_CALLS = {
    "tr",
    "tr_key",
    "bind",
    "setObjectName",
    "setProperty",
    "property",
    "setStyleSheet",
    "QColor",
    "QKeySequence",
    "hasattr",
    "getattr",
    "setattr",
    "files",
    "joinpath",
    "push_uci",
    "from_uci",
    "Formatter",
    "startswith",
    "endswith",
}
"""Calls whose string arguments are never shown to the user."""
LOGGERS = {"_log", "log", "logger", "logging"}
TECHNICAL_KEYWORDS = {"name", "encoding"}
"""Keyword arguments that take an object name (`_label(name="muted")`) or an encoding."""
TECHNICAL_TARGET = re.compile(r"__all__|.*STYLE.*|.*_FORMAT")
TOKEN = re.compile(r"[a-z][A-Za-z0-9_-]*|[a-z_]+(\.[a-z_]+)+|#[0-9a-fA-F]{3,8}")
"""Object names, property values, message keys, encodings and colours."""
STYLE_RULE = re.compile(r"[\w\])#*:-]\s*\{[^{}]*:[^{}]*\}")
"""A style-sheet rule, `#title { font-size: 22px; }`."""
TAG = re.compile(r"<[^>]*>")


def _call_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_logging(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in LOGGERS
    )


def _literal_text(node: ast.expr) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    assert isinstance(node, ast.JoinedStr)
    return "".join(
        part.value
        for part in node.values
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
    )


def _looks_like_prose(text: str) -> bool:
    visible = TAG.sub("", text).strip()
    if not any(c.isalpha() for c in visible) or STYLE_RULE.search(visible):
        return False
    return TOKEN.fullmatch(visible) is None


def _exempt(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    child, parent = node, parents.get(node)
    while parent is not None:
        if isinstance(parent, ast.Expr) and child is node:
            return True  # a docstring or a bare string statement
        if isinstance(parent, ast.FormattedValue) and child is parent.format_spec:
            return True  # `f"{value:,.0f}"`
        if isinstance(parent, ast.Raise):
            return True  # exception messages are for developers and the log
        if isinstance(parent, ast.keyword) and parent.arg in TECHNICAL_KEYWORDS:
            return True
        technical = isinstance(parent, ast.Call) and (
            _call_name(parent) in TECHNICAL_CALLS or _is_logging(parent)
        )
        if technical and child is not getattr(parent, "func", None):
            return True
        if isinstance(parent, ast.Assign | ast.AnnAssign):
            targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if any(TECHNICAL_TARGET.fullmatch(name) for name in names):
                return True
        if isinstance(parent, ast.ClassDef):
            bases = [b.id if isinstance(b, ast.Name) else "" for b in parent.bases]
            if any(base.endswith("Enum") for base in bases):
                return True
        child, parent = parent, parents.get(parent)
    return False


def user_facing_literals(source: str) -> list[tuple[int, str]]:
    """`(line, text)` of every string literal in `source` that looks like user-facing text."""
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    inside_fstring = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in node.values
    }
    found = []
    for node in ast.walk(tree):
        is_str = isinstance(node, ast.Constant) and isinstance(node.value, str)
        if not (is_str or isinstance(node, ast.JoinedStr)) or id(node) in inside_fstring:
            continue
        assert isinstance(node, ast.expr)
        text = _literal_text(node)
        if _looks_like_prose(text) and not _exempt(node, parents):
            found.append((node.lineno, text))
    return sorted(found)


def test_the_checker_flags_prose_and_spares_technical_strings() -> None:
    source = '''
"""Module docstring."""
import logging
from enum import StrEnum
_log = logging.getLogger(__name__)
_STYLE = "#title { font-size: 22px; }"
class Tone(StrEnum):
    GOOD = "Good"
def build(label, button, count, dialogs):
    label.setObjectName("setName")
    label.setProperty("tone", "good")
    label.setText(tr("home.title"))
    texts.bind(button.setText, "home.import")
    make_label(name="caption")
    _log.warning("cannot read %s", count)
    colour = QColor("#ffffff")
    html = f"<b>{label}</b> — {count}"
    if count < 0:
        raise ValueError("count must not be negative")
    button.setText("Next puzzle")
    button.setToolTip(f"{count} puzzles left")
    dialogs.error("Oops", tr("home.import_failed"))
    return "Continue"
'''
    assert user_facing_literals(source) == [
        (20, "Next puzzle"),
        (21, " puzzles left"),
        (22, "Oops"),
        (23, "Continue"),
    ]


@pytest.mark.parametrize("module", UI_MODULES, ids=lambda path: path.name)
def test_ui_modules_have_no_user_facing_literals(module: Path) -> None:
    found = user_facing_literals(module.read_text(encoding="utf-8"))
    assert not found, (
        f"{module.name} has user-facing text that does not go through tr() (SPEC §8.1): "
        + "; ".join(f"line {line}: {text!r}" for line, text in found)
    )


# --- message keys ---------------------------------------------------------------------------


def used_keys(source: str) -> set[str]:
    """Literal message keys in `source`: `tr(key)`, `tr_key(key)`, `texts.bind(setter, key)`."""
    keys = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        position = {"tr": 0, "tr_key": 0, "bind": 1}.get(name or "")
        if position is None or len(node.args) <= position:
            continue
        arg = node.args[position]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value:
            keys.add(arg.value)
    return keys


def data_keys() -> set[str]:
    """Message keys that bundled data refers to: the endgame index's names and descriptions,
    and the hint texts of featured endgame positions."""
    keys: set[str] = set()
    for entry in load_index():
        keys |= {entry.name_key, entry.description_key}
        keys |= {p.hint_key for p in load_endgame(entry).positions if p.hint_key}
    return keys


def all_used_keys() -> set[str]:
    code = set().union(*(used_keys(m.read_text(encoding="utf-8")) for m in ALL_MODULES))
    return code | data_keys()


def test_every_key_used_in_code_exists_in_english() -> None:
    missing = all_used_keys() - Translator().keys(DEFAULT_LANGUAGE)
    assert not missing, f"keys used in code but missing from en.json: {sorted(missing)}"


def test_every_english_key_is_used_in_code() -> None:
    unused = Translator().keys(DEFAULT_LANGUAGE) - all_used_keys()
    assert not unused, f"keys in en.json that no code uses: {sorted(unused)}"


def test_the_keys_of_the_bundled_endgame_data_exist_in_english() -> None:
    missing = data_keys() - Translator().keys(DEFAULT_LANGUAGE)
    assert not missing, f"endgame names, descriptions or hints without text: {sorted(missing)}"
    assert len(data_keys()) >= 2 * 44 + 1


def test_used_keys_finds_every_form() -> None:
    source = 'tr("a.b", n=1)\nX = tr_key("c.d")\ntexts.bind(label.setText, "e.f")\ntr(key)\n'
    assert used_keys(source) == {"a.b", "c.d", "e.f"}
