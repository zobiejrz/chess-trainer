"""Language files, the translator and `tr()`. See SPEC.md §8.1.

Every user-facing text is looked up by a namespaced key (`settings.title`) in the current
language's file, `resources/i18n/<code>.json`, falling back to English for a key that is missing
or broken there. `{placeholder}` fields are filled with `str.format`, so format specs work
(`{count:,}`); a message can have plural forms chosen by the `count` parameter. Nothing here
raises on a bad file or a missing key: it is logged and the English text (or the key) is shown.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from importlib import resources
from importlib.resources.abc import Traversable

DEFAULT_LANGUAGE = "en"
PLURAL_FORMS = ("zero", "one", "other")
"""Keys of a plural message: `zero` (optional, count 0), `one` (count 1), `other` (required)."""

_log = logging.getLogger(__name__)
_CODE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")

Message = str | Mapping[str, str]


def is_valid_code(code: object) -> bool:
    """Whether `code` is a language code a file may be named after (`en`, `pt-BR`)."""
    return isinstance(code, str) and _CODE.fullmatch(code) is not None


def match_language(locale_name: str, codes: Iterable[str]) -> str | None:
    """The code in `codes` for a system locale such as `de_DE` or `pt-BR`: an exact match
    (ignoring case), else the bare language (`de`); `None` if there is neither."""
    by_lower = {code.lower(): code for code in codes}
    tag = locale_name.split(".")[0].split("@")[0].replace("_", "-").lower()
    return by_lower.get(tag) or by_lower.get(tag.split("-")[0])


def tr_key(key: str) -> str:
    """Mark `key` as a message key that is passed to `tr()` later (e.g. kept in a table)."""
    return key


@dataclass(frozen=True, slots=True)
class Language:
    code: str
    name: str
    """The language's name in itself ("Deutsch"), as shown in the language lists."""
    english_name: str


@dataclass(frozen=True, slots=True)
class Catalog:
    """One language file: its language and its messages by flattened key."""

    language: Language
    messages: Mapping[str, Message]


class CatalogError(ValueError):
    """A language file is not valid (§8.1)."""


def _is_plural(node: Mapping[str, object]) -> bool:
    return "other" in node and set(node) <= set(PLURAL_FORMS)


def _flatten(prefix: str, node: Mapping[str, object], out: dict[str, Message]) -> None:
    for name, value in node.items():
        key = f"{prefix}.{name}" if prefix else name
        if isinstance(value, str):
            out[key] = value
        elif isinstance(value, Mapping) and _is_plural(value):
            if not all(isinstance(form, str) for form in value.values()):
                raise CatalogError(f"plural forms of {key} must be strings")
            out[key] = dict(value)
        elif isinstance(value, Mapping) and value:
            _flatten(key, value, out)
        else:
            raise CatalogError(f"{key} must be a string, plural forms or a group of messages")


