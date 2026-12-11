"""The settings file: typed values, validation, atomic save. See SPEC.md §9.1.

Unknown keys (including `window`, which the UI owns) are kept verbatim and written back.
Invalid or missing values fall back to their defaults with a logged warning.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from chess_trainer.clock import DEFAULT_ROLLOVER_HOUR, MAX_TS_MS
from chess_trainer.i18n import DEFAULT_LANGUAGE, is_valid_code
from chess_trainer.pieceset import DEFAULT_PIECE_SET, is_valid_id
from chess_trainer.updates import parse_version

SCHEMA_VERSION = 1
SETTINGS_ENCODING = "utf-8-sig"
"""How `settings.json` is read: UTF-8, a leading byte-order mark (some editors write one) dropped,
so a hand-edited file keeps its settings (§9.1). It is always written without one."""
MAX_DELAY_MS = 60_000
"""Upper bound for every `*_ms` setting."""
MAX_ENGINE_COUNT = 64
MAX_ENGINE_THREADS = 256
MAX_ENGINE_DEPTH = 30
MAX_ENGINE_MULTIPV = 10
MAX_PATH_CHARS = 4096
MAX_SOUND_VOLUME = 100
MAX_ANALYSIS_LINES = 5
MAX_USER_AGENT_FIELD_CHARS = 100
"""Upper bound for `user_agent.username` and `user_agent.email` (§9.1, §13.7)."""
JUDGE_THREADS_RANGE = (1, 64)
JUDGE_HASH_MB_RANGE = (16, 1024)
JUDGE_NODES_RANGE = (10_000, 5_000_000)
"""`engines.judge_*`: the rated-endgames judge's budget (§9.1, §12.5)."""
ENDGAME_THRESHOLD_RANGE = (50, 99)
"""`endgames.threshold`, a percentage (§9.1, §12.10); the Moves tab offers 70 to 95."""

_log = logging.getLogger(__name__)
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
_COLOUR_KEYS = {"light", "dark", "accent"}


@dataclass(frozen=True, slots=True)
class BoardColours:
    light: str = "#f6f5f4"
    dark: str = "#3584e4"
    accent: str = ""
    """The app's accent colour (§8); empty means the dark square colour."""

    def __post_init__(self) -> None:
        if not self.accent:
            object.__setattr__(self, "accent", self.dark)


class DownloadPolicy(StrEnum):
    """Whether a player-evaluation report may download missing games (§13.11)."""

    ASK = "ask"
    ALWAYS = "always"
    NEVER = "never"


class Autoplay(StrEnum):
    """When the next puzzle, opening line or pure endgame position follows by itself (§7 rule 6)."""

    OFF = "off"
    SUCCESS = "success"
    """Only after one done perfectly: no wrong move, no hint, no solution shown."""
    COMPLETION = "completion"
    """After every one completed."""

    def plays_next(self, *, perfect: bool) -> bool:
        """Whether the next one follows by itself after one completed `perfect`ly or not."""
        return self is Autoplay.COMPLETION or (self is Autoplay.SUCCESS and perfect)


class AutoplayKind(StrEnum):
    """The pages that have an autoplay setting of their own; the value is its key in the
    `autoplay` object (§9.1)."""

    PUZZLES = "puzzles"
    """Training, free play and rated puzzles (§7, §7.3, §17.3)."""
    OPENINGS = "openings"
    """Opening training and repertoire practice (§14.5, §14.8)."""
    ENDGAMES = "endgames"
    """Pure Endgames (§12.19)."""


class AppTheme(StrEnum):
    """The application's colour scheme; `SYSTEM` follows the operating system."""

    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


