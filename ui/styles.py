"""
视觉主题：单一亮色主题（中性白底 + 纯白卡片 + 墨黑文字 + 钴蓝强调）。

设计定调（一次定死，不做双主题）：
    目的   游戏前 30 秒内完成"选谱 → 调速率 → 开弹"，所有信息一眼可达
    调性   Modern-neutral：大面积留白、发丝级描边、只有交互才上色
    记忆点 墨黑 Logo 方块 + 钴蓝主按钮 + 等宽数字 + 极轻的悬停灰

约束：
    - 颜色全部集中在 Theme 数据类，QSS 用 %TOKEN% 占位渲染，
      避免 str.format 与 QSS 大量花括号打架。
    - 不引入图片资源（除 assets/ui 下少量箭头/勾选位图），其余靠 QPainter。
    - 只保留亮色：深色会让人在白天看不清，也把界面拉回"黑白灰"。
    - 不再用暖砂纸底与黄铜色：那套配色在 2026 年的屏幕上显得旧。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, fields
from typing import Dict, Tuple

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

Rgba = Tuple[int, int, int, int]

DEFAULT_THEME = "light"


@dataclass(frozen=True)
class Theme:
    """一套完整配色（字符串给 QSS，元组给 QPainter）"""

    key: str
    label: str
    hint: str

    # 基础表面
    bg: str                 # 应用底色（中性浅灰）
    card: str               # 卡片（纯白）
    card_hi: str            # 卡片内浮层 / 按钮底
    field: str              # 输入框
    border: str             # 常规描边（发丝线）
    border_hi: str          # 悬停描边

    # 文字
    text: str
    muted: str
    dim: str
    title: str
    card_title: str

    # 品牌色（墨黑承载身份，钴蓝只做交互）
    logo_text: str
    logo_g1: str
    logo_g2: str
    accent: str
    accent_dark: str
    accent_soft: str
    accent_bd: str
    accent_contrast: str

    # 次强调（中性，只用于分组标题与弱化按钮）
    accent2: str
    accent2_soft: str
    accent2_bd: str

    # 主按钮
    primary_text: str
    primary_hover_g1: str
    primary_hover_g2: str

    # 语义色
    ok: str
    ok_bg: str
    ok_bd: str
    warn: str
    warn_bg: str
    warn_bd: str
    danger: str
    danger_bg: str
    danger_bd: str

    # 交互态
    hover_bg: str
    press_bg: str
    sel_bg: str
    sel_text: str
    table_line: str
    scroll: str
    slider_groove: str
    slider_handle: str
    slider_handle_hi: str

    # 控制台（白色玻璃板）
    float_top: Rgba
    float_bottom: Rgba
    float_border: Rgba
    float_edge: Rgba
    float_combo_bg: str
    float_btn_bg: str
    float_btn_press: str
    float_btn_hover_text: str
    float_play_bg: str
    float_play_bd: str
    float_play_text: str
    float_play_hover: str
    float_stop_bg: str
    float_stop_bd: str
    float_stop_text: str
    float_stop_hover: str
    float_grip: str
    float_title: str
    float_progress_bg: str
    float_sel_bg: str

    # ------------------------------------------------------------------
    def tokens(self) -> Dict[str, str]:
        """把字段转成 %TOKEN% 表：字符串原样，RGBA 元组转 CSS rgba()"""
        out: Dict[str, str] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, str):
                out[f.name.upper()] = value
            elif isinstance(value, tuple):
                out[f.name.upper()] = "rgba(%d, %d, %d, %d)" % value
        return out


# --- 亮色主题（唯一） ------------------------------------------------------
LIGHT = Theme(
    key="light",
    label="亮色",
    hint="白卡 + 中性灰底 + 钴蓝交互，白天与明亮房间都清楚",
    bg="#F5F6F8",
    card="#FFFFFF",
    card_hi="#F7F8FA",
    field="#FFFFFF",
    border="#E7E9EE",
    border_hi="#D3D8E0",
    text="#14161A",
    muted="#69707D",
    dim="#A6ACB8",
    title="#0B0D10",
    card_title="#1A1D23",
    logo_text="#FFFFFF",
    logo_g1="#262B33",
    logo_g2="#0E1116",
    accent="#2F6BFF",
    accent_dark="#1F4ED8",
    accent_soft="rgba(47, 107, 255, 16)",
    accent_bd="rgba(47, 107, 255, 62)",
    accent_contrast="#FFFFFF",
    accent2="#69707D",
    accent2_soft="rgba(20, 22, 26, 10)",
    accent2_bd="rgba(20, 22, 26, 46)",
    primary_text="#FFFFFF",
    primary_hover_g1="#4A7DFF",
    primary_hover_g2="#2457E6",
    ok="#0E9F6E",
    ok_bg="rgba(14, 159, 110, 16)",
    ok_bd="rgba(14, 159, 110, 78)",
    warn="#B45309",
    warn_bg="rgba(180, 83, 9, 18)",
    warn_bd="rgba(180, 83, 9, 72)",
    danger="#DC2626",
    danger_bg="rgba(220, 38, 38, 16)",
    danger_bd="rgba(220, 38, 38, 72)",
    hover_bg="#F2F4F8",
    press_bg="#E9ECF2",
    sel_bg="rgba(47, 107, 255, 28)",
    sel_text="#12306E",
    table_line="rgba(231, 233, 238, 210)",
    scroll="#D5DAE3",
    slider_groove="#E8EBF0",
    slider_handle="#FFFFFF",
    slider_handle_hi="#FFFFFF",
    float_top=(252, 253, 254, 246),
    float_bottom=(255, 255, 255, 242),
    float_border=(47, 107, 255, 72),
    float_edge=(255, 255, 255, 220),
    float_combo_bg="rgba(255, 255, 255, 238)",
    float_btn_bg="rgba(247, 248, 250, 242)",
    float_btn_press="rgba(47, 107, 255, 36)",
    float_btn_hover_text="#1F4ED8",
    float_play_bg="rgba(47, 107, 255, 26)",
    float_play_bd="rgba(47, 107, 255, 110)",
    float_play_text="#1F4ED8",
    float_play_hover="rgba(47, 107, 255, 46)",
    float_stop_bg="rgba(220, 38, 38, 20)",
    float_stop_bd="rgba(220, 38, 38, 88)",
    float_stop_text="#B91C1C",
    float_stop_hover="rgba(220, 38, 38, 42)",
    float_grip="#9AA1AD",
    float_title="#14161A",
    float_progress_bg="rgba(20, 22, 26, 32)",
    float_sel_bg="rgba(47, 107, 255, 28)",
)

THEMES: Dict[str, Theme] = {"light": LIGHT}
THEME_ORDER = ("light",)

_current: Theme = THEMES[DEFAULT_THEME]


def get_theme() -> Theme:
    """当前生效的主题（供需要动态取色的代码使用）"""
    return _current


def set_theme(name: str) -> Theme:
    """只保留亮色；旧配置里的 dark 会被静默收回到 light"""
    global _current
    _current = THEMES.get(str(name).lower(), LIGHT)
    return _current


def theme_choices() -> list[tuple[str, str]]:
    """给下拉框的 [(key, 显示名)]（现在只有一个）"""
    return [(k, THEMES[k].label) for k in THEME_ORDER]


# ==========================================================================
# QSS 模板（%TOKEN% 由 Theme.tokens() 填充）
# ==========================================================================
MAIN_QSS_TEMPLATE = """
* {
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI";
    outline: none;
}
QWidget {
    color: %TEXT%;
    font-size: 12px;
}
QMainWindow, QWidget#Root {
    background: %BG%;
}
QFrame#Card {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-radius: 12px;
}
QFrame#CardAccent {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-left: 2px solid %ACCENT%;
    border-radius: 12px;
}
QFrame#Divider {
    background: %BORDER%;
    max-height: 1px;
    border: none;
}
QFrame#FreeBar {
    background: %ACCENT_SOFT%;
    border: 1px solid %ACCENT_BD%;
    border-radius: 10px;
}
QLabel#FreeTag {
    background: %ACCENT%;
    color: #FFFFFF;
    border-radius: 7px;
    padding: 1px 9px;
    font-size: 11px;
    font-weight: 700;
}
QLabel#FreeText {
    color: %TEXT%;
    font-size: 12px;
}
QLabel#Title {
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 0.5px;
    color: %TITLE%;
}
QLabel#Subtitle {
    color: %DIM%;
    font-size: 9px;
    letter-spacing: 2px;
}
QLabel#Logo {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 %LOGO_G1%, stop:1 %LOGO_G2%);
    color: %LOGO_TEXT%;
    border-radius: 10px;
    font-size: 20px;
    font-weight: 700;
}
QLabel#CardTitle {
    font-size: 13px;
    font-weight: 700;
    color: %CARD_TITLE%;
}
QLabel#GroupTitle {
    font-size: 11px;
    font-weight: 700;
    color: %MUTED%;
    letter-spacing: 1.4px;
}
QLabel#Hint, QLabel#Muted {
    color: %MUTED%;
    font-size: 11px;
}
QLabel#Mono {
    font-family: "Consolas", "Cascadia Mono", monospace;
    color: %MUTED%;
    font-size: 11px;
}
QLabel#Badge {
    background: %CARD_HI%;
    border: 1px solid %BORDER%;
    border-radius: 10px;
    color: %MUTED%;
    padding: 2px 8px;
}
QLabel#StatusPill {
    border-radius: 11px;
    padding: 4px 12px;
    font-size: 11px;
    border: 1px solid %BORDER%;
    background: %CARD%;
    color: %MUTED%;
}
QLabel#StatusPill[tone="ok"] {
    color: %OK%;
    border-color: %OK_BD%;
    background: %OK_BG%;
}
QLabel#StatusPill[tone="warn"] {
    color: %WARN%;
    border-color: %WARN_BD%;
    background: %WARN_BG%;
}
QLabel#StatusPill[tone="bad"] {
    color: %DANGER%;
    border-color: %DANGER_BD%;
    background: %DANGER_BG%;
}

