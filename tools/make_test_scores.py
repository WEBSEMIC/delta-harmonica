"""
生成 3 个测试曲谱（MIDI / JSON / TXT 各一），用于验证解析器与演奏引擎。

运行：python tools/make_test_scores.py
产物：assets/scores/*.mid / *.json / *.txt
"""

from __future__ import annotations

import json
import os

import mido

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "assets", "scores")


def pitch(name: str) -> int:
    names = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6,
             "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}
    letter, octave = name[:-1], int(name[-1])
    return 12 * (octave + 1) + names[letter]


def make_midi() -> str:
    """小星星（C5 起，含一条伴奏轨，用于验证主旋律提取）"""
    bpm = 108
    melody = [
        ("C5", 1), ("C5", 1), ("G5", 1), ("G5", 1), ("A5", 1), ("A5", 1), ("G5", 2),
        ("F5", 1), ("F5", 1), ("E5", 1), ("E5", 1), ("D5", 1), ("D5", 1), ("C5", 2),
        ("G5", 1), ("G5", 1), ("F5", 1), ("F5", 1), ("E5", 1), ("E5", 1), ("D5", 2),
        ("G5", 1), ("G5", 1), ("F5", 1), ("F5", 1), ("E5", 1), ("E5", 1), ("D5", 2),
        ("C5", 1), ("C5", 1), ("G5", 1), ("G5", 1), ("A5", 1), ("A5", 1), ("G5", 2),
        ("F5", 1), ("F5", 1), ("E5", 1), ("E5", 1), ("D5", 1), ("D5", 1), ("C5", 2),
    ]
    bass = [("C4", 2), ("C4", 2), ("F4", 2), ("C4", 2), ("G4", 2), ("C4", 2)]

    mf = mido.MidiFile(ticks_per_beat=480, type=1)
    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=0))
    meta.append(mido.MetaMessage("track_name", name="Twinkle", time=0))
    mf.tracks.append(meta)

    def build(events, channel, velocity):
        track = mido.MidiTrack()
        last = 0
        for name, beats in events:
            ticks = int(beats * 480)
            track.append(mido.Message("note_on", note=pitch(name), velocity=velocity,
                                      time=0, channel=channel))
            track.append(mido.Message("note_off", note=pitch(name), velocity=0,
                                      time=ticks, channel=channel))
            last += ticks
        return track, last

    mel_track, _mel_ticks = build(melody, 0, 100)
    mf.tracks.append(mel_track)

    # 伴奏铺底（音符数更少，确保主旋律挑选逻辑选中上面那条轨）
    bass_track = mido.MidiTrack()
    for _round in range(3):
        for name, beats in bass:
            bass_track.append(mido.Message("note_on", note=pitch(name) - 12, velocity=45,
                                           time=0, channel=1))
            bass_track.append(mido.Message("note_off", note=pitch(name) - 12, velocity=0,
                                           time=int(beats * 480), channel=1))
    mf.tracks.append(bass_track)

    path = os.path.join(OUT, "测试_小星星.mid")
    mf.save(path)
    return path


def make_json() -> str:
    """欢乐颂片段（含休止与不同时值，用于验证 JSON 校验）"""
    bpm = 96
    seq = [
        ("E4", 1), ("E4", 1), ("F4", 1), ("G4", 1),
        ("G4", 1), ("F4", 1), ("E4", 1), ("D4", 1),
        ("C4", 1), ("C4", 1), ("D4", 1), ("E4", 1),
        ("E4", 1.5), ("D4", 0.5), ("D4", 2),
        (None, 1),
        ("E4", 1), ("E4", 1), ("F4", 1), ("G4", 1),
        ("G4", 1), ("F4", 1), ("E4", 1), ("D4", 1),
        ("C4", 1), ("C4", 1), ("D4", 1), ("E4", 1),
        ("D4", 1.5), ("C4", 0.5), ("C4", 2),
    ]
    data = {"name": "测试_欢乐颂", "bpm": bpm, "notes": []}
    cursor = 0.0
    for name, beats in seq:
        data["notes"].append({"b": round(cursor, 3), "db": beats, "n": name})
        cursor += beats

    path = os.path.join(OUT, "测试_欢乐颂.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    return path


def make_txt() -> str:
    """半音阶爬升练习（C4 -> C6，验证八度/升半音修饰键组合）"""
    lines = [
        "# 守夜人口琴 · 半音阶爬升练习",
        "# 格式：音名 时值（拍）。bpm 决定速度。",
        "name 测试_半音阶爬升",
        "bpm 120",
    ]
    base = pitch("C4")
    for i in range(25):  # C4 ~ C6
        names = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
        p = base + i
        lines.append(f"{names[p % 12]}{p // 12 - 1} 0.5")
        if i % 6 == 5:
            lines.append("- 0.5")
    lines.append("C6 2")

    path = os.path.join(OUT, "测试_半音阶爬升.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for p in (make_midi(), make_json(), make_txt()):
        print("已生成：", p)
