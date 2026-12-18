"""
DeltaHarmonica 安装程序（单文件 setup.exe 的实现）

它做四件事：
1. 把内置的 payload.zip（= 打包后的 onedir 应用，约 68 MB / LZMA 压缩后约 22 MB）解压到目标目录
2. 创建桌面 / 开始菜单快捷方式
3. 写「控制面板 → 程序和功能」卸载项，并把自身复制成 <安装目录>\\uninstall.exe
4. 强制调用内置的 interception 安装器装内核驱动（需重启生效；装完不弹成功/失败窗）

设计约束：
- 只用标准库 tkinter 画界面：安装器本身必须小（PySide6 已经那份在 payload 里了，
  再给安装器单独带一份会让 setup.exe 翻倍）。主程序界面仍然全部是 PySide6。
- 驱动安装复用 core/driver.py：哈希校验、提权、退出码解读都跟主程序里【驱动向导】一致，
  不另写一套判定逻辑，避免两处行为分叉。
- 卸载时自身文件被占用，所以先把 uninstall.exe 复制到 %TEMP% 再重新执行一次，
  由临时副本删除安装目录（Windows 不能删正在运行的可执行文件）。

命令行（供无人值守安装/测试）：
    setup.exe --silent --dir D:\\Apps\\DeltaHarmonica --no-driver
    uninstall.exe --silent
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from typing import Callable, List, Optional

APP_NAME = "DeltaHarmonica"
DISPLAY_NAME = "我不是琴神-航天乱不乱，鼠鼠说了算"
APP_VERSION = "0.2.9"
EXE_NAME = "DeltaHarmonica.exe"
UNINST_NAME = "uninstall.exe"

# 主题色（与主程序的亮色主题一致）
C_BG = "#F5F6F8"
C_CARD = "#FFFFFF"
C_TEXT = "#14161A"
C_MUTED = "#69707D"
C_ACCENT = "#2F6BFF"
C_ACCENT_HOVER = "#1F4ED8"
C_LINE = "#E7E9EE"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from installer import winapi  # noqa: E402
from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)
from ui.icon import make_app_icon  # noqa: E402
from ui.styles import apply_theme, get_theme  # noqa: E402


# ======================================================================
# 资源定位
# ======================================================================


def resource_dir() -> str:
    base = getattr(sys, "_MEIPASS", None)
    return base or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def payload_path() -> str:
    """打包后取 _MEIPASS/payload.zip；源码直跑时取 _pkg/payload.zip（build_installer.py 生成）"""
    for cand in (os.path.join(resource_dir(), "payload.zip"),
                 os.path.join(resource_dir(), "_pkg", "payload.zip")):
        if os.path.isfile(cand):
            return cand
    return os.path.join(resource_dir(), "payload.zip")


def default_target() -> str:
    # 已安装过就沿用原安装目录（覆盖安装不换位置、不产生第二份）
    existing = winapi.read_uninstall_value("InstallLocation") or ""
    if existing and os.path.isfile(os.path.join(existing, EXE_NAME)):
        return existing
    if winapi.is_admin():
        return os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), APP_NAME)
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local, "Programs", APP_NAME)


def human(n: float) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{n / 1024:.0f} KB"


# ======================================================================
# 安装 / 卸载核心逻辑（与界面无关，便于 CLI 与单元测试调用）
# ======================================================================


class InstallError(Exception):
    pass


def _payload_entries(zf: zipfile.ZipFile):
    """按 zip 内顺序产出 (相对路径, 读取函数, 原始大小)"""
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"):
            raise InstallError(f"安装包内含非法路径：{info.filename}")
        yield name, (lambda i=info: zf.read(i)), info.file_size


def _write_uninstaller(dest: str) -> None:
    """
    生成目标目录里的 uninstall.exe。

    优先复制安装包里附带的独立小卸载器（约 8 MB，只含 tkinter）；
    只有没带时才退回复制 setup 自身（约 60 MB，能跑但占空间）。
    """
    bundled = os.path.join(resource_dir(), UNINST_NAME)
    running = os.path.abspath(sys.executable) if getattr(sys, "frozen", False) else ""
    if os.path.isfile(bundled) and os.path.abspath(bundled) != running:
        src = bundled
    elif running:
        src = running
    else:
        # 源码直跑（不是打包后的 setup）：没有可复制的独立卸载器，交给调用方降级
        raise RuntimeError("源码模式下没有打包好的 uninstall.exe，请先运行 build_installer.py")
    with open(src, "rb") as fh:
        _write_bytes_with_retry(dest, fh.read())


def _running_exe_path() -> str:
    return os.path.abspath(sys.executable if getattr(sys, "frozen", False) else sys.argv[0])


def _is_inside_target(target: str) -> bool:
    exe = _running_exe_path()
    target_abs = os.path.abspath(target)
    return os.path.normcase(exe).startswith(os.path.normcase(target_abs) + os.sep)


def _relocate_self_if_inside(target: str) -> tuple[Optional[str], str]:
    """
    卸载时若当前进程就是安装目录里的 uninstall.exe，试着把它改名挪到 %TEMP%，
    这样安装目录能当场删干净。Windows 有时不允许重命名正在运行的映像，
    失败时返回错误信息，由调用方改用「退出后由后台进程清理」。
    返回 (挪到的新路径 或 None, 错误信息 或 "")。
    """
    if not _is_inside_target(target):
        return None, ""
    exe = _running_exe_path()
    dst = os.path.join(tempfile.gettempdir(),
                       f"dh_uninstall_{os.getpid()}_{int(time.time())}.exe")
    try:
        shutil.move(exe, dst)
        return dst, ""
    except OSError as exc:
        return None, str(exc)


def _schedule_dir_delete(path: str) -> bool:
    """
    兜底清理：起一个分离的 shell 进程，等本进程退出后再删目录。
    卸载器自己就是安装目录里最后一个删不掉的文件，只能这样做。

    两个坑必须避开：
      1) 整条命令要作为一个字符串交给 CreateProcess。写成 ["cmd", "/c", cmd] 列表时，
         subprocess 会把内层引号转义成 \\"，shell 收到 \\"D:\\...\\" 这种非法路径，
         直接报「文件名、目录名或卷标语法不正确」后退出 1，目录永远删不掉。
      2) 延时用 ping，不要用 timeout —— timeout 需要真实控制台，在无窗口进程里会立即失败。
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmdline = f'cmd /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{path}"'
    try:
        subprocess.Popen(cmdline, creationflags=flags, close_fds=True)
        return True
    except OSError:
        return False


