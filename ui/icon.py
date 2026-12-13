"""应用图标：纯 QPainter 绘制（避免依赖外部图片资源）"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPixmap


def make_app_icon(size: int = 64) -> QIcon:
    """墨黑圆角方块 + 白色音符 + 一枚钴蓝角标，与界面主题一致"""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    # 底：极深的石墨渐变（不是纯黑，屏幕上更耐看）
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#252A33"))
    grad.setColorAt(1.0, QColor("#0C0E12"))
    p.setBrush(QBrush(grad))
    p.setPen(Qt.NoPen)
    radius = size * 0.27
    p.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)

    # 右下角钴蓝角标：小面积高饱和，一眼认出是这软件
    dot = size * 0.20
    p.setBrush(QColor("#2F6BFF"))
    p.drawEllipse(QRectF(size - dot * 1.9, size - dot * 1.9, dot, dot))

    # 音符
    p.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI Symbol")
    font.setPixelSize(int(size * 0.58))
    font.setBold(True)
    p.setFont(font)
    p.drawText(QRectF(0, -size * 0.05, size, size), Qt.AlignCenter, "♫")
    p.end()
    return QIcon(pix)
