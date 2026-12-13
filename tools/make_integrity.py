"""
生成防篡改签名清单 integrity.dat（打包产物落盘后执行）

为什么必须放在打包之后
----------------------
清单里要记录主程序自身的 SHA-256。主程序是在打包最后一步才写出的，
清单只能等它落盘后再算——这也是「自己校验自己」唯一可行的顺序：
    打包 → 算哈希 → 写入 _internal/integrity.dat → 分发

用法
----
    # PyInstaller 目录模式（build_pyinstaller.py 会自动调用）
    python tools/make_integrity.py --base dist/DeltaHarmonica/_internal --exe dist/DeltaHarmonica/DeltaHarmonica.exe

    # Nuitka standalone
    python tools/make_integrity.py --base dist_nuitka/main.dist --exe dist_nuitka/main.dist/DeltaHarmonica.exe

    # 只看会纳入校验的文件，不写盘
    python tools/make_integrity.py --base ... --exe ... --dry-run
"""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import guard  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="生成程序完整性签名清单")
    ap.add_argument("--base", required=True, help="待校验文件所在目录（PyInstaller 为 _internal）")
    ap.add_argument("--exe", required=True, help="主程序 exe 路径")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写文件")
    ns = ap.parse_args()

    base = os.path.abspath(ns.base)
    exe = os.path.abspath(ns.exe)
    if not os.path.isdir(base):
        print(f"[!] 目录不存在：{base}")
        return 1
    if not os.path.isfile(exe):
        print(f"[!] 主程序不存在：{exe}")
        return 1

    targets = guard.collect_targets(base)
    if not targets:
        print("[!] 没有可校验文件，检查 --base 是否指到了 _internal")
        return 1

    total = sum(os.path.getsize(os.path.join(base, t.replace("/", os.sep))) for t in targets)
    print(f"[*] 纳入校验：{len(targets)} 个文件，共 {total / 1024 / 1024:.1f} MB")
    print(f"[*] 主程序：{os.path.basename(exe)}（{os.path.getsize(exe) / 1024 / 1024:.1f} MB）")

    if ns.dry_run:
        for t in targets[:10]:
            print("    -", t)
        print("    ...")
        return 0

    try:
        path = guard.write_manifest(base, exe)
    except RuntimeError as exc:
        print(f"[!] 生成失败：{exc}")
        return 2

    # 立刻回读验证一次：确认写出的清单能被同一套逻辑验签通过，
    # 避免「生成成功但启动被拒」这种最尴尬的故障。
    try:
        import hmac
        import json

        with open(path, "r", encoding="utf-8") as fp:
            doc = json.load(fp)
        raw = json.dumps(doc["payload"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ok = hmac.compare_digest(guard.sign(raw), doc["mac"])
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 回读失败：{exc}")
        return 3

    if not ok:
        print("[!] 清单签名回读不一致")
        return 3

    size = os.path.getsize(path) / 1024
    print(f"[√] 已写出 {path}（{size:.1f} KB），签名回读一致")
    print(f"    哈希条目：{len(doc['payload']['files'])} 个 + 主程序自身")
    return 0


if __name__ == "__main__":
    sys.exit(main())