def _unlink_with_retry(path: str, attempts: int = 12) -> None:
    """删除旧版本文件；被短暂占用时反复重试，清掉只读属性后仍失败才报错"""
    last: Optional[OSError] = None
    for i in range(attempts):
        if not os.path.exists(path):
            return
        try:
            try:
                os.chmod(path, 0o666)
            except OSError:
                pass
            os.remove(path)
            return
        except OSError as exc:
            last = exc
            time.sleep(0.2 * (i + 1))
    raise InstallError(f"无法替换旧文件 {path}：{last}\n请先关闭占用该文件的程序后重试")


def _clean_old_install(target: str, log: Optional[Callable[[str], None]] = None) -> None:
    """覆盖安装前清掉已知旧版本文件（保留安装目录里其它未知文件）"""
    removed: List[str] = []
    for name in (EXE_NAME, UNINST_NAME):
        path = os.path.join(target, name)
        if os.path.exists(path):
            _unlink_with_retry(path)
            removed.append(name)
    internal = os.path.join(target, "_internal")
    if os.path.isdir(internal):
        ok, leftovers = winapi.remove_tree(internal)
        if not ok:
            # 可能仍有句柄未释放：再等一轮重试，仍失败则给出明确文件
            ok, leftovers = winapi.remove_tree(internal)
        if not ok:
            detail = "；".join(leftovers[:3]) or internal
            raise InstallError(f"无法清理旧版本文件（可能仍在运行）：{detail}\n请关闭相关程序后重试")
        removed.append("_internal")
    if removed and log:
        log("覆盖安装：已清理旧版本 " + "、".join(removed))


def _write_bytes_with_retry(path: str, data: bytes, attempts: int = 8) -> None:
    """写文件遇到占用/只读短暂冲突时重试（覆盖安装时旧 DLL/EXE 句柄释放可能慢一拍）"""
    last: Optional[OSError] = None
    for i in range(attempts):
        try:
            with open(path, "wb") as fh:
                fh.write(data)
            return
        except OSError as exc:
            last = exc
            try:
                if os.path.exists(path):
                    os.chmod(path, 0o666)
            except OSError:
                pass
            time.sleep(0.2 * (i + 1))
    raise InstallError(f"写入 {path} 失败：{last}")


