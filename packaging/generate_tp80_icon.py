"""Generate the Windows icon from the guided setup TP80 drawing."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guided_setup import _tp80_icon  # noqa: E402


def write_icon(path: Path, *, white_background: bool) -> None:
    sizes = (16, 24, 32, 48, 64, 128, 256)
    images: list[bytes] = []
    for size in sizes:
        drawing = _tp80_icon(size=size).pixmap(size, size)
        if white_background:
            pixmap = QPixmap(size, size)
            pixmap.fill(QColor("#FFFFFF"))
            painter = QPainter(pixmap)
            painter.drawPixmap(0, 0, drawing)
            painter.end()
        else:
            pixmap = drawing
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not pixmap.save(buffer, "PNG"):
            raise RuntimeError(f"Could not render TP80 icon at {size}px")
        images.append(bytes(buffer.data()))
        buffer.close()

    path.parent.mkdir(parents=True, exist_ok=True)
    offset = 6 + 16 * len(images)
    with path.open("wb") as handle:
        handle.write(struct.pack("<HHH", 0, 1, len(images)))
        for size, data in zip(sizes, images):
            dimension = 0 if size == 256 else size
            handle.write(struct.pack(
                "<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(data), offset
            ))
            offset += len(data)
        for data in images:
            handle.write(data)
    print(path)


def main() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    write_icon(ROOT / "assets" / "tp80.ico", white_background=False)
    write_icon(ROOT / "assets" / "tp80_white.ico", white_background=True)


if __name__ == "__main__":
    main()
