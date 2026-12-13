"""
core 层单元测试（不依赖 Qt，可直接在无 GUI 环境跑）

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import keymap, score  # noqa: E402
from core.config import AppConfig, load_config, save_config  # noqa: E402
from core.hotkeys import (  # noqa: E402
    MOD_ALT, MOD_CONTROL, HotkeyError, binding_to_text, parse_binding, validate_binding,
)

SCORES = os.path.join(ROOT, "assets", "scores")


class KeymapTest(unittest.TestCase):
    def test_coverage(self):
        lo, hi, count = keymap.coverage()
        self.assertEqual((lo, hi), (60, 85))
        self.assertEqual(count, 26)

    def test_white_keys(self):
        self.assertEqual(keymap.resolve(60).key, "Z")
        self.assertEqual(keymap.resolve(62).key, "X")
        self.assertEqual(keymap.resolve(71).key, "M")
        self.assertEqual(keymap.resolve(72).key, ",")
        self.assertEqual(keymap.resolve(60).mods, ())

    def test_sharp_and_octave(self):
        self.assertEqual(keymap.resolve(61).mods, ("MMB",))            # C#4 = 中键+Z
        self.assertEqual(keymap.resolve(73).key, ",")                  # C#5 = 中键+,
        self.assertEqual(keymap.resolve(73).mods, ("MMB",))
        self.assertEqual(keymap.resolve(74).key, "X")                  # D5 = 右键+X
        self.assertEqual(keymap.resolve(74).mods, ("RMB",))
        self.assertEqual(keymap.resolve(84).mods, ("RMB",))            # C6 = 右键+,
        self.assertEqual(keymap.resolve(85).mods, ("RMB", "MMB"))      # C#6

    def test_out_of_range(self):
        self.assertIsNone(keymap.resolve(59))
        self.assertIsNone(keymap.resolve(86))
        self.assertIsNone(keymap.resolve("abc"))

    def test_note_names(self):
        self.assertEqual(keymap.name_to_midi("C4"), 60)
        self.assertEqual(keymap.name_to_midi("C#5"), 73)
        self.assertEqual(keymap.name_to_midi("Db5"), 73)
        self.assertEqual(keymap.midi_to_name(85), "C#6")
        self.assertIsNone(keymap.name_to_midi("H2"))


class ScoreTest(unittest.TestCase):
    def test_three_formats(self):
        expect = {"测试_小星星.mid": "MIDI", "测试_欢乐颂.json": "JSON", "测试_半音阶爬升.txt": "TXT"}
        for name, fmt in expect.items():
            s = score.load_score(os.path.join(SCORES, name))
            self.assertEqual(s.fmt, fmt)
            self.assertGreater(s.playable_count, 10, name)
            self.assertEqual(s.unmapped_count, 0, name)
            self.assertGreater(s.duration, 1.0)

    def test_midi_melody_extraction(self):
        s = score.load_score(os.path.join(SCORES, "测试_小星星.mid"))
        self.assertEqual(s.note_count, 42)             # 只取主旋律轨，不含伴奏
        self.assertEqual(s.notes[0].pitch, 72)         # C5
        self.assertTrue(all(n.playable for n in s.notes))

    def test_json_invalid(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump({"notes": [{"b": 0, "db": 1, "n": "C4"}]}, fh)  # 缺 bpm
            path = fh.name
        try:
            with self.assertRaises(score.ScoreError):
                score.load_score(path)
        finally:
            os.unlink(path)

    def test_txt_invalid(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
            fh.write("Q9 1\n")
            path = fh.name
        try:
            with self.assertRaises(score.ScoreError):
                score.load_score(path)
        finally:
            os.unlink(path)

    def test_unmapped_marking(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump({"notes": [{"t": 0, "d": 0.4, "n": "C2"},
                                 {"t": 0.4, "d": 0.4, "n": "C7"}]}, fh)
            path = fh.name
        try:
            s = score.load_score(path, auto_fold=False)
            self.assertEqual(s.playable_count, 0)
            self.assertEqual(s.unmapped_count, 2)
        finally:
            os.unlink(path)


class ConfigTest(unittest.TestCase):
    def test_roundtrip_and_clamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            cfg = AppConfig(rate=9.9, jitter_min_ms=-5, jitter_max_ms=100,
                            fx=-99999, floating_opacity=1, backend="nope")
            save_config(cfg, path)
            loaded = load_config(path)
            self.assertAlmostEqual(loaded.rate, 2.0)
            self.assertEqual(loaded.jitter_min_ms, 0)
            self.assertGreaterEqual(loaded.jitter_max_ms, loaded.jitter_min_ms)
            self.assertGreaterEqual(loaded.fx, -2000)
            self.assertGreaterEqual(loaded.floating_opacity, 55)
            self.assertEqual(loaded.backend, "auto")

    def test_broken_file_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{ this is not json")
            cfg = load_config(path)
            self.assertAlmostEqual(cfg.rate, 1.0)


class HotkeyTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_binding("Ctrl+Alt+P"), (MOD_CONTROL | MOD_ALT, ord("P")))
        self.assertEqual(parse_binding("Mouse4")[1], 0x05)
        self.assertEqual(parse_binding("Alt+F1")[1], 0x70)
        with self.assertRaises(HotkeyError):
            parse_binding("Shift")
        with self.assertRaises(HotkeyError):
            parse_binding("Ctrl+P+Q")

    def test_format(self):
        self.assertEqual(binding_to_text(MOD_CONTROL | MOD_ALT, ord("P")), "Ctrl+Alt+P")
        self.assertEqual(binding_to_text(0, 0x05), "Mouse4")

    def test_validate(self):
        self.assertTrue(validate_binding("Ctrl+Alt+P")[0])
        self.assertFalse(validate_binding("Win+L")[0])
        self.assertFalse(validate_binding("Alt+F4")[0])
        ok, msg = validate_binding("P")
        self.assertTrue(ok)
        self.assertIn("误触", msg)


if __name__ == "__main__":
    unittest.main()