def install(
    target: str,
    with_driver: bool,
    desktop_shortcut: bool,
    startmenu_shortcut: bool,
    launch_after: bool,
    progress: Optional[Callable[[int, str], None]] = None,
    log: Optional[Callable[[str], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> dict:
    """
    执行安装。progress(百分比 0~100, 说明文字)；log(一行文本)。
    返回 dict：target / driver_result / warnings / size。
    """
    def _p(pct: int, text: str) -> None:
        if progress:
            progress(max(0, min(100, pct)), text)

    def _log(text: str) -> None:
        if log:
            log(text)

    target = os.path.abspath(target)
    src = payload_path()
    if not os.path.isfile(src):
        raise InstallError(f"安装包损坏：找不到内置文件 {os.path.basename(src)}")

    warnings: List[str] = []
    _p(1, "检查运行中的程序…")
    if winapi.running_pids(EXE_NAME):
        _log("检测到正在运行的 DeltaHarmonica，先结束进程")
        if not winapi.kill_processes(EXE_NAME):
            raise InstallError("无法结束正在运行的 DeltaHarmonica.exe，请手动关闭后重试")

    _p(3, f"准备目录 {target}")
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        raise InstallError(f"无法创建安装目录：{exc}") from exc

    probe = os.path.join(target, ".__write_test")
    try:
        with open(probe, "wb") as fh:
            fh.write(b"ok")
        os.remove(probe)
    except OSError as exc:
        raise InstallError(f"目标目录不可写：{exc}") from exc

    # 覆盖安装：先清掉旧版本 exe / 卸载器 / _internal，避免旧 DLL 占用或残留文件
    if os.path.isfile(os.path.join(target, EXE_NAME)) or os.path.isdir(os.path.join(target, "_internal")):
        _log("检测到已有安装，按覆盖安装处理")
        _clean_old_install(target, _log)

    _log(f"解压到 {target}")
    with zipfile.ZipFile(src) as zf:
        entries = list(_payload_entries(zf))
        total = sum(size for _n, _r, size in entries) or 1
        done = 0
        for name, reader, size in entries:
            if should_cancel and should_cancel():
                raise InstallError("已取消")
            dest = os.path.join(target, name)
            parent = os.path.dirname(dest)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            data = reader()
            _write_bytes_with_retry(dest, data)
            done += size
            if done % (2 * 1024 * 1024) < size or done >= total:
                _p(5 + int(done * 65 / total), f"正在安装：{name}")

    app_exe = os.path.join(target, EXE_NAME)
    if not os.path.isfile(app_exe):
        raise InstallError("解压完成后找不到主程序，安装包可能不完整")

    icon = os.path.join(target, "_internal", "assets", "app.ico")
    icon_arg = icon if os.path.isfile(icon) else app_exe

    _p(74, "创建快捷方式…")
    desk = None
    if desktop_shortcut:
        desk = os.path.join(winapi.public_desktop_dir(), f"{APP_NAME}.lnk")
        try:
            winapi.create_shortcut(desk, app_exe, workdir=target, icon=icon_arg,
                                   description=DISPLAY_NAME)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"桌面快捷方式创建失败：{exc}")
            desk = None

    menu = None
    if startmenu_shortcut:
        folder = os.path.join(winapi.start_menu_dir(), APP_NAME)
        try:
            os.makedirs(folder, exist_ok=True)
            menu = os.path.join(folder, f"{APP_NAME}.lnk")
            winapi.create_shortcut(menu, app_exe, workdir=target, icon=icon_arg,
                                   description=DISPLAY_NAME)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"开始菜单快捷方式创建失败：{exc}")
            menu = None

    _p(80, "登记卸载信息…")
    uninst = os.path.join(target, UNINST_NAME)
    try:
        _write_uninstaller(uninst)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"卸载程序写入失败（仍可从安装目录手动删除）：{exc}")
        uninst = ""
    try:
        winapi.write_uninstall_entry(
            display_name=f"{DISPLAY_NAME} (DeltaHarmonica)",
            version=APP_VERSION,
            install_dir=target,
            uninstall_string=f'"{os.path.join(target, UNINST_NAME)}"',
            icon=icon_arg,
            size_bytes=winapi.dir_size(target),
        )
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"写注册表卸载项失败（不影响使用）：{exc}")

    driver_result = None
    if with_driver:
        _p(84, "安装口琴输入驱动…")
        try:
            from core import driver as drv
            _log("调用内置 interception 安装器")
            driver_result = drv.install()
            if driver_result.ok:
                _log(f"驱动安装器返回 {driver_result.exit_code}，需重启后生效")
            else:
                # 驱动结果只进日志与状态栏：装完不弹任何「成功/失败」窗口，
                # 到底能不能用由主界面启动时的检测说了算。
                _log(f"驱动安装未成功：{driver_result.message}（不拦截安装，主界面会再次检测）")
        except Exception as exc:  # noqa: BLE001
            _log(f"驱动安装异常：{exc}（不拦截安装，主界面会再次检测）")

    _p(99, "完成")
    if launch_after:
        try:
            subprocess.Popen([app_exe], cwd=target)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"启动程序失败：{exc}")

    _p(100, "安装完成")
    return {
        "target": target, "app_exe": app_exe, "desktop": desk, "menu": menu,
        "uninstall": uninst, "driver": driver_result, "warnings": warnings,
        "size": winapi.dir_size(target),
    }


