"""The About dialog: version, the app's copyright and licence notice, data folders, every bundled
asset and library with its licence, and the engines and data the app uses but does not ship.

See SPEC.md §8 (About) and §9.3. The credits come from the Qt-free `about` module; this dialog
only lays them out. It is built in the current language; the main window reopens it after a
language switch (§8.1).
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from chess_trainer import APP_NAME, COPYRIGHT, LICENSE_URL, SOURCE_URL, __version__
from chess_trainer.about import Credit
from chess_trainer.i18n import tr
from chess_trainer.ui.icons import app_icon

ICON_SIZE = 64


def _link(target: str) -> str:
    """`target` as a link if it is a URL, else as plain text (e.g. a citation)."""
    text = escape(target)
    if target.startswith(("https://", "http://")):
        return f'<a href="{text}">{text}</a>'
    return text


def legal_html(source_url: str = SOURCE_URL) -> str:
    """The app's own legal notice (GPL-3.0 §5(d), SPEC §8): copyright, the licence with a link to
    its text, no warranty, and a link to the source code unless `source_url` is empty."""
    links = [f'<a href="{escape(LICENSE_URL)}">{escape(tr("about.licence_link"))}</a>']
    if source_url:
        links.append(f'<a href="{escape(source_url)}">{escape(tr("about.source_code_link"))}</a>')
    return "<br>".join((escape(COPYRIGHT), escape(tr("about.gpl_notice")), " · ".join(links)))


def credits_html(
    assets: Sequence[Credit], libraries: Sequence[Credit], external: Sequence[Credit] = ()
) -> str:
    """The credits as rich text: one block per asset, library or external item, each list under
    its heading (an empty `external` list has none)."""

    def block(credit: Credit) -> str:
        lines = [f"<b>{escape(credit.name)}</b> — {escape(credit.detail)}"]
        if credit.author:
            lines.append(escape(tr("about.by", author=credit.author)))
        lines.append(escape(tr("about.licence", license=credit.license)))
        source_label = escape(tr("about.source"))
        lines += [f"{source_label} {_link(source)}" for source in credit.sources]
        return "<p>" + "<br>".join(lines) + "</p>"

    return (
        f"<h3>{escape(tr('about.assets'))}</h3>"
        + "".join(block(credit) for credit in assets)
        + f"<h3>{escape(tr('about.libraries'))}</h3>"
        + "".join(block(credit) for credit in libraries)
        + (
            f"<h3>{escape(tr('about.external'))}</h3>" + "".join(block(c) for c in external)
            if external
            else ""
        )
    )


class AboutDialog(QDialog):
    """Application name, version and description; the legal notice; the data folders; the
    credits."""

    def __init__(
        self,
        assets: Sequence[Credit],
        libraries: Sequence[Credit],
        folders: Sequence[tuple[str, Path]] = (),
        external: Sequence[Credit] = (),
        parent: QWidget | None = None,
    ) -> None:
        """`folders` are `(label, path)` pairs shown as links, e.g. the user sets folder;
        `external` lists what the app uses but does not ship (engines, downloaded data)."""
        super().__init__(parent)
        self.setWindowTitle(tr("about.title", app=APP_NAME))
        self.resize(560, 620)

        icon = QLabel()
        icon.setPixmap(app_icon().pixmap(ICON_SIZE, ICON_SIZE))
        icon.setFixedSize(ICON_SIZE, ICON_SIZE)
        self.title_label = QLabel(f"<b style='font-size: 20px'>{escape(APP_NAME)}</b>")
        self.version_label = QLabel(escape(tr("about.version", version=__version__)))
        self.version_label.setObjectName("muted")
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(self.title_label)
        heading.addWidget(self.version_label)
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(heading, 1)

        description = QLabel(tr("about.description"))
        description.setWordWrap(True)
        self.legal_label = QLabel(legal_html())
        self.legal_label.setObjectName("muted")
        self.legal_label.setWordWrap(True)
        self.legal_label.setOpenExternalLinks(True)
        self.legal_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.folders_label = QLabel(
            "<br>".join(
                f'{escape(label)}: <a href="{escape(QUrl.fromLocalFile(str(path)).toString())}">'
                f"{escape(str(path))}</a>"
                for label, path in folders
            )
        )
        self.folders_label.setWordWrap(True)
        self.folders_label.setOpenExternalLinks(True)
        self.folders_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        if not folders:
            self.folders_label.hide()

        self.credits = QTextBrowser()
        self.credits.setOpenExternalLinks(True)
        self.credits.setHtml(credits_html(assets, libraries, external))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("common.close"))
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(description)
        layout.addWidget(self.legal_label)
        layout.addWidget(self.folders_label)
        layout.addWidget(self.credits, 1)
        layout.addWidget(buttons)
