"""What can be done to an opening or a folder from a card, a library row or a folder's page:
pins and the right-click menus. See SPEC.md §14.7, §14.9 and §14.10.

`OpeningCommands` builds the menus and runs their actions against the `FolderStore`: pin and
unpin, add an opening to a folder (folders that hold it or a conflicting opening are grayed out),
show its file, rename a folder, choose or remove its icon, edit and delete it (deleting asks
first), and show the About of an opening or a folder. Anything that needs another page
(training, an opening's line statistics, a folder's page) is a signal; anything saved emits
`changed`, so the page shows the file as it now is. Every failure is an error dialog, never an
exception.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QMenu, QWidget

from chess_trainer.i18n import tr
from chess_trainer.openings import (
    FolderError,
    FolderScan,
    FolderStore,
    Opening,
    OpeningFolder,
    OpeningScan,
    Pin,
    conflicts,
    conflicts_with,
)
from chess_trainer.openings.about import folder_info, opening_info
from chess_trainer.ui.dialogs import Dialogs, QtDialogs
from chess_trainer.ui.folder_icon import icon_png
from chess_trainer.ui.opening_folder_dialog import (
    FolderAction,
    FolderEditor,
    FolderPicker,
    FolderRenamer,
    FolderRequest,
    FolderTarget,
    qt_folder_editor,
    qt_folder_picker,
    qt_folder_renamer,
)
from chess_trainer.ui.set_info_dialog import InfoViewer, qt_info_viewer
from chess_trainer.ui.settings_dialog import open_in_file_manager

_log = logging.getLogger(__name__)

IconChooser = Callable[[], Path | None]
"""Asks for a picture to be a folder's icon; `None` if cancelled."""


class OpeningSource(Protocol):
    """What the pages need of the openings (`OpeningLibrary` implements it)."""

    @property
    def directory(self) -> Path: ...

    def scan(self) -> OpeningScan: ...

    def first_seen_ms(self, set_id: uuid.UUID) -> int | None: ...


def qt_icon_chooser(parent: QWidget) -> IconChooser:
    def choose() -> Path | None:
        name, _ = QFileDialog.getOpenFileName(
            parent, tr("openings.icon.choose_title"), "", tr("openings.icon.file_filter")
        )
        return Path(name) if name else None

    return choose