@dataclass(frozen=True, slots=True)
class Settings:
    """Every setting of §9.1 except `window`, with its default."""

    active_set_id: uuid.UUID | None = None
    """`None` means the bundled default set."""
    piece_set: str = DEFAULT_PIECE_SET
    board_theme: BoardColours = field(default_factory=BoardColours)
    custom_board_theme: BoardColours | None = None
    """The user's own square colours, kept while a preset is in use (§8); `None`: none yet."""
    show_coordinates: bool = True
    highlight_last_move: bool = True
    show_legal_moves: bool = True
    animation_ms: int = 200
    setup_move_delay_ms: int = 500
    opponent_reply_delay_ms: int = 300
    wrong_move_display_ms: int = 600
    premoves: bool = True
    """Whether the user may queue a move during the opponent's turn (§7 rule 3a)."""
    autoplay_puzzles: Autoplay = Autoplay.COMPLETION
    """`autoplay.puzzles`: chosen in the solving page's panel (§7 rule 6)."""
    autoplay_openings: Autoplay = Autoplay.COMPLETION
    """`autoplay.openings` (§14.5, §14.8)."""
    autoplay_endgames: Autoplay = Autoplay.COMPLETION
    """`autoplay.endgames`: Pure Endgames (§12.19)."""
    auto_advance_delay_ms: int = 800
    """How long a completed one stays on the board before autoplay moves on."""
    sound_enabled: bool = True
    sound_volume: int = MAX_SOUND_VOLUME
    """Output volume in percent; kept while sound is off (§8)."""
    rollover_hour: int = DEFAULT_ROLLOVER_HOUR
    app_theme: AppTheme = AppTheme.SYSTEM
    language: str = DEFAULT_LANGUAGE
    """Language code of the UI (§8.1)."""
    language_picker_shown: bool = False
    """Whether the first-launch language picker has been shown (§8.1)."""
    streamer_mode: bool = False
    """Hide usernames and real names on screen (§13.3)."""
    player_eval_download: DownloadPolicy = DownloadPolicy.ASK
    """`player_eval.download` (§13.11)."""
    engine_count: int = 0
    """`player_eval.engine_count`: engines run side by side; 0 = automatic (§13.10)."""
    engine_threads: int = 0
    """`player_eval.engine_threads`: CPU threads the engines share; 0 = all (§13.10)."""
    engine_depth: int = 14
    engine_multipv: int = 3
    analysis_lines: int = 3
    """`analysis.lines`: the analysis board's engine lines (§15.4)."""
    analysis_engine: bool = True
    """`analysis.engine`: the analysis board's engine toggle."""
    analysis_best_arrow: bool = True
    """`analysis.best_arrow`: the analysis board's best-move arrow."""
    user_agent_username: str = ""
    """`user_agent.username`: the user's chess.com username in the User-Agent (§13.7)."""
    user_agent_email: str = ""
    """`user_agent.email`: the contact address in the User-Agent (§13.7)."""
    transfer_folder: str | None = None
    """`transfer.folder`: the transfer folder shared with other devices (§16.14); `None`:
    none. Device-local (§9.1)."""
    transfer_export_on_quit: bool = True
    """`transfer.export_on_quit`: write this device's save file there on quit (§16.14)."""
    stockfish_path: str | None = None
    """`engines.stockfish_path` (formerly `player_eval.engine_path`): the Stockfish executable
    of rated endgames, player evaluation and the analysis boards; `None`: `stockfish` on
    `PATH`. Device-local, like every `engines` key (§9.1)."""
    maia_path: str | None = None
    """`engines.maia_path`: Maia-3's `maia3-uci`; `None`: `maia3-uci` on `PATH` (§12.5)."""
    syzygy_path: str | None = None
    """`engines.syzygy_path`: a folder of Syzygy tables; `None`: the download folder (§4.1)."""
    judge_threads: int = 2
    judge_hash_mb: int = 64
    judge_nodes: int = 150_000
    """`engines.judge_*`: the rated-endgames judge's threads, hash and nodes per check."""
    endgame_threshold: int = 85
    """`endgames.threshold`: the chance (percent) that completes an attempt (§12.10)."""
    update_check: bool = False
    """`updates.check`: check for a newer release automatically, at most daily (§18); off until
    the user says yes. Device-local, like every `updates` key (§9.1)."""
    update_prompt_shown: bool = False
    """`updates.prompt_shown`: whether the first-launch question about update checks was asked."""
    update_last_check_ms: int | None = None
    """`updates.last_check_ms`: when the last check got an answer; `None`: never."""
    update_latest_tag: str | None = None
    """`updates.latest_tag`: the newest release's tag the last check found, so a newer version
    is announced without asking again; `None`: none known."""
    extra: Mapping[str, object] = field(default_factory=dict, compare=False)
    """Keys this version does not model, preserved on save."""

    def __post_init__(self) -> None:
        for name, value in _to_json(self).items():
            if _parse(name, value) is _INVALID:
                raise ValueError(f"invalid setting {name}: {value!r}")

    def replace(self, **changes: Any) -> Settings:
        return dataclasses.replace(self, **changes)

    def autoplay(self, kind: AutoplayKind) -> Autoplay:
        """The autoplay of `kind`'s pages."""
        match kind:
            case AutoplayKind.PUZZLES:
                return self.autoplay_puzzles
            case AutoplayKind.OPENINGS:
                return self.autoplay_openings
            case AutoplayKind.ENDGAMES:
                return self.autoplay_endgames


