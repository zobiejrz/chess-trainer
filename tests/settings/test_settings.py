import json
import logging
import os
import uuid
from pathlib import Path

import pytest

from chess_trainer import APP_ID
from chess_trainer.settings import (
    BOARD_PRESETS,
    AppPaths,
    AppTheme,
    Autoplay,
    AutoplayKind,
    BoardColours,
    Settings,
    SettingsStore,
    load_settings,
    preset_for,
    save_settings,
    settings_from_json,
    settings_to_json,
)
from chess_trainer.settings.paths import DATA_ROOT_VARIABLE, data_root

SET_ID = uuid.UUID("c7f4a1e2-0000-4000-8000-000000000001")


def test_missing_file_means_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "settings.json") == Settings()


def test_defaults_match_spec() -> None:
    settings = Settings()
    assert settings.active_set_id is None
    assert settings.piece_set == "cburnett"
    assert settings.board_theme == BoardColours("#f6f5f4", "#3584e4")
    assert (settings.animation_ms, settings.setup_move_delay_ms) == (200, 500)
    assert (settings.opponent_reply_delay_ms, settings.wrong_move_display_ms) == (300, 600)
    assert settings.auto_advance_delay_ms == 800
    assert settings.autoplay_puzzles is Autoplay.COMPLETION
    assert settings.autoplay_openings is Autoplay.COMPLETION
    assert settings.autoplay_endgames is Autoplay.COMPLETION
    assert (settings.sound_enabled, settings.rollover_hour) == (True, 4)
    assert settings.premoves is True


def test_round_trip_preserves_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    window = {"geometry": "AAAA", "state": "BBBB"}
    path.write_text(
        json.dumps({"schema_version": 1, "window": window, "future": [1, 2], "animation_ms": 0}),
        encoding="utf-8",
    )
    settings = load_settings(path).replace(active_set_id=SET_ID, sound_enabled=False)
    save_settings(path, settings)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["window"] == window and data["future"] == [1, 2]
    assert data["active_set_id"] == str(SET_ID)
    assert data["board_theme"] == {"light": "#f6f5f4", "dark": "#3584e4", "accent": "#3584e4"}
    assert load_settings(path) == settings
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]  # no temp file left


def test_invalid_values_fall_back_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        settings = settings_from_json(
            {
                "animation_ms": True,  # bools are not numbers here
                "setup_move_delay_ms": -1,
                "rollover_hour": 24,
                "active_set_id": str(SET_ID).upper(),  # not canonical
                "piece_set": "../evil",
                "board_theme": {"light": "red", "dark": "#000000"},
                "sound_enabled": "yes",
                "sound_volume": 101,
                "premoves": False,
                "autoplay": {"puzzles": "never", "openings": True, "endgames": "off"},
            }
        )
    defaults = Settings()
    assert settings == defaults.replace(premoves=False, autoplay_endgames=Autoplay.OFF)
    assert len(caplog.records) == 10


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_unreadable_file_means_defaults(tmp_path: Path, text: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(text, encoding="utf-8")
    assert load_settings(path) == Settings()


def test_deeply_nested_file_means_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    assert load_settings(path) == Settings()


def test_text_that_cannot_be_written_back_is_dropped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """JSON's `\\ud800` escapes decode to lone surrogates, which UTF-8 cannot hold: such values
    fall back or are dropped on load, so every later save still works (§9.1)."""
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "rollover_hour": 7,
                "engines": {"stockfish_path": "/x/\ud800"},
                "user_agent": {"username": "me\udcff"},
                "player_eval": {"players": [{"name": "a"}, {"name": "b\ud800"}], "x": 1},
                "custom\ud800": 1,
                "window": {"geometry": "\udfff"},
            }
        ),
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING):
        store = SettingsStore(path)
    assert store.current.rollover_hour == 7
    assert store.current.stockfish_path is None
    assert store.current.user_agent_username == Settings().user_agent_username
    assert store.current.extra["player_eval"] == {"players": [{"name": "a"}, {}], "x": 1}
    assert "custom\ud800" not in store.current.extra
    assert store.current.extra["window"] == {}
    store.update(sound_enabled=False)
    assert "cannot save" not in caplog.text
    assert load_settings(path).sound_enabled is False