def parse_catalog(code: str, text: str) -> Catalog:
    """Decode the language file of `code`; raises `CatalogError` if it is not valid."""
    if not is_valid_code(code):
        raise CatalogError(f"{code!r} is not a language code")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CatalogError(f"not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise CatalogError("not a JSON object")
    meta, strings = data.get("language"), data.get("strings")
    if not isinstance(meta, Mapping) or not isinstance(meta.get("name"), str):
        raise CatalogError('"language" must be an object with a "name"')
    if not isinstance(strings, Mapping):
        raise CatalogError('"strings" must be an object')
    english = meta.get("english_name", meta["name"])
    if not isinstance(english, str):
        raise CatalogError('"language.english_name" must be a string')
    messages: dict[str, Message] = {}
    _flatten("", strings, messages)
    return Catalog(Language(code, meta["name"], english), messages)


def bundled_root() -> Traversable:
    """The folder of the bundled language files, read through `importlib.resources`."""
    return resources.files("chess_trainer.resources").joinpath("i18n")


def _select(message: Message, count: object) -> str | None:
    if isinstance(message, str):
        return message
    if isinstance(count, int) and not isinstance(count, bool):
        if count == 0 and "zero" in message:
            return message["zero"]
        if count == 1 and "one" in message:
            return message["one"]
    return message.get("other")


class Translator:
    """The language files in one folder and the current language."""

    def __init__(self, root: Traversable | None = None, language: str = DEFAULT_LANGUAGE) -> None:
        """Read every `<code>.json` in `root` (default: the bundled files)."""
        self._catalogs = dict(self._load_all(root or bundled_root()))
        fallback = self._catalogs.get(DEFAULT_LANGUAGE)
        if fallback is None:
            _log.error("the English language file is missing; showing message keys")
            fallback = Catalog(Language(DEFAULT_LANGUAGE, "English", "English"), {})
            self._catalogs[DEFAULT_LANGUAGE] = fallback
        self._fallback = fallback
        self._current = fallback
        self._requested = DEFAULT_LANGUAGE
        self._reported: set[tuple[str, str]] = set()
        self.set_language(language)

    @staticmethod
    def _load_all(root: Traversable) -> Iterable[tuple[str, Catalog]]:
        try:
            files = sorted(root.iterdir(), key=lambda f: f.name)
        except OSError as exc:
            _log.error("cannot list the language files in %s: %s", root, exc)
            return
        for file in files:
            code, dot, extension = file.name.rpartition(".")
            if not dot or extension.lower() != "json" or code.startswith("."):
                continue
            try:
                yield code, parse_catalog(code, file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, CatalogError) as exc:
                _log.warning("language file %s not loaded: %s", file.name, exc)

    @property
    def language(self) -> Language:
        return self._current.language

    def languages(self) -> list[Language]:
        """Every loaded language, sorted by its own name."""
        found = (catalog.language for catalog in self._catalogs.values())
        return sorted(found, key=lambda language: language.name.casefold())

    def is_available(self, code: str) -> bool:
        return code in self._catalogs

    def set_language(self, code: str) -> bool:
        """Use `code` (English if it is not available); whether the language changed."""
        catalog = self._catalogs.get(code)
        if catalog is None:
            if code != self._requested:
                _log.warning("language %r is not available; using English", code)
            catalog = self._fallback
        self._requested = code
        changed = catalog is not self._current
        self._current = catalog
        return changed

    def keys(self, code: str = DEFAULT_LANGUAGE) -> set[str]:
        catalog = self._catalogs.get(code)
        return set(catalog.messages) if catalog is not None else set()

    def tr(self, key: str, /, **params: object) -> str:
        """The message `key` in the current language, filled with `params`."""
        template: str | None = None
        catalogs = [self._current]
        if self._current is not self._fallback:
            catalogs.append(self._fallback)
        for catalog in catalogs:
            message = catalog.messages.get(key)
            text = None if message is None else _select(message, params.get("count"))
            if text is None:
                continue
            template = text  # English's, if it gets that far
            try:
                return text.format_map(params)
            except (KeyError, IndexError, ValueError, AttributeError, TypeError) as exc:
                self._report(catalog.language.code, key, f"cannot be filled in ({exc!r})")
        if template is None:
            self._report(self._current.language.code, key, "is missing")
            return key
        return template

    def _report(self, code: str, key: str, problem: str) -> None:
        if (code, key) not in self._reported:
            self._reported.add((code, key))
            _log.warning("message %s %s in language %s", key, problem, code)


# --- the application's translator -----------------------------------------------------------

_translator: Translator | None = None
_listeners: list[Callable[[], None]] = []


def translator() -> Translator:
    """The translator `tr()` uses (the bundled language files, read on first use)."""
    global _translator
    if _translator is None:
        _translator = Translator()
    return _translator


def install(new: Translator) -> None:
    """Make `new` the translator `tr()` uses (tests) and tell the listeners."""
    global _translator
    _translator = new
    _notify()


def set_language(code: str) -> Language:
    """Switch the application's language; listeners hear about an actual change."""
    if translator().set_language(code):
        _notify()
    return translator().language


def current_language() -> Language:
    return translator().language


def available_languages() -> list[Language]:
    return translator().languages()


def subscribe(listener: Callable[[], None]) -> Callable[[], None]:
    """Call `listener` after every language change; returns a function that unsubscribes it."""
    _listeners.append(listener)
    return lambda: _listeners.remove(listener)


def _notify() -> None:
    for listener in list(_listeners):
        listener()


def tr(key: str, /, **params: object) -> str:
    """The user-facing text `key` in the current language, `{placeholders}` filled from
    `params`; `count` also picks the plural form."""
    return translator().tr(key, **params)


# --- dates ----------------------------------------------------------------------------------

MONTH_KEYS = (
    tr_key("date.month.jan"),
    tr_key("date.month.feb"),
    tr_key("date.month.mar"),
    tr_key("date.month.apr"),
    tr_key("date.month.may"),
    tr_key("date.month.jun"),
    tr_key("date.month.jul"),
    tr_key("date.month.aug"),
    tr_key("date.month.sep"),
    tr_key("date.month.oct"),
    tr_key("date.month.nov"),
    tr_key("date.month.dec"),
)
WEEKDAY_KEYS = (
    tr_key("date.weekday.mon"),
    tr_key("date.weekday.tue"),
    tr_key("date.weekday.wed"),
    tr_key("date.weekday.thu"),
    tr_key("date.weekday.fri"),
    tr_key("date.weekday.sat"),
    tr_key("date.weekday.sun"),
)


def _date_params(day: date) -> dict[str, object]:
    return {
        "day": day.day,
        "month": tr(MONTH_KEYS[day.month - 1]),
        "year": day.year,
        "weekday": tr(WEEKDAY_KEYS[day.weekday()]),
    }


def format_day_month(day: date) -> str:
    """`3 Oct` in English."""
    return tr("date.day_month", **_date_params(day))


def format_day_month_year(day: date) -> str:
    """`3 Oct 2026` in English."""
    return tr("date.day_month_year", **_date_params(day))


def format_day_month_year_time(moment: datetime) -> str:
    """`3 Oct 2026, 14:05` in English (24-hour clock)."""
    return tr(
        "date.day_month_year_time",
        **_date_params(moment.date()),
        time=f"{moment.hour:02d}:{moment.minute:02d}",
    )


def format_weekday_day_month(day: date) -> str:
    """`Sat 3 Oct` in English."""
    return tr("date.weekday_day_month", **_date_params(day))
