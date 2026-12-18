"""
两个独立页面：使用教程（TutorialDialog）与关于（AboutDialog）。

两者都用全局 QSS，不再单独写内联样式；只有二维码卡片需要一点
"实体卡片"质感，用 QLabel 的 border + 白底实现。
"""

from __future__ import annotations

import os
import webbrowser

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from core import license as lic
from core.hotkeys import ACTION_FIELDS, ACTION_LABELS, ACTION_ORDER
from core.paths import assets_dir

from .styles import get_theme
from .widgets import Card, GroupTitle, HLine


def _open(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass


# ==========================================================================
# 使用教程
# ==========================================================================
STEPS = [
    ("01", "装好输入驱动",
     "安装包会自动装 Interception 内核驱动，装完必须重启一次电脑才会加载。\n"
     "驱动是机器级的：这台电脑装过一次就长期有效，换电脑才需要重装。\n"
     "主界面右上角的状态条会实时告诉你驱动是否就绪。"),
    ("02", "导入曲谱",
     "点【导入曲谱】可多选 .mid / .midi / .json / .txt；\n"
     "社区下载的罗技 .lua 宏先点【Lua 转换】看预览，逐条核对简谱后再入库。\n"
     "双击任意曲谱可以看音域与指法预览，超域音符会自动八度折叠。"),
    ("03", "调速率与热键",
     "播放速率 0.5x–2.0x，只改节奏不改音高；长音上限控制按住时长。\n"
     "四个全局热键按你习惯改，冲突时会当场提示，改完自动记住。"),
    ("04", "启动演奏器",
     "点右下角【启动演奏器】，主界面隐藏、控制台出现在桌面左上角。\n"
     "控制台占任务栏、也能 Alt+Tab 切过去；切过去时鼠标会自动归位到窗口中间。\n"
     "默认勾着「演奏时自动收起控制台」——一开弹，画面就完整让给游戏；收起延迟可在主界面调。"),
    ("05", "回游戏开弹",
     "回到游戏、手持口琴，按【播放 / 暂停】热键开始；到设定延迟后（默认 0.9 秒）控制台自动收起。\n"
     "控制台不提供播放按钮——演奏键必须从游戏里按下，否则按键会打在控制台上。\n"
     "暂停、按停止或演奏自然结束时控制台自动弹回；中途想隐藏或唤出，按老板键。\n"
     "主界面开着时，同一个老板键也能隐藏 / 恢复主界面（还可从托盘图标恢复）。"),
]

FAQ = [
    ("按了播放但游戏没声音",
     "① 驱动没装或装了没重启；② 游戏不在前台（口琴只在前台响应按键）；"
     "③ 游戏里的输入法 / 聊天框抢了焦点。先点【键位自检】确认驱动链路。"),
    ("停止后某个键一直按住",
     "程序在停止、异常、紧急终止时都会无条件抬起 8 个音阶键与 3 个鼠标键。"
     "若仍卡住，按一次【紧急终止】热键，它不做任何判断直接全清。"),
    ("弹起来后控制台不见了",
     "正常现象：默认「演奏时自动收起控制台」，把画面完整让给游戏（延迟可在主界面调，默认 0.9 秒）。\n"
     "暂停、停止或曲子弹完都会自己弹回；中途想隐藏或唤出，按一次老板键（默认 Ctrl+Alt+H）。"
     "老板键暂停后，再按【播放 / 暂停】热键会直接继续演奏并唤出控制台。"),
    ("主界面也想一键隐身",
     "主界面打开时老板键照样生效：按一次隐藏主界面，再按一次恢复；"
     "也可以点系统托盘里的图标恢复，右键托盘图标可退出程序。"),
    ("曲谱听着不对 / 跑调",
     "多半是 .lua 宏文件头的修饰键声明与游戏实测协议不一致。打开【Lua 转换】"
     "看日志里写的映射表，再对照站内简谱核对。"),
]


class TutorialDialog(QDialog):
    """使用教程：一条纵向流程 + 快捷键表 + FAQ"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("使用教程 · " + lic.APP_SHORT)
        self.resize(760, 780)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(22, 18, 22, 14)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        t = QLabel("使用教程")
        t.setObjectName("Title")
        s = QLabel("从装驱动到在游戏里弹出第一句，五分钟走完")
        s.setObjectName("Muted")
        title_box.addWidget(t)
        title_box.addWidget(s)
        head_lay.addLayout(title_box, 1)
        root.addWidget(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(22, 4, 22, 18)
        lay.setSpacing(10)

        for num, title, text in STEPS:
            lay.addWidget(self._step_card(num, title, text))

        lay.addWidget(HLine())

        lay.addWidget(GroupTitle("全局热键（可在主界面改）"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnMinimumWidth(0, 130)
        grid.setColumnMinimumWidth(1, 110)
        grid.setColumnStretch(2, 1)
        heads = ("功能", "默认键", "说明")
        for col, text in enumerate(heads):
            lab = QLabel(text)
            lab.setObjectName("Muted")
            grid.addWidget(lab, 0, col)
        notes = {
            "toggle": "开始 / 暂停 / 继续（演奏中只认这个键）",
            "stop": "停止并回到主界面",
            "boss": "老板键：隐藏或唤出控制台，可设为同时暂停演奏",
            "panic": "紧急终止：立刻停线程并无条件抬起所有按键",
        }
        self._hotkey_rows = []
        for row, action in enumerate(ACTION_ORDER, start=1):
            name = QLabel(ACTION_LABELS.get(action, action))
            name.setMinimumWidth(120)
            key = QLabel("—")
            key.setObjectName("Mono")
            desc = QLabel(notes.get(action, ""))
            desc.setObjectName("Muted")
            desc.setWordWrap(True)
            grid.addWidget(name, row, 0)
            grid.addWidget(key, row, 1)
            grid.addWidget(desc, row, 2)
            self._hotkey_rows.append((key, action))
        lay.addLayout(grid)
        self._fill_hotkeys()

        lay.addWidget(HLine())
        lay.addWidget(GroupTitle("常见问题"))
        for q, a in FAQ:
            qa = QVBoxLayout()
            qa.setSpacing(2)
            ql = QLabel("Q  " + q)
            ql.setObjectName("CardTitle")
            al = QLabel(a)
            al.setObjectName("Muted")
            al.setWordWrap(True)
            qa.addWidget(ql)
            qa.addWidget(al)
            box = QWidget()
            box.setLayout(qa)
            lay.addWidget(box)

        lay.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.setContentsMargins(22, 10, 22, 16)
        foot.addStretch(1)
        close = QPushButton("知道了")
        close.setObjectName("Primary")
        close.setFixedWidth(120)
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        root.addLayout(foot)

    def _fill_hotkeys(self) -> None:
        """从配置里读当前热键，展示真实的键位而不是写死的默认值"""
        cfg = None
        try:
            from core.config import load_config

            cfg = load_config()
        except Exception:  # noqa: BLE001
            cfg = None
        for label, action in getattr(self, "_hotkey_rows", []):
            text = ""
            if cfg is not None:
                text = str(getattr(cfg, ACTION_FIELDS.get(action, ""), "") or "")
            label.setText(text or "未设置")

    def _step_card(self, num: str, title: str, text: str) -> Card:
        card = Card()
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(14)
        badge = QLabel(num)
        badge.setObjectName("Logo")
        badge.setFixedSize(38, 38)
        badge.setAlignment(Qt.AlignCenter)
        row.addWidget(badge, 0, Qt.AlignTop)
        box = QVBoxLayout()
        box.setSpacing(3)
        tl = QLabel(title)
        tl.setObjectName("CardTitle")
        bl = QLabel(text)
        bl.setObjectName("Muted")
        bl.setWordWrap(True)
        box.addWidget(tl)
        box.addWidget(bl)
        row.addLayout(box, 1)
        return card


# ==========================================================================
# 关于
# ==========================================================================
SPONSOR_TEXT = (
    "这软件是纯为爱发电做的：没有激活码，没有付费版，也没有「高级功能」要解锁。\n"
    "赞助不会改变任何功能——你仍然什么都得不到。\n"
    "但我一定会把你的昵称写进首页致谢名单，并且更有动力继续修 bug、加新功能。\n"
    "只想让这东西活得久一点就扫一下；不想扫也完全没关系，用得开心就够了。"
)


class AboutDialog(QDialog):
    """关于：版本 / 标识 / 免费声明 / 赞助区 / 反馈入口"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("关于 · " + lic.APP_NAME)
        self.resize(720, 660)
        self._build()

    def _build(self) -> None:
        theme = get_theme()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 头部：图标 + 名称 + 版本
        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(24, 22, 24, 16)
        head_lay.setSpacing(16)

        from .icon import make_app_icon

        icon = QLabel()
        icon.setPixmap(make_app_icon().pixmap(56, 56))
        icon.setFixedSize(56, 56)
        head_lay.addWidget(icon, 0, Qt.AlignTop)

        box = QVBoxLayout()
        box.setSpacing(2)
        name = QLabel(lic.APP_NAME)
        name.setObjectName("Title")
        ver = QLabel(f"版本 {lic.APP_VERSION}   ·   免费软件")
        ver.setObjectName("Mono")
        box.addWidget(name)
        box.addWidget(ver)
        head_lay.addLayout(box, 1)
        root.addWidget(head)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background:{theme.border};")
        root.addWidget(line)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(24, 16, 24, 18)
        lay.setSpacing(12)

        # ---- 一句话说明
        intro = QLabel(
            "《三角洲行动》烽火地带的口琴自动演奏器：\n"
            "把曲谱翻译成游戏内按键，由内核驱动直接注入，不需要任何宏软件在后台跑。"
        )
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        # ---- 赞助区
        lay.addWidget(GroupTitle("赞助 · 让我把这件事做久一点"))
        qr_row = QHBoxLayout()
        qr_row.setSpacing(18)
        for title, filename, hint in (
            ("支付宝", "alipay.png", "扫我买包烟"),
            ("微信", "wechat.png", "扫我续个服务器"),
        ):
            qr_row.addWidget(self._qr_card(title, filename, hint), 1)
        lay.addLayout(qr_row)

        note = QLabel(SPONSOR_TEXT)
        note.setObjectName("Muted")
        note.setWordWrap(True)
        lay.addWidget(note)

        lay.addWidget(HLine())

        # ---- 链接
        lay.addWidget(GroupTitle("找到我"))
        links = QHBoxLayout()
        links.setSpacing(10)
        b1 = QPushButton("项目主页 / 使用教程")
        b1.setObjectName("TutorialBtn")
        b1.clicked.connect(lambda: _open(lic.BLOG_POST))
        links.addWidget(b1)
        b2 = QPushButton("反馈与建议")
        b2.setObjectName("FeedbackBtn")
        b2.clicked.connect(lambda: _open(lic.BLOG_POST + "#反馈"))
        links.addWidget(b2)
        links.addStretch(1)
        lay.addLayout(links)

        lay.addStretch(1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.setContentsMargins(24, 10, 24, 16)
        self.lbl_update = QLabel("")
        self.lbl_update.setObjectName("Hint")
        foot.addWidget(self.lbl_update, 1)
        check = QPushButton("检查更新")
        check.setObjectName("Ghost")
        check.clicked.connect(self._check_update)
        foot.addWidget(check)
        close = QPushButton("关闭")
        close.setObjectName("Primary")
        close.setFixedWidth(110)
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        root.addLayout(foot)

    def _qr_card(self, title: str, filename: str, hint: str) -> Card:
        card = Card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        name = QLabel(title)
        name.setObjectName("CardTitle")
        lay.addWidget(name, 0, Qt.AlignHCenter)

        holder = QLabel()
        holder.setFixedSize(178, 178)
        holder.setAlignment(Qt.AlignCenter)
        path = os.path.join(assets_dir(), "support", filename)
        pix = QPixmap(path) if os.path.isfile(path) else QPixmap()
        theme = get_theme()
        if pix.isNull():
            holder.setText("未找到\n" + filename)
            holder.setObjectName("Hint")
            holder.setStyleSheet(
                f"border:1px dashed {theme.border_hi}; border-radius:10px;")
        else:
            holder.setPixmap(pix.scaled(174, 174, Qt.KeepAspectRatio,
                                        Qt.SmoothTransformation))
            holder.setStyleSheet(
                f"background:#FFFFFF; border:1px solid {theme.border};"
                " border-radius:10px;")
        lay.addWidget(holder, 0, Qt.AlignHCenter)

        sub = QLabel(hint)
        sub.setObjectName("Muted")
        sub.setAlignment(Qt.AlignCenter)
        lay.addWidget(sub)
        return card

    def _check_update(self) -> None:
        self.lbl_update.setText("正在连接软件管理器…")
        self.repaint()
        info = lic.fetch_app_info(use_cache=False)
        if info is None:
            self.lbl_update.setText("连不上软件管理器，稍后再试（不影响使用）")
            return
        hint = info.update_hint()
        if hint:
            self.lbl_update.setText(hint)
        else:
            self.lbl_update.setText(f"已是最新版本（服务器登记 {info.version or lic.APP_VERSION}）")
