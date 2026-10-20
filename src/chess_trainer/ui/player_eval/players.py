"""The app's player list as a QObject: one shared instance, a `changed` signal for every page
that shows players. See SPEC.md §13.3.

Edits act at once (outside the settings dialog's draft) and are saved through the settings
store; changes saved elsewhere (another window, a hand-edited file reloaded) are announced
too. The first player is the default. In streamer mode (§13.3) names are shown masked;
`display_changed` announces switching it.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from chess_trainer.player_eval.models import Account
from chess_trainer.player_eval.players import (
    shown_opponent,
    shown_real_name,
    shown_username,
    watch_players,
    watch_streamer_mode,
)
from chess_trainer.player_eval.storage import players_from_settings, settings_with_players
from chess_trainer.settings import SettingsStore


class PlayerRegistry(QObject):
    changed = Signal(object)
    """The new player list, a `tuple[Account, ...]` (first = default)."""
    display_changed = Signal()
    """Streamer mode was switched: every shown name changes."""

    def __init__(self, settings: SettingsStore, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        unwatch = watch_players(settings, self.changed.emit)
        unwatch_streamer = watch_streamer_mode(settings, lambda _on: self.display_changed.emit())

        def stop() -> None:
            unwatch()
            unwatch_streamer()

        self.destroyed.connect(lambda: stop())

    @property
    def streamer_mode(self) -> bool:
        return self._settings.current.streamer_mode

    def shown(self, username: str) -> str:
        """`username` as the screen shows it (masked in streamer mode)."""
        return shown_username(self._settings.current, username)

    def shown_opponent(self, username: str) -> str:
        """An opponent's `username` as the screen shows it (hidden in streamer mode)."""
        return shown_opponent(self._settings.current, username)

    def shown_real_name(self, name: str) -> str:
        return shown_real_name(self._settings.current, name)

    @property
    def players(self) -> tuple[Account, ...]:
        return players_from_settings(self._settings.current)

    @property
    def default(self) -> Account | None:
        players = self.players
        return players[0] if players else None

    def contains(self, account: Account) -> bool:
        return any(p.key == account.key for p in self.players)

    def add(self, account: Account) -> bool:
        """Append `account`; `False` (nothing saved) if it is already listed."""
        if self.contains(account):
            return False
        self._save((*self.players, account))
        return True

    def remove(self, account: Account) -> bool:
        players = self.players
        kept = tuple(p for p in players if p.key != account.key)
        if len(kept) == len(players):
            return False
        self._save(kept)
        return True

    def move(self, account: Account, index: int) -> bool:
        """Put `account` at `index` (clamped); index 0 makes it the default."""
        players = list(self.players)
        current = next((i for i, p in enumerate(players) if p.key == account.key), None)
        if current is None:
            return False
        index = max(0, min(index, len(players) - 1))
        if index == current:
            return False
        players.insert(index, players.pop(current))
        self._save(tuple(players))
        return True

    def set_order(self, players: tuple[Account, ...]) -> None:
        """Save a reordering of the same players (a drag in the list)."""
        if {p.key for p in players} != {p.key for p in self.players}:
            raise ValueError("set_order only reorders the listed players")
        self._save(players)

    def _save(self, players: tuple[Account, ...]) -> None:
        current = self._settings.current
        self._settings.update(extra=settings_with_players(current, players).extra)
