"""可复用的小部件（统一外观，避免各处重复写 QSS）"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDoubleSpinBox, QFrame, QLabel, QSpinBox, QVBoxLayout, QWidget


class Card(QFrame):
    """圆角卡片容器"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setFrameShape(QFrame.NoFrame)


class HLine(QFrame):
    """1px 分隔线"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Divider")
        self.setFixedHeight(1)


def GroupTitle(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("GroupTitle")
    return label


def badge(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Badge")
    label.setAlignment(Qt.AlignCenter)
    return label


def hint_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Hint")
    label.setWordWrap(True)
    return label


def make_spin(minimum: int, maximum: int, value: int, suffix: str = "",
              step: int = 1) -> QSpinBox:
    box = QSpinBox()
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setValue(value)
    if suffix:
        box.setSuffix(" " + suffix if suffix.isalpha() else suffix)
    box.setAlignment(Qt.AlignCenter)
    box.setButtonSymbols(QSpinBox.UpDownArrows)
    box.setMinimumHeight(26)
    return box


def make_dspin(minimum: float, maximum: float, value: float, step: float = 0.05,
               suffix: str = "", decimals: int = 2) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    box.setValue(value)
    if suffix:
        box.setSuffix(suffix)
    box.setAlignment(Qt.AlignCenter)
    box.setMinimumHeight(26)
    return box


def vbox(widget: QWidget) -> QVBoxLayout:
    lay = QVBoxLayout(widget)
    lay.setContentsMargins(0, 0, 0, 0)
    return lay
