"""
《三角洲行动》守夜人 · 口琴自动演奏器 —— 程序入口

架构：
    core/    纯逻辑（键位映射、曲谱解析、内核注入、热键、配置）—— 不依赖 Qt
    engine/  演奏调度线程（只依赖 QtCore）
    ui/      主界面 / 悬浮窗 / 编排层（PySide6）
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import traceback

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox

from core.config import APP_NAME, app_dir, log_dir
from core import guard
from core import license as lic
from ui.controller import AppController
from ui.icon import make_app_icon
from ui.styles import apply_theme


#: 闸门轮询间隔（毫秒）：结论来自后台心跳，这里只负责把它捞出来处置
_LICENSE_TICK_MS = 2000


def setup_logging() -> str:
    path = os.path.join(log_dir(), "app.log")
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    handlers = [logging.FileHandler(path, encoding="utf-8")]
    # --windowed 打包后 sys.stdout 为 None，直接挂 StreamHandler 会反复报错
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format=fmt, handlers=handlers)
    logging.getLogger("PySide6").setLevel(logging.WARNING)
    return path


def _install_excepthook(log_path: str) -> None:
    """未捕获异常也写入日志文件，方便排查（无控制台运行时尤为重要）"""

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        logging.getLogger("crash").error("未捕获异常：\n%s", text)
        try:
            QMessageBox.critical(None, "程序异常", f"{exc}\n\n详细日志：{log_path}")
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = hook


def _set_app_user_model_id() -> None:
    """让任务栏使用应用自己的图标而不是 python.exe 的图标

    AppUserModelID 用固定的英文串，不跟中文品牌名走：中文 ID 在部分
    Windows 版本上会导致任务栏图标/固定项失效。
    """
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Local.DeltaHarmonica.Player")
    except Exception:  # noqa: BLE001
        pass


def _watch_license(app: QApplication) -> None:
    """盯首报结论，只在「被封禁 / 已下架 / 强制更新」时打断用户。

    UI 不等网络：窗口立刻出来，报到结果后到再处理。断网、超时、服务器
    故障一律当没连上——免费软件不该因为服务器抖一下就打不开。
    """

    # 常驻轮询，而不是只看启动那 20 秒：
    # 强制更新可能来自后面某一次心跳（30 分钟一次），只在启动窗口里检查
    # 会让「服务端改了版本号、客户端一直不退出」——这正是之前的漏洞。
    def tick() -> None:
        block = lic.take_block()
        if block is not None:
            _show_block(block, app)
            return
        QTimer.singleShot(_LICENSE_TICK_MS, tick)

    QTimer.singleShot(_LICENSE_TICK_MS, tick)


def _show_block(block: "lic.Verdict", app: QApplication) -> None:
    if block.code == "VERSION_MISMATCH":
        text = block.msg or f"发现新版本 {block.latest}，请更新后使用"
        box = QMessageBox(QMessageBox.Warning, "需要更新", text)
        open_btn = box.addButton("打开下载页", QMessageBox.AcceptRole)
        box.addButton("退出", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl(block.download_url or lic.BLOG_POST))
    else:
        QMessageBox.critical(None, "无法使用", block.msg or "该软件或设备已被停用。")
    app.quit()


def main() -> int:
    log_path = setup_logging()
    _install_excepthook(log_path)
    _set_app_user_model_id()

    logging.info("=" * 60)
    logging.info("%s 启动 | Python %s | 配置目录 %s", APP_NAME, sys.version.split()[0], app_dir())

    # 防篡改闸门：必须在任何业务逻辑之前。源码运行时 guard 自动跳过，
    # 打包后逐项核对清单签名、主程序与运行时文件哈希、调试器状态。
    # 深度校验已并入 enforce()（约 0.3s），失败即拒绝启动。
    if not guard.enforce():
        return 3

    app = QApplication(sys.argv)
    app.setApplicationName("DeltaHarmonica")
    app.setApplicationDisplayName(lic.APP_NAME)
    app.setOrganizationName("DeltaHarmonica")
    app.setQuitOnLastWindowClosed(True)
    app.setWindowIcon(make_app_icon())

    controller = AppController(app)
    # 先按用户上次选择的配色套用主题，再建窗口（避免开场闪一下默认色）
    apply_theme(app, controller.cfg.theme)
    controller.bootstrap()

    # 软件管理器只做两件事：登记这台设备（管理端「设备」列表才看得到它），
    # 以及把封禁/下架/强制更新下发下来。不设登录窗、不要卡密、断网不拦。
    lic.start_reporter()
    _watch_license(app)

    code = app.exec()
    logging.info("退出码：%s", code)
    return code


if __name__ == "__main__":
    sys.exit(main())