def test_a_save_that_cannot_encode_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = SettingsStore(tmp_path / "settings.json", Settings(extra={"note": "\ud800"}))
    with caplog.at_level(logging.WARNING):
        store.update(sound_enabled=False)
    assert store.current.sound_enabled is False
    assert "cannot save" in caplog.text
    assert not list(tmp_path.glob("*.tmp"))  # the temporary file is removed


def test_byte_order_mark_keeps_the_settings(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'{"rollover_hour": 7, "animation_ms": 0}')
    settings = load_settings(path)
    assert (settings.rollover_hour, settings.animation_ms) == (7, 0)
    save_settings(path, settings)
    assert not path.read_bytes().startswith(b"\xef\xbb\xbf")  # written without one


def test_file_that_is_not_utf8_means_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b"\xff\xfe{}")
    assert load_settings(path) == Settings()


def test_constructor_rejects_invalid_values() -> None:
    with pytest.raises(ValueError, match="animation_ms"):
        Settings(animation_ms=-5)
    with pytest.raises(ValueError, match="rollover_hour"):
        Settings().replace(rollover_hour=25)


def test_store_saves_and_notifies(tmp_path: Path) -> None:
    path = tmp_path / "config" / "settings.json"
    store = SettingsStore(path)
    seen: list[Settings] = []
    unsubscribe = store.subscribe(seen.append)
    store.update(sound_enabled=False)
    assert store.current.sound_enabled is False
    assert seen == [store.current]
    assert load_settings(path).sound_enabled is False
    unsubscribe()
    store.update(animation_ms=0)
    assert len(seen) == 1


