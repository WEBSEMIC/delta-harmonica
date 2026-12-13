"""
第二界面：游戏内悬浮控制台（FloatingWidget）

关键实现：
    - FramelessWindowHint + WindowStaysOnTopHint + Qt.Window（占任务栏、可 Alt+Tab）
    - WA_TranslucentBackground + QPainter 画圆角半透明底板（亮白玻璃观感）
    - 只有顶部「把手」区域可拖拽，其余区域点击不会移动窗口，避免误触
    - 激活到本窗口时若光标不在窗内，直接把它归位到窗口中央
    - 曲目用「分页列表」而不是下拉框：每页 10 条，翻页看全部曲库
    - 不提供播放按钮：演奏键必须从游戏里按，否则注入的键会打进本窗口
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import List, Tuple

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QCursor, QGuiApplication, QLinearGradient, QMouseEvent, QPainter, QPen,
)
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
    QVBoxLayout, QWidget,
)

from core.config import AppConfig
from core.license import APP_SHORT
from core.hotkeys import (
    ACTION_BOSS, ACTION_CONSOLE, ACTION_FIELDS, ACTION_LABELS, ACTION_PANIC,
    ACTION_STOP, ACTION_TOGGLE,
)

from .styles import floating_qss, get_theme

log = logging.getLogger(__name__)

# Win32 常量
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

STATE_TEXT = {
    "idle": "就绪",
    "playing": "演奏中",
    "paused": "已回到开头",
    "stopped": "已停止",
    "finished": "已完成",
    "error": "异常",
}


class _Grip(QLabel):
    """顶部拖拽把手：只有这里按住才能移动窗口"""

    def __init__(self, host: "FloatingWidget") -> None:
        super().__init__(f"{APP_SHORT} · 控制台", host)
        self.setObjectName("FxTitle")
        self._host = host
        self._offset = QPoint()
        self._dragging = False
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("按住此处拖动悬浮窗位置（自动记忆）")

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._offset = event.globalPosition().toPoint() - self._host.frameGeometry().topLeft()
            self._dragging = True
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.buttons() & Qt.LeftButton and self._dragging:
            self._host.move(event.globalPosition().toPoint() - self._offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._dragging:
            return super().mouseReleaseEvent(event)
        self._dragging = False
        self.setCursor(Qt.OpenHandCursor)
        self._offset = QPoint()
        self._host.on_drag_finished()
        super().mouseReleaseEvent(event)


class _ScoreList(QListWidget):
    """曲目列表：固定显示 10 行，超出靠翻页，不再用下拉框"""

    ROWS = 10

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setUniformItemSizes(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 行高按实际字体算：QSS 的 11px 字号在不同 DPI 下行高不同，
        # 写死 19px 会在 125%/150% 缩放下把第 10 行压到分页条上。
        row_h = self.fontMetrics().height() + 9
        self.setFixedHeight(self.ROWS * row_h + 10)


class FloatingWidget(QWidget):
    """游戏内悬浮控制台"""

    playPauseRequested = Signal()
    stopRequested = Signal()
    scoreChanged = Signal(str)
    rateChanged = Signal(float)
    positionChanged = Signal(int, int)

    #: 放大了：曲目列表要 10 行，提示与快捷键表也要放得下
    WIDTH = 336
    HEIGHT = 452
    MIN_HEIGHT = 440
    PAGE_SIZE = 10

    def __init__(self, cfg: AppConfig, scores: List[Tuple[str, str]], parent=None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._rate = float(cfg.rate)
        self._state = "idle"
        self._silent = False
        self._scores: List[Tuple[str, str]] = []
        self._page = 0
        self._current_path = ""

        # 用 Qt.Window 而不是 Qt.Tool：Qt.Tool 会被 Windows 当成工具栏窗口，
        # 既不占任务栏也不进 Alt+Tab 循环，用户没法用键盘切回来。
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 显示时不抢焦点：开始演奏的一刻若把悬浮窗设为前台，
        # 注入的音阶键会打进本窗口而不是游戏，口琴就发不出声。
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFixedWidth(self.WIDTH)
        self.setStyleSheet(floating_qss())
        self.setWindowOpacity(cfg.floating_opacity / 100.0)
        self.setWindowTitle(f"{APP_SHORT} · 控制台")

        self._build_ui()
        self._fit_size()
        self.set_scores(scores, cfg.current_score)
        self._apply_state("idle")
        # 在窗口首次映射之前打好任务栏样式，否则按钮要等下一次显示才出现
        self._ensure_taskbar_button()

        # 定时把窗口重新顶到最前（游戏切全屏/任务栏抢焦点后仍可见）
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(3000)
        self._topmost_timer.timeout.connect(self._force_topmost)

    # ==================================================================
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(7)

        # 第一行：拖拽把手 + 状态
        head = QHBoxLayout()
        head.setSpacing(6)
        self.grip = _Grip(self)
        head.addWidget(self.grip, 1)
        self.lbl_state = QLabel("● 就绪")
        self.lbl_state.setObjectName("FxStatus")
        head.addWidget(self.lbl_state, 0, Qt.AlignRight)
        lay.addLayout(head)

        # 关键提示：播放键必须从游戏里按
        self.lbl_hint = QLabel("")
        self.lbl_hint.setObjectName("FxHint")
        self.lbl_hint.setWordWrap(True)
        fm = self.fontMetrics()
        lay.addWidget(self.lbl_hint)

        # 曲目：分页列表（每页 10 条）
        sec1 = QLabel("曲目")
        sec1.setObjectName("FxSection")
        sec1.setFixedHeight(fm.height() + 6)
        lay.addWidget(sec1)
        self.list = _ScoreList()
        self.list.itemClicked.connect(self._on_item_clicked)
        self.list.currentItemChanged.connect(self._on_current_changed)
        lay.addWidget(self.list)

        pager = QHBoxLayout()
        pager.setSpacing(4)
        self.btn_prev = QPushButton("‹")
        self.btn_prev.setObjectName("FxPage")
        self.btn_prev.setFixedSize(26, 22)
        self.btn_prev.setToolTip("上一页")
        self.btn_prev.clicked.connect(lambda: self._turn_page(-1))
        pager.addWidget(self.btn_prev)
        self.lbl_page = QLabel("1 / 1")
        self.lbl_page.setObjectName("FxStatus")
        self.lbl_page.setAlignment(Qt.AlignCenter)
        pager.addWidget(self.lbl_page, 1)
        self.btn_next = QPushButton("›")
        self.btn_next.setObjectName("FxPage")
        self.btn_next.setFixedSize(26, 22)
        self.btn_next.setToolTip("下一页")
        self.btn_next.clicked.connect(lambda: self._turn_page(1))
        pager.addWidget(self.btn_next)
        lay.addLayout(pager)

        # 速率
        ctrl = QHBoxLayout()
        ctrl.setSpacing(5)
        rate_tag = QLabel("速率")
        rate_tag.setObjectName("FxStatus")
        ctrl.addWidget(rate_tag)
        self.btn_minus = QPushButton("−")
        self.btn_minus.setFixedSize(24, 22)
        self.btn_minus.setToolTip("速率 -0.05x")
        self.btn_minus.clicked.connect(lambda: self._nudge_rate(-0.05))
        ctrl.addWidget(self.btn_minus)
        self.lbl_rate = QLabel("1.00x")
        self.lbl_rate.setObjectName("FxNote")
        self.lbl_rate.setAlignment(Qt.AlignCenter)
        self.lbl_rate.setFixedWidth(44)
        ctrl.addWidget(self.lbl_rate)
        self.btn_plus = QPushButton("+")
        self.btn_plus.setFixedSize(24, 22)
        self.btn_plus.setToolTip("速率 +0.05x")
        self.btn_plus.clicked.connect(lambda: self._nudge_rate(0.05))
        ctrl.addWidget(self.btn_plus)
        ctrl.addStretch(1)
        self.btn_stop = QPushButton("■ 停止")
        self.btn_stop.setObjectName("FxStop")
        self.btn_stop.setFixedHeight(22)
        self.btn_stop.setToolTip("停止演奏并返回主界面")
        self.btn_stop.clicked.connect(self.stopRequested.emit)
        ctrl.addWidget(self.btn_stop)
        lay.addLayout(ctrl)

        # 进度 + 当前音
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        lay.addWidget(self.progress)

        self.lbl_note = QLabel("等待演奏")
        self.lbl_note.setObjectName("FxStatus")
        self.lbl_note.setMaximumHeight(15)
        lay.addWidget(self.lbl_note, 0, Qt.AlignLeft)

        # 快捷键表：把四个动作与实际键位都摊开
        sec2 = QLabel("快捷键")
        sec2.setObjectName("FxSection")
        sec2.setFixedHeight(fm.height() + 6)
        lay.addWidget(sec2)
        self._key_labels = []
        for action in (ACTION_TOGGLE, ACTION_STOP, ACTION_BOSS, ACTION_CONSOLE, ACTION_PANIC):
            row = QHBoxLayout()
            row.setSpacing(6)
            name = QLabel(ACTION_LABELS.get(action, action))
            name.setObjectName("FxStatus")
            key = QLabel("—")
            key.setObjectName("FxKey")
            key.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(name, 1)
            row.addWidget(key, 0)
            lay.addLayout(row)
            self._key_labels.append((key, action))

        self._refresh_hotkeys()

    # ==================================================================
    # 数据与状态
    # ==================================================================
    def _fit_size(self) -> None:
        """按实际文本宽度反算提示条高度，再让窗口高度跟着内容走。

        固定 2*行高会把两行提示压成一行半（QLabel 的 wordWrap 在固定
        宽度下会提前换行），所以这里用 heightForWidth 拿真实需求。
        """
        width = self.WIDTH - 24
        h = self.lbl_hint.heightForWidth(width)
        if h <= 0:
            h = self.lbl_hint.sizeHint().height()
        self.lbl_hint.setFixedHeight(max(30, h))
        self.lbl_hint.setFixedWidth(width)
        self.layout().activate()
        height = max(self.MIN_HEIGHT, self.layout().sizeHint().height() + 10)
        self.setFixedSize(self.WIDTH, height)

    def _refresh_hotkeys(self) -> None:
        for label, action in getattr(self, "_key_labels", []):
            text = str(getattr(self._cfg, ACTION_FIELDS.get(action, ""), "") or "")
            label.setText(text or "未设置")
        toggle_key = str(getattr(self._cfg, ACTION_FIELDS[ACTION_TOGGLE], "") or "")
        console_key = str(getattr(self._cfg, ACTION_FIELDS[ACTION_CONSOLE], "") or "")
        hint = f"返回游戏、手持口琴，按 {toggle_key or '播放热键'} 开始"
        if getattr(self._cfg, "auto_hide_on_play", True):
            hint += "\n演奏时本窗自动收起，停止 / 暂停 / 播完自动弹回"
            if console_key:
                hint += f"；按 {console_key} 随时唤出"
        else:
            hint += "\n（本窗口不设播放按钮：按键必须从游戏里发出去）"
        self.lbl_hint.setText(hint)
        self._fit_size()

    def set_scores(self, scores: List[Tuple[str, str]], current: str) -> None:
        """scores: [(path, 显示名)]；只渲染当前页，翻页再看其余"""
        self._scores = list(scores)
        self._silent = True
        self._current_path = current or (self._scores[0][0] if self._scores else "")
        idx = next((i for i, (p, _) in enumerate(self._scores) if p == self._current_path), 0)
        self._page = idx // self.PAGE_SIZE
        self._render_page()
        self._silent = False

    def _render_page(self) -> None:
        self._silent = True
        self.list.clear()
        start = self._page * self.PAGE_SIZE
        for path, label in self._scores[start:start + self.PAGE_SIZE]:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.list.addItem(item)
            if path == self._current_path:
                self.list.setCurrentItem(item)
        total_pages = max(1, (len(self._scores) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.lbl_page.setText(f"{self._page + 1} / {total_pages}")
        self.btn_prev.setEnabled(self._page > 0)
        self.btn_next.setEnabled(self._page + 1 < total_pages)
        self._silent = False

    def _turn_page(self, delta: int) -> None:
        total_pages = max(1, (len(self._scores) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        new_page = max(0, min(total_pages - 1, self._page + delta))
        if new_page == self._page:
            return
        self._page = new_page
        self._render_page()

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        """单击直接选中并切曲（列表项点一下就生效，不用再点确认）"""
        if item is None or self._silent:
            return
        path = item.data(Qt.UserRole) or ""
        if path and path != self._current_path:
            self._current_path = path
            self.set_progress(0, 0)
            self.scoreChanged.emit(path)

    def _on_current_changed(self, current: QListWidgetItem, _previous) -> None:
        if self._silent or current is None:
            return
        self._on_item_clicked(current)

    @property
    def current_path(self) -> str:
        return self._current_path

    def set_rate(self, rate: float) -> None:
        self._rate = min(2.0, max(0.5, float(rate)))
        self.lbl_rate.setText(f"{self._rate:.2f}x")

    def _nudge_rate(self, delta: float) -> None:
        self.set_rate(round(self._rate + delta, 2))
        self.rateChanged.emit(self._rate)

    def set_state(self, state: str) -> None:
        """由控制器通知状态：idle/playing/paused/stopped/finished/error"""
        self._apply_state(state)

    def _apply_state(self, state: str) -> None:
        self._state = state
        text = STATE_TEXT.get(state, state)
        theme = get_theme()
        colors = {"playing": theme.ok, "paused": theme.warn, "error": theme.danger,
                  "finished": theme.accent, "stopped": theme.muted, "idle": theme.muted}
        self.lbl_state.setText(f"● {text}")
        self.lbl_state.setStyleSheet(f"color:{colors.get(state, theme.muted)};")
        if state == "playing":
            self.lbl_note.setText("演奏中…")
        elif state == "paused":
            self.progress.setValue(0)
            self.lbl_note.setText("已回到开头，下次播放从头开始")
        elif state == "finished":
            self.progress.setValue(1000)
            self.lbl_note.setText("演奏完成，可重播或换曲")
        elif state == "stopped":
            self.progress.setValue(0)
            if self.lbl_note.text().strip() in ("", "等待演奏"):
                self.lbl_note.setText("已停止，所有按键已释放")
        elif state == "error":
            self.progress.setValue(0)
            if not self.lbl_note.text().strip():
                self.lbl_note.setText("演奏异常，已释放按键")
        elif state == "idle":
            self.progress.setValue(0)

    def set_progress(self, index: int, total: int) -> None:
        if total <= 0:
            self.progress.setValue(0)
            return
        self.progress.setValue(int(1000 * min(1.0, index / total)))

    def set_note_label(self, text: str) -> None:
        self.lbl_note.setText(text)

    # ==================================================================
    # 置顶 / 显示
    # ==================================================================
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._place_by_config()
        self._force_topmost()
        self._topmost_timer.start()
        # 这里不挪鼠标：开始演奏往往发生在游戏里，闪现一下就把光标拽走
        # 会打断操作。归位只在「用户切到本窗口」时做（见 event()）。

    def event(self, event) -> bool:  # noqa: N802
        """窗口被激活时（Alt+Tab、点任务栏）把光标归位到窗口中央。

        只在「光标本来就在窗口外」时才移动：用户是在窗内点击控件时，
        同样会收到 WindowActivate，这时若把光标拽到中央，
        点击位置会被挪走，等于点错按钮。
        """
        if event.type() == QEvent.WindowActivate:
            QTimer.singleShot(0, self._recenter_if_outside)
        return super().event(event)

    def _recenter_if_outside(self) -> None:
        if not self.isVisible():
            return
        if self.frameGeometry().contains(QCursor.pos()):
            return
        self._center_cursor()

    def _center_cursor(self) -> None:
        """把鼠标归位到悬浮窗中央（用于切到本窗口的瞬间）"""
        if not self.isVisible():
            return
        center = self.frameGeometry().center()
        try:
            # 用 QCursor 而不是 SetCursorPos：Qt 会按当前显示器的缩放
            # 在逻辑坐标与物理像素之间换算，多屏不同 DPI 下也不会偏。
            QCursor.setPos(center)
            # 窗口刚完成映射时这一次 setPos 偶尔会被系统连同位置更新一起吃掉
            # （实测会残留几个像素的偏差）。读回确认，偏了就补发一次。
            if (QCursor.pos() - center).manhattanLength() > 2:
                QCursor.setPos(center)
                log.debug("光标归位补发一次：%s -> %s", center, QCursor.pos())
            log.debug("光标已归位到悬浮窗中央：%s", center)
        except Exception:  # noqa: BLE001
            log.debug("光标归位失败", exc_info=True)

    def _ensure_taskbar_button(self) -> None:
        """确保窗口有任务栏按钮。

        无边框窗口若被系统按「工具窗口」(WS_EX_TOOLWINDOW) 处理，任务栏就
        不会出现按钮、Alt+Tab 也没有它。这里显式清掉 TOOLWINDOW 并补上
        APPWINDOW，强制进任务栏与切换列表。
        """
        if sys.platform != "win32":
            return
        try:
            u = ctypes.windll.user32
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            want = (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
            if want != style:
                u.SetWindowLongW(hwnd, GWL_EXSTYLE, want)
                log.debug("补充任务栏样式：0x%08X -> 0x%08X", style, want)
        except Exception:  # noqa: BLE001
            log.debug("设置任务栏样式失败", exc_info=True)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._topmost_timer.stop()
        super().hideEvent(event)

    def _place_by_config(self) -> None:
        """严格按配置的边距吸附在桌面左上角，并做屏幕内收敛"""
        screen = QGuiApplication.primaryScreen()
        x, y = int(self._cfg.fx), int(self._cfg.fy)
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() - 40, min(x, geo.right() - self.WIDTH + 40))
            y = max(geo.top() - 20, min(y, geo.bottom() - self.HEIGHT + 20))
        self.move(x, y)

    def _force_topmost(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            ctypes.windll.user32.SetWindowPos(
                hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        except Exception:  # noqa: BLE001
            log.debug("SetWindowPos 置顶失败", exc_info=True)

    def on_drag_finished(self) -> None:
        pos = self.pos()
        self._cfg.fx, self._cfg.fy = pos.x(), pos.y()
        self.positionChanged.emit(pos.x(), pos.y())

    def apply_opacity(self, opacity: int) -> None:
        self.setWindowOpacity(max(0.55, min(1.0, opacity / 100.0)))

    def apply_theme(self, name: str | None = None) -> None:
        """主题换过之后重新套用局部样式（底板渐变在 paintEvent 里按当前主题取色）"""
        self.setStyleSheet(floating_qss(name))
        self._apply_state(self._state)
        self.update()

    # ==================================================================
    # 底板绘制
    # ==================================================================
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        theme = get_theme()
        grad = QLinearGradient(0, 0, 0, self.height())
        grad.setColorAt(0.0, QColor(*theme.float_top))
        grad.setColorAt(1.0, QColor(*theme.float_bottom))
        painter.setBrush(grad)
        painter.setPen(QPen(QColor(*theme.float_border), 1))
        painter.drawRoundedRect(rect, 14, 14)

        # 顶部高光细线，增加毛玻璃层次
        painter.setPen(QPen(QColor(*theme.float_edge), 1))
        painter.drawLine(14, 1, self.width() - 14, 1)
        painter.end()
