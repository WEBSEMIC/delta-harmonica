"""生成多尺寸应用图标 assets/app.ico（ICO 容器内嵌 PNG，Windows Vista+ 支持）"""

from __future__ import annotations

import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QImage, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.icon import make_app_icon  # noqa: E402


def png_bytes(size: int) -> bytes:
    icon = make_app_icon(size)
    pix: QPixmap = icon.pixmap(size, size)
    image: QImage = pix.toImage().convertToFormat(QImage.Format_ARGB32)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    image.save(buf, "PNG")
    return bytes(buf.data())


def write_ico(path: str, sizes=(16, 32, 48, 64, 128, 256)) -> str:
    payloads = [(s, png_bytes(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(payloads))
    offset = 6 + 16 * len(payloads)
    entries = b""
    for size, data in payloads:
        entries += struct.pack(
            "<BBBBHHII",
            0 if size >= 256 else size,
            0 if size >= 256 else size,
            0, 0, 1, 32, len(data), offset)
        offset += len(data)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(header + entries + b"".join(p[1] for p in payloads))
    return path


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = write_ico(os.path.join(root, "assets", "app.ico"))
    print("已生成：", out, os.path.getsize(out), "bytes")
