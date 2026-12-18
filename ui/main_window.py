"""
第一界面：主配置与曲谱管理（MainWindow）

职责边界：
    - 只负责「配置 GUI + 校验 + 持久化 + 发出启动信号」
    - 不创建输入后端、不启动演奏线程、不注册热键（全部由 AppController 负责）
"""

from __future__ import annotations

import logging
import os
import shutil
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from core import keymap
from core import license as lic
from core.backends import BACKEND_LABELS
from core.config import AppConfig, config_path, save_config
from core.license import AppInfo as LicAppInfo
from core.hotkeys import (
    ACTION_BOSS, ACTION_FIELDS, ACTION_LABELS, ACTION_ORDER,
    ACTION_PANIC, ACTION_STOP, ACTION_TOGGLE, HotkeyError, parse_binding,
    probe_registration, validate_binding,
)
from core.score import Score, ScoreError, load_score, SUPPORTED_EXTS

from .hotkey_edit import HotkeyEdit
from .styles import get_theme
from .icon import make_app_icon
from .widgets import Card, GroupTitle, HLine, badge, hint_label, make_dspin, make_spin

log = logging.getLogger(__name__)

FILE_FILTER = (
    "曲谱文件 (*.mid *.midi *.json *.txt *.lua);;"
    "罗技 Lua 宏 (*.lua);;"
    "MIDI (*.mid *.midi);;JSON (*.json);;文本谱 (*.txt);;所有文件 (*)"
)


def _fmt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


