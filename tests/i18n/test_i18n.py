import json
import logging
import string
from datetime import date
from pathlib import Path

import pytest

from chess_puzzle_trainer import i18n
from chess_puzzle_trainer.i18n import (
    DEFAULT_LANGUAGE,
    CatalogError,
    Language,
    Translator,
    available_languages,
    current_language,
    format_day_month,
    format_day_month_year,
    format_weekday_day_month,
    is_valid_code,
    match_language,
    parse_catalog,
    set_language,
    subscribe,
    tr,
)


def catalog_text(strings: object, name: str = "Test") -> str:
    return json.dumps({"language": {"name": name}, "strings": strings})


def write(folder: Path, code: str, strings: object, name: str = "Test") -> None:
    folder.mkdir(exist_ok=True)
    (folder / f"{code}.json").write_text(catalog_text(strings, name), encoding="utf-8")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """English and French files with a few messages."""
    folder = tmp_path / "i18n"
    write(
        folder,
        "en",
        {
            "greeting": "Hello, {name}",
            "apples": {"zero": "No apples", "one": "{count} apple", "other": "{count:,} apples"},
            "nested": {"deep": {"key": "Deep"}},
            "only_english": "Only in English",
        },
        "English",
    )
    write(
        folder,
        "fr",
        {
            "greeting": "Bonjour, {name}",
            "apples": {"one": "{count} pomme", "other": "{count} pommes"},
            "nested": {"deep": {"key": "Profond {missing}"}},
        },
        "Français",
    )
    return folder


def test_tr_fills_placeholders_and_nests_keys(folder: Path) -> None:
    translator = Translator(folder)
    assert translator.tr("greeting", name="Ada") == "Hello, Ada"
    assert translator.tr("nested.deep.key") == "Deep"


def test_plural_forms(folder: Path) -> None:
    translator = Translator(folder)
    assert translator.tr("apples", count=0) == "No apples"
    assert translator.tr("apples", count=1) == "1 apple"
    assert translator.tr("apples", count=1234) == "1,234 apples"
    assert translator.tr("apples") == "{count:,} apples"  # no count: `other`, unfilled
    translator.set_language("fr")
    assert translator.tr("apples", count=0) == "0 pommes"  # no `zero` form: `other`


def test_missing_and_broken_messages_fall_back_to_english(
    folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    translator = Translator(folder, "fr")
    assert translator.language == Language("fr", "Français", "Français")
    assert translator.tr("greeting", name="Ada") == "Bonjour, Ada"
    assert translator.tr("only_english") == "Only in English"
    with caplog.at_level(logging.WARNING):
        assert translator.tr("nested.deep.key") == "Deep"  # French lacks {missing}
        assert translator.tr("no.such.key") == "no.such.key"
        assert translator.tr("no.such.key") == "no.such.key"
    assert caplog.text.count("no.such.key") == 1  # reported once
    assert "nested.deep.key" in caplog.text


def test_unfillable_english_message_is_shown_unfilled(folder: Path) -> None:
    assert Translator(folder).tr("greeting") == "Hello, {name}"


def test_languages_are_listed_by_their_own_name(folder: Path) -> None:
    write(folder, "de", {"greeting": "Hallo"}, "Deutsch")
    translator = Translator(folder)
    assert [language.name for language in translator.languages()] == [
        "Deutsch",
        "English",
        "Français",
    ]
    assert translator.is_available("de") and not translator.is_available("es")


def test_unknown_language_means_english(folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    translator = Translator(folder, "fr")
    with caplog.at_level(logging.WARNING):
        assert translator.set_language("es") is True
        assert translator.set_language("es") is False
    assert translator.language.code == "en"
    assert caplog.text.count("'es'") == 1


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("es.json", "{not json"),
        ("it.json", json.dumps({"strings": {}})),
        ("pt.json", json.dumps({"language": {"name": "Português"}, "strings": {"a": 1}})),
        ("nl.json", json.dumps({"language": {"name": "Nederlands"}, "strings": {"a": {}}})),
        ("Bad Name.json", catalog_text({})),
        ("notes.txt", "not a language file"),
        (".hidden.json", catalog_text({})),
    ],
)
def test_invalid_files_are_skipped(folder: Path, name: str, content: str) -> None:
    (folder / name).write_text(content, encoding="utf-8")
    codes = {language.code for language in Translator(folder).languages()}
    assert codes == {"en", "fr"}


