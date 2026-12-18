"""
构建 Windows 安装程序（setup.exe）与独立卸载器（uninstall.exe）

用法（项目根目录）：
    python build_installer.py

产物：
    dist_installer/DeltaHarmonica-Setup-1.0.3.exe   一键安装包（约 71 MB）
    dist_installer/uninstall.exe                    独立卸载器（约 25 MB，装完后自动复制进安装目录）

工作流程：
    1) 校验 dist/DeltaHarmonica 已由 build_pyinstaller.py 生成
    2) 先把 installer/installer_app.py 打成「无 payload」的小 uninstall.exe
    3) 把 dist/DeltaHarmonica 压成 payload.zip（LZMA，约 22 MB）
    4) 把 payload.zip + uninstall.exe + assets/driver 一起塞进 setup.exe（onefile）
       其中 assets/driver 用于安装时直接调用内置 interception 安装器并做哈希校验

为什么不用 Inno Setup / NSIS：本机没装，且它们需要额外工具链；
PyInstaller 自带 bootloader 本身就是一个自解压壳，够用且产物可控。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
APP_NAME = "DeltaHarmonica"
SETUP_NAME = "DeltaHarmonica-Setup"
VERSION = "0.2.9"
APP_DIR = os.path.join(ROOT, "dist", APP_NAME)
OUT_DIR = os.path.join(ROOT, "dist_installer")
PKG_DIR = os.path.join(ROOT, "_pkg")
MANIFEST = os.path.join(ROOT, "packaging", "app.manifest")
HOOKS_DIR = os.path.join(ROOT, "packaging", "pyi_hooks")
ICON = os.path.join(ROOT, "assets", "app.ico")

# 安装器只用 QtCore / QtGui / QtWidgets，其余大模块全部剔掉，
# 否则 setup.exe 会平白多出二三十 MB（QtQuick / Qml / WebEngine / Pdf / OpenGL）。
EXCLUDES: list[str] = []
for mod in (
    "mido", "tkinter",
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick", "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets", "PySide6.Qt3DCore", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtBluetooth",
    "PySide6.QtPositioning", "PySide6.QtLocation", "PySide6.QtSql", "PySide6.QtTest",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtUiTools", "PySide6.QtScxml",
    "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtTextToSpeech",
    "PySide6.QtWebSockets", "PySide6.QtWebChannel", "PySide6.QtRemoteObjects",
):
    EXCLUDES += ["--exclude-module", mod]


def _run(args: list[str], desc: str) -> int:
    print(f"[*] {desc}")
    code = subprocess.call(args, cwd=ROOT)
    if code != 0:
        print(f"[!] {desc} 失败，退出码 {code}")
    return code


def make_payload() -> str:
    out = os.path.join(PKG_DIR, "payload.zip")
    os.makedirs(PKG_DIR, exist_ok=True)
    t0 = time.time()
    count = 0
    raw = 0
    # LZMA 比 DEFLATE 再小约 22%；安装端用 Python 自带 zipfile（_lzma 已随包）读取，
    # 用户仍是双击安装，无需额外操作。
    with zipfile.ZipFile(out, "w", zipfile.ZIP_LZMA) as zf:
        for root, _dirs, files in os.walk(APP_DIR):
            for name in files:
                path = os.path.join(root, name)
                arc = os.path.relpath(path, APP_DIR).replace("\\", "/")
                zf.write(path, arc)
                count += 1
                raw += os.path.getsize(path)
    print(f"[*] payload.zip：{count} 个文件，{raw / 1e6:.1f} MB → "
          f"{os.path.getsize(out) / 1e6:.1f} MB（{time.time() - t0:.1f}s）")
    return out


def build_uninstaller() -> str:
    sep = ";" if os.name == "nt" else ":"
    target = os.path.join(OUT_DIR, "uninstall.exe")
    if os.path.isfile(target):
        os.remove(target)
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "uninstall",
        "--icon", ICON,
        "--paths", ROOT,
        # 裁剪版 Qt 钩子：安装器只用 Qt Core/Gui/Widgets，不收集未使用的 Qt 大文件
        "--additional-hooks-dir", HOOKS_DIR,
        # 带上 assets：安装器界面复用主程序主题，需要 app.ico / check.png / arrow_*.png
        "--add-data", f"{os.path.join(ROOT, 'assets')}{sep}assets",
        "--distpath", OUT_DIR,
        "--workpath", os.path.join(ROOT, "build_installer"),
        "--specpath", os.path.join(ROOT, "build_installer"),
        *EXCLUDES,
        "--manifest", MANIFEST, "--uac-admin",
        os.path.join(ROOT, "installer", "installer_app.py"),
    ]
    if _run(args, "打包独立卸载器") != 0:
        return ""
    return target if os.path.isfile(target) else ""


def build_setup(payload: str, uninstaller: str) -> str:
    name = f"{SETUP_NAME}-{VERSION}"
    sep = ";" if os.name == "nt" else ":"
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", name,
        "--icon", ICON,
        "--paths", ROOT,
        # 裁剪版 Qt 钩子：与卸载器同一套精简 Qt 依赖
        "--additional-hooks-dir", HOOKS_DIR,
        # 带上 assets：安装器界面复用主程序主题，需要 app.ico / check.png / arrow_*.png
        "--add-data", f"{os.path.join(ROOT, 'assets')}{sep}assets",
        "--distpath", OUT_DIR,
        "--workpath", os.path.join(ROOT, "build_installer"),
        "--specpath", os.path.join(ROOT, "build_installer"),
        "--add-data", f"{payload}{sep}.",
        "--add-data", f"{os.path.join(ROOT, 'assets', 'driver')}{sep}assets{os.sep}driver",
        *EXCLUDES,
        "--manifest", MANIFEST, "--uac-admin",
    ]
    if uninstaller:
        args += ["--add-data", f"{uninstaller}{sep}."]
    args.append(os.path.join(ROOT, "installer", "installer_app.py"))
    if _run(args, "打包 setup.exe") != 0:
        return ""
    return os.path.join(OUT_DIR, f"{name}.exe")


def prune() -> None:
    for tmp in (os.path.join(ROOT, "build_installer"),):
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 DeltaHarmonica 安装程序")
    parser.add_argument("--keep-payload", action="store_true", help="保留 _pkg/payload.zip")
    args = parser.parse_args()

    if importlib.util.find_spec("PyInstaller") is None:
        print("[!] 未安装 PyInstaller：pip install pyinstaller")
        return 1
    if not os.path.isfile(os.path.join(APP_DIR, f"{APP_NAME}.exe")):
        print(f"[!] 找不到 {APP_DIR}\\{APP_NAME}.exe\n"
              f"    请先执行：python build_pyinstaller.py")
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)
    payload = make_payload()
    uninstaller = build_uninstaller()
    if not uninstaller:
        print("[!] 卸载器未生成，setup 里将退回复制自身作为卸载程序（体积更大）")
    setup = build_setup(payload, uninstaller)
    if not setup:
        return 1

    size = os.path.getsize(setup) / 1e6
    print(f"[√] 安装包：{setup}（{size:.1f} MB）")
    if uninstaller:
        print(f"[√] 卸载器：{uninstaller}（{os.path.getsize(uninstaller) / 1e6:.1f} MB）")
    print("[i] 双击 setup 会请求 UAC（清单声明 requireAdministrator），"
          "因为要写 Program Files 与注册表、并装内核驱动。")

    if not args.keep_payload:
        shutil.rmtree(PKG_DIR, ignore_errors=True)
    prune()
    return 0


if __name__ == "__main__":
    sys.exit(main())
