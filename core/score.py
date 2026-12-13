"""
曲谱解析层（纯逻辑，不依赖 Qt）

支持四种格式：
    .mid / .midi  —— 通过 mido 解析，自动提取主旋律并做单音化处理
    .json         —— 结构化曲谱（时间/时值/音高）
    .txt          —— 极简文本谱（拍数与 BPM，便于手写）
    .lua          —— 罗技 LGS / G HUB 导出的鼠标宏，交给 core.lua_converter 静态解析

统一输出 Score 对象，每个音符已经带上口琴指法（物理键 + 修饰键）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from . import keymap

# 单个曲谱允许的最大音符数，防止异常文件拖垮内存
MAX_NOTES = 8000
# 短于该时长（秒）的音符视为脏数据丢弃
MIN_NOTE_DURATION = 0.03


class ScoreError(Exception):
    """曲谱解析错误（携带人类可读原因）"""


@dataclass
class Note:
    """一个已经映射到口琴指法的音符"""

    t: float                       # 相对曲首的时间（秒）
    d: float                       # 时值（秒）
    pitch: Optional[int]           # MIDI 音高，None 表示休止
    key: Optional[str] = None      # 物理音阶键，None 表示无法映射
    mods: Tuple[str, ...] = ()     # 修饰键组合

    @property
    def playable(self) -> bool:
        return self.key is not None

    @property
    def label(self) -> str:
        if self.pitch is None:
            return "休止"
        name = keymap.midi_to_name(self.pitch)
        if not self.playable:
            return f"{name} (超出口琴音域)"
        mods = "/".join(self.mods) if self.mods else ""
        return f"{name} → {mods + '+' if mods else ''}{self.key}"


@dataclass
class Score:
    """解析完成的曲谱"""

    name: str
    fmt: str
    path: str
    notes: List[Note] = field(default_factory=list)
    duration: float = 0.0
    warnings: List[str] = field(default_factory=list)

    @property
    def note_count(self) -> int:
        return len(self.notes)

    @property
    def playable_count(self) -> int:
        return sum(1 for n in self.notes if n.playable)

    @property
    def unmapped_count(self) -> int:
        return sum(1 for n in self.notes if n.pitch is not None and not n.playable)

    def summary(self) -> str:
        return f"{self.name} · {self.fmt} · {self.playable_count} 音符 · {self.duration:.1f}s"


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------


def _pitch_from_key(key: str, mods: Sequence[str]) -> Optional[int]:
    """由「音阶键 + 修饰键 token」反推 MIDI 音高（内置 Lua 谱用，避免音高往返丢精度）"""
    if not key:
        return None
    octave = 0
    if keymap.MOD_LOW in mods:
        octave -= 1
    if keymap.MOD_HIGH in mods:
        octave += 1
    sharp = 1 if keymap.MOD_SHARP in mods else 0
    try:
        if key == keymap.HIGH_KEY:
            base = keymap._high_pitch(octave)          # noqa: SLF001 - 同包内部工具
        else:
            base = keymap._white_pitch(keymap.SCALE_KEYS.index(key), octave)  # noqa: SLF001
    except (ValueError, IndexError):
        return None
    return base + sharp


_JSON_KEY_ALIASES = {
    "z": "Z", "x": "X", "c": "C", "v": "V", "b": "B", "n": "N", "m": "M",
    "1": "Z", "2": "X", "3": "C", "4": "V", "5": "B", "6": "N", "7": "M",
    ",": ",", "comma": ",", "commakey": ",", "i": ",", "high1": ",",
}

_JSON_MOD_ALIASES = {
    "lmb": keymap.MOD_LOW, "left_hold": keymap.MOD_LOW, "low": keymap.MOD_LOW,
    "rmb": keymap.MOD_HIGH, "right_hold": keymap.MOD_HIGH, "high": keymap.MOD_HIGH,
    "mmb": keymap.MOD_SHARP, "mid_hold": keymap.MOD_SHARP, "sharp": keymap.MOD_SHARP,
}


def _clean_notes(raw: Sequence[Sequence], auto_fold: bool = True) -> Tuple[List[Note], List[str]]:
    """把 (时间, 时值, 音高[, 音阶键, 修饰键]) 整理成有序、单音化的 Note 列表

    第 4/5 项可选：给了音阶键就按指法直用（内置 Lua 谱走这条路），
    没给才按音高解析并做八度折叠（MIDI / TXT / 普通 JSON 走那条路）。
    """
    warns: List[str] = []
    items = []
    for row in raw:
        t, d, p = row[0], row[1], row[2]
        key = row[3] if len(row) > 3 else None
        mods = tuple(row[4]) if len(row) > 4 and row[4] else ()
        try:
            t = float(t)
            d = float(d)
        except (TypeError, ValueError):
            continue
        if d <= 0:
            continue
        if p is not None:
            try:
                p = int(p)
            except (TypeError, ValueError):
                p = None
        if key:
            key = str(key)
            if key != keymap.HIGH_KEY:
                key = key.upper()
        else:
            key = None
        if key is not None and p is None:
            p = _pitch_from_key(key, mods)
        items.append((max(0.0, t), d, p, key, mods))

    items.sort(key=lambda x: (x[0], -(x[2] or 0)))
    if not items:
        raise ScoreError("曲谱中没有任何有效音符")

    # 自动八度折叠：只对「按音高解析」的音符生效；整首都是指法谱时无需折叠
    shift = 0
    by_pitch = [it for it in items if it[3] is None]
    if auto_fold and by_pitch:
        best = None
        for cand in (0, 12, -12, 24, -24):
            mapped = sum(1 for _, _, p, _k, _m in by_pitch
                         if p is None or keymap.resolve(p + cand) is not None)
            if best is None or mapped > best[0]:
                best = (mapped, cand)
        shift = best[1] if best else 0
        if shift:
            warns.append(f"自动八度折叠 {shift:+d} 半音，以适配口琴音域 C4~C#6")

    notes: List[Note] = []
    for idx, (t, d, p, key, mods) in enumerate(items):
        # 单音化：截断到下一个音符起点，避免叠音导致按键错乱
        if idx + 1 < len(items):
            next_t = items[idx + 1][0]
            if next_t > t and next_t - t < d:
                d = next_t - t
        if d < MIN_NOTE_DURATION:
            continue
        if key is not None:
            notes.append(Note(t=round(t, 4), d=round(d, 4), pitch=p, key=key, mods=mods))
            continue
        if p is None:
            notes.append(Note(t=round(t, 4), d=round(d, 4), pitch=None))
            continue
        pitch = p + shift
        fing = keymap.resolve(pitch)
        notes.append(Note(
            t=round(t, 4),
            d=round(d, 4),
            pitch=pitch,
            key=fing.key if fing else None,
            mods=fing.mods if fing else (),
        ))

    if not notes:
        raise ScoreError("曲谱中没有任何有效音符")
    if len(notes) > MAX_NOTES:
        warns.append(f"音符过多（{len(notes)}），已截断为前 {MAX_NOTES} 个")
        notes = notes[:MAX_NOTES]

    unmapped = sum(1 for n in notes if n.pitch is not None and not n.playable)
    if unmapped:
        warns.append(f"{unmapped} 个音符超出口琴音域，演奏时将跳过（节奏保留）")
    return notes, warns


# ---------------------------------------------------------------------------
# MIDI
# ---------------------------------------------------------------------------


def _build_tempo_map(mido_mod, mf) -> List[Tuple[int, int]]:
    """收集全局速度表：[(绝对 tick, 每拍微秒), ...]，按 tick 升序"""
    events: List[Tuple[int, int]] = [(0, 500000)]
    for track in mf.tracks:
        abs_tick = 0
        for msg in track:
            abs_tick += msg.time
            if msg.type == "set_tempo":
                events.append((abs_tick, msg.tempo))
    events.sort(key=lambda x: x[0])
    # 去重（同一 tick 以最后一个为准）
    merged: List[Tuple[int, int]] = []
    for tick, tempo in events:
        if merged and merged[-1][0] == tick:
            merged[-1] = (tick, tempo)
        else:
            merged.append((tick, tempo))
    return merged


def _tick_to_sec(tick: float, ticks_per_beat: int, tempo_map: List[Tuple[int, int]]) -> float:
    """按速度表把 tick 换算为秒"""
    if ticks_per_beat <= 0:
        return 0.0
    total = 0.0
    prev_tick, prev_tempo = tempo_map[0]
    for cur_tick, cur_tempo in tempo_map[1:]:
        if tick <= cur_tick:
            break
        total += (cur_tick - prev_tick) / ticks_per_beat * (prev_tempo / 1_000_000.0)
        prev_tick, prev_tempo = cur_tick, cur_tempo
    total += max(0.0, tick - prev_tick) / ticks_per_beat * (prev_tempo / 1_000_000.0)
    return total


def _parse_midi(path: str, auto_fold: bool = True) -> Score:
    try:
        import mido
    except ImportError as exc:  # pragma: no cover
        raise ScoreError("缺少 mido 依赖，无法解析 MIDI 文件（pip install mido）") from exc

    try:
        mf = mido.MidiFile(path)
    except Exception as exc:
        raise ScoreError(f"MIDI 文件无法打开：{exc}") from exc

    if mf.type == 2:
        raise ScoreError("不支持 MIDI Type 2（多序列）文件，请先转换为 Type 0/1")

    ticks_per_beat = mf.ticks_per_beat
    tempo_map = _build_tempo_map(mido, mf)

    # 逐轨提取音符，用于挑选主旋律
    track_notes: List[List[Tuple[float, float, int]]] = []
    for track in mf.tracks:
        abs_tick = 0
        active: Dict[int, Tuple[float, int]] = {}
        collected: List[Tuple[float, float, int]] = []
        for msg in track:
            abs_tick += msg.time
            if msg.type == "note_on" and msg.velocity > 0 and msg.channel != 9:
                active[msg.note] = (_tick_to_sec(abs_tick, ticks_per_beat, tempo_map), msg.velocity)
            elif msg.type in ("note_off",) or (msg.type == "note_on" and msg.velocity == 0):
                if msg.note in active:
                    start, vel = active.pop(msg.note)
                    end = _tick_to_sec(abs_tick, ticks_per_beat, tempo_map)
                    if end - start >= MIN_NOTE_DURATION:
                        collected.append((start, end - start, msg.note))
        # 未闭合的音符按最后一拍收尾
        total_sec = _tick_to_sec(abs_tick, ticks_per_beat, tempo_map)
        for note, (start, _vel) in active.items():
            collected.append((start, max(MIN_NOTE_DURATION, total_sec - start), note))
        collected.sort(key=lambda x: x[0])
        track_notes.append(collected)

    if not track_notes or not any(track_notes):
        raise ScoreError("MIDI 中没有找到任何音符（可能全是打击乐或空轨）")

    # 主旋律挑选：音符最多的轨道；数量接近时优先平均音高更高的轨道
    scored = []
    for idx, notes in enumerate(track_notes):
        if not notes:
            continue
        avg_pitch = sum(n[2] for n in notes) / len(notes)
        scored.append((len(notes), avg_pitch, idx, notes))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    melody = scored[0][3]

    warns: List[str] = [f"已从 {len(track_notes)} 个轨道的 MIDI 中提取主旋律（{len(melody)} 个音符）"]
    notes, extra = _clean_notes([(t, d, p) for t, d, p in melody], auto_fold=auto_fold)
    warns.extend(extra)

    duration = max((n.t + n.d) for n in notes)
    return Score(
        name=os.path.splitext(os.path.basename(path))[0],
        fmt="MIDI",
        path=path,
        notes=notes,
        duration=duration,
        warnings=warns,
    )


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def _parse_json(path: str, auto_fold: bool = True) -> Score:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ScoreError(f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列 —— {exc.msg}") from exc
    except OSError as exc:
        raise ScoreError(f"文件读取失败：{exc}") from exc

    if isinstance(data, list):
        data = {"notes": data}
    if not isinstance(data, dict):
        raise ScoreError("JSON 顶层必须是对象或数组")

    raw_notes = data.get("notes")
    if not isinstance(raw_notes, list) or not raw_notes:
        raise ScoreError("JSON 缺少 notes 数组，或数组为空")

    bpm = float(data.get("bpm", 0) or 0)
    beat_sec = 60.0 / bpm if bpm > 0 else None

    raw: List[Sequence] = []
    for i, item in enumerate(raw_notes):
        if not isinstance(item, dict):
            raise ScoreError(f"notes[{i}] 必须是对象")

        # 指法直存（内置 Lua 谱）：key = "z" / ","，mods = ["RMB","MMB"]，
        # 这样不必经过「音高 -> 指法」的往返，作者写什么就弹什么。
        key = None
        key_src = item.get("key")
        if key_src not in (None, ""):
            key = _JSON_KEY_ALIASES.get(str(key_src).strip().lower())
            if key is None:
                raise ScoreError(f"notes[{i}] 指法键无法识别：{key_src!r}")
        mods: Tuple[str, ...] = ()
        mods_src = item.get("mods") or item.get("modifier")
        if mods_src:
            if isinstance(mods_src, str):
                mods_src = [m for m in mods_src.replace("+", ",").split(",") if m.strip()]
            if not isinstance(mods_src, (list, tuple)):
                raise ScoreError(f"notes[{i}] mods 必须是数组")
            picked = []
            for tok in mods_src:
                mapped = _JSON_MOD_ALIASES.get(str(tok).strip().lower())
                if mapped is None:
                    raise ScoreError(f"notes[{i}] 修饰键无法识别：{tok!r}")
                if mapped not in picked:
                    picked.append(mapped)
            mods = tuple(picked)

        pitch_src = item.get("n", item.get("note", item.get("pitch")))
        pitch = keymap.name_to_midi(pitch_src) if not isinstance(pitch_src, int) else int(pitch_src)
        if pitch_src is not None and pitch is None:
            raise ScoreError(f"notes[{i}] 音高无法识别：{pitch_src!r}")

        if "b" in item and not beat_sec:
            raise ScoreError(f"notes[{i}] 使用了拍单位 b，但文件缺少 bpm 字段")
        if "b" in item and beat_sec:  # 以「拍」表示的时间
            t = float(item["b"]) * beat_sec
        else:
            t = float(item.get("t", item.get("time", item.get("start", 0))))

        if "db" in item and beat_sec:
            d = float(item["db"]) * beat_sec
        else:
            d = float(item.get("d", item.get("dur", item.get("duration", 0.5))))

        raw.append((t, d, pitch, key, mods))

    notes, warns = _clean_notes(raw, auto_fold=auto_fold)
    duration = max(n.t + n.d for n in notes)
    return Score(
        name=str(data.get("name") or os.path.splitext(os.path.basename(path))[0]),
        fmt=str(data.get("fmt") or "JSON"),
        path=path,
        notes=notes,
        duration=duration,
        warnings=warns,
    )


# ---------------------------------------------------------------------------
# TXT
# ---------------------------------------------------------------------------


_KEY_TO_PITCH = {k: keymap._white_pitch(i, 0) for i, k in enumerate(keymap.SCALE_KEYS)}
_KEY_TO_PITCH[keymap.HIGH_KEY] = keymap._high_pitch(0)
_KEY_TO_PITCH["I"] = keymap._high_pitch(0)

_REST_TOKENS = {"-", "r", "rest", "0", "_"}


def _parse_txt(path: str, auto_fold: bool = True) -> Score:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            lines = fh.readlines()
    except OSError as exc:
        raise ScoreError(f"文件读取失败：{exc}") from exc

    name = os.path.splitext(os.path.basename(path))[0]
    bpm = 100.0
    raw: List[Tuple[float, float, Optional[int]]] = []
    t = 0.0
    beat_sec = 60.0 / bpm

    for lineno, line in enumerate(lines, 1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        # 指令行：bpm 100 / name 小星星
        low = s.lower()
        if low.startswith("bpm"):
            parts = s.replace(":", " ").replace("=", " ").split()
            if len(parts) < 2:
                raise ScoreError(f"第 {lineno} 行：bpm 指令缺少数值")
            try:
                bpm = float(parts[1])
            except ValueError as exc:
                raise ScoreError(f"第 {lineno} 行：bpm 数值非法") from exc
            if bpm <= 0:
                raise ScoreError(f"第 {lineno} 行：bpm 必须大于 0")
            beat_sec = 60.0 / bpm
            continue
        if low.startswith("name"):
            name = s.split(None, 1)[1].strip() if len(s.split(None, 1)) > 1 else name
            continue

        parts = s.replace(":", " ").replace("=", " ").replace(",", " ,").split()
        if len(parts) < 2:
            raise ScoreError(f"第 {lineno} 行：格式应为「音符 时值（拍）」，例如 “Z 1”")
        token, dur_s = parts[0], parts[1]
        try:
            beats = float(dur_s)
        except ValueError as exc:
            raise ScoreError(f"第 {lineno} 行：时值「{dur_s}」不是数字") from exc
        if beats <= 0:
            raise ScoreError(f"第 {lineno} 行：时值必须大于 0")

        tok = token.strip()
        if tok.lower() in _REST_TOKENS:
            pitch = None
        elif tok.upper() in _KEY_TO_PITCH:
            pitch = _KEY_TO_PITCH[tok.upper()]
        else:
            pitch = keymap.name_to_midi(tok)
            if pitch is None:
                raise ScoreError(f"第 {lineno} 行：无法识别的音符「{tok}」")
        dur = beats * beat_sec
        raw.append((t, dur, pitch))
        t += dur

    if not raw:
        raise ScoreError("TXT 曲谱中没有任何音符行")

    notes, warns = _clean_notes(raw, auto_fold=auto_fold)
    warns.insert(0, f"TXT 谱按 BPM={bpm:g} 换算拍数（1 拍 = {beat_sec * 1000:.0f}ms）")
    duration = max(n.t + n.d for n in notes)
    return Score(name=name, fmt="TXT", path=path, notes=notes, duration=duration, warnings=warns)


# ---------------------------------------------------------------------------
# 罗技 Lua 宏（转换为口琴指法序列）
# ---------------------------------------------------------------------------


def _parse_lua(path: str, auto_fold: bool = True) -> Score:
    """
    罗技 Lua 宏：交给 core.lua_converter 做纯文本静态解析。
    宏里已经是「音阶键 + 鼠标修饰键」，天生就在口琴音域内，
    因此 auto_fold 对 .lua 无意义（保留参数只为与其它解析器签名一致）。
    """
    from .lua_converter import LuaConvertError, convert_file

    try:
        res = convert_file(path)
    except LuaConvertError as exc:
        raise ScoreError(str(exc)) from exc

    if not res.records:
        reason = res.errors[-1] if res.errors else "未识别到有效口琴按键，可能为非口琴宏或格式过复杂"
        raise ScoreError(reason)

    notes: List[Note] = []
    for t, d, pitch, key, mods in res.timed_notes():
        notes.append(Note(t=t, d=round(d, 4), pitch=pitch, key=key, mods=mods))

    duration = max((n.t + n.d) for n in notes)
    warns: List[str] = [f"罗技 Lua 宏静态转换：{res.button_map_text()}"]
    warns.extend(res.warnings)
    if res.errors:
        warns.append(f"{len(res.errors)} 行未能解析，已跳过（详见转换预览）")
        warns.extend(res.errors[:5])

    return Score(
        name=res.name or os.path.splitext(os.path.basename(path))[0],
        fmt="Logitech Lua",
        path=path,
        notes=notes,
        duration=duration,
        warnings=warns,
    )


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------


SUPPORTED_EXTS = (".mid", ".midi", ".json", ".txt", ".lua")


def load_score(path: str, auto_fold: bool = True) -> Score:
    """按扩展名解析曲谱，失败抛 ScoreError"""
    if not os.path.isfile(path):
        raise ScoreError(f"文件不存在：{path}")
    ext = os.path.splitext(path)[1].lower()
    if ext in (".mid", ".midi"):
        return _parse_midi(path, auto_fold=auto_fold)
    if ext == ".json":
        return _parse_json(path, auto_fold=auto_fold)
    if ext == ".txt":
        return _parse_txt(path, auto_fold=auto_fold)
    if ext == ".lua":
        return _parse_lua(path, auto_fold=auto_fold)
    raise ScoreError(f"不支持的格式：{ext}（仅支持 .mid/.midi/.json/.txt/.lua）")