def autoplay_field(kind: AutoplayKind) -> str:
    """The `Settings` field of `kind`'s autoplay, for `SettingsStore.update`."""
    return f"autoplay_{kind.value}"


_INVALID = object()
_DROP = object()


def _encodable(text: str) -> bool:
    """Whether `text` can be written as UTF-8: JSON's `\\ud800` escapes decode to lone
    surrogates, which no file can hold (§9.1)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _scrub(value: object) -> object:
    """`value` without the strings (object keys, values or array items) that cannot be written
    back; `_DROP` when `value` itself is one."""
    if isinstance(value, str):
        return value if _encodable(value) else _DROP
    if isinstance(value, Mapping):
        out: dict[object, object] = {}
        for key, item in value.items():
            if isinstance(key, str) and not _encodable(key):
                continue
            kept = _scrub(item)
            if kept is not _DROP:
                out[key] = kept
        return out
    if isinstance(value, list):
        return [kept for kept in map(_scrub, value) if kept is not _DROP]
    return value


def _bool(value: object) -> object:
    return value if isinstance(value, bool) else _INVALID


def _ms(value: object) -> object:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_DELAY_MS
    return value if ok else _INVALID


def _set_id(value: object) -> object:
    if value is None:
        return None
    if not isinstance(value, str):
        return _INVALID
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return _INVALID
    return parsed if str(parsed) == value else _INVALID  # canonical lowercase form only


def _piece_set(value: object) -> object:
    return value if isinstance(value, str) and is_valid_id(value) else _INVALID


def _colours(value: object) -> object:
    if not isinstance(value, Mapping) or set(value) not in ({"light", "dark"}, _COLOUR_KEYS):
        return _INVALID
    if not all(isinstance(v, str) and _COLOUR.fullmatch(v) for v in value.values()):
        return _INVALID
    return BoardColours(value["light"], value["dark"], value.get("accent", ""))


def _custom_colours(value: object) -> object:
    return None if value is None else _colours(value)


def _app_theme(value: object) -> object:
    if not isinstance(value, str):
        return _INVALID
    try:
        return AppTheme(value)
    except ValueError:
        return _INVALID


def _language(value: object) -> object:
    return value if is_valid_code(value) else _INVALID


def _autoplay(value: object) -> object:
    if not isinstance(value, str):
        return _INVALID
    try:
        return Autoplay(value)
    except ValueError:
        return _INVALID


def _former_auto_advance(value: object) -> object:
    """The former `auto_advance` toggle as an autoplay: on is "completion", off is "off"."""
    if isinstance(value, bool):
        return (Autoplay.COMPLETION if value else Autoplay.OFF).value
    return value


def _download(value: object) -> object:
    if not isinstance(value, str):
        return _INVALID
    try:
        return DownloadPolicy(value)
    except ValueError:
        return _INVALID


def _path(value: object) -> object:
    """A non-empty path of at most 4096 characters, or `None`."""
    if value is None:
        return None
    ok = (
        isinstance(value, str)
        and 0 < len(value) <= MAX_PATH_CHARS
        and "\x00" not in value
        and _encodable(value)
    )
    return value if ok else _INVALID


def _transfer_folder(value: object) -> object:
    """An absolute path of at most 4096 characters, or `None` (§9.1)."""
    if value is None:
        return None
    ok = (
        isinstance(value, str)
        and 0 < len(value) <= MAX_PATH_CHARS
        and "\x00" not in value
        and _encodable(value)
        and Path(value).is_absolute()
    )
    return value if ok else _INVALID


def _user_agent_field(value: object) -> object:
    ok = isinstance(value, str) and len(value) <= MAX_USER_AGENT_FIELD_CHARS and _encodable(value)
    return value if ok else _INVALID


def _time_ms(value: object) -> object:
    """An epoch time in ms before the year 3000, or `None`."""
    if value is None:
        return None
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_TS_MS
    return value if ok else _INVALID


def _release_tag(value: object) -> object:
    """A release tag that names a version (`v0.18.0`), or `None` (§18)."""
    if value is None:
        return None
    ok = isinstance(value, str) and parse_version(value) is not None
    return value if ok else _INVALID


def _int_in(low: int, high: int) -> Callable[[object], object]:
    def parse(value: object) -> object:
        ok = isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
        return value if ok else _INVALID

    return parse


def _rollover(value: object) -> object:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 23
    return value if ok else _INVALID


_PARSERS: dict[str, Callable[[object], object]] = {
    "active_set_id": _set_id,
    "piece_set": _piece_set,
    "board_theme": _colours,
    "custom_board_theme": _custom_colours,
    "show_coordinates": _bool,
    "highlight_last_move": _bool,
    "show_legal_moves": _bool,
    "animation_ms": _ms,
    "setup_move_delay_ms": _ms,
    "opponent_reply_delay_ms": _ms,
    "wrong_move_display_ms": _ms,
    "premoves": _bool,
    "autoplay_puzzles": _autoplay,
    "autoplay_openings": _autoplay,
    "autoplay_endgames": _autoplay,
    "auto_advance_delay_ms": _ms,
    "sound_enabled": _bool,
    "sound_volume": _int_in(0, MAX_SOUND_VOLUME),
    "rollover_hour": _rollover,
    "app_theme": _app_theme,
    "language": _language,
    "language_picker_shown": _bool,
    "streamer_mode": _bool,
    "player_eval_download": _download,
    "engine_count": _int_in(0, MAX_ENGINE_COUNT),
    "engine_threads": _int_in(0, MAX_ENGINE_THREADS),
    "engine_depth": _int_in(1, MAX_ENGINE_DEPTH),
    "engine_multipv": _int_in(1, MAX_ENGINE_MULTIPV),
    "analysis_lines": _int_in(1, MAX_ANALYSIS_LINES),
    "analysis_engine": _bool,
    "analysis_best_arrow": _bool,
    "user_agent_username": _user_agent_field,
    "user_agent_email": _user_agent_field,
    "transfer_folder": _transfer_folder,
    "transfer_export_on_quit": _bool,
    "stockfish_path": _path,
    "maia_path": _path,
    "syzygy_path": _path,
    "judge_threads": _int_in(*JUDGE_THREADS_RANGE),
    "judge_hash_mb": _int_in(*JUDGE_HASH_MB_RANGE),
    "judge_nodes": _int_in(*JUDGE_NODES_RANGE),
    "endgame_threshold": _int_in(*ENDGAME_THRESHOLD_RANGE),
    "update_check": _bool,
    "update_prompt_shown": _bool,
    "update_last_check_ms": _time_ms,
    "update_latest_tag": _release_tag,
}

PLAYER_EVAL = "player_eval"
ANALYSIS = "analysis"
USER_AGENT = "user_agent"
TRANSFER = "transfer"
ENGINES = "engines"
ENDGAMES = "endgames"
UPDATES = "updates"
AUTOPLAY = "autoplay"
_NESTED: dict[str, tuple[str, str]] = {
    "player_eval_download": (PLAYER_EVAL, "download"),
    "engine_count": (PLAYER_EVAL, "engine_count"),
    "engine_threads": (PLAYER_EVAL, "engine_threads"),
    "engine_depth": (PLAYER_EVAL, "engine_depth"),
    "engine_multipv": (PLAYER_EVAL, "engine_multipv"),
    "analysis_lines": (ANALYSIS, "lines"),
    "analysis_engine": (ANALYSIS, "engine"),
    "analysis_best_arrow": (ANALYSIS, "best_arrow"),
    "user_agent_username": (USER_AGENT, "username"),
    "user_agent_email": (USER_AGENT, "email"),
    "transfer_folder": (TRANSFER, "folder"),
    "transfer_export_on_quit": (TRANSFER, "export_on_quit"),
    "stockfish_path": (ENGINES, "stockfish_path"),
    "maia_path": (ENGINES, "maia_path"),
    "syzygy_path": (ENGINES, "syzygy_path"),
    "judge_threads": (ENGINES, "judge_threads"),
    "judge_hash_mb": (ENGINES, "judge_hash_mb"),
    "judge_nodes": (ENGINES, "judge_nodes"),
    "endgame_threshold": (ENDGAMES, "threshold"),
    **{autoplay_field(kind): (AUTOPLAY, kind.value) for kind in AutoplayKind},
    "update_check": (UPDATES, "check"),
    "update_prompt_shown": (UPDATES, "prompt_shown"),
    "update_last_check_ms": (UPDATES, "last_check_ms"),
    "update_latest_tag": (UPDATES, "latest_tag"),
}
"""Settings stored inside an object of the file (`{"player_eval": {"download": …}}`); the
object's other keys (the players list, §13.3) stay in `extra`."""
_FORMER: dict[str, tuple[str, ...]] = {
    "stockfish_path": (PLAYER_EVAL, "engine_path"),
    **{autoplay_field(kind): ("auto_advance",) for kind in AutoplayKind},
}
"""Where a setting was stored before (a top-level key, or an object and its key): read when the
new key is missing, dropped on save."""
_FORMER_VALUES: dict[str, Callable[[object], object]] = {
    autoplay_field(kind): _former_auto_advance for kind in AutoplayKind
}
"""How a former value reads as the setting's value, where it was stored differently."""


