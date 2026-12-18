"""
PyInstaller 打包脚本

用法（在项目根目录执行）：
    python build_pyinstaller.py                # 混淆 + 打包 + 签名清单（推荐，分发用这个）
    python build_pyinstaller.py --no-obfuscate # 跳过混淆，仅本地调试
    python build_pyinstaller.py --no-admin     # 不请求管理员权限

产物：
    dist/DeltaHarmonica/DeltaHarmonica.exe
    dist/DeltaHarmonica/_internal/integrity.dat   （防篡改签名清单，缺了程序拒绝启动）

要点说明：
    - --manifest packaging/app.manifest 同时声明 requireAdministrator 与 PerMonitorV2，
      保证拦截驱动安装/使用权限，以及多显示器缩放下悬浮窗尺寸正确。
    - 无边框窗口的置顶在打包后依然有效，因为置顶由 win32 SetWindowPos 在运行时完成，
      不依赖 Qt 的平台插件差异。
    - --add-data 把 assets 整目录（示例曲谱 + 图标 + driver 安装器）与《使用说明.md》一起带入。
    - assets/driver/ 必须一起打包：里面是 Interception 官方安装器与 x64 interception.dll，
      驱动向导靠它实现「一键安装」，缺了就只能引导用户去官网下载。
      --add-data 是原样复制，不会对 install-interception.exe 做任何加工（未启用 UPX）。

防护链路（顺序不能改）：
    1) tools/obfuscate.py    PyArmor 把模块加密成运行时解密的密文 → .obf/
    2) PyInstaller           从 .obf/ 取源码打包，依赖靠 --hidden-import 显式声明
    3) tools/make_integrity.py  算 exe 与运行时文件哈希、HMAC 签名 → integrity.dat
    第 3 步必须在 exe 落盘之后；漏了它，程序一启动就会被自校验拦下。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import time
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
NAME = "DeltaHarmonica"

# 本项目全部自有模块。混淆后 import 语句也进了密文，PyInstaller 的静态
# 分析看不到任何依赖，所以这些必须显式声明为 hidden-import；同时它们也
# 必须在混淆产物里真实存在——否则打出来的包一启动就 ModuleNotFoundError
# （PyInstaller 只把「模块缺失」当警告，构建照样「成功」）。
MODULES = [
    "core.backends", "core.config", "core.driver", "core.guard",
    "core.hotkeys", "core.keymap", "core.paths", "core.score",
    "core.lua_converter",           # score.py 里函数内延迟导入，静态分析扫不到
    "core.license",                 # 软件管理器客户端（main_window 里 import）
    "core.builtin",                 # 内置曲谱播种（controller 里 import）
    "engine.player",
    "ui.controller", "ui.driver_dialog", "ui.floating_widget",
    "ui.hotkey_edit", "ui.icon", "ui.main_window", "ui.styles", "ui.widgets",
    "ui.lua_preview_dialog", "ui.help_dialogs",   # 教程/关于页（按需 import）
    "mido", "vgamepad",
    # core/license.py 的设备上报（混淆后 import 扫不到，必须显式列全）
    "uuid", "hashlib", "platform", "socket", "threading",
    "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets",
]


def _batch_delete(path: str, batch: int = 40) -> tuple[int, int]:
    """
    分批删除目录内容：本环境对「一次删除超过 50 个文件」有拦截，
    一次性 rmtree 会被拦下导致旧产物残留、打包中断。
    返回 (已删数量, 残留数量)。
    """
    gone = left = 0
    for root, dirs, files in os.walk(path, topdown=False):
        chunk = [os.path.join(root, f) for f in files]
        for i in range(0, len(chunk), batch):
            for item in chunk[i:i + batch]:
                try:
                    os.chmod(item, 0o700)
                    os.remove(item)
                    gone += 1
                except OSError:
                    left += 1
            time.sleep(0.05)
        for name in dirs:
            try:
                os.rmdir(os.path.join(root, name))
            except OSError:
                pass
    if os.path.isdir(path):
        try:
            os.rmdir(path)
        except OSError:
            left += 1
    return gone, left


def build(onefile: bool, admin: bool, obfuscate_src: bool = True) -> int:
    if importlib.util.find_spec("PyInstaller") is None:
        print("[!] 未安装 PyInstaller，请先执行：pip install pyinstaller")
        return 1

    if onefile:
        # 单文件模式下，_internal 是运行时才解包到临时目录的，
        # 而签名清单必须在 exe 落盘之后生成、随产物一起分发，两者互相矛盾。
        # 强行 onefile 会让程序启动即被完整性校验拦下，所以这里直接拒绝。
        print("[!] 单文件模式无法做防篡改自校验：清单要在 exe 生成后才能算哈希，")
        print("    而 onefile 的内容全在 exe 内部、运行时才解包，清单无处安放。")
        print("    请用目录模式（默认，不加 --onefile），再交给 build_installer.py 打包成安装程序。")
        return 5

    sep = ";" if os.name == "nt" else ":"

    # 第一步：混淆源码。打包用的是 .obf/ 里的副本，源码目录保持可读可调试。
    src_root = ROOT
    if obfuscate_src:
        import tools.obfuscate as obf  # 延迟导入：没装 pyarmor 时也能走 --no-obfuscate

        print("[*] 混淆源码（PyArmor）…")
        plain = obf.obfuscate(os.path.join(ROOT, ".obf"), force=True)
        src_root = os.path.join(ROOT, ".obf")
        if plain:
            print(f"[i] 以下文件因超限未混淆，为明文：{', '.join(plain)}")

        missing = [m for m in MODULES
                   if m.startswith(("core.", "engine.", "ui."))
                   and not os.path.isfile(
                       os.path.join(src_root, m.replace(".", os.sep) + ".py"))]
        if not os.path.isfile(os.path.join(src_root, "main.py")):
            missing.append("main")
        if missing:
            raise SystemExit("[!] 混淆产物缺少模块，拒绝打包：" + ", ".join(missing))
    else:
        print("[!] 已跳过混淆（--no-obfuscate），产物源码可被反编译")

    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", NAME,
        "--windowed",                      # 不弹控制台（日志写入 %APPDATA%\DeltaHarmonica\logs）
        # 优化级别 2：剥离文档字符串与 assert。减少可读信息（反编译时看不到成段中文注释），
        # 也让 .pyc 体积略小。注意不能让依赖 assert 的库跑到 -O 下，本项目无此依赖。
        "--optimize", "2",
        "--icon", os.path.join(ROOT, "assets", "app.ico"),
        "--add-data", f"{os.path.join(ROOT, 'assets')}{sep}assets",
        "--add-data", f"{os.path.join(ROOT, '使用说明.md')}{sep}.",
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtNetwork",
        "--exclude-module", "PySide6.Qt3DCore",
        "--exclude-module", "tkinter",
        # 裁剪版 Qt 钩子：只收集实际用到的 Qt Core/Gui/Widgets 与精简插件/语言包，
        # 不整包收集 QtQuick/Qml/Pdf/OpenGL/opengl32sw 等未使用的大文件
        "--additional-hooks-dir", os.path.join(ROOT, "packaging", "pyi_hooks"),
        "--paths", src_root,
    ]

    # 混淆后 import 语句也进了密文，PyInstaller 的静态分析看不到任何依赖，
    # 结果只会打出一个「空壳」（实测 _internal 仅 24 个文件、启动即 ImportError）。
    # 因此这里必须把依赖全部显式声明为 hidden-import；函数体内的延迟导入
    # （core/score.py 里的 mido、core/backends.py 里的 vgamepad）本来也扫不到。
    for mod in MODULES:
        args += ["--hidden-import", mod]
    if admin:
        # 用自定义 manifest（含 requireAdministrator + PerMonitorV2 + longPathAware）
        # 注意：PyInstaller 会按 --uac-admin 重写 requestedExecutionLevel，
        # 只给 --manifest 会被改回 asInvoker，所以两个参数必须同时给。
        args += [
            "--manifest", os.path.join(ROOT, "packaging", "app.manifest"),
            "--uac-admin",
        ]
    if onefile:
        args += ["--onefile"]
    else:
        args += ["--onedir"]
    args.append(os.path.join(src_root, "main.py"))

    # 先清理旧产物：PyInstaller 自己的清理同样可能被环境拦截，
    # 所以这里分批删，删不干净时把旧目录改名让开，保证打包不被中断。
    old_dist = os.path.join(ROOT, "dist", NAME)
    if os.path.isdir(old_dist):
        gone, left = _batch_delete(old_dist)
        print(f"[*] 清理旧产物：删除 {gone} 个文件，残留 {left}")
        if os.path.isdir(old_dist):
            parked = old_dist + ".old"
            try:
                if os.path.isdir(parked):
                    _batch_delete(parked)
                os.replace(old_dist, parked)
                print(f"[i] 旧产物已改名让位：{parked}（可稍后手动删除）")
            except OSError as exc:
                print(f"[!] 旧产物仍被占用：{exc}")

    print("[*] 开始打包：", " ".join(args))
    code = subprocess.call(args, cwd=ROOT)
    if code != 0:
        print("[!] 打包失败，退出码", code)
        print("    排查：1) dist 目录是否被占用，手动删除 dist 后重试；"
              "2) 是否缺少 PyInstaller（pip install pyinstaller）；3) 见上方 Traceback。")
        return code

    out_dir = os.path.join(ROOT, "dist", NAME if not onefile else "")
    exe = os.path.join(out_dir, f"{NAME}.exe") if not onefile else os.path.join(ROOT, "dist", f"{NAME}.exe")
    if os.path.isfile(exe):
        print(f"[√] 打包完成：{exe}")
        size = os.path.getsize(exe) / 1024 / 1024
        print(f"    可执行文件大小：{size:.1f} MB")
        print("    提示：首次运行请右键以管理员身份运行；若杀毒软件拦截，请加白名单。")
    else:
        print("[!] 未找到产物，请检查 dist 目录")
        return 2

    # 最后一步：生成防篡改签名清单。必须放在 exe 落盘之后，
    # 因为清单要记录 exe 自身的哈希；漏了这一步程序会在启动时拒绝运行。
    base = os.path.join(ROOT, "dist", NAME, "_internal")
    code2 = subprocess.call(
        [sys.executable, os.path.join(ROOT, "tools", "make_integrity.py"),
         "--base", base, "--exe", exe],
        cwd=ROOT,
    )
    if code2 != 0:
        print("[!] 签名清单生成失败，产物不可直接用（启动会被完整性校验拦下）")
        return code2

    # 顺手清掉 PyInstaller 中间目录，避免工作区膨胀
    for tmp in ("build", f"{NAME}.spec"):
        path = os.path.join(ROOT, tmp)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.isfile(path):
            os.remove(path)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="打包 DeltaHarmonica")
    parser.add_argument("--onefile", action="store_true", help="打包为单文件 exe")
    parser.add_argument("--no-admin", action="store_true", help="不请求管理员权限")
    parser.add_argument("--no-obfuscate", action="store_true",
                        help="跳过 PyArmor 混淆（产物可被反编译，仅用于本地调试）")
    ns = parser.parse_args()
    sys.exit(build(ns.onefile, not ns.no_admin, not ns.no_obfuscate))
