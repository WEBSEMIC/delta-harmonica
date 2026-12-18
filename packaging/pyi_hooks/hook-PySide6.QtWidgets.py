"""裁剪版 QtWidgets 钩子：保留 Windows 11 风格插件，其余不收。"""

import os

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

KEEP_BINARIES = {"qmodernwindowsstyle.dll"}

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [(src, dst) for src, dst in binaries if os.path.basename(src) in KEEP_BINARIES]
datas = [(src, dst) for src, dst in datas if os.path.basename(src) in {"qt_zh_CN.qm", "qtbase_zh_CN.qm"}]
