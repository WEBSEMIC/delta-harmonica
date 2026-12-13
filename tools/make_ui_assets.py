"""
生成 UI 用的小图标：数字输入框的上下小箭头 + 复选框的对勾。

为什么需要：
    Qt QSS 不支持用 CSS border 画三角形（`width:0;height:0;border-*` 会被画成黑块），
    官方做法是给 `::up-arrow / ::down-arrow` 指定 `image: url(...)`。
    这里直接生成两张中性灰 PNG，浅色/深色主题都能看清。

用法：python tools/make_ui_assets.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF  # noqa: E402

OUT = os.path.join(ROOT, "assets", "ui")
COLOR = QColor("#69707D")   # 中性灰：与正文次要色一致，白底与石墨底都能看清
SCALE = 2                   # 生成 2 倍尺寸，高 DPI 下缩放到 9x6 也不糊


def make_triangle(up: bool, path: str) -> None:
    w, h = 9 * SCALE, 6 * SCALE
    # 多留 2px 透明边，避免箭头贴边
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(COLOR)
    if up:
        poly = QPolygonF([QPointF(0, h), QPointF(w, h), QPointF(w / 2, 0)])
    else:
        poly = QPolygonF([QPointF(0, 0), QPointF(w, 0), QPointF(w / 2, h)])
    painter.drawPolygon(poly)
    painter.end()
    img.save(path)
    print("saved", path, img.size())


def make_check(path: str) -> None:
    """
    白色对勾：QSS 里复选框选中态是整块强调色底，没有图形时用户分不清
    「选中」和「不确定」，所以补一张对勾图（11x9，放大 2 倍绘制）。
    """
    # QSS 的 image: 不做缩放，会按原始像素画在 15x15 的指示器里，
    # 所以这里直接按逻辑尺寸 11x9 输出（先 2 倍绘制再平滑缩小，边缘才不锯齿）。
    w, h = 11 * SCALE, 9 * SCALE
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor("#FFFFFF"))
    pen.setWidthF(2.1 * SCALE)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline(QPolygonF([
        QPointF(0.14 * w, 0.55 * h),
        QPointF(0.40 * w, 0.82 * h),
        QPointF(0.88 * w, 0.18 * h),
    ]))
    painter.end()
    img = img.scaled(11, 9, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    img.save(path)
    print("saved", path, img.size())


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    make_triangle(True, os.path.join(OUT, "arrow_up.png"))
    make_triangle(False, os.path.join(OUT, "arrow_down.png"))
    make_check(os.path.join(OUT, "check.png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
