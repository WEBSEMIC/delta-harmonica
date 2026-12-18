"""裁剪版 PySide6 钩子：只收集实际导入的 Qt 模块，不整包收集 opengl32sw 等大文件。

PyInstaller 自带 hook-PySide6.py 会调用 collect_extra_binaries()，额外收集
opengl32sw.dll（20.6 MB，软件 OpenGL 兜底）。本项目只用 Qt Widgets 光栅绘制，
不需要 OpenGL/QML/Quick/PDF，所以这里跳过它；QtCore/QtGui/QtWidgets 等
实际用到的库仍由各自模块钩子与依赖分析自动收集。
"""

from PyInstaller.utils.hooks import check_requirement
from PyInstaller.utils.hooks.qt import pyside6_library_info, ensure_single_qt_bindings_package

ensure_single_qt_bindings_package("PySide6")

hiddenimports = []
binaries = []
datas = []

if pyside6_library_info.version is not None:
    hiddenimports = ["shiboken6", "inspect"]
    if check_requirement("PySide6 >= 6.4.0"):
        hiddenimports += ["PySide6.support.deprecated"]
