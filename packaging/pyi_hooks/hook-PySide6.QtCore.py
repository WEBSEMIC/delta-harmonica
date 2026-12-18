"""裁剪版 QtCore 钩子：语言包只保留简体中文，去掉其余 90 多个 locale。"""

import os

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

KEEP_TRANSLATIONS = {"qt_zh_CN.qm", "qtbase_zh_CN.qm"}

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
datas = [(src, dst) for src, dst in datas if os.path.basename(src) in KEEP_TRANSLATIONS]