/* ---- 表格 ---- */
QTableWidget {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-radius: 10px;
    gridline-color: transparent;
    selection-background-color: %SEL_BG%;
    selection-color: %SEL_TEXT%;
    alternate-background-color: %CARD_HI%;
}
QTableWidget::item {
    padding: 7px 8px;
    border-bottom: 1px solid %TABLE_LINE%;
}
QTableWidget::item:hover {
    background: %HOVER_BG%;
}
QHeaderView::section {
    background: %CARD%;
    color: %MUTED%;
    border: none;
    border-bottom: 1px solid %BORDER%;
    padding: 8px 8px;
    font-size: 11px;
    font-weight: 700;
}
QTableCornerButton::section {
    background: %CARD%;
    border: none;
}

/* ---- 按钮 ---- */
QPushButton {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-radius: 8px;
    padding: 7px 14px;
    color: %TEXT%;
    font-size: 12px;
}
QPushButton:hover {
    border-color: %BORDER_HI%;
    background: %HOVER_BG%;
}
QPushButton:pressed {
    background: %PRESS_BG%;
}
QPushButton:disabled {
    color: %DIM%;
    border-color: %BORDER%;
    background: %CARD_HI%;
}
QPushButton#Primary {
    background: %ACCENT%;
    color: %PRIMARY_TEXT%;
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 1px;
    border: none;
    border-radius: 9px;
    padding: 11px 24px;
}
QPushButton#Primary:hover {
    background: %PRIMARY_HOVER_G1%;
}
QPushButton#Primary:pressed {
    background: %ACCENT_DARK%;
}
QPushButton#Primary:disabled {
    background: %CARD_HI%;
    color: %DIM%;
    border: 1px solid %BORDER%;
}
QPushButton#Ghost {
    background: transparent;
    border: 1px solid transparent;
    color: %MUTED%;
    padding: 6px 10px;
}
QPushButton#Ghost:hover {
    color: %TEXT%;
    background: %CARD_HI%;
    border-color: %BORDER%;
}
/* 「关于」按钮：故意做成全界面唯一带描边的入口 */
QPushButton#AboutBtn {
    background: %CARD%;
    border: 1px solid %ACCENT%;
    color: %ACCENT%;
    font-weight: 700;
    letter-spacing: 0.5px;
    border-radius: 8px;
    padding: 7px 16px;
}
QPushButton#AboutBtn:hover {
    background: %ACCENT%;
    color: %PRIMARY_TEXT%;
    border-color: %ACCENT%;
}
QPushButton#TutorialBtn {
    background: %CARD%;
    border: 1px solid %BORDER%;
    color: %TEXT%;
    font-weight: 700;
    border-radius: 8px;
    padding: 7px 16px;
}
QPushButton#TutorialBtn:hover {
    background: %TEXT%;
    border-color: %TEXT%;
    color: %CARD%;
}
QPushButton#FeedbackBtn {
    background: %CARD%;
    border: 1px solid %BORDER%;
    color: %MUTED%;
    border-radius: 8px;
    padding: 7px 14px;
}
QPushButton#FeedbackBtn:hover {
    color: %ACCENT%;
    border-color: %ACCENT%;
    background: %ACCENT_SOFT%;
}
QToolButton {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-radius: 7px;
    padding: 4px 6px;
    color: %MUTED%;
}
QToolButton:hover {
    color: %TEXT%;
    border-color: %BORDER_HI%;
    background: %HOVER_BG%;
}
QToolButton#Preset {
    background: transparent;
    border: 1px solid transparent;
    color: %DIM%;
    padding: 0px;
    font-size: 12px;
}
QToolButton#Preset:hover {
    color: %TEXT%;
    border-color: %BORDER%;
    background: %HOVER_BG%;
}
QToolButton::menu-indicator { image: none; width: 0px; }

