"""
把一批社区 .lua 宏转成「内置曲谱」JSON，随安装包一起分发。

为什么单独做这一步：
    .lua 依赖用户本地的下载目录，换机器就断链。内置谱把「键名 + 修饰键」
    直接存进 JSON（走 core.score 的 key/mods 分支），不经过
    「音高 → 指法」的往返，作者写什么就弹什么，也不会被八度折叠改写。

用法：
    python tools/make_builtin_scores.py                 # 从 %USERPROFILE%\\Downloads 找
    python tools/make_builtin_scores.py --src D:\\谱      # 指定来源目录
    python tools/make_builtin_scores.py --verify        # 只校验已生成的文件

输出：assets/scores/<原文件名>.json（文件名保留中文，便于与用户的 .lua 去重）
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.lua_converter import convert_file  # noqa: E402
from core.score import load_score  # noqa: E402

#: (来源 .lua 文件名, 目标 JSON 文件名, 展示名)
BUILTINS = [
    ("父亲(零帧起手版).lua", "父亲(零帧起手版).json", "父亲（零帧起手版）"),
    ("兰亭序-（感化无名的来）.lua", "兰亭序-（感化无名的来）.json", "兰亭序（感化无名的来）"),
    ("荒.lua", "荒.json", "荒"),
    ("（三角洲适配）寂寞的人伤心的歌—得吃小曲.lua",
     "（三角洲适配）寂寞的人伤心的歌—得吃小曲.json", "寂寞的人伤心的歌 · 得吃小曲"),
    ("一路生花.lua", "一路生花.json", "一路生花"),
    ("大雨还在下.lua", "大雨还在下.json", "大雨还在下"),
    ("lemon(完整版).lua", "lemon(完整版).json", "Lemon（完整版）"),
    ("再见.lua", "再见.json", "再见"),
    ("太阳照常升起.lua", "太阳照常升起.json", "太阳照常升起"),
    ("苦命的小曲.lua", "苦命的小曲.json", "苦命的小曲"),
    ("朋友的酒.lua", "朋友的酒.json", "朋友的酒"),
]


def _default_src() -> str:
    return os.path.join(os.path.expanduser("~"), "Downloads")


def build_one(src_dir: str, lua_name: str, json_name: str, title: str) -> dict:
    src = os.path.join(src_dir, lua_name)
    if not os.path.isfile(src):
        raise FileNotFoundError(src)

    # jitter=False：内置谱要可复现，不能把随机抖动烘进文件里
    res = convert_file(src, jitter=False)
    if not res.records:
        raise RuntimeError(f"{lua_name}：未识别到有效按键")

    notes = []
    t = 0.0
    for idx, rec in enumerate(res.records):
        t += rec["gap_ms"] / 1000.0
        d = rec["duration_ms"] / 1000.0
        item = {"t": round(t, 4), "d": round(d, 4), "key": rec["note_key"]}
        pitch = res.pitches[idx] if idx < len(res.pitches) else None
        if pitch is not None:
            item["n"] = int(pitch)
        mods = [m for m in str(rec["modifier"]).split("+") if m and m != "none"]
        if mods:
            item["mods"] = mods
        notes.append(item)
        t += d

    return {
        "name": title,
        "fmt": "内置",
        "source": lua_name,
        "bpm": res.bpm,
        "notes": notes,
    }


def write(out_dir: str, src_dir: str) -> int:
    os.makedirs(out_dir, exist_ok=True)
    total = 0
    for lua_name, json_name, title in BUILTINS:
        try:
            data = build_one(src_dir, lua_name, json_name, title)
        except Exception as exc:  # noqa: BLE001
            print(f"[x] {lua_name}：{exc}")
            return 1
        path = os.path.join(out_dir, json_name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        total += len(data["notes"])
        print(f"[ok] {json_name:44s} {len(data['notes']):4d} 音符  {os.path.getsize(path) / 1024:6.1f} KB")
    print(f"[√] 共 {len(BUILTINS)} 首 / {total} 音符 -> {out_dir}")
    return 0


def verify(out_dir: str) -> int:
    bad = 0
    for _lua, json_name, title in BUILTINS:
        path = os.path.join(out_dir, json_name)
        if not os.path.isfile(path):
            print(f"[x] 缺失：{json_name}")
            bad += 1
            continue
        try:
            score = load_score(path)
        except Exception as exc:  # noqa: BLE001
            print(f"[x] 解析失败 {json_name}：{exc}")
            bad += 1
            continue
        flag = "" if score.name == title else f"（名称={score.name}）"
        print(f"[ok] {title:24s} {score.playable_count:4d} 音符 {score.duration:6.1f}s {flag}")
        if score.unmapped_count:
            print(f"     ! {score.unmapped_count} 个音符超域")
    return 1 if bad else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="生成内置 Lua 曲谱")
    parser.add_argument("--src", default=_default_src(), help="来源目录（默认 Downloads）")
    parser.add_argument("--out", default=os.path.join(ROOT, "assets", "scores"), help="输出目录")
    parser.add_argument("--verify", action="store_true", help="只校验已生成的内置谱")
    args = parser.parse_args()

    if args.verify:
        return verify(args.out)
    return write(args.out, args.src)


if __name__ == "__main__":
    sys.exit(main())
