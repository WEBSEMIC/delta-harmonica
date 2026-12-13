"""资源路径解析：同时兼容源码运行、PyInstaller(--onefile/--onedir) 与 Nuitka 打包"""

from __future__ import annotations

import os
import sys


def _candidates() -> list[str]:
    bases: list[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(meipass)
    bases.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 源码根目录
    if getattr(sys, "frozen", False) or os.path.isfile(sys.executable):
        bases.append(os.path.dirname(os.path.abspath(sys.executable)))
    return bases


def assets_dir() -> str:
    """返回 assets 目录（存在者优先，找不到时返回源码内的路径）"""
    for base in _candidates():
        path = os.path.join(base, "assets")
        if os.path.isdir(path):
            return path
    return os.path.join(_candidates()[-1], "assets")


def scores_dir() -> str:
    return os.path.join(assets_dir(), "scores")


def icon_path() -> str:
    return os.path.join(assets_dir(), "app.ico")


def user_scores_dir() -> str:
    """用户自己导入的曲谱副本目录：%APPDATA%/DeltaHarmonica/scores/user

    用户从 Downloads 导入的 .lua 会先复制到这里再入库。原因是 Downloads
    会被系统清理、也可能被用户自己整理走，一旦源文件不在了，重启后
    曲谱库就会把这条剔掉——表现就是「导入的曲子第二天不见了」。
    副本放在 APPDATA 里，和安装位置、下载目录都解耦。
    """
    from .config import app_dir

    path = os.path.join(app_dir(), "scores", "user")
    os.makedirs(path, exist_ok=True)
    return path