def test_without_an_english_file_keys_are_shown(tmp_path: Path) -> None:
    translator = Translator(tmp_path / "missing")
    assert translator.language.code == "en"
    assert translator.tr("home.title") == "home.title"


def test_parse_catalog_rejects_malformed_files() -> None:
    with pytest.raises(CatalogError):
        parse_catalog("EN", catalog_text({}))
    with pytest.raises(CatalogError):
        parse_catalog("en", json.dumps([]))
    with pytest.raises(CatalogError):
        parse_catalog("en", json.dumps({"language": {"name": "x"}, "strings": []}))
    with pytest.raises(CatalogError):
        parse_catalog("en", catalog_text({"n": {"one": "x", "other": 2}}))
    catalog = parse_catalog(
        "de", json.dumps({"language": {"name": "Deutsch", "english_name": "German"}, "strings": {}})
    )
    assert catalog.language == Language("de", "Deutsch", "German")


@pytest.mark.parametrize(
    ("code", "valid"),
    [
        ("en", True),
        ("pt-BR", True),
        ("ast", True),
        ("zh-Hant-TW", True),
        ("EN", False),
        ("en_US", False),
        ("e", False),
        ("", False),
        (None, False),
        ("../en", False),
    ],
)
def test_is_valid_code(code: object, valid: bool) -> None:
    assert is_valid_code(code) is valid


@pytest.mark.parametrize(
    ("locale_name", "expected"),
    [
        ("de_DE", "de"),
        ("pt_BR", "pt-BR"),
        ("pt_PT", "pt"),
        ("de_DE.UTF-8", "de"),
        ("sr_RS@latin", None),
        ("C", None),
    ],
)
def test_match_language(locale_name: str, expected: str | None) -> None:
    assert match_language(locale_name, ["en", "de", "pt", "pt-BR"]) == expected


def test_global_language_switch_notifies_listeners(german: Path) -> None:
    heard: list[str] = []
    unsubscribe = subscribe(lambda: heard.append(current_language().code))
    try:
        assert set_language("de").name == "Deutsch"
        set_language("de")  # unchanged: no notification
        assert tr("home.title") == "Puzzlesätze"
        assert tr("home.import") == "Import set…"  # falls back to English
        assert tr("home.puzzle_count", count=1) == "1 Aufgabe"
        set_language("en")
    finally:
        unsubscribe()
    assert heard == ["de", "en"]
    assert [language.code for language in available_languages()] == ["de", "en"]


def test_dates(german: Path) -> None:
    day = date(2026, 10, 3)
    assert format_day_month(day) == "3 Oct"
    assert format_day_month_year(day) == "3 Oct 2026"
    assert format_weekday_day_month(day) == "Sat 3 Oct"
    set_language("de")
    assert format_day_month(day) == "3 Okt."


# --- the bundled language files -------------------------------------------------------------


def _fields(message: i18n.Message) -> set[str]:
    texts = [message] if isinstance(message, str) else list(message.values())
    return {name for text in texts for _, name, _, _ in string.Formatter().parse(text) if name}


def test_bundled_english_is_complete() -> None:
    translator = Translator()
    assert translator.language.code == DEFAULT_LANGUAGE
    assert translator.tr("settings.language") == "Language"
    assert translator.keys()


def test_bundled_translations_match_english() -> None:
    """Translations may lack keys (English fills in) but use no others, with English's fields."""
    root = i18n.bundled_root()
    english = parse_catalog("en", root.joinpath("en.json").read_text(encoding="utf-8"))
    for file in root.iterdir():
        code = file.name.removesuffix(".json")
        catalog = parse_catalog(code, file.read_text(encoding="utf-8"))
        for key, message in catalog.messages.items():
            assert key in english.messages, f"{file.name}: {key} is not an English key"
            assert _fields(message) <= _fields(english.messages[key]), f"{file.name}: {key}"