def _parse(name: str, value: object) -> object:
    return _PARSERS[name](value)


def _to_json(settings: Settings) -> dict[str, object]:
    out: dict[str, object] = {}
    for name in _PARSERS:
        value = getattr(settings, name)
        if isinstance(value, uuid.UUID):
            value = str(value)
        elif isinstance(value, BoardColours):
            value = {"light": value.light, "dark": value.dark, "accent": value.accent}
        elif isinstance(value, AppTheme | Autoplay | DownloadPolicy):
            value = value.value
        out[name] = value
    return out


def settings_from_json(data: object) -> Settings:
    """Build settings from a decoded JSON document, defaulting anything invalid or missing."""
    if not isinstance(data, Mapping):
        _log.warning("settings file is not a JSON object; using defaults")
        return Settings()
    values: dict[str, Any] = {}
    for name in _PARSERS:
        found = _stored(data, _NESTED.get(name, (name,)))
        former = found is None and name in _FORMER
        if former:
            found = _stored(data, _FORMER[name])
        if found is None:
            continue
        label, value = found
        if former and name in _FORMER_VALUES:
            value = _FORMER_VALUES[name](value)
        parsed = _parse(name, value)
        if parsed is _INVALID:
            _log.warning("invalid setting %s=%r; using the default", label, value)
        else:
            values[name] = parsed
    dropped = {where[0] for where in _FORMER.values() if len(where) == 1}
    extra = {
        k: v
        for k, v in data.items()
        if k not in _PARSERS and k not in dropped and k != "schema_version"
    }
    for key, value in list(extra.items()):
        try:
            kept = _drop_unwritable(value) if isinstance(key, str) and _encodable(key) else _DROP
        except RecursionError:
            kept = _DROP
        if kept is value:
            continue
        _log.warning("setting %r holds text that cannot be saved; dropping that text", key)
        if kept is _DROP:
            del extra[key]
        else:
            extra[key] = kept
    for parent in {parent for parent, _ in _NESTED.values()}:
        if isinstance(extra.get(parent), Mapping):
            modeled = {
                where[-1]
                for where in [*_NESTED.values(), *_FORMER.values()]
                if where[:-1] == (parent,)
            }
            extra[parent] = {k: v for k, v in extra[parent].items() if k not in modeled}
    return Settings(**values, extra=extra)