class MainWindow(QMainWindow):
    """主界面"""

    startRequested = Signal(object)     # 发出 AppConfig
    selfTestRequested = Signal()        # 请求做一次真实键位自检
    driverWizardRequested = Signal()    # 打开驱动安装向导
    libraryChanged = Signal()
    hotkeyChanged = Signal()            # 主界面热键改动后通知控制器重挂老板键
    themeChanged = Signal(str)          # 保留接口（现在只有亮色，不再触发切换）
    _appInfo = Signal(object)           # 软件管理器的版本/公告（后台线程 -> GUI）

    def __init__(self, cfg: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._scores: Dict[str, Score] = {}
        self._hotkey_edits: Dict[str, HotkeyEdit] = {}
        self._loading = False

        self.setWindowTitle(f"{lic.APP_NAME} · 演奏台")
        self.setWindowIcon(make_app_icon())
        self.resize(880, 744)
        self.setMinimumSize(820, 640)

        self._build_ui()
        self._apply_config(cfg)
        self.refresh_library()
        self._validate_hotkeys()

    # ==================================================================
    # UI 构建
    # ==================================================================
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 16, 18, 14)
        outer.setSpacing(12)

        outer.addLayout(self._build_header())
        outer.addWidget(self._build_free_notice())
        outer.addWidget(self._build_notice())

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_library_card(), 5)
        body.addWidget(self._build_settings_card(), 4)
        outer.addLayout(body, 1)

        outer.addLayout(self._build_footer())

        # 启动后再做后端探测，避免拖慢窗口显示
        QTimer.singleShot(120, self._probe_backend)
        # 软件管理器（版本 / 公告）：后台拉，不阻塞开窗
        QTimer.singleShot(900, self._load_app_info)

    # ---------------------------------------------------------------- 头部
    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)

        logo = QLabel("♫")
        logo.setObjectName("Logo")
        logo.setFixedSize(42, 42)
        logo.setAlignment(Qt.AlignCenter)
        row.addWidget(logo)

        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel(lic.APP_SHORT)
        title.setObjectName("Title")
        sub = QLabel("航天乱不乱，鼠鼠说了算 · DELTA FORCE HARMONICA PLAYER")
        sub.setObjectName("Subtitle")
        titles.addWidget(title)
        titles.addWidget(sub)
        row.addLayout(titles)

        row.addStretch(1)

        self.pill_backend = QLabel("输入后端：自检中…")
        self.pill_backend.setObjectName("StatusPill")
        self.pill_backend.setProperty("tone", "warn")
        row.addWidget(self.pill_backend, 0, Qt.AlignVCenter)

        self.btn_about = QPushButton("关于 / 赞助")
        self.btn_about.setObjectName("AboutBtn")
        self.btn_about.setCursor(Qt.PointingHandCursor)
        self.btn_about.setToolTip("版本信息、免费声明与赞助方式（不含任何付费功能）")
        self.btn_about.clicked.connect(self._on_about)
        row.addWidget(self.btn_about, 0, Qt.AlignVCenter)

        self.btn_driver = QToolButton()
        self.btn_driver.setText("驱动向导")
        self.btn_driver.setToolTip("检测 / 一键安装 Interception 内核驱动（装一次，长期生效）")
        self.btn_driver.setCursor(Qt.PointingHandCursor)
        self.btn_driver.clicked.connect(self.driverWizardRequested.emit)
        row.addWidget(self.btn_driver, 0, Qt.AlignVCenter)
        return row

    # ------------------------------------------------------------ 免费声明
    def _build_free_notice(self) -> QFrame:
        """常驻一句：完全免费，买来的就是被骗了。不给任何「付费解锁」留想象空间。"""
        bar = QFrame()
        bar.setObjectName("FreeBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)
        tag = QLabel("免费")
        tag.setObjectName("FreeTag")
        lay.addWidget(tag, 0, Qt.AlignVCenter)
        text = QLabel(lic.FREE_NOTICE)
        text.setObjectName("FreeText")
        text.setWordWrap(True)
        lay.addWidget(text, 1)
        return bar

    # ------------------------------------------------------------ 公告条
    def _build_notice(self) -> QFrame:
        """软件管理器公告条：没有公告时整条隐藏，不占位也不留白"""
        bar = QFrame()
        bar.setObjectName("CardAccent")
        bar.setVisible(False)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

        tag = QLabel("公告")
        tag.setObjectName("GroupTitle")
        lay.addWidget(tag, 0, Qt.AlignTop)

        self.lbl_notice = QLabel("")
        self.lbl_notice.setObjectName("Muted")
        self.lbl_notice.setWordWrap(True)
        lay.addWidget(self.lbl_notice, 1)

        self.btn_notice = QPushButton("查看")
        self.btn_notice.setObjectName("Ghost")
        self.btn_notice.clicked.connect(self._on_feedback)
        lay.addWidget(self.btn_notice, 0, Qt.AlignTop)
        self.notice_bar = bar
        return bar

    # -------------------------------------------------------------- 曲谱库
    def _build_library_card(self) -> QFrame:
        card = Card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(GroupTitle("曲谱库"))
        head.addStretch(1)
        self.badge_count = badge("0 首")
        head.addWidget(self.badge_count)
        lay.addLayout(head)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["曲谱名", "格式", "音符", "时长"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2, 3):
            hh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        hh.setHighlightSections(False)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(lambda _i: self._show_score_detail())
        lay.addWidget(self.table, 1)

        self.lbl_detail = QLabel("尚未导入曲谱")
        self.lbl_detail.setObjectName("Hint")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setMinimumHeight(34)
        lay.addWidget(self.lbl_detail)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_import = QPushButton("导入曲谱")
        self.btn_import.setToolTip("支持多选 .mid / .midi / .json / .txt / .lua")
        self.btn_import.clicked.connect(self._on_import)
        btns.addWidget(self.btn_import)

        self.btn_lua = QPushButton("Lua 转换")
        self.btn_lua.setToolTip(
            "把罗技 LGS / G HUB 导出的 .lua 鼠标宏静态解析成口琴指法（只读文件文本，\n"
            "不加载宏驱动）。先看转换预览，逐条核对简谱后再入库。"
        )
        self.btn_lua.clicked.connect(self._on_lua_preview)
        btns.addWidget(self.btn_lua)

        self.btn_delete = QPushButton("删除曲谱")
        self.btn_delete.clicked.connect(self._on_delete)
        btns.addWidget(self.btn_delete)

        self.btn_batch = QToolButton()
        self.btn_batch.setText("批量管理 ▾")
        self.btn_batch.setPopupMode(QToolButton.InstantPopup)
        self.btn_batch.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn_batch.setMinimumHeight(32)
        self.btn_batch.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        menu = QMenu(self.btn_batch)
        act_all = QAction("全选", self)
        act_all.triggered.connect(self._select_all)
        act_clear = QAction("清空列表", self)
        act_clear.triggered.connect(self._clear_library)
        act_export = QAction("导出配置…", self)
        act_export.triggered.connect(self._export_config)
        menu.addAction(act_all)
        menu.addAction(act_clear)
        menu.addSeparator()
        menu.addAction(act_export)
        self.btn_batch.setMenu(menu)
        btns.addWidget(self.btn_batch, 1)
        lay.addLayout(btns)

        tip = hint_label(
            "提示：双击曲谱可查看音域与指法预览；超出口琴音域的音符会自动八度折叠或按休止跳过；"
            ".lua 宏请先用【Lua 转换】核对简谱再入库。"
        )
        lay.addWidget(tip)
        return card

    # ------------------------------------------------------------ 参数设置
    def _build_settings_card(self) -> QFrame:
        card = Card()
        outer = QVBoxLayout(card)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        # ---- 演奏参数
        lay.addWidget(GroupTitle("演奏参数"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(1, 1)

        grid.addWidget(QLabel("播放速率"), 0, 0)
        rate_row = QHBoxLayout()
        rate_row.setSpacing(8)
        self.slider_rate = QSlider(Qt.Horizontal)
        self.slider_rate.setRange(50, 200)
        self.slider_rate.setSingleStep(5)
        self.slider_rate.setPageStep(10)
        self.spin_rate = make_dspin(0.5, 2.0, 1.0, 0.05, "x", 2)
        self.spin_rate.setFixedWidth(80)
        self.slider_rate.valueChanged.connect(self._on_slider_rate)
        self.spin_rate.valueChanged.connect(self._on_spin_rate)
        rate_row.addWidget(self.slider_rate, 1)
        rate_row.addWidget(self.spin_rate)
        grid.addLayout(rate_row, 0, 1)

        grid.addWidget(QLabel("人性化抖动"), 1, 0)
        jit_row = QHBoxLayout()
        jit_row.setSpacing(6)
        self.spin_jmin = make_spin(0, 50, 5, "ms", 1)
        self.spin_jmax = make_spin(0, 80, 15, "ms", 1)
        jit_row.addWidget(self.spin_jmin)
        dash = QLabel("~")
        dash.setObjectName("Muted")
        jit_row.addWidget(dash)
        jit_row.addWidget(self.spin_jmax)
        jit_row.addStretch(1)
        grid.addLayout(jit_row, 1, 1)

        grid.addWidget(QLabel("长音上限"), 2, 0)
        self.spin_hold = make_dspin(0.2, 10.0, 2.5, 0.1, " s", 1)
        grid.addWidget(self.spin_hold, 2, 1)

        grid.addWidget(QLabel("注入后端"), 3, 0)
        self.combo_backend = QComboBox()
        for key, label in BACKEND_LABELS.items():
            self.combo_backend.addItem(label, key)
        grid.addWidget(self.combo_backend, 3, 1)
        lay.addLayout(grid)

        self.chk_fold = QCheckBox("自动八度折叠（超音域音符整体平移）")
        lay.addWidget(self.chk_fold)

        lay.addWidget(HLine())

        # ---- 控制台
        lay.addWidget(GroupTitle("控制台"))
        grid2 = QGridLayout()
        grid2.setHorizontalSpacing(10)
        grid2.setVerticalSpacing(7)
        grid2.setColumnStretch(1, 1)

        grid2.addWidget(QLabel("边距 X / Y"), 0, 0)
        pos_row = QHBoxLayout()
        pos_row.setSpacing(6)
        self.spin_x = make_spin(-2000, 8000, 20, "px", 10)
        self.spin_y = make_spin(-2000, 8000, 20, "px", 10)
        pos_row.addWidget(self.spin_x)
        pos_row.addWidget(self.spin_y)
        pos_row.addStretch(1)
        grid2.addLayout(pos_row, 0, 1)

        grid2.addWidget(QLabel("不透明度"), 1, 0)
        op_row = QHBoxLayout()
        op_row.setSpacing(8)
        self.slider_opacity = QSlider(Qt.Horizontal)
        self.slider_opacity.setRange(55, 100)
        self.lbl_opacity = QLabel("100%")
        self.lbl_opacity.setObjectName("Muted")
        self.lbl_opacity.setFixedWidth(38)
        self.lbl_opacity.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.slider_opacity.valueChanged.connect(lambda v: self.lbl_opacity.setText(f"{v}%"))
        op_row.addWidget(self.slider_opacity, 1)
        op_row.addWidget(self.lbl_opacity)
        grid2.addLayout(op_row, 1, 1)
        lay.addLayout(grid2)

        self.chk_auto_hide = QCheckBox("演奏时自动收起控制台（停止 / 暂停 / 播完自动弹回）")
        self.chk_auto_hide.setToolTip(
            "演奏时控制台会挡住游戏画面。勾上后按播放键到设定延迟自动收起，"
            "暂停、停止、播完或出错时自动弹回；也可用「隐藏 / 显示控制台（老板键）」热键随时开关。不勾则全程显示。")
        lay.addWidget(self.chk_auto_hide)

        delay_row = QHBoxLayout()
        delay_row.setContentsMargins(24, 0, 0, 0)
        delay_row.setSpacing(6)
        lbl_delay = QLabel("自动收起延迟")
        lbl_delay.setObjectName("Muted")
        self.spin_auto_delay = make_spin(200, 5000, 900, " ms", 50)
        self.spin_auto_delay.setToolTip("按播放键后多久收起控制台（200–5000 毫秒）；怕收得太早可以调大")
        self.chk_auto_hide.toggled.connect(self.spin_auto_delay.setEnabled)
        delay_row.addWidget(lbl_delay)
        delay_row.addWidget(self.spin_auto_delay)
        delay_row.addStretch(1)
        lay.addLayout(delay_row)

        self.chk_pause_hide = QCheckBox("老板键隐藏控制台时暂停演奏（再按一次恢复并继续）")
        lay.addWidget(self.chk_pause_hide)

        lay.addWidget(HLine())

        # ---- 热键
        lay.addWidget(GroupTitle("全局热键"))
        hk_grid = QGridLayout()
        hk_grid.setHorizontalSpacing(8)
        hk_grid.setVerticalSpacing(5)
        hk_grid.setColumnStretch(1, 1)
        for row, action in enumerate(ACTION_ORDER):
            label = QLabel(ACTION_LABELS[action])
            label.setObjectName("Muted")
            edit = HotkeyEdit(getattr(self.cfg, ACTION_FIELDS[action]))
            edit.bindingChanged.connect(self._on_hotkey_changed)
            edit.recordingChanged.connect(self._on_recording_changed)
            self._hotkey_edits[action] = edit
            hk_grid.addWidget(label, row, 0)
            hk_grid.addWidget(edit, row, 1)
            preset = QToolButton()
            preset.setObjectName("Preset")
            preset.setText("▾")
            preset.setToolTip("快捷填入推荐热键")
            preset.setFixedSize(26, 24)
            preset.setPopupMode(QToolButton.InstantPopup)
            preset.setMenu(self._preset_menu(action, edit))
            hk_grid.addWidget(preset, row, 2)
        lay.addLayout(hk_grid)

        self.lbl_hotkey_state = QLabel("")
        self.lbl_hotkey_state.setObjectName("Hint")
        self.lbl_hotkey_state.setWordWrap(True)
        lay.addWidget(self.lbl_hotkey_state)

        lay.addStretch(1)

        scroll.setWidget(inner)
        outer.addWidget(scroll)
        return card

    def _preset_menu(self, action: str, edit: HotkeyEdit) -> QMenu:
        menu = QMenu(edit)
        presets = {
            ACTION_TOGGLE: ["Ctrl+Alt+P", "Ctrl+Alt+Space", "Mouse4"],
            ACTION_STOP: ["Ctrl+Alt+S", "Ctrl+Alt+X", "Mouse5"],
            ACTION_BOSS: ["Ctrl+Alt+H", "Ctrl+Alt+B", "Alt+Shift+H", "Ctrl+Alt+W"],
            ACTION_PANIC: ["Ctrl+Alt+Q", "Ctrl+Alt+Backspace", "Ctrl+Shift+F12"],
        }.get(action, [])
        for text in presets:
            act = menu.addAction(text)
            act.triggered.connect(lambda _c=False, t=text, e=edit: self._apply_preset(e, t))
        return menu

    def _apply_preset(self, edit: HotkeyEdit, text: str) -> None:
        edit.set_binding(text)
        self._on_hotkey_changed(text)

    def _set_footer(self, text: str) -> None:
        """底部状态文字：显示短句，完整内容挂 tooltip 防截断"""
        self.lbl_footer.setText(text)
        self.lbl_footer.setToolTip(text)

    # ---------------------------------------------------------------- 底部
    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.lbl_footer = QLabel("准备就绪")
        self.lbl_footer.setObjectName("Muted")
        self.lbl_footer.setToolTip("战前准备：导入曲谱 → 调好速率与热键 → 启动演奏器")
        # 状态文字可能较长：允许收缩不撑宽窗口，完整内容看 tooltip
        self.lbl_footer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.lbl_footer, 1)

        # 软件版本与检查更新：从设置卡片底部挪到「使用教程」旁边
        self.lbl_version = QLabel(f"版本 {lic.APP_VERSION} · 免费软件")
        self.lbl_version.setObjectName("Mono")
        row.addWidget(self.lbl_version)

        self.btn_update = QPushButton("检查更新")
        self.btn_update.setObjectName("Ghost")
        self.btn_update.setToolTip("连接软件管理器读取最新版本（断网也不影响使用）")
        self.btn_update.clicked.connect(self._check_update)
        row.addWidget(self.btn_update)

        self.btn_tutorial = QPushButton("使用教程")
        self.btn_tutorial.setObjectName("TutorialBtn")
        self.btn_tutorial.setCursor(Qt.PointingHandCursor)
        self.btn_tutorial.setToolTip("五步上手：装驱动 → 导入曲谱 → 调速率 → 启动 → 回游戏开弹")
        self.btn_tutorial.clicked.connect(self._on_tutorial)
        row.addWidget(self.btn_tutorial)

        self.btn_feedback = QPushButton("反馈与建议")
        self.btn_feedback.setObjectName("FeedbackBtn")
        self.btn_feedback.setCursor(Qt.PointingHandCursor)
        self.btn_feedback.setToolTip("打不开就在浏览器里搜「tensormz.pages.dev」的 NOTE 栏目")
        self.btn_feedback.clicked.connect(self._on_feedback)
        row.addWidget(self.btn_feedback)

        self.btn_selftest = QPushButton("键位自检")
        self.btn_selftest.setObjectName("Ghost")
        self.btn_selftest.setToolTip("用当前后端试按一次 C4（Z 键），验证驱动是否被游戏接收")
        self.btn_selftest.clicked.connect(self.selfTestRequested.emit)
        row.addWidget(self.btn_selftest)

        self.btn_start = QPushButton("启动演奏器")
        self.btn_start.setObjectName("Primary")
        self.btn_start.setMinimumWidth(168)
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.clicked.connect(self._on_start)
        row.addWidget(self.btn_start)
        return row

    # ==================================================================
    # 配置同步
    # ==================================================================
    def _apply_config(self, cfg: AppConfig) -> None:
        self._loading = True
        self.slider_rate.setValue(int(round(cfg.rate * 100)))
        self.spin_rate.setValue(cfg.rate)
        self.spin_jmin.setValue(cfg.jitter_min_ms)
        self.spin_jmax.setValue(cfg.jitter_max_ms)
        self.spin_hold.setValue(cfg.hold_cap)
        idx = self.combo_backend.findData(cfg.backend)
        self.combo_backend.setCurrentIndex(idx if idx >= 0 else 0)
        self.chk_fold.setChecked(cfg.auto_fold)
        self.spin_x.setValue(cfg.fx)
        self.spin_y.setValue(cfg.fy)
        self.slider_opacity.setValue(cfg.floating_opacity)
        self.lbl_opacity.setText(f"{cfg.floating_opacity}%")
        self.chk_pause_hide.setChecked(cfg.pause_on_hide)
        self.chk_auto_hide.setChecked(getattr(cfg, "auto_hide_on_play", True))
        self.spin_auto_delay.setValue(int(getattr(cfg, "auto_hide_delay_ms", 900) or 900))
        self.spin_auto_delay.setEnabled(self.chk_auto_hide.isChecked())
        for action, edit in self._hotkey_edits.items():
            edit.set_binding(getattr(cfg, ACTION_FIELDS[action]))
        self._loading = False

    def collect_config(self) -> AppConfig:
        """把界面值写回配置对象（不落盘，由调用方决定）"""
        cfg = self.cfg
        cfg.rate = float(self.spin_rate.value())
        cfg.jitter_min_ms = self.spin_jmin.value()
        cfg.jitter_max_ms = max(self.spin_jmin.value(), self.spin_jmax.value())
        cfg.hold_cap = float(self.spin_hold.value())
        cfg.backend = self.combo_backend.currentData() or "auto"
        cfg.auto_fold = self.chk_fold.isChecked()
        cfg.fx = self.spin_x.value()
        cfg.fy = self.spin_y.value()
        cfg.floating_opacity = self.slider_opacity.value()
        cfg.pause_on_hide = self.chk_pause_hide.isChecked()
        cfg.auto_hide_on_play = self.chk_auto_hide.isChecked()
        cfg.auto_hide_delay_ms = int(self.spin_auto_delay.value())
        cfg.theme = "light"        # 只保留亮色，旧配置里的 dark 一并收回
        for action, edit in self._hotkey_edits.items():
            setattr(cfg, ACTION_FIELDS[action], edit.binding)
        cfg.library = list(self.cfg.library)
        selected = self.current_score_path()
        if selected:
            cfg.current_score = selected
        return cfg

    def current_score_path(self) -> str:
        items = self.table.selectedItems()
        if not items:
            return ""
        row = items[0].row()
        cell = self.table.item(row, 0)
        return cell.data(Qt.UserRole) if cell else ""

    # ---------------------------------------------------------- 速率联动
    def _on_slider_rate(self, value: int) -> None:
        if self._loading:
            return
        self.spin_rate.blockSignals(True)
        self.spin_rate.setValue(value / 100.0)
        self.spin_rate.blockSignals(False)

    def _on_spin_rate(self, value: float) -> None:
        if self._loading:
            return
        self.slider_rate.blockSignals(True)
        self.slider_rate.setValue(int(round(float(value) * 100)))
        self.slider_rate.blockSignals(False)

    # ---------------------------------------------------------- 教程 / 关于
    def _on_tutorial(self) -> None:
        from .help_dialogs import TutorialDialog

        TutorialDialog(self).exec()

    def _on_about(self) -> None:
        from .help_dialogs import AboutDialog

        AboutDialog(self).exec()

    def _on_feedback(self) -> None:
        """反馈与建议：直接打开博客上本软件那一页（不进浏览器首页绕一圈）"""
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl

        if not QDesktopServices.openUrl(QUrl(lic.BLOG_POST)):
            QMessageBox.information(
                self, "反馈与建议",
                "没能自动打开浏览器。\n\n手动访问：\n" + lic.BLOG_POST +
                "\n\n把遇到的问题、游戏版本、曲谱名写在评论区就行。")

    # ---------------------------------------------------------- 软件管理器
    def _load_app_info(self) -> None:
        """后台线程拉版本/公告；成功后再回 GUI 线程更新控件"""
        import threading

        def _work() -> None:
            info = lic.fetch_app_info()
            if info is not None:
                self._appInfo.emit(info)

        self._appInfo.connect(self._apply_app_info)
        threading.Thread(target=_work, daemon=True).start()

    def _apply_app_info(self, info) -> None:
        if not isinstance(info, LicAppInfo):
            return
        hint = info.update_hint()
        if hint:
            self.lbl_version.setText(f"版本 {lic.APP_VERSION} · {hint}")
            self.lbl_version.setStyleSheet(f"color:{get_theme().warn};")
        if info.notice.strip():
            self.lbl_notice.setText(info.notice.strip())
            self.notice_bar.setVisible(True)

    def _check_update(self) -> None:
        self.btn_update.setEnabled(False)
        self.btn_update.setText("查询中…")
        self.repaint()
        info = lic.fetch_app_info(use_cache=False)
        self.btn_update.setEnabled(True)
        self.btn_update.setText("检查更新")
        if info is None:
            self.lbl_version.setText(f"版本 {lic.APP_VERSION} · 连不上软件管理器（不影响使用）")
            return
        hint = info.update_hint()
        if hint:
            self.lbl_version.setText(f"版本 {lic.APP_VERSION} · {hint}")
            QMessageBox.information(
                self, "发现新版本",
                f"{hint}\n\n最新版本：{info.version}\n" +
                (f"下载地址：{info.download_url}" if info.download_url else
                 "下载地址请见博客文章页。"))
        else:
            self.lbl_version.setText(f"版本 {lic.APP_VERSION} · 已是最新")

    def refresh_theme(self) -> None:
        """全局 QSS 换过之后：重绘那些用内联颜色、绕开 QSS 的控件"""
        for widget in (self.pill_backend, self.lbl_opacity, self.lbl_hotkey_state,
                       self.lbl_version, self.table):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self._validate_hotkeys()
        self.update()

    # ==================================================================
    # 曲谱库操作
    # ==================================================================
    def _probe_backend(self) -> None:
        """
        轻量自检：用 driver 模块拿分层结论，比只看「上下文能否创建」
        更能说清卡在哪一层（缺 DLL / 未安装 / 已装未加载）。
        """
        try:
            from core.driver import detect

            st = detect()
        except Exception as exc:  # noqa: BLE001
            self.set_backend_status("内核驱动：探测异常", "warn")
            self.pill_backend.setToolTip(str(exc))
            return

        if st.ready:
            self.set_backend_status("内核驱动：就绪", "ok")
            self.btn_driver.setToolTip("驱动已就绪。点开可查看详情或卸载。")
        else:
            self.set_backend_status(st.headline(), "warn")
            self.btn_driver.setToolTip(f"{st.headline()} · {st.next_action()}")
            self.btn_driver.setText("驱动向导 ●")
        self.pill_backend.setToolTip(f"{st.headline()}\n{st.next_action()}")

    def apply_driver_status(self, st) -> None:
        """驱动向导关闭/状态变化后回填状态条（供 Controller 调用）"""
        if st is None:
            self._probe_backend()
            return
        tone = {"ok": "ok", "warn": "warn", "error": "warn"}.get(st.level, "muted")
        self.set_backend_status(st.headline(), tone)
        self.btn_driver.setText("驱动向导" if st.ready else "驱动向导 ●")
        self.btn_driver.setToolTip(f"{st.headline()} · {st.next_action()}")
        self.pill_backend.setToolTip(f"{st.headline()}\n{st.next_action()}")

    def set_backend_status(self, text: str, tone: str = "muted") -> None:
        self.pill_backend.setText(text)
        self.pill_backend.setProperty("tone", tone)
        self.pill_backend.style().unpolish(self.pill_backend)
        self.pill_backend.style().polish(self.pill_backend)

    def library_items(self) -> List[tuple]:
        """给控制台用的 [(路径, 展示名)]"""
        items = []
        for path in self.cfg.library:
            score = self._scores.get(path)
            if score is None:
                try:
                    score = load_score(path, auto_fold=self.chk_fold.isChecked())
                    self._scores[path] = score
                except ScoreError:
                    score = None
            if score is not None:
                items.append((path, f"{score.name} · {score.fmt}"))
            else:
                items.append((path, os.path.splitext(os.path.basename(path))[0]))
        return items

    def _migrate_external_scores(self) -> None:
        """把库里仍指向 APPDATA 之外的曲谱迁进 user 副本。

        老版本入库的是 Downloads 原路径，源文件一被清理，重启就丢。
        这里在开窗时静默搬一次：文件还在的复制、路径换掉；已经不在的
        交给 refresh_library 正常剔除。
        """
        from core.config import app_dir

        root = os.path.normcase(os.path.abspath(app_dir())) + os.sep
        changed = False
        for i, path in enumerate(list(self.cfg.library)):
            if not os.path.isfile(path):
                continue
            ap = os.path.normcase(os.path.abspath(path))
            if ap.startswith(root):
                continue
            new = self._persist_user_score(path)
            if new != path:
                self.cfg.library[i] = new
                changed = True
        if changed:
            try:
                save_config(self.cfg)
                log.info("已把外部曲谱迁入用户目录")
            except Exception:  # noqa: BLE001
                log.exception("迁移曲谱路径后保存失败")

    def refresh_library(self) -> None:
        """按 cfg.library 重建表格（解析结果缓存）"""
        self._migrate_external_scores()
        self._loading = True
        self.table.setRowCount(0)
        valid: List[str] = []
        for path in self.cfg.library:
            if not os.path.isfile(path):
                log.warning("曲谱文件缺失，已从库中移除：%s", path)
                continue
            valid.append(path)
            self._append_row(path)
        self.cfg.library = valid
        self._loading = False
        self.badge_count.setText(f"{self.table.rowCount()} 首")
        if self.table.rowCount() and not self.table.selectedItems():
            self.table.selectRow(0)
        self._on_selection_changed()

    def _append_row(self, path: str) -> None:
        score: Optional[Score] = self._scores.get(path)
        if score is None:
            try:
                score = load_score(path, auto_fold=self.chk_fold.isChecked() if hasattr(self, "chk_fold") else True)
                self._scores[path] = score
            except ScoreError as exc:
                log.warning("曲谱解析失败 %s：%s", path, exc)
                score = None

        row = self.table.rowCount()
        self.table.insertRow(row)
        name = score.name if score else os.path.basename(path)
        fmt = score.fmt if score else os.path.splitext(path)[1].lstrip(".").upper()
        count = str(score.playable_count) if score else "解析失败"
        dur = _fmt_time(score.duration) if score else "--"

        first = QTableWidgetItem(f"{name}")
        first.setData(Qt.UserRole, path)
        first.setToolTip(path)
        self.table.setItem(row, 0, first)
        for col, text in ((1, fmt), (2, count), (3, dur)):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, col, item)

    def _on_import(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "导入曲谱（可多选，支持 .lua 宏）", "", FILE_FILTER)
        if not paths:
            return
        added, errors = 0, []
        for path in paths:
            ext = os.path.splitext(path)[1].lower()
            if ext not in SUPPORTED_EXTS:
                errors.append(f"{os.path.basename(path)}：不支持的格式 {ext}")
                continue
            if path in self.cfg.library:
                continue
            if ext == ".lua":
                # Lua 宏先走「转换预览」人工核对，再入库
                if self._import_lua_file(path):
                    added += 1
                continue
            stored = self._persist_user_score(path)
            if stored in self.cfg.library:
                continue
            try:
                score = load_score(stored, auto_fold=self.chk_fold.isChecked())
            except ScoreError as exc:
                errors.append(f"{os.path.basename(path)}：{exc}")
                continue
            self._scores[stored] = score
            self.cfg.library.append(stored)
            self._append_row(stored)
            added += 1

        self.badge_count.setText(f"{self.table.rowCount()} 首")
        if added:
            self.table.scrollToBottom()
            self.table.selectRow(self.table.rowCount() - 1)
            self.libraryChanged.emit()
            self._set_footer(f"已导入 {added} 首曲谱")
        if errors:
            QMessageBox.warning(self, "部分曲谱未能导入", "\n".join(errors[:12]))
        self._save_quietly()

    # ---------------------------------------------------------------- 副本
    def _persist_user_score(self, path: str) -> str:
        """把用户导入的曲谱复制到 %APPDATA% 的 user 目录，返回副本路径。

        直接引用 Downloads 里的文件是上一版「导入的曲子第二天消失」的主因：
        Downloads 会被系统清理、被用户自己整理走，路径一断，重启时曲库
        就把这条剔掉了。复制一份到 APPDATA 后，源文件怎么动都不影响曲库。
        """
        from core.paths import user_scores_dir

        folder = user_scores_dir()
        stem, ext = os.path.splitext(os.path.basename(path))
        n = 1
        while True:
            name = f"{stem}{ext}" if n == 1 else f"{stem} ({n}){ext}"
            dst = os.path.join(folder, name)
            if not os.path.isfile(dst):
                try:
                    shutil.copy2(path, dst)
                    log.info("曲谱副本已保存：%s -> %s", path, dst)
                    return dst
                except OSError as exc:
                    log.warning("曲谱副本保存失败，继续引用原文件：%s", exc)
                    return path
            # 已存在同名且大小相同：当作同一份，直接复用
            try:
                if os.path.getsize(dst) == os.path.getsize(path):
                    return dst
            except OSError:
                pass
            n += 1

    # ---------------------------------------------------------------- Lua 宏
    def _on_lua_preview(self) -> None:
        """「Lua 转换」按钮：优先预览当前选中的 .lua，否则弹出文件选择"""
        path = self.current_score_path()
        if not path or not path.lower().endswith(".lua"):
            path, _ = QFileDialog.getOpenFileName(
                self, "选择罗技 Lua 宏文件", "", "罗技 Lua 宏 (*.lua);;所有文件 (*)")
        if not path:
            return
        if self._import_lua_file(path):
            self._set_footer("Lua 宏已转换并加入曲谱库")

    def _import_lua_file(self, path: str) -> bool:
        """
        转换预览 -> 入库。返回 True 表示成功入库（用户点「加入曲谱库」）。
        转换发生在主线程，但纯正则处理 100KB 级脚本仅需几十毫秒，不会卡界面。
        """
        from .lua_preview_dialog import preview_lua

        try:
            accepted = preview_lua(self, path, speed=self.cfg.rate)
        except Exception as exc:  # noqa: BLE001 - 预览异常不该拖垮主界面
            log.exception("Lua 转换预览失败")
            QMessageBox.critical(self, "Lua 转换失败", f"{os.path.basename(path)}：{exc}")
            return False
        if not accepted:
            return False

        stored = self._persist_user_score(path)
        if stored in self.cfg.library:
            self._set_footer("该 Lua 宏已在曲谱库中")
            return True
        try:
            score = load_score(stored, auto_fold=self.chk_fold.isChecked())
        except ScoreError as exc:
            QMessageBox.warning(self, "Lua 转换失败", f"{os.path.basename(path)}：{exc}")
            return False

        self._scores[stored] = score
        self.cfg.library.append(stored)
        self._append_row(stored)
        self.badge_count.setText(f"{self.table.rowCount()} 首")
        self.table.scrollToBottom()
        self.table.selectRow(self.table.rowCount() - 1)
        self.libraryChanged.emit()
        self._set_footer(f"已转换并入库：{score.name}（{score.playable_count} 音符）")
        self._save_quietly()
        return True

    def _on_delete(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedItems()}, reverse=True)
        if not rows:
            QMessageBox.information(self, "删除曲谱", "请先选中要删除的曲谱（可多选）。")
            return
        names = []
        for row in rows:
            cell = self.table.item(row, 0)
            if not cell:
                continue
            path = cell.data(Qt.UserRole)
            names.append(os.path.basename(path))
            if path in self.cfg.library:
                self.cfg.library.remove(path)
            self._scores.pop(path, None)
            self.table.removeRow(row)
        self.badge_count.setText(f"{self.table.rowCount()} 首")
        self._on_selection_changed()
        self.libraryChanged.emit()
        self._set_footer(f"已从曲谱库移除 {len(names)} 首（不会删除磁盘文件）")
        self._save_quietly()

    def _select_all(self) -> None:
        self.table.selectAll()

    def _clear_library(self) -> None:
        if not self.table.rowCount():
            return
        ret = QMessageBox.question(self, "清空曲谱库",
                                   "确认清空曲谱库列表？\n（只影响列表，不会删除磁盘上的曲谱文件）",
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        self.cfg.library.clear()
        self._scores.clear()
        self.table.setRowCount(0)
        self.badge_count.setText("0 首")
        self._on_selection_changed()
        self.libraryChanged.emit()
        self._save_quietly()

    def _export_config(self) -> None:
        self.collect_config()
        path, _ = QFileDialog.getSaveFileName(
            self, "导出配置", os.path.join(os.path.expanduser("~"), "DeltaHarmonica-配置.json"),
            "JSON 配置 (*.json)")
        if not path:
            return
        try:
            save_config(self.cfg)
            shutil.copyfile(config_path(), path)
            self._set_footer(f"配置已导出：{path}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "导出失败", str(exc))

    def _on_selection_changed(self) -> None:
        path = self.current_score_path()
        if not path:
            self.lbl_detail.setText("尚未选择曲谱")
            return
        score = self._scores.get(path)
        if not score:
            self.lbl_detail.setText(f"{os.path.basename(path)}：解析失败，建议删除后重新导入")
            return
        pitches = [n.pitch for n in score.notes if n.pitch is not None]
        rng = ""
        if pitches:
            rng = f" · 音域 {keymap.midi_to_name(min(pitches))}~{keymap.midi_to_name(max(pitches))}"
        extra = ""
        if score.unmapped_count:
            extra = f" · {score.unmapped_count} 个音符超域"
        self.lbl_detail.setText(
            f"已选择：{score.name} · {score.fmt} · {score.playable_count} 音符 · "
            f"{_fmt_time(score.duration)}{rng}{extra}")

    def _show_score_detail(self) -> None:
        path = self.current_score_path()
        if not path:
            return
        score = self._scores.get(path)
        if not score:
            return
        lines = [f"格式：{score.fmt}", f"音符：{score.playable_count}（共 {score.note_count} 段）",
                 f"时长：{_fmt_time(score.duration)}", ""]
        preview = [n for n in score.notes[:16]]
        lines.append("前 16 个音符指法：")
        for n in preview:
            lines.append(f"  {n.t:6.2f}s  {n.label}")
        if score.warnings:
            lines.append("")
            lines.append("解析提示：")
            lines.extend(f"  · {w}" for w in score.warnings)
        QMessageBox.information(self, f"曲谱预览 · {score.name}", "\n".join(lines))

    # ==================================================================
    # 热键校验
    # ==================================================================
    def _on_recording_changed(self, recording: bool) -> None:
        if recording:
            self.lbl_hotkey_state.setText("录制中：按下想要的组合键（Esc 取消 / Backspace 清空）")
            self.lbl_hotkey_state.setStyleSheet(f"color:{get_theme().accent};")

    def _on_hotkey_changed(self, _text: str = "") -> None:
        self._validate_hotkeys()
        self._save_quietly()
        self.hotkeyChanged.emit()

    def _validate_hotkeys(self) -> tuple[bool, Dict[str, str]]:
        """返回 (是否全部可用, {动作: 错误})，并同步界面提示"""
        errors: Dict[str, str] = {}
        hints: List[str] = []
        seen: Dict[str, str] = {}

        for action in ACTION_ORDER:
            text = self._hotkey_edits[action].binding
            if not text:
                errors[action] = "热键为空"
                continue
            ok, msg = validate_binding(text)
            if not ok:
                errors[action] = msg
                continue
            try:
                key_sig = "%d-%d" % parse_binding(text)
            except HotkeyError as exc:
                errors[action] = str(exc)
                continue
            if key_sig in seen:
                errors[action] = f"与「{ACTION_LABELS[seen[key_sig]]}」重复"
                hints.append(f"{text} 被「{ACTION_LABELS[seen[key_sig]]}」与「{ACTION_LABELS[action]}」同时占用")
            else:
                seen[key_sig] = action
            fixed_ok, fixed_msg = probe_registration(text)
            if not fixed_ok:
                # 被占用只提醒、不拦启动：该热键先空着，仍可鼠标点击控制台
                hints.append(f"{fixed_msg}（仅提醒，仍可启动）")
                continue
            if msg:
                hints.append(msg)

        if errors:
            self.lbl_hotkey_state.setText("热键问题：" + "；".join(errors.values()))
            self.lbl_hotkey_state.setStyleSheet(f"color:{get_theme().danger};")
            self.btn_start.setEnabled(False)
        elif hints:
            self.lbl_hotkey_state.setText("热键提醒：" + "；".join(hints))
            self.lbl_hotkey_state.setStyleSheet(f"color:{get_theme().warn};")
            self.btn_start.setEnabled(True)
        else:
            self.lbl_hotkey_state.setText("热键就绪：点击输入框可直接按物理键录制，建议 Ctrl+Alt 组合或鼠标侧键")
            self.lbl_hotkey_state.setStyleSheet(f"color:{get_theme().ok};")
            self.btn_start.setEnabled(True)
        return (not errors), errors

    # ==================================================================
    # 启动
    # ==================================================================
    def _on_start(self) -> None:
        ok, errors = self._validate_hotkeys()
        if not ok:
            QMessageBox.warning(self, "热键配置有误",
                                "请先修正以下热键后再启动：\n\n" + "\n".join(errors.values()))
            return

        if not self.cfg.library:
            QMessageBox.warning(self, "曲谱库为空",
                                "请先通过【导入曲谱】添加至少一首曲谱（.mid/.json/.txt）。")
            return

        cfg = self.collect_config()
        if cfg.jitter_min_ms > cfg.jitter_max_ms:
            cfg.jitter_min_ms, cfg.jitter_max_ms = cfg.jitter_max_ms, cfg.jitter_min_ms
        try:
            save_config(cfg)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "配置保存失败", f"{exc}\n\n程序仍会使用当前设置启动。")

        self.startRequested.emit(cfg)

    def _save_quietly(self) -> None:
        if self._loading:
            return
        try:
            save_config(self.collect_config())
        except Exception:  # noqa: BLE001
            log.exception("静默保存配置失败")

    # ==================================================================
    def refresh_hotkeys_from_config(self) -> None:
        for action, edit in self._hotkey_edits.items():
            edit.set_binding(getattr(self.cfg, ACTION_FIELDS[action]))
        self._validate_hotkeys()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        try:
            save_config(self.collect_config())
        except Exception:  # noqa: BLE001
            log.exception("关闭时保存配置失败")
        super().closeEvent(event)