def uninstall(
    target: Optional[str] = None,
    remove_driver: bool = False,
    progress: Optional[Callable[[int, str], None]] = None,
    log: Optional[Callable[[str], None]] = None,
) -> dict:
    """卸载：删快捷方式 / 注册表 / 目录（目录由临时副本删除），可选卸驱动"""
    def _p(pct: int, text: str) -> None:
        if progress:
            progress(max(0, min(100, pct)), text)

    def _log(text: str) -> None:
        if log:
            log(text)

    target = os.path.abspath(
        target or winapi.read_uninstall_value("InstallLocation") or default_target())
    warnings: List[str] = []

    exe_inside = _is_inside_target(target)
    moved_self, reloc_err = _relocate_self_if_inside(target)
    if moved_self:
        _log(f"卸载器自身已搬到 {moved_self}，安装目录才能删干净")
    elif reloc_err:
        _log(f"卸载器自身无法搬走（{reloc_err}），改用退出后后台清理")

    _p(5, "结束正在运行的程序…")
    if winapi.running_pids(EXE_NAME):
        if not winapi.kill_processes(EXE_NAME):
            warnings.append("有 DeltaHarmonica 进程未能结束，相关文件可能删不掉")

    _p(20, "删除快捷方式…")
    for lnk in (
        os.path.join(winapi.public_desktop_dir(), f"{APP_NAME}.lnk"),
        os.path.join(winapi.start_menu_dir(), APP_NAME),
    ):
        try:
            if os.path.isdir(lnk):
                shutil.rmtree(lnk, ignore_errors=True)
            elif os.path.isfile(lnk):
                os.remove(lnk)
        except OSError as exc:
            warnings.append(f"删除 {lnk} 失败：{exc}")

    _p(35, "清理注册表…")
    try:
        winapi.remove_uninstall_entry()
    except OSError as exc:
        warnings.append(f"清理注册表失败：{exc}")

    driver_result = None
    if remove_driver:
        _p(50, "卸载口琴输入驱动…")
        try:
            from core import driver as drv
            driver_result = drv.uninstall()
            if not driver_result.ok:
                warnings.append(f"驱动卸载未成功：{driver_result.message}")
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"驱动卸载异常：{exc}")

    _p(70, "删除安装目录…")
    ok, leftovers = winapi.remove_tree(target)
    if not ok:
        if exe_inside and not moved_self and _schedule_dir_delete(target):
            leftovers = []
            ok = True
            warnings.append("卸载器自身仍在运行，安装目录会在关闭本窗口后由后台进程清空")
        else:
            warnings.append("部分文件被占用，未能删除：" + "；".join(leftovers[:5]))

    _p(95, "完成")
    _log(f"卸载完成，残留 {len(leftovers)} 项")
    _p(100, "卸载完成")
    return {"target": target, "warnings": warnings, "leftovers": leftovers,
            "driver": driver_result}


# ======================================================================
# PySide6 界面
# ======================================================================
#
# 为什么不用 tkinter：本机 Python 是精简发行版，没有 _tkinter 与 tcl/tk 运行时，
# 既跑不起来也打不进包。安装器与主程序统一用 PySide6，样式也沿用主程序的浅色主题。


