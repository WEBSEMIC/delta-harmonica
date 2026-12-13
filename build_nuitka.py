"""
Nuitka 编译脚本（备选路线，当前环境不可用，保留以备升级）

前置：
    pip install nuitka ordered-set zstandard
    需要一个 C 编译器：MSVC（Visual Studio 生成工具）
    ⚠ 已实测：Nuitka 4.4 不再支持 Python 3.13 的 MinGW 后端
      （报 "cannot use '--mingw64' on Python version 3.13 or higher"），
      本机又没装 MSVC，所以这条路目前走不通。装了 VS 生成工具后可用。

用法（项目根目录执行）：
    python build_nuitka.py
    python build_nuitka.py --onefile
    python build_nuitka.py --no-admin

产物：
    dist_nuitka/main.dist/DeltaHarmonica.exe

为什么值得保留：
    Nuitka 把 Python 编译成机器码，是防逆向的上一级台阶——
    「改代码」从「改一段字节码」变成「改汇编并重排指针」。
    一旦环境具备 MSVC，这个脚本跑完同样会补签 integrity.dat，
    与 PyInstaller 产物共用同一套防篡改闸门。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
NAME = "DeltaHarmonica"


def build(onefile: bool, admin: bool) -> int:
    if importlib.util.find_spec("nuitka") is None:
        print("[!] 未安装 Nuitka，请先执行：pip install nuitka ordered-set zstandard")
        return 1

    args = [
        sys.executable, "-m", "nuitka",
        "--standalone",
        "--enable-plugin=pyside6",
        "--assume-yes-for-downloads",
        "--windows-console-mode=disable",
        "--windows-icon-from-ico=assets/app.ico",
        "--include-data-dir=assets=assets",
        "--include-data-file=使用说明.md=使用说明.md",
        f"--output-filename={NAME}.exe",
        "--output-dir=dist_nuitka",
        "--company-name=DeltaHarmonica",
        "--product-name=守夜人·口琴演奏台",
        "--file-description=Delta Force Harmonica Auto Player",
        "--file-version=1.0.0.0",
        "--product-version=1.0.0.0",
    ]
    if admin:
        args.append("--windows-uac-admin")
    if onefile:
        args.append("--onefile")
    args.append("main.py")

    print("[*] 开始编译：", " ".join(args))
    code = subprocess.call(args, cwd=ROOT)
    if code == 0:
        print("[√] 编译完成，产物位于 dist_nuitka/ 下")
        print("    说明：Nuitka 默认按 PerMonitorV2 声明 DPI，无边框置顶同样由运行时 SetWindowPos 保证。")

        # Nuitka 产物同样受完整性闸门约束（core/guard.py 用 __compiled__ 识别），
        # 所以必须补签清单，否则一启动就报「缺少完整性清单」。
        out = os.path.join(ROOT, "dist_nuitka", "main.dist")
        exe = os.path.join(out, f"{NAME}.exe")
        if os.path.isfile(exe):
            subprocess.call(
                [sys.executable, os.path.join(ROOT, "tools", "make_integrity.py"),
                 "--base", out, "--exe", exe],
                cwd=ROOT,
            )
    else:
        print("[!] 编译失败，退出码", code)
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="用 Nuitka 编译 DeltaHarmonica")
    parser.add_argument("--onefile", action="store_true", help="单文件模式")
    parser.add_argument("--no-admin", action="store_true", help="不请求管理员权限")
    ns = parser.parse_args()
    sys.exit(build(ns.onefile, not ns.no_admin))
