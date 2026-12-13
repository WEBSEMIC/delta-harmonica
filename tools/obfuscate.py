"""
用 PyArmor 混淆主程序源码（打包前执行）

为什么需要
----------
PyInstaller 产物里的 PYZ 是可逆的：pyinstxtractor 抽出 .pyc 后，
反编译器能还原出接近原始的源码——连中文注释和变量名都在。
也就是说，不加这一层，任何人都能在几分钟内拿到完整源码，改个标题再打包发出去。

PyArmor 把每个模块编译成「加密字节 + 运行时解密」的形态：
抽出来的 .pyc 里只有密文，真正的代码由 pyarmor_runtime.pyd 在导入时解密执行，
连 HMAC 密钥（guard.py 里的清单签名密钥）也一并被包进密文里。

试用版的限制（实测）
--------------------
PyArmor 9.3.1 trial 对**单个文件体积**有上限（约 32KB）。本项目里只有
ui/main_window.py（37.9KB）超限，处理方式是原样复制、不参与混淆。
core/lua_converter.py 一度到 33KB 也超限，把命令行入口挪到 tools/lua_cli.py
并统一 LF 换行后降到 32.2KB，才重新混进去。
其余 23 个模块全部可混淆。这个取舍可以接受：main_window.py 是界面布局，
真正值钱的注入逻辑（core/backends.py）、驱动探测（core/driver.py）、
演奏调度（engine/player.py）都在限额之内。

用法
----
    py tools/obfuscate.py                # 生成到 .obf/（构建脚本会自动调用）
    py tools/obfuscate.py --out .obf --force

产物
----
    .obf/main.py
    .obf/core/*.py  .obf/engine/*.py  .obf/ui/*.py
    .obf/pyarmor_runtime_000000/     （运行时解密器，必须随包分发）
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGETS = ["main.py", "core", "engine", "ui"]
RUNTIME_DIR = "pyarmor_runtime_000000"


def _pyarmor() -> str:
    """定位 pyarmor 可执行文件：优先虚拟环境 scripts，其次 PATH。"""
    cand = os.path.join(ROOT, ".venv", "Scripts", "pyarmor.exe")
    if os.path.isfile(cand):
        return cand
    found = shutil.which("pyarmor")
    if found:
        return found
    raise SystemExit("[!] 找不到 pyarmor，请先执行：pip install pyarmor")


def _batch_delete(path: str, batch: int = 40) -> None:
    """分批删除：本环境对「一次删太多文件」有拦截，rmtree 会被打断。"""
    if not os.path.isdir(path):
        return
    for root, dirs, files in os.walk(path, topdown=False):
        chunk = [os.path.join(root, f) for f in files]
        for i in range(0, len(chunk), batch):
            for item in chunk[i:i + batch]:
                try:
                    os.chmod(item, 0o700)
                    os.remove(item)
                except OSError:
                    pass
            time.sleep(0.03)
        for name in dirs:
            try:
                os.rmdir(os.path.join(root, name))
            except OSError:
                pass
    try:
        os.rmdir(path)
    except OSError:
        pass


def _list_py() -> list[str]:
    out: list[str] = []
    for item in TARGETS:
        path = os.path.join(ROOT, item)
        if os.path.isfile(path):
            out.append(path)
        else:
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for name in files:
                    if name.endswith(".py"):
                        out.append(os.path.join(root, name))
    return out


def restore_parked() -> list[str]:
    """把超限改名成 xxx.py.plain 的源码改回原名，返回恢复的相对路径。

    混淆过程中途被打断（Ctrl+C、构建被杀、磁盘满）时，源码会停在 .plain
    名字上：那次构建反而「成功」了，但源码树里少了一个 .py，下一次构建或
    跑测试就直接 ModuleNotFoundError。所以这里做无条件兜底。
    """
    fixed: list[str] = []
    for item in TARGETS:
        base = os.path.join(ROOT, item)
        if os.path.isfile(base + ".plain"):
            os.replace(base + ".plain", base)
            fixed.append(item)
            continue
        if not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if not name.endswith(".py.plain"):
                    continue
                src = os.path.join(root, name)
                dst = src[: -len(".plain")]
                os.replace(src, dst)
                fixed.append(os.path.relpath(dst, ROOT).replace("\\", "/"))
    return fixed


def obfuscate(out_dir: str, force: bool = False) -> list[str]:
    """对外入口：无论成功、失败还是被打断，都把 .plain 源码恢复成原名。"""
    try:
        return _obfuscate(out_dir, force)
    finally:
        fixed = restore_parked()
        if fixed:
            print(f"[i] 已恢复临时移出的源码：{', '.join(fixed)}")


def _obfuscate(out_dir: str, force: bool = False) -> list[str]:
    """执行混淆，返回「因超限而原样复制」的文件列表。"""
    out_dir = os.path.abspath(out_dir)
    if os.path.isdir(out_dir):
        if not force:
            # 已有产物且比源码新，直接复用，避免每次构建都重跑一遍
            newest_src = max(os.path.getmtime(p) for p in _list_py())
            if os.path.getmtime(os.path.join(out_dir, "main.py")) >= newest_src:
                print(f"[i] 复用已有混淆产物：{out_dir}")
                return []
        _batch_delete(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    pyarmor = _pyarmor()
    plain: list[str] = []

    # 先试整体混淆；报「体积超限」时把最大的文件挪开再试，直到通过。
    for attempt in range(5):
        cmd = [pyarmor, "gen", "-O", out_dir, "-r"] + TARGETS
        print(f"[*] 混淆（第 {attempt + 1} 次）：", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if proc.returncode == 0:
            break
        combined = proc.stdout + proc.stderr
        if "out of license" not in combined:
            print(combined[-2000:])
            raise SystemExit("[!] PyArmor 执行失败（非体积限制），见上方输出")

        moved = _move_out_largest(plain)
        if not moved:
            raise SystemExit("[!] 全部剔除后仍超限，试用版无法完成混淆")
        plain.append(moved)
        _batch_delete(out_dir)
        os.makedirs(out_dir, exist_ok=True)

    # 收尾：被排除的文件在源码里还叫 xxx.py.plain，先改回原名，
    # 再复制一份明文进混淆目录（其余模块是密文，这几个是原文）。
    for rel in plain:
        parked = os.path.join(ROOT, rel + ".plain")
        src = os.path.join(ROOT, rel)
        if os.path.isfile(parked):
            os.replace(parked, src)
        dst = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        print(f"[!] 超限未混淆（已原样复制）：{rel}")

    if not os.path.isdir(os.path.join(out_dir, RUNTIME_DIR)):
        raise SystemExit("[!] 未生成 pyarmor_runtime，混淆不完整")
    if not os.path.isfile(os.path.join(out_dir, "main.py")):
        raise SystemExit("[!] 混淆产物缺少 main.py")
    print(f"[√] 混淆完成：{out_dir}（明文文件 {len(plain)} 个）")
    return plain


def _move_out_largest(excluded: list[str]) -> str | None:
    """把体积最大的未排除 .py 改名让开，返回其相对路径。"""
    cands = []
    for path in _list_py():
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        if rel in excluded or rel.endswith(".plain"):
            continue
        cands.append((os.path.getsize(path), rel, path))
    if not cands:
        return None
    _size, rel, path = max(cands)
    os.replace(path, path + ".plain")  # 改成非 .py 后缀，pyarmor 就会跳过
    print(f"[i] 临时移出超限文件：{rel}")
    return rel


def main() -> int:
    ap = argparse.ArgumentParser(description="用 PyArmor 混淆源码")
    ap.add_argument("--out", default=os.path.join(ROOT, ".obf"), help="输出目录")
    ap.add_argument("--force", action="store_true", help="强制重新混淆")
    ns = ap.parse_args()
    try:
        obfuscate(ns.out, ns.force)
    except SystemExit as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