/* ---- 输入控件 ---- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: %FIELD%;
    border: 1px solid %BORDER%;
    border-radius: 8px;
    padding: 5px 8px;
    color: %TEXT%;
    selection-background-color: %ACCENT%;
    selection-color: %ACCENT_CONTRAST%;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {
    border-color: %BORDER_HI%;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border-color: %ACCENT%;
}
QLineEdit[recording="true"] {
    border: 1px solid %ACCENT%;
    background: %ACCENT_SOFT%;
    color: %ACCENT_DARK%;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox::down-arrow {
    image: %ARROW_DOWN%;
    width: 9px; height: 6px;
}
QComboBox QAbstractItemView {
    background: %CARD%;
    border: 1px solid %BORDER_HI%;
    border-radius: 8px;
    selection-background-color: %SEL_BG%;
    selection-color: %SEL_TEXT%;
    padding: 4px;
    outline: none;
}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    width: 16px;
    background: transparent;
    border: none;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: %ARROW_UP%;
    width: 9px; height: 6px;
}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: %ARROW_DOWN%;
    width: 9px; height: 6px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: %HOVER_BG%;
}

/* ---- 滑块 ---- */
QSlider::groove:horizontal {
    height: 4px;
    background: %SLIDER_GROOVE%;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: %ACCENT%;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: %SLIDER_HANDLE%;
    border: 2px solid %ACCENT%;
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 7px;
}
QSlider::handle:horizontal:hover {
    background: %SLIDER_HANDLE_HI%;
    border-color: %ACCENT_DARK%;
}

