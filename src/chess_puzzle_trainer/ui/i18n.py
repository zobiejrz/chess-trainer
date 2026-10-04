"""Live language switching for widgets. See SPEC.md §8.1.

`language_events().changed` is the one application-wide signal, emitted after every switch of
the core translator's language. Widgets connect to it with `on_language_changed`, which drops
the connection when the widget is destroyed. `Texts` remembers which widget text shows which
message, so a widget's `retranslate` can re-apply all of them in one call.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from chess_puzzle_trainer import i18n
from chess_puzzle_trainer.i18n import tr


class _LanguageEvents(QObject):
    changed = Signal()


_events: _LanguageEvents | None = None


def language_events() -> _LanguageEvents:
    """The object whose `changed` signal fires after every language switch."""
    global _events
    if _events is None:
        _events = _LanguageEvents()
        events = _events
        i18n.subscribe(events.changed.emit)
    return _events


def on_language_changed(receiver: QObject, slot: Callable[[], None]) -> None:
    """Call `slot` after every language switch until `receiver` is destroyed."""
    changed = language_events().changed

    def call() -> None:  # a plain function: disconnecting it never touches the dead receiver
        slot()

    def disconnect() -> None:
        with contextlib.suppress(RuntimeError):  # at exit the signal's owner may go first
            changed.disconnect(call)

    changed.connect(call)
    receiver.destroyed.connect(disconnect)


class Texts:
    """Widget texts bound to message keys, re-applied by `apply()` after a language switch."""

    def __init__(self) -> None:
        self._bindings: list[tuple[Callable[[str], object], str, dict[str, object]]] = []

    def bind(self, setter: Callable[[str], object], key: str, /, **params: object) -> None:
        """Show message `key` through `setter` (e.g. `button.setText`) now and on `apply()`."""
        self._bindings.append((setter, key, params))
        setter(tr(key, **params))

    def apply(self) -> None:
        for setter, key, params in self._bindings:
            setter(tr(key, **params))