class OpeningCommands(QObject):
    """The pin toggles and right-click menus of one page, and their actions."""

    train_requested = Signal(object)
    """Train that `Opening`."""
    lines_requested = Signal(object)
    """Show that `Opening`'s line statistics (§14.6)."""
    folder_requested = Signal(object)
    """Show that `OpeningFolder`'s page."""
    folder_deleted = Signal(object)
    """The folder of that id was deleted (its page goes back)."""
    changed = Signal()
    """The folders or pins were saved: show them again."""

    def __init__(
        self,
        openings: OpeningSource,
        folders: FolderStore,
        parent: QWidget,
        *,
        dialogs: Dialogs | None = None,
        edit_folder: FolderEditor | None = None,
        rename_folder: FolderRenamer | None = None,
        choose_icon: IconChooser | None = None,
        pick_folder: FolderPicker | None = None,
        open_folder: Callable[[Path], object] = open_in_file_manager,
        show_info: InfoViewer | None = None,
    ) -> None:
        """The defaults are the modal dialogs over `parent` and the file manager; `show_info`
        shows an About (§14.10)."""
        super().__init__(parent)
        self._openings = openings
        self.folders = folders
        self._dialogs: Dialogs = dialogs or QtDialogs(parent)
        self._edit_folder = edit_folder or qt_folder_editor(parent, self._dialogs.confirm)
        self._rename_folder = rename_folder or qt_folder_renamer(parent)
        self._choose_icon = choose_icon or qt_icon_chooser(parent)
        self._pick_folder = pick_folder or qt_folder_picker(parent)
        self._open_folder = open_folder
        self._show_info = show_info or qt_info_viewer(parent, open_folder)

    # --- pins ------------------------------------------------------------------------------

    def set_pinned(self, pin: Pin, pinned: bool) -> bool:
        """Pin (last) or unpin; whether it was saved (an error dialog if not)."""
        try:
            if pinned:
                self.folders.pin(pin)
            else:
                self.folders.unpin(pin)
        except FolderError as exc:
            _log.warning("changing the pin of %s %s failed: %s", pin.kind.value, pin.id, exc)
            self._dialogs.error(
                tr("openings.pin_failed_title"), tr("openings.folder_save_failed", error=exc)
            )
            self.changed.emit()  # the toggle shows the pin as it is
            return False
        self.changed.emit()
        return True

    def move_pin(self, pin: Pin, index: int) -> bool:
        """Put a pin at `index` of the pins without it; whether it was saved."""
        try:
            self.folders.move_pin(pin, index)
        except FolderError as exc:
            _log.warning("moving the pin of %s %s failed: %s", pin.kind.value, pin.id, exc)
            self._dialogs.error(
                tr("openings.pin_failed_title"), tr("openings.folder_save_failed", error=exc)
            )
            self.changed.emit()
            return False
        self.changed.emit()
        return True

    # --- menus -----------------------------------------------------------------------------

    def opening_menu(
        self, opening: Opening, saved: FolderScan, parent: QWidget | None = None
    ) -> QMenu:
        """Train, Statistics, Add to folder…, the folders holding it, Show in file manager (not
        for a bundled opening, which has no file), Pin or Unpin, About."""
        menu = _transient_menu(parent)
        _action(menu, tr("openings.train"), lambda: self.train_requested.emit(opening))
        _action(menu, tr("openings.statistics"), lambda: self.lines_requested.emit(opening))
        menu.addSeparator()
        _action(menu, tr("openings.menu.add_to_folder"), lambda: self.add_to_folder(opening))
        holding = [f for f in saved.folders if opening.set_id in f.set_ids]
        if holding:
            sub = menu.addMenu(tr("openings.menu.in_folders", count=len(holding)))
            for folder in holding:
                _action(sub, folder.name, partial(self.folder_requested.emit, folder))
        else:
            _action(menu, tr("openings.menu.in_no_folder"), lambda: None).setEnabled(False)
        if not opening.bundled:
            _action(menu, tr("openings.menu.show_in_file_manager"), lambda: self.show_file(opening))
        menu.addSeparator()
        self._pin_action(menu, Pin.opening(opening.set_id), saved)
        menu.addSeparator()
        _action(menu, tr("set_info.action"), lambda: self.show_about(opening))
        return menu

    def folder_menu(
        self, folder: OpeningFolder, saved: FolderScan, parent: QWidget | None = None
    ) -> QMenu:
        """Open, Rename…, Choose icon…, Remove icon, Edit folder, Pin or Unpin, Delete
        folder…, About."""
        menu = _transient_menu(parent)
        _action(menu, tr("openings.open_folder_card"), lambda: self.folder_requested.emit(folder))
        menu.addSeparator()
        _action(menu, tr("openings.folder_page.rename"), lambda: self.rename(folder))
        _action(menu, tr("openings.folder_page.choose_icon"), lambda: self.choose_icon(folder))
        remove = _action(
            menu, tr("openings.folder_page.remove_icon"), lambda: self.remove_icon(folder)
        )
        remove.setEnabled(self.folders.icon_path(folder.id).is_file())
        _action(menu, tr("openings.folder_page.edit"), lambda: self.edit(folder))
        menu.addSeparator()
        self._pin_action(menu, Pin.folder(folder.id), saved)
        _action(menu, tr("openings.menu.delete_folder"), lambda: self.delete(folder))
        menu.addSeparator()
        _action(menu, tr("set_info.action"), lambda: self.show_folder_about(folder))
        return menu

    def _pin_action(self, menu: QMenu, pin: Pin, saved: FolderScan) -> None:
        pinned = pin in saved.pins
        text = tr("openings.menu.unpin") if pinned else tr("openings.menu.pin")
        _action(menu, text, lambda: self.set_pinned(pin, not pinned))

    # --- an opening ------------------------------------------------------------------------

    def add_to_folder(self, opening: Opening) -> OpeningFolder | None:
        """Ask for a folder (grayed out: those holding the opening already or an opening that
        conflicts with it, §14.7) and add the opening at its end; the saved folder."""
        title = tr("openings.add_failed_title")
        saved = self._readable(title)
        if saved is None:
            return None
        loaded = {o.set_id: o for o in self._openings.scan().openings}
        in_folders = [loaded[i] for f in saved.folders for i in f.set_ids if i in loaded]
        clashing = conflicts_with(opening, {o.set_id: o for o in in_folders}.values())
        targets = []
        for folder in saved.folders:
            blocked = None
            if opening.set_id in folder.set_ids:
                blocked = tr("openings.add_dialog.already_in", name=opening.name)
            elif clash := [loaded[i].name for i in folder.set_ids if i in clashing]:
                blocked = tr("openings.folder_dialog.conflict_tip", names=", ".join(clash))
            targets.append(FolderTarget(folder, blocked))
        picked = self._pick_folder(opening, tuple(targets))
        chosen = None if picked is None else saved.get(picked)
        current = None if chosen is None else self._current(chosen, title)
        if current is None:
            return None
        if opening.set_id in current.set_ids:
            return current
        return self._saved(
            title,
            current,
            lambda: self.folders.update(
                current.id, current.name, (*current.set_ids, opening.set_id)
            ),
        )

    def show_about(self, opening: Opening) -> None:
        """Show the opening's About (§14.10)."""
        self._show_info(opening_info(opening, self._openings.first_seen_ms))

    def show_file(self, opening: Opening) -> None:
        """Open the folder holding the opening's file in the file manager."""
        path = opening.entry.path
        self._open_folder(path.parent if path is not None else self._openings.directory)

    # --- a folder --------------------------------------------------------------------------

    def show_folder_about(self, folder: OpeningFolder) -> None:
        """Show the folder's About (§14.10), as the file has it now if it still does."""
        current = self.folders.load().get(folder.id) or folder
        self._show_info(folder_info(current, self._openings.scan().openings, self.folders))

    def rename(self, folder: OpeningFolder) -> OpeningFolder | None:
        """Ask for a new name for the folder as it is saved now and save it; the folder keeps
        its id, openings, pin and icon. The renamed folder, or `None` if nothing changed."""
        title = tr("openings.folder_rename_failed_title")
        saved = self._readable(title)
        current = None if saved is None else self._current(folder, title, saved)
        if saved is None or current is None:
            return None
        name = self._rename_folder(current, saved.folders)
        if name is None:
            return None
        return self._saved(title, current, lambda: self.folders.rename(current.id, name))

    def edit(self, folder: OpeningFolder) -> OpeningFolder | FolderAction | None:
        """Show the "Edit folder" dialog for the folder as it is saved now, then save the new
        name and openings or delete the folder (its openings and their progress stay). The
        saved folder, `FolderAction.DELETE`, or `None` if nothing changed."""
        title = tr("openings.folder_edit_failed_title")
        saved = self._readable(title)
        current = None if saved is None else self._current(folder, title, saved)
        if saved is None or current is None:
            return None
        scan = self._openings.scan()
        request = FolderRequest(scan.openings, saved.folders, conflicts(scan.openings), current)
        result = self._edit_folder(request)
        if result is None:
            return None
        if result is FolderAction.DELETE:
            return result if self._delete(current) else None
        return self._saved(
            title, current, lambda: self.folders.update(current.id, result.name, result.set_ids)
        )

    def delete(self, folder: OpeningFolder) -> bool:
        """Ask first, then delete the folder, its pin and its icon (never its openings);
        whether it was deleted."""
        if not self._dialogs.confirm(
            tr("openings.edit_dialog.delete_title"),
            tr("openings.edit_dialog.delete_text", name=folder.name),
            tr("openings.edit_dialog.delete"),
        ):
            return False
        return self._delete(folder)

    def _delete(self, folder: OpeningFolder) -> bool:
        try:
            self.folders.delete(folder.id)
        except FolderError as exc:
            _log.warning("deleting the opening folder %r failed: %s", folder.name, exc)
            self._dialogs.error(
                tr("openings.folder_delete_failed_title"),
                tr("openings.folder_delete_failed", error=exc),
            )
            return False
        self.folder_deleted.emit(folder.id)
        self.changed.emit()
        return True

    def choose_icon(self, folder: OpeningFolder) -> bool:
        """Ask for a picture and make it the folder's icon (a centred square, PNG). A picture
        that cannot be read changes nothing and says so. Whether the icon was saved."""
        path = self._choose_icon()
        if path is None:
            return False
        title = tr("openings.icon.failed_title")
        png = icon_png(path)
        if png is None:
            _log.warning("folder icon %s cannot be read as a picture", path)
            self._dialogs.error(title, tr("openings.icon.unreadable", name=path.name))
            return False
        try:
            self.folders.save_icon(folder.id, png)
        except FolderError as exc:
            _log.warning("saving the icon of folder %r failed: %s", folder.name, exc)
            self._dialogs.error(title, tr("openings.folder_save_failed", error=exc))
            return False
        self.changed.emit()
        return True

    def remove_icon(self, folder: OpeningFolder) -> bool:
        """Delete the folder's icon (its card shows the mosaic again); whether it was."""
        try:
            self.folders.remove_icon(folder.id)
        except FolderError as exc:
            _log.warning("removing the icon of folder %r failed: %s", folder.name, exc)
            self._dialogs.error(
                tr("openings.icon.failed_title"), tr("openings.folder_save_failed", error=exc)
            )
            return False
        self.changed.emit()
        return True

    # --- internals -------------------------------------------------------------------------

    def _readable(self, title: str) -> FolderScan | None:
        """The saved folders; `None` after an error dialog if the file cannot be read."""
        saved = self.folders.load()
        if saved.problem is not None:
            self._dialogs.error(
                title,
                tr(
                    "openings.folder_save_failed",
                    error=f"{self.folders.path.name}: {saved.problem}",
                ),
            )
            return None
        return saved

    def _current(
        self, folder: OpeningFolder, title: str, saved: FolderScan | None = None
    ) -> OpeningFolder | None:
        """The folder as the file has it now; `None` after an error dialog if it is gone (the
        pages are then shown afresh: a folder's page goes back)."""
        saved = saved or self.folders.load()
        current = saved.get(folder.id)
        if current is None:  # the file was changed by hand
            self._dialogs.error(title, tr("openings.folder_gone", name=folder.name))
            self.folder_deleted.emit(folder.id)
            self.changed.emit()
        return current

    def _saved(
        self, title: str, current: OpeningFolder, save: Callable[[], OpeningFolder]
    ) -> OpeningFolder | None:
        """Run `save`; the saved folder, or `None` after an error dialog."""
        try:
            folder = save()
        except FolderError as exc:
            _log.warning("saving the opening folder %r failed: %s", current.name, exc)
            self._dialogs.error(title, tr("openings.folder_save_failed", error=exc))
            return None
        self.changed.emit()
        return folder


def _transient_menu(parent: QWidget | None) -> QMenu:
    """A right-click menu built for one showing: it frees itself (with its actions and the
    objects their slots hold) once it hides, after the chosen action has run, so menus do not
    pile up on the page."""
    menu = QMenu(parent)
    menu.aboutToHide.connect(menu.deleteLater)
    return menu


def _action(menu: QMenu, text: str, slot: Callable[[], object]) -> QAction:
    action = menu.addAction(text)
    action.triggered.connect(lambda _checked=False: slot())
    return action


def find_action(menu: QMenu, text: str) -> QAction | None:
    """The menu's (or a sub-menu's) action with that text."""
    for action in menu.actions():
        if action.text() == text:
            return action
        sub = action.menu()
        if isinstance(sub, QMenu) and (found := find_action(sub, text)) is not None:
            return found
    return None
