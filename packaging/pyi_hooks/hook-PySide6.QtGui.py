"""裁剪版 QtGui 钩子：只保留 Windows 平台插件与 ICO 图标插件。

去掉：图片格式插件（tiff/webp/jpeg 等，主程序只用 PNG 与 ICO，
PNG 解码内置于 QtGui）、qdirect2d/qminimal 平台插件、
虚拟键盘、SVG 图标引擎与触摸插件。
"""

import os

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

KEEP_BINARIES = {"qwindows.dll", "qoffscreen.dll", "qico.dll"}
KEEP_TRANSLATIONS = {"qt_zh_CN.qm", "qtbase_zh_CN.qm"}

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [(src, dst) for src, dst in binaries if os.path.basename(src) in KEEP_BINARIES]
datas = [(src, dst) for src, dst in datas if os.path.basename(src) in KEEP_TRANSLATIONS]