/* ---- 勾选框 ---- */
QCheckBox {
    spacing: 8px;
    color: %TEXT%;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid %BORDER_HI%;
    background: %FIELD%;
}
QCheckBox::indicator:checked {
    background: %ACCENT%;
    border-color: %ACCENT%;
    image: %CHECK%;
}
QCheckBox::indicator:hover {
    border-color: %ACCENT%;
}

/* ---- 列表（教程/关于/控制台曲目） ---- */
QListWidget {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-radius: 10px;
    padding: 4px;
    outline: none;
}
QListWidget::item {
    padding: 6px 8px;
    border-radius: 6px;
    color: %TEXT%;
}
QListWidget::item:hover {
    background: %HOVER_BG%;
}
QListWidget::item:selected {
    background: %SEL_BG%;
    color: %SEL_TEXT%;
}

/* ---- 滚动条 ---- */
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: %SCROLL%;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover { background: %BORDER_HI%; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { height: 10px; background: transparent; }
QScrollBar::handle:horizontal { background: %SCROLL%; border-radius: 4px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

/* ---- 菜单 ---- */
QMenu {
    background: %CARD%;
    border: 1px solid %BORDER_HI%;
    border-radius: 9px;
    padding: 5px;
}
QMenu::item {
    padding: 7px 22px 7px 14px;
    border-radius: 6px;
    color: %TEXT%;
}
QMenu::item:selected {
    background: %SEL_BG%;
    color: %SEL_TEXT%;
}
QMenu::separator {
    height: 1px;
    background: %BORDER%;
    margin: 5px 8px;
}

/* ---- 提示气泡 / 对话框 ---- */
QToolTip {
    background: %TEXT%;
    color: %CARD%;
    border: none;
    border-radius: 6px;
    padding: 5px 8px;
}
QMessageBox { background: %CARD%; }
QMessageBox QLabel { color: %TEXT%; }
QDialog { background: %CARD%; }
QTextBrowser {
    background: %CARD%;
    border: 1px solid %BORDER%;
    border-radius: 10px;
    color: %TEXT%;
    padding: 8px;
}
"""


# --- 控制台专用样式（白色玻璃 + 更大的点击区） ------------------------------
FLOATING_QSS_TEMPLATE = """
* {
    font-family: "Microsoft YaHei UI", "Segoe UI";
}
QWidget { color: %TEXT%; font-size: 11px; }
QWidget#FloatRoot { background: transparent; }
QLabel#FxTitle {
    color: %FLOAT_TITLE%;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.5px;
}
QLabel#FxStatus {
    color: %MUTED%;
    font-size: 11px;
}
QLabel#FxNote {
    color: %ACCENT%;
    font-size: 11px;
    font-weight: 700;
}
QLabel#FxSection {
    color: %DIM%;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1.4px;
}
QLabel#FxKey {
    color: %TEXT%;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 11px;
}
QLabel#FxHint {
    color: %ACCENT%;
    font-size: 12px;
    font-weight: 700;
}
QPushButton {
    background: %FLOAT_BTN_BG%;
    border: 1px solid %BORDER%;
    border-radius: 7px;
    color: %TEXT%;
    font-size: 12px;
    padding: 2px 6px;
}
QPushButton:hover { border-color: %BORDER_HI%; background: %CARD%; color: %FLOAT_BTN_HOVER_TEXT%; }
QPushButton:pressed { background: %FLOAT_BTN_PRESS%; }
QPushButton:disabled { color: %DIM%; border-color: %BORDER%; }
QPushButton#FxPage {
    background: transparent;
    border: 1px solid %BORDER%;
    color: %MUTED%;
    font-size: 11px;
    padding: 0px;
}
QPushButton#FxPage:hover { color: %TEXT%; border-color: %BORDER_HI%; background: %CARD%; }
QPushButton#FxPage:disabled { color: %DIM%; border-color: %BORDER%; }
QPushButton#FxStop {
    background: %CARD%;
    border: 1px solid %DANGER_BD%;
    color: %FLOAT_STOP_TEXT%;
    font-weight: 600;
}
QPushButton#FxStop:hover { background: %FLOAT_STOP_HOVER%; border-color: %DANGER%; }
QPushButton#FxGrip {
    background: transparent;
    border: none;
    color: %FLOAT_GRIP%;
    font-size: 11px;
    padding: 0px;
}
QPushButton#FxGrip:hover { color: %ACCENT%; }
QListWidget {
    background: %FLOAT_COMBO_BG%;
    border: 1px solid %BORDER%;
    border-radius: 9px;
    padding: 3px;
    outline: none;
    font-size: 12px;
}
QListWidget::item {
    padding: 4px 7px;
    border-radius: 6px;
    color: %TEXT%;
}
QListWidget::item:hover { background: %HOVER_BG%; }
QListWidget::item:selected {
    background: %FLOAT_SEL_BG%;
    color: %SEL_TEXT%;
}
QProgressBar {
    background: %FLOAT_PROGRESS_BG%;
    border: none;
    border-radius: 2px;
    height: 4px;
}
QProgressBar::chunk {
    background: %ACCENT%;
    border-radius: 2px;
}
"""

_TOKEN_RE = re.compile(r"%([A-Z0-9_]+)%")


def _asset_url(filename: str) -> str:
    """把 assets/ui 下的图片转成 QSS 可用的 url()（找不到时退化为 none）"""
    try:
        from core.paths import assets_dir

        path = os.path.join(assets_dir(), "ui", filename)
        if os.path.isfile(path):
            return 'url("%s")' % path.replace("\\", "/")
    except Exception:  # noqa: BLE001  资源缺失不该让界面起不来
        pass
    return "none"


def _render(template: str, theme: Theme) -> str:
    tokens = theme.tokens()
    tokens.setdefault("ARROW_UP", _asset_url("arrow_up.png"))
    tokens.setdefault("CHECK", _asset_url("check.png"))
    tokens.setdefault("ARROW_DOWN", _asset_url("arrow_down.png"))

    def _sub(match: "re.Match[str]") -> str:
        name = match.group(1)
        try:
            return tokens[name]
        except KeyError as exc:  # 模板写错时立刻暴露，而不是渲染成灰色控件
            raise KeyError(f"QSS 模板里的占位符 %{name}% 在主题 {theme.key} 中没有对应字段") from exc

    return _TOKEN_RE.sub(_sub, template)


def main_qss(name: str | None = None) -> str:
    return _render(MAIN_QSS_TEMPLATE, THEMES.get((name or _current.key).lower(), _current))


def floating_qss(name: str | None = None) -> str:
    return _render(FLOATING_QSS_TEMPLATE, THEMES.get((name or _current.key).lower(), _current))


def build_palette(theme: Theme) -> QPalette:
    """Fusion 调色板：避免系统主题把控件染回系统色"""
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(theme.bg))
    pal.setColor(QPalette.WindowText, QColor(theme.text))
    pal.setColor(QPalette.Base, QColor(theme.field))
    pal.setColor(QPalette.AlternateBase, QColor(theme.card_hi))
    pal.setColor(QPalette.Text, QColor(theme.text))
    pal.setColor(QPalette.Button, QColor(theme.card_hi))
    pal.setColor(QPalette.ButtonText, QColor(theme.text))
    pal.setColor(QPalette.Highlight, QColor(theme.accent))
    pal.setColor(QPalette.HighlightedText, QColor(theme.accent_contrast))
    pal.setColor(QPalette.ToolTipBase, QColor(theme.text))
    pal.setColor(QPalette.ToolTipText, QColor(theme.card))
    pal.setColor(QPalette.PlaceholderText, QColor(theme.dim))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(theme.dim))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(theme.dim))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(theme.dim))
    return pal


def apply_theme(app: QApplication, name: str | None = None) -> Theme:
    """切换全局主题：设置当前主题 + Fusion 调色板 + 全局 QSS"""
    theme = set_theme(name or _current.key)
    app.setStyle("Fusion")
    app.setPalette(build_palette(theme))
    app.setStyleSheet(main_qss(theme.key))
    return theme
