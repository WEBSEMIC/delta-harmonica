"""
罗技 Lua 宏批量转换命令行（不启动 GUI，不做任何注入）

用法：
    python tools/lua_cli.py "C:\\Downloads\\父亲.lua"            # 单文件，打印前 20 音
    python tools/lua_cli.py C:\\Downloads\\lua --out out          # 整个目录 -> out/*.notes.json
    python tools/lua_cli.py song.lua --speed 1.25 --table        # 变速 + 全量表格
    python tools/lua_cli.py song.lua --json -                    # 标准 JSON 输出到 stdout

适用场景：先把一批社区脚本转成 JSON 巡检一遍（看音符数、时长、告警），
确认没问题再拖进主界面【导入曲谱】。转换只读文本，不加载 Lua。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import keymap                      # noqa: E402
from core.lua_converter import convert_file  # noqa: E402

MOD_TEXT = {
    "none": "—",
    "left_hold": "左·降八度",
    "right_hold": "右·升八度",
    "mid_hold": "中·升半音",
    "left_hold+mid_hold": "左+中",
    "right_hold+mid_hold": "右+中",
}


def _print_table(res, limit: int = 0) -> None:
    rows = res.records if limit <= 0 else res.records[:limit]
    print(f"{'#':>4}  {'简谱':<6} {'键':<4} {'修饰':<12} {'时长':>6} {'间隙':>6}  音名")
    for i, rec in enumerate(rows, 1):
        pitch = res.pitches[i - 1]
        name = keymap.midi_to_name(pitch) if pitch is not None else "?"
        hint = (res.hints[i - 1] if i - 1 < len(res.hints) else "") or ""
        print(f"{i:>4}  {hint:<6} {rec['note_key']:<4} "
              f"{MOD_TEXT.get(rec['modifier'], rec['modifier']):<12} "
              f"{rec['duration_ms']:>5}ms {rec['gap_ms']:>5}ms  {name:>4}")
    if limit > 0 and len(res.records) > limit:
        print(f"… 共 {len(res.records)} 个音符，仅显示前 {limit} 个")


def _report(path: str, res, table: bool, limit: int) -> None:
    print("=" * 78)
    print(os.path.basename(path), "->", res.summary())
    print("修饰键映射：", res.button_map_text())
    for w in res.warnings:
        print("  !", w)
    for e in res.errors[:20]:
        print("  x", e)
    if len(res.errors) > 20:
        print(f"  x … 另有 {len(res.errors) - 20} 条错误")
    if table:
        _print_table(res, limit)


def main() -> int:
    ap = argparse.ArgumentParser(description="罗技 Lua 宏 -> 引擎音符序列 JSON")
    ap.add_argument("target", help=".lua 文件，或包含 .lua 的目录")
    ap.add_argument("--out", help="输出目录（默认与源文件同目录）")
    ap.add_argument("--speed", type=float, default=1.0, help="速率倍数，默认 1.0")
    ap.add_argument("--table", action="store_true", help="打印逐音表格")
    ap.add_argument("--limit", type=int, default=20, help="表格最多显示多少行，0=全部")
    args = ap.parse_args()

    if os.path.isdir(args.target):
        files = sorted(glob.glob(os.path.join(args.target, "*.lua")))
    else:
        files = [args.target]
    if not files:
        print("[!] 没有找到任何 .lua 文件")
        return 2

    out_dir = args.out or os.path.dirname(os.path.abspath(files[0]))
    if args.out:
        os.makedirs(out_dir, exist_ok=True)

    failed = 0
    for path in files:
        try:
            res = convert_file(path, speed=args.speed)
        except Exception as exc:  # noqa: BLE001
            print(f"[x] {path}: {exc}")
            failed += 1
            continue
        _report(path, res, args.table, args.limit)
        if not res.records:
            failed += 1
            continue
        stem = os.path.splitext(os.path.basename(path))[0]
        dest = os.path.join(out_dir, stem + ".notes.json")
        with open(dest, "w", encoding="utf-8") as fh:
            json.dump(res.records, fh, ensure_ascii=False, indent=2)
        print("  ->", dest, f"({len(res.records)} 音符)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