def _drop_unwritable(value: object) -> object:
    """`value` itself when it can be written back unchanged, else `_scrub(value)`."""
    try:
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return _scrub(value)
    return value


def _stored(data: Mapping[str, Any], where: tuple[str, ...]) -> tuple[str, object] | None:
    """The value at `where` (a top-level key, or an object and its key) with its dotted name;
    `None` if it is missing."""
    container: object = data
    for key in where[:-1]:
        container = container.get(key) if isinstance(container, Mapping) else None
    if not isinstance(container, Mapping) or where[-1] not in container:
        return None
    return ".".join(where), container[where[-1]]


def settings_to_json(settings: Settings) -> dict[str, object]:
    out: dict[str, object] = {"schema_version": SCHEMA_VERSION, **settings.extra}
    for name, value in _to_json(settings).items():
        if name not in _NESTED:
            out[name] = value
            continue
        parent, key = _NESTED[name]
        container = out.get(parent)
        out[parent] = {**(container if isinstance(container, Mapping) else {}), key: value}
    return out


def load_settings(path: Path) -> Settings:
    """Read `path`; a missing or unreadable file means all defaults."""
    try:
        text = path.read_text(encoding=SETTINGS_ENCODING)
    except FileNotFoundError:
        return Settings()
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning("cannot read %s (%s); using defaults", path, exc)
        return Settings()
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:  # nested too deeply: as damaged as bad syntax
        _log.warning("%s is not valid JSON (%s); using defaults", path, exc)
        return Settings()
    return settings_from_json(data)