class _InstallWorker(QObject):
    """在子线程里跑安装/卸载，通过信号回到界面线程（绝不在子线程碰控件）"""

    progress = Signal(int, str)
    finished = Signal(object)      # 成功：结果 dict
    failed = Signal(str)           # 失败：错误文本

    def __init__(self, mode: str, kwargs: dict) -> None:
        super().__init__()
        self.mode = mode
        self.kwargs = kwargs

    def run(self) -> None:
        try:
            if self.mode == "install":
                result = install(
                    progress=lambda p, t: self.progress.emit(p, t),
                    log=lambda line: None,
                    should_cancel=lambda: False,
                    **self.kwargs,
                )
            else:
                result = uninstall(
                    progress=lambda p, t: self.progress.emit(p, t),
                    log=lambda line: None,
                    **self.kwargs,
                )
            self.finished.emit(result)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(str(exc))


class _AlwaysOn:
    """占位对象：驱动已改为强制安装，界面上不再有勾选框。

    保留同名属性是为了让 _on_go / 无人值守路径不必分叉写两套逻辑，
    也避免以后有人误以为这里还能关掉。
    """

    def isChecked(self) -> bool:  # noqa: N802  Qt 风格命名
        return True

    def __init__(self, _value: bool = True) -> None:  # 允许 _AlwaysOn(True) 的写法
        pass