def test_reload_reads_a_file_written_elsewhere_and_notifies(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    seen: list[Settings] = []
    store.subscribe(seen.append)
    save_settings(path, Settings(sound_enabled=False))  # a restore wrote it (SPEC §16.11)
    assert store.current.sound_enabled is True  # until reloaded
    assert store.reload().sound_enabled is False
    assert seen == [store.current]
    memory = SettingsStore(None, Settings(animation_ms=0))
    assert memory.reload() == Settings(animation_ms=0)


def test_unwritable_file_still_applies_and_notifies(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed save (here: the config folder's place is taken by a file) is logged; the
    change applies and the listeners hear of it, so nothing raises into the UI (§9.1)."""
    (tmp_path / "config").write_text("not a folder", encoding="utf-8")
    store = SettingsStore(tmp_path / "config" / "settings.json")
    seen: list[Settings] = []
    store.subscribe(seen.append)
    with caplog.at_level(logging.WARNING):
        store.update(sound_enabled=False)
    assert store.current.sound_enabled is False
    assert seen == [store.current]
    assert "cannot save" in caplog.text


def test_in_memory_store_writes_nothing(tmp_path: Path) -> None:
    store = SettingsStore(None, Settings(animation_ms=0))
    store.update(premoves=False)
    assert store.current == Settings(animation_ms=0, premoves=False)
    assert list(tmp_path.iterdir()) == []


def test_paths_under_base(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    assert paths.settings_file == tmp_path / "config" / "settings.json"
    assert paths.database == tmp_path / "data" / "trainer.sqlite3"
    assert paths.log_file == tmp_path / "log" / "trainer.log"
    assert paths.sets_dir.is_dir() and paths.pieces_dir.is_dir()
    assert paths.tablebases_dir == paths.sets_dir.parent / "tablebases"  # next to the sets
    assert paths.tablebases_dir.is_dir()


def test_backups_are_made_when_first_needed(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    paths.create()
    assert paths.backups_dir == tmp_path / "data" / "backups"  # SPEC §4.1, §16.8
    assert not paths.backups_dir.exists()


def test_the_data_root_comes_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert data_root({}) is None
    assert data_root({DATA_ROOT_VARIABLE: ""}) is None  # set but empty: not used
    assert data_root({DATA_ROOT_VARIABLE: str(tmp_path / "a")}) == tmp_path / "a"
    relative = data_root({DATA_ROOT_VARIABLE: "device-b"})
    assert relative == tmp_path / "device-b" and relative.is_absolute()  # from the working dir
    paths = AppPaths.under(relative)
    for location in (paths.settings_file, paths.database, paths.log_file, paths.cache_dir):
        assert location.is_relative_to(relative)


def test_default_paths_use_app_id() -> None:
    paths = AppPaths.default()
    for directory in (paths.config_dir, paths.data_dir, paths.log_dir):
        assert APP_ID in directory.parts


def test_legacy_paths_use_earlier_app_ids() -> None:
    (legacy,) = AppPaths.legacy()
    assert "chess-puzzle-trainer" in legacy.data_dir.parts


def test_adopt_moves_legacy_folders(tmp_path: Path) -> None:
    old = AppPaths.under(tmp_path / "old")
    old.create()
    old.database.write_bytes(b"db")
    old.settings_file.write_text("{}", encoding="utf-8")
    new = AppPaths.under(tmp_path / "new")
    moves = new.adopt(old)
    assert {(source, target) for source, target, _ in moves} == {
        (old.config_dir, new.config_dir),
        (old.data_dir, new.data_dir),
        (old.log_dir, new.log_dir),
    }  # no cache folder to move
    assert all(error is None for _, _, error in moves)
    assert new.database.read_bytes() == b"db"
    assert new.settings_file.is_file()
    assert not old.data_dir.exists()


def test_adopt_keeps_existing_new_folders(tmp_path: Path) -> None:
    old = AppPaths.under(tmp_path / "old")
    old.create()
    old.database.write_bytes(b"old")
    new = AppPaths.under(tmp_path / "new")
    new.create()
    new.database.write_bytes(b"new")
    assert new.adopt(old) == []
    assert new.database.read_bytes() == b"new"
    assert old.database.read_bytes() == b"old"


def test_adopt_moves_nested_folders_with_their_parent(tmp_path: Path) -> None:
    # Windows: config == data, and logs and cache live inside the data folder.
    def nested(base: Path) -> AppPaths:
        return AppPaths(base, base, base / "Logs", base / "Cache")

    old, new = nested(tmp_path / "old"), nested(tmp_path / "new")
    (old.log_dir).mkdir(parents=True)
    old.log_file.write_text("log", encoding="utf-8")
    old.database.write_bytes(b"db")
    moves = new.adopt(old)
    assert [(source, target) for source, target, _ in moves] == [(old.data_dir, new.data_dir)]
    assert new.log_file.read_text(encoding="utf-8") == "log"
    assert new.database.read_bytes() == b"db"


OLD_ENTRIES = (f"{'0a' * 32}.json", f"{'f9' * 32}.json", ".ab_3z9k0.tmp")
"""Files the decoded-set cache of earlier versions wrote (a payload digest, a temp file)."""


def old_set_cache(paths: AppPaths) -> Path:
    folder = paths.cache_dir / "sets"
    folder.mkdir(parents=True)
    for name in OLD_ENTRIES:
        (folder / name).write_text("{}", encoding="utf-8")
    return folder


def test_the_old_set_cache_is_removed(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """SPEC §4.1: the files the removed cache wrote, then its empty folder; nothing else."""
    paths = AppPaths.under(tmp_path)
    folder = old_set_cache(paths)
    other = paths.cache_dir / "player_eval" / "analysis.sqlite3"
    other.parent.mkdir()
    other.write_bytes(b"kept")
    with caplog.at_level(logging.INFO):
        paths.remove_old_set_cache()
    assert not folder.exists()
    assert other.read_bytes() == b"kept"
    assert {r.levelno for r in caplog.records} == {logging.INFO}
    assert "removed 3 old cached sets" in caplog.text
    caplog.clear()
    paths.remove_old_set_cache()  # once: nothing left to do, nothing logged
    assert caplog.text == ""


def test_files_the_old_set_cache_did_not_write_are_kept(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    paths = AppPaths.under(tmp_path)
    folder = old_set_cache(paths)
    foreign = [
        "notes.txt",
        f"{'AB' * 32}.json",  # the cache wrote lower-case digests
        f"{'ab' * 31}.json",  # too short for a digest
        f"{'ab' * 32}.json.bak",
        ".left-over.tmp",  # not `mkstemp`'s name
        f".{'ab' * 32}.json",
    ]
    for name in foreign:
        (folder / name).write_text("mine", encoding="utf-8")
    nested = folder / f"{'cd' * 32}.json"  # a folder of the cache's file name, and its file
    nested.mkdir()
    (nested / "inner.json").write_text("mine", encoding="utf-8")
    with caplog.at_level(logging.INFO):
        paths.remove_old_set_cache()
    assert sorted(path.name for path in folder.iterdir()) == sorted([*foreign, nested.name])
    assert all((folder / name).read_text(encoding="utf-8") == "mine" for name in foreign)
    assert (nested / "inner.json").is_file()
    assert {r.levelno for r in caplog.records} == {logging.INFO}
    assert "removed 3 old cached sets" in caplog.text and "kept" in caplog.text


def test_links_are_not_followed_when_removing_the_old_set_cache(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = elsewhere / OLD_ENTRIES[0]
    target.write_text("mine", encoding="utf-8")
    paths.cache_dir.mkdir()
    try:
        (paths.cache_dir / "sets").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    paths.remove_old_set_cache()  # `sets` is a link: not the cache's folder
    assert target.is_file()
    (paths.cache_dir / "sets").unlink()
    folder = paths.cache_dir / "sets"
    folder.mkdir()
    (folder / OLD_ENTRIES[1]).symlink_to(target)  # a link with the cache's file name
    paths.remove_old_set_cache()
    assert target.read_text(encoding="utf-8") == "mine"
    assert (folder / OLD_ENTRIES[1]).is_symlink()


def test_errors_removing_the_old_set_cache_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    paths = AppPaths.under(tmp_path)
    folder = old_set_cache(paths)

    def refused(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "unlink", refused)
    with caplog.at_level(logging.INFO):
        paths.remove_old_set_cache()  # nothing raised
    assert sorted(path.name for path in folder.iterdir()) == sorted(OLD_ENTRIES)
    assert {r.levelno for r in caplog.records} == {logging.INFO}
    assert "Permission denied" in caplog.text

    def unlistable(self: Path) -> object:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "iterdir", unlistable)
    paths.remove_old_set_cache()  # nothing raised
    assert sorted(os.listdir(folder)) == sorted(OLD_ENTRIES)


def test_a_file_named_like_the_old_set_cache_folder_is_kept(tmp_path: Path) -> None:
    paths = AppPaths.under(tmp_path)
    paths.cache_dir.mkdir()
    (paths.cache_dir / "sets").write_text("mine", encoding="utf-8")
    paths.remove_old_set_cache()
    assert (paths.cache_dir / "sets").read_text(encoding="utf-8") == "mine"
    assert not (tmp_path / "data").exists()  # nothing else made either


def test_app_theme_defaults_to_system_and_round_trips(tmp_path: Path) -> None:
    assert Settings().app_theme is AppTheme.SYSTEM
    path = tmp_path / "settings.json"
    save_settings(path, Settings(app_theme=AppTheme.DARK))
    assert json.loads(path.read_text(encoding="utf-8"))["app_theme"] == "dark"
    assert load_settings(path).app_theme is AppTheme.DARK


@pytest.mark.parametrize("value", ["Dark", "night", 1, None])
def test_invalid_app_theme_falls_back(value: object, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert settings_from_json({"app_theme": value}).app_theme is AppTheme.SYSTEM
    assert "app_theme" in caplog.text


def test_autoplay_round_trips_in_its_object(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"autoplay": {"puzzles": "success", "endgames": "off", "future": 1}}),
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.autoplay(AutoplayKind.PUZZLES) is Autoplay.SUCCESS
    assert settings.autoplay(AutoplayKind.OPENINGS) is Autoplay.COMPLETION  # missing: default
    assert settings.autoplay(AutoplayKind.ENDGAMES) is Autoplay.OFF
    save_settings(path, settings)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["autoplay"] == {
        "future": 1,  # unknown keys of the object are kept
        "puzzles": "success",
        "openings": "completion",
        "endgames": "off",
    }
    assert load_settings(path) == settings


@pytest.mark.parametrize(("on", "autoplay"), [(True, Autoplay.COMPLETION), (False, Autoplay.OFF)])
def test_the_former_auto_advance_toggle_becomes_every_autoplay(
    tmp_path: Path, on: bool, autoplay: Autoplay
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"auto_advance": on, "auto_advance_delay_ms": 400}), "utf-8")
    settings = load_settings(path)
    assert {settings.autoplay(kind) for kind in AutoplayKind} == {autoplay}
    assert settings.auto_advance_delay_ms == 400
    save_settings(path, settings)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "auto_advance" not in data  # dropped on save
    assert set(data["autoplay"].values()) == {autoplay.value}


def test_the_autoplay_object_wins_over_the_former_toggle() -> None:
    settings = settings_from_json({"auto_advance": False, "autoplay": {"puzzles": "success"}})
    assert settings.autoplay_puzzles is Autoplay.SUCCESS
    assert settings.autoplay_openings is Autoplay.OFF  # missing here: the former toggle
    assert "auto_advance" not in settings.extra


def test_an_invalid_former_toggle_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        settings = settings_from_json({"auto_advance": "yes"})
    assert settings == Settings()
    assert "auto_advance" in caplog.text


def test_when_autoplay_plays_the_next_one() -> None:
    assert [mode.plays_next(perfect=True) for mode in Autoplay] == [False, True, True]
    assert [mode.plays_next(perfect=False) for mode in Autoplay] == [False, False, True]


def test_board_presets() -> None:
    names = [preset.name for preset in BOARD_PRESETS]
    assert names[0] == "Ocean" and len(set(names)) == len(names)
    assert BOARD_PRESETS[0].colours == Settings().board_theme
    for preset in BOARD_PRESETS:
        Settings(board_theme=preset.colours)  # valid #rrggbb colours
        assert preset_for(preset.colours) == preset
    assert preset_for(BoardColours("#EAEDD0", "#73955A")) == BOARD_PRESETS[2]
    assert preset_for(BoardColours("#123456", "#654321")) is None
    assert preset_for(BoardColours("#eaedd0", "#73955a", "#ff0000")) is None


def test_accent_defaults_to_the_dark_squares(tmp_path: Path) -> None:
    assert BoardColours("#aabbcc", "#102030").accent == "#102030"
    assert BoardColours("#aabbcc", "#102030") == BoardColours("#aabbcc", "#102030", "#102030")
    legacy = settings_from_json({"board_theme": {"light": "#aabbcc", "dark": "#102030"}})
    assert legacy.board_theme == BoardColours("#aabbcc", "#102030", "#102030")
    path = tmp_path / "settings.json"
    custom = BoardColours("#aabbcc", "#102030", "#ff8800")
    save_settings(path, Settings(board_theme=custom))
    assert json.loads(path.read_text(encoding="utf-8"))["board_theme"]["accent"] == "#ff8800"
    assert load_settings(path).board_theme == custom


@pytest.mark.parametrize(
    "value",
    [
        {"light": "#aabbcc", "dark": "#102030", "accent": "red"},
        {"light": "#aabbcc", "dark": "#102030", "accent": None},
        {"light": "#aabbcc", "accent": "#102030"},
        {"light": "#aabbcc", "dark": "#102030", "accent": "#102030", "x": "#000000"},
    ],
)
def test_invalid_accent_falls_back(value: object) -> None:
    assert settings_from_json({"board_theme": value}).board_theme == BoardColours()


def test_language_defaults_and_round_trips(tmp_path: Path) -> None:
    settings = Settings()
    assert settings.language == "en" and settings.language_picker_shown is False
    path = tmp_path / "settings.json"
    save_settings(path, Settings(language="pt-BR", language_picker_shown=True))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["language"] == "pt-BR" and data["language_picker_shown"] is True
    loaded = load_settings(path)
    assert loaded.language == "pt-BR" and loaded.language_picker_shown


def test_streamer_mode_defaults_off_and_round_trips(tmp_path: Path) -> None:
    assert Settings().streamer_mode is False
    path = tmp_path / "settings.json"
    save_settings(path, Settings(streamer_mode=True))
    assert json.loads(path.read_text(encoding="utf-8"))["streamer_mode"] is True
    assert load_settings(path).streamer_mode is True
    assert settings_from_json({"streamer_mode": "yes"}).streamer_mode is False


def test_unavailable_language_is_kept() -> None:
    """An unknown but well-formed code is kept; the UI falls back to English (§9.1)."""
    assert settings_from_json({"language": "xx"}).language == "xx"


@pytest.mark.parametrize("value", ["EN", "english", "", "en_US", 1, None])
def test_invalid_language_falls_back(value: object, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert settings_from_json({"language": value}).language == "en"
    assert "language" in caplog.text


def test_custom_board_theme_round_trips(tmp_path: Path) -> None:
    assert Settings().custom_board_theme is None
    path = tmp_path / "settings.json"
    save_settings(path, Settings(custom_board_theme=BoardColours("#aabbcc", "#102030")))
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = {"light": "#aabbcc", "dark": "#102030", "accent": "#102030"}
    assert data["custom_board_theme"] == expected
    assert load_settings(path).custom_board_theme == BoardColours("#aabbcc", "#102030")


@pytest.mark.parametrize("value", [{"light": "#fff"}, "brown", 3])
def test_invalid_custom_board_theme_falls_back(
    value: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert settings_from_json({"custom_board_theme": value}).custom_board_theme is None
    assert "custom_board_theme" in caplog.text


def test_transfer_round_trip_and_fallbacks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """`transfer` (§9.1, §16.14): the folder (absolute, at most 4096 characters, or null) and
    `export_on_quit`; invalid values fall back to the defaults, unknown keys are kept."""
    assert (Settings().transfer_folder, Settings().transfer_export_on_quit) == (None, True)
    folder = str(tmp_path / "Dropbox" / "Chess Trainer")
    path = tmp_path / "settings.json"
    save_settings(path, Settings(transfer_folder=folder, transfer_export_on_quit=False))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["transfer"] == {"folder": folder, "export_on_quit": False}
    loaded = load_settings(path)
    assert (loaded.transfer_folder, loaded.transfer_export_on_quit) == (folder, False)
    assert settings_to_json(Settings())["transfer"] == {"folder": None, "export_on_quit": True}

    with caplog.at_level(logging.WARNING):
        for bad_folder in ("relative/folder", "", "/" + "x" * 4096, 7, "/a\x00b"):
            bad = settings_from_json({"transfer": {"folder": bad_folder, "export_on_quit": 1}})
            assert (bad.transfer_folder, bad.transfer_export_on_quit) == (None, True)
    assert len(caplog.records) == 10
    kept = settings_from_json({"transfer": {"folder": folder, "later": [1]}})
    assert settings_to_json(kept)["transfer"] == {
        "later": [1],
        "folder": folder,
        "export_on_quit": True,
    }
    assert settings_from_json({"transfer": "/x"}) == Settings()  # not an object: the defaults
    with pytest.raises(ValueError, match="transfer_folder"):
        Settings(transfer_folder="not/absolute")