def save_settings(path: Path, settings: Settings) -> None:
    """Write `path` atomically: a temp file in the same directory, then `os.replace`."""
    text = json.dumps(settings_to_json(settings), indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class SettingsStore:
    """The current settings plus change listeners; every update is saved at once."""

    def __init__(self, path: Path | None, settings: Settings | None = None) -> None:
        """`path=None` keeps settings in memory only (tests, demos)."""
        self.path = path
        if settings is None:
            settings = Settings() if path is None else load_settings(path)
        self._settings = settings
        self._listeners: list[Callable[[Settings], None]] = []

    @property
    def current(self) -> Settings:
        return self._settings

    def update(self, **changes: Any) -> Settings:
        """Apply `changes` (field names of `Settings`), save, then notify listeners.

        A file that cannot be written is logged, not raised: the changes still apply until
        the app quits (§9.1), so the settings and their listeners never disagree.
        """
        self._settings = self._settings.replace(**changes)
        if self.path is not None:
            try:
                save_settings(self.path, self._settings)
            except (OSError, ValueError) as exc:  # ValueError: text that cannot be encoded
                _log.warning("cannot save %s (%s); the change is not kept", self.path, exc)
        for listener in list(self._listeners):
            listener(self._settings)
        return self._settings

    def reload(self) -> Settings:
        """Read the file again (another writer replaced it: a restore, §16.11 step 6), then
        notify listeners. An in-memory store keeps its settings."""
        if self.path is not None:
            self._settings = load_settings(self.path)
        for listener in list(self._listeners):
            listener(self._settings)
        return self._settings

    def subscribe(self, listener: Callable[[Settings], None]) -> Callable[[], None]:
        """Call `listener` after every update; returns a function that unsubscribes it."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)