class InstallerDialog(QDialog):
    WIDTH = 680

    def __init__(self, uninstall_mode: bool, args) -> None:
        super().__init__()
        self.uninstall_mode = uninstall_mode
        self.args = args
        self.busy = False
        self.worker = None
        self.thread = None
        self._close_left = 0            # 自动关窗倒计时（秒）
        self._close_timer: Optional[QTimer] = None
        self._close_prefix = ""

        self.setWindowTitle(("卸载 " if uninstall_mode else "安装 ") + DISPLAY_NAME)
        self.setWindowIcon(make_app_icon())
        self.setFixedWidth(self.WIDTH)
        self.setModal(True)
        self._build()

    # ---------------- 布局 ----------------

    def _build(self) -> None:
        theme = get_theme()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(18, 16, 18, 14)
        head_lay.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(make_app_icon().pixmap(40, 40))
        icon.setFixedSize(40, 40)
        head_lay.addWidget(icon, 0, Qt.AlignTop)

        text_box = QVBoxLayout()
        text_box.setSpacing(2)
        title = QLabel(("卸载 " if self.uninstall_mode else "安装 ") + DISPLAY_NAME)
        title.setObjectName("Title")
        sub = QLabel(f"版本 {APP_VERSION} · DELTA FORCE HARMONICA PLAYER")
        sub.setObjectName("Muted")
        text_box.addWidget(title)
        text_box.addWidget(sub)
        head_lay.addLayout(text_box, 1)
        root.addWidget(head)

        # 一条 2px 钴蓝细线：把「这是一个安装向导」和主界面区分开，
        # 又不至于像传统安装包那样塞一张大 banner 图。
        accent = QFrame()
        accent.setFixedHeight(2)
        accent.setStyleSheet(f"background: {theme.accent};")
        root.addWidget(accent)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background:{theme.border};")
        root.addWidget(line)

        body = QVBoxLayout()
        body.setContentsMargins(16, 14, 16, 14)
        body.setSpacing(10)
        root.addLayout(body)

        if self.uninstall_mode:
            self._build_uninstall(body, theme)
        else:
            self._build_install(body, theme)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        body.addWidget(self.bar)

        self.lbl_status = QLabel("准备就绪")
        self.lbl_status.setObjectName("Muted")
        self.lbl_status.setWordWrap(True)
        body.addWidget(self.lbl_status)

        foot_line = QFrame()
        foot_line.setFixedHeight(1)
        foot_line.setStyleSheet(f"background:{theme.border};")
        root.addWidget(foot_line)

        foot = QHBoxLayout()
        foot.setContentsMargins(16, 12, 16, 14)
        foot.setSpacing(8)
        foot.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("Ghost")
        self.btn_cancel.setFixedWidth(96)
        self.btn_cancel.clicked.connect(self._on_cancel)
        foot.addWidget(self.btn_cancel)

        self.btn_go = QPushButton("卸载" if self.uninstall_mode else "开始安装")
        self.btn_go.setObjectName("Primary")
        self.btn_go.setFixedWidth(132)
        self.btn_go.setDefault(True)
        self.btn_go.clicked.connect(self._on_go)
        foot.addWidget(self.btn_go)
        root.addLayout(foot)

    def _build_install(self, body: QVBoxLayout, theme) -> None:
        label = QLabel("安装位置")
        label.setObjectName("GroupTitle")
        body.addWidget(label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.edit_dir = QLineEdit(getattr(self.args, "dir", "") or default_target())
        self.edit_dir.setMinimumHeight(30)
        row.addWidget(self.edit_dir, 1)
        btn = QPushButton("浏览…")
        btn.setFixedWidth(84)
        btn.clicked.connect(self._pick_dir)
        row.addWidget(btn)
        body.addLayout(row)

        self.chk_desktop = QCheckBox("创建桌面快捷方式")
        self.chk_menu = QCheckBox("创建开始菜单项")
        self.chk_launch = QCheckBox("安装完成后立即启动程序")
        self.chk_desktop.setChecked(not getattr(self.args, "no_desktop", False))
        self.chk_menu.setChecked(not getattr(self.args, "no_startmenu", False))
        self.chk_launch.setChecked(not getattr(self.args, "no_launch", False))
        for chk in (self.chk_desktop, self.chk_menu, self.chk_launch):
            body.addWidget(chk)

        # 驱动不再作为选项：安装包一律装，装完重启一次即可。
        # 状态检测只放在主界面（那里才需要知道"现在能不能真发按键"）。
        self.chk_driver = _AlwaysOn(True)

        card = QFrame()
        card.setObjectName("CardAccent")
        card_lay = QHBoxLayout(card)
        card_lay.setContentsMargins(12, 10, 12, 10)
        card_lay.setSpacing(10)
        tag = QLabel("驱动")
        tag.setObjectName("GroupTitle")
        card_lay.addWidget(tag, 0, Qt.AlignTop)
        tip = QLabel(
            "安装过程会自动装入口琴输入驱动（Interception），无需勾选。\n"
            "装完请重启一次电脑，驱动才会加载；重启后打开主程序即可看到驱动状态。"
        )
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        card_lay.addWidget(tip, 1)
        body.addWidget(card)

    def _build_uninstall(self, body: QVBoxLayout, theme) -> None:
        loc = winapi.read_uninstall_value("InstallLocation") or default_target()
        label = QLabel("将从此位置删除程序")
        label.setObjectName("GroupTitle")
        body.addWidget(label)

        self.edit_dir = QLineEdit(getattr(self.args, "dir", "") or loc)
        self.edit_dir.setReadOnly(True)
        self.edit_dir.setMinimumHeight(30)
        body.addWidget(self.edit_dir)

        info = QLabel("会删除：程序文件、桌面快捷方式、开始菜单项、「程序和功能」里的登记项。\n"
                      "不会删除：曲谱库与配置（%APPDATA%\\DeltaHarmonica），需要彻底清理请手动删除该目录。")
        info.setObjectName("Hint")
        info.setWordWrap(True)
        body.addWidget(info)

        self.chk_driver = QCheckBox("同时卸载口琴输入驱动（Interception，需重启生效）")
        self.chk_driver.setChecked(False)
        body.addWidget(self.chk_driver)

    def _pick_dir(self) -> None:
        parent = QFileDialog.getExistingDirectory(self, "选择安装到哪个目录",
                                                  os.path.dirname(self.edit_dir.text()) or "C:\\")
        if not parent:
            return
        current = parent.replace("/", "\\")
        if not current.rstrip("\\").lower().endswith(APP_NAME.lower()):
            current = os.path.join(current, APP_NAME)
        self.edit_dir.setText(current)

    # ---------------- 交互 ----------------

    def _set_status(self, text: str, tone: str = "muted") -> None:
        theme = get_theme()
        colors = {"muted": theme.muted, "ok": theme.ok, "warn": theme.warn, "err": theme.danger}
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet(f"color:{colors.get(tone, theme.muted)};")

    def _set_progress(self, value: int) -> None:
        self.bar.setValue(max(0, min(100, value)))

    def _on_cancel(self) -> None:
        if self.busy:
            self._set_status("正在收尾，请稍候…")
            return
        self.reject()

    def _on_go(self) -> None:
        if self.busy:
            return
        target = self.edit_dir.text().strip().rstrip("\\")
        if not target:
            QMessageBox.warning(self, "安装位置无效", "请填写安装目录。")
            return

        if not self.uninstall_mode:
            if os.path.isdir(target) and os.listdir(target) and not os.path.isfile(
                    os.path.join(target, EXE_NAME)):
                ok = QMessageBox.question(
                    self, "目录非空",
                    f"{target} 里已有其他文件，继续会与它们混在一起。\n\n仍要安装到这里吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if ok != QMessageBox.Yes:
                    return
            kwargs = dict(target=target, with_driver=self.chk_driver.isChecked(),
                          desktop_shortcut=self.chk_desktop.isChecked(),
                          startmenu_shortcut=self.chk_menu.isChecked(),
                          launch_after=self.chk_launch.isChecked())
            self._start("install", kwargs, "开始安装…")
        else:
            ok = QMessageBox.question(
                self, "确认卸载", f"确定卸载 {DISPLAY_NAME}？\n\n{target}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ok != QMessageBox.Yes:
                return
            self._start("uninstall", dict(target=target, remove_driver=self.chk_driver.isChecked()),
                        "开始卸载…")

    def _start(self, mode: str, kwargs: dict, status: str) -> None:
        self.busy = True
        self.btn_go.setEnabled(False)
        self.btn_cancel.setText("请稍候")
        self._set_progress(0)
        self._set_status(status)

        self.worker = _InstallWorker(mode, kwargs)
        self.thread = QThread(self)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(lambda p, t: (self._set_progress(p), self._set_status(t)))
        self.worker.finished.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self.thread.start()

    def _finish(self) -> None:
        self.busy = False
        self.btn_go.setEnabled(True)
        self.btn_cancel.setText("关闭")
        if self.thread:
            self.thread.quit()
            self.thread.wait(2000)

    def _on_done(self, result: dict) -> None:
        self._finish()
        self._set_progress(100)
        warns = result.get("warnings") or []

        if self.uninstall_mode:
            if warns:
                self._set_status("卸载完成（有提醒）", "warn")
                QMessageBox.warning(self, "卸载完成，但有提醒", "\n".join(f"· {w}" for w in warns))
                return
            self._auto_close(2200, "卸载完成")
            return

        # 安装成功一律不弹窗：驱动装成没装成都不再单独提示（装完要重启，
        # 主界面自己会检测），只把结论写进状态栏。
        if warns:
            base = f"安装完成（{len(warns)} 条提醒），共 {human(result['size'])} → {result['target']}"
            self._set_status(base, "warn")
        else:
            base = f"安装完成，共 {human(result['size'])} → {result['target']}"
            self._set_status(base, "ok")
        # 装完自动关掉安装包：有提醒时多留两秒让人看清那句话
        self._auto_close(4200 if warns else 2500, base)

    def _auto_close(self, delay_ms: int, prefix: str = "") -> None:
        """延迟关窗；关窗前把倒计时写进状态栏，避免「它怎么突然没了」"""
        self.btn_go.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        total = max(1, delay_ms // 1000)
        self._close_left = total
        self._close_prefix = prefix or ("卸载完成" if self.uninstall_mode else "安装完成")
        self._set_status(f"{self._close_prefix}，{total} 秒后自动关闭", "ok")
        if self._close_timer is not None:
            self._close_timer.stop()
        # 定时器必须挂在 self 上持有引用：局部 QTimer 可能被 GC 回收，导致窗口永远不关
        self._close_timer = QTimer(self)
        self._close_timer.setSingleShot(True)
        self._close_timer.timeout.connect(self._tick_close)
        self._close_timer.start(1000)

    def _tick_close(self) -> None:
        self._close_left -= 1
        if self._close_left > 0:
            self._set_status(f"{self._close_prefix}，{self._close_left} 秒后自动关闭", "ok")
            if self._close_timer is not None:
                self._close_timer.start(1000)
        else:
            self.close()

    def _on_failed(self, message: str) -> None:
        _gui_log(f"{'卸载' if self.uninstall_mode else '安装'}失败：{message}")
        self._finish()
        self._set_status(f"未完成：{message}", "err")
        QMessageBox.critical(self, "未完成", message)


GUI_LOG = os.path.join(tempfile.gettempdir(), "DeltaHarmonica-gui.log")


def _gui_log(msg: str, reset: bool = False) -> None:
    """界面路径的落盘日志：windowed 打包后没有控制台，闪退时只看得到日志"""
    try:
        with open(GUI_LOG, "w" if reset else "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass


def run_gui(uninstall_mode: bool, args) -> int:
    _gui_log(f"启动界面 argv={sys.argv} frozen={getattr(sys, 'frozen', False)}", reset=True)
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        _gui_log("QApplication 就绪")
        apply_theme(app, "light")
        _gui_log("主题已套用")
        app.setApplicationName(APP_NAME)
        app.setWindowIcon(make_app_icon())
        dialog = InstallerDialog(uninstall_mode, args)
        _gui_log(f"对话框已构建 size={dialog.size().width()}x{dialog.size().height()}")
        dialog.show()
        _gui_log("对话框已显示")
        dialog.raise_()
        dialog.activateWindow()
        code = app.exec()
        _gui_log(f"事件循环退出 code={code}")
        return code
    except Exception:  # noqa: BLE001
        _gui_log("界面启动失败：\n" + traceback.format_exc())
        return 1

# ======================================================================
# 入口
# ======================================================================


SILENT_LOG = os.path.join(tempfile.gettempdir(), "DeltaHarmonica-setup.log")


def _make_silent_logger():
    """无人值守模式：打包后是 windowed exe，没有控制台，输出必须落文件才看得见"""
    fh = None
    try:
        fh = open(SILENT_LOG, "w", encoding="utf-8")
    except OSError:
        fh = None

    def _out(text: str) -> None:
        print(text)
        if fh:
            try:
                fh.write(text + "\n")
                fh.flush()
            except OSError:
                pass
    return _out, fh


def _run_silent(args: argparse.Namespace, uninstall_mode: bool) -> int:
    out, _fh = _make_silent_logger()
    if uninstall_mode:
        target = args.dir or winapi.read_uninstall_value("InstallLocation") or default_target()
        out(f"[*] 卸载 {DISPLAY_NAME} ← {target}")
        try:
            result = uninstall(target=target, remove_driver=args.driver,
                               progress=lambda p, t: out(f"[{p:3d}%] {t}"))
        except Exception as exc:  # noqa: BLE001
            out(f"[!] 卸载失败：{exc}")
            traceback.print_exc()
            return 1
        for w in result["warnings"]:
            out(f"[!] {w}")
        out("[√] 卸载完成" if not result["leftovers"] else "[√] 卸载完成（有残留）")
        return 0

    target = args.dir or default_target()
    out(f"[*] 安装 {DISPLAY_NAME} → {target}")
    out(f"[*] 参数：驱动={not args.no_driver} 桌面={not args.no_desktop} "
          f"开始菜单={not args.no_startmenu} 启动={not args.no_launch}")
    try:
        result = install(
            target=target,
            with_driver=not args.no_driver,
            desktop_shortcut=not args.no_desktop,
            startmenu_shortcut=not args.no_startmenu,
            launch_after=not args.no_launch,
            progress=lambda p, t: out(f"[{p:3d}%] {t}"),
            log=lambda line: out(f"      · {line}"),
        )
    except Exception as exc:  # noqa: BLE001
        out(f"[!] 安装失败：{exc}")
        traceback.print_exc()
        return 1
    for w in result["warnings"]:
        out(f"[!] {w}")
    drv = result.get("driver")
    if drv is not None:
        out(f"[*] 驱动：launched={drv.launched} exit={drv.exit_code} {drv.message}")
    out(f"[√] 安装完成：{result['app_exe']}（{human(result['size'])}）")
    out(f"[i] 日志：{SILENT_LOG}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="installer", description="DeltaHarmonica 安装 / 卸载")
    parser.add_argument("--silent", action="store_true", help="无人值守模式，只输出命令行进度")
    parser.add_argument("--uninstall", action="store_true", help="进入卸载流程")
    parser.add_argument("--dir", default="", help="安装目录（默认 C:\\Program Files\\DeltaHarmonica）")
    parser.add_argument("--driver", action="store_true", help="卸载时同时卸载驱动")
    parser.add_argument("--no-driver", action="store_true", help="不安装驱动")
    parser.add_argument("--no-desktop", action="store_true", help="不建桌面快捷方式")
    parser.add_argument("--no-startmenu", action="store_true", help="不建开始菜单项")
    parser.add_argument("--no-launch", action="store_true", help="装完不启动")
    args = parser.parse_args(argv)

    # 以 uninstall.exe 身份被双击时，直接进卸载流程
    uninstall_mode = args.uninstall or os.path.basename(sys.argv[0]).lower().startswith("uninstall")

    if args.silent:
        return _run_silent(args, uninstall_mode)

    if uninstall_mode and not winapi.is_admin():
        print("[!] 卸载需要管理员权限（要删 Program Files 下的文件与注册表）", file=sys.stderr)

    return run_gui(uninstall_mode, args)


if __name__ == "__main__":
    sys.exit(main())
