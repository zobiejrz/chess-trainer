"""Opening folder icons: a picture the user chose, made square and small. See SPEC.md §14.7.

The chosen file is untrusted: anything Qt cannot decode is `None`, never an exception. The core
(`FolderStore`) writes the PNG bytes made here and works out where they live.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, Qt
from PySide6.QtGui import QImage, QImageReader, QPixmap

ICON_SIZE = 256
"""The stored icon's width and height, in pixels."""
ICON_FORMAT = "PNG"


def _read(path: Path) -> QImage | None:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)  # honour EXIF orientation
    image = reader.read()
    return None if image.isNull() else image


def _square(image: QImage, pixels: int) -> QImage:
    """The image's centred square, scaled to `pixels` wide and high."""
    side = min(image.width(), image.height())
    square = image.copy(
        QRect((image.width() - side) // 2, (image.height() - side) // 2, side, side)
    )
    return square.scaled(
        pixels,
        pixels,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def icon_png(path: Path) -> bytes | None:
    """The image at `path` cropped to a centred square and scaled to `ICON_SIZE`, as PNG bytes;
    `None` if the file cannot be read or decoded."""
    image = _read(path)
    if image is None:
        return None
    icon = _square(image, ICON_SIZE)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        # PySide6 takes the format as a str at run time, though its stubs say bytes.
        if not icon.save(buffer, ICON_FORMAT):  # type: ignore[call-overload]
            return None
    finally:
        buffer.close()
    return bytes(data.data())


def icon_pixmap(path: Path, size: int, ratio: float) -> QPixmap | None:
    """The icon at `path` as a `size`-pixel (logical) square for a display of `ratio`; `None`
    if there is none or it cannot be decoded."""
    if not path.is_file():
        return None
    image = _read(path)
    if image is None:
        return None
    pixmap = QPixmap.fromImage(_square(image, round(size * ratio)))
    pixmap.setDevicePixelRatio(ratio)
    return pixmap
