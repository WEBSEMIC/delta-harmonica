"""内置曲谱：JSON 指法直存 + 按版本播种 / 去重替换"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import builtin  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.score import load_score  # noqa: E402


class ScoreJsonFingeringTest(unittest.TestCase):
    def test_builtin_file_keeps_fingering(self):
        path = os.path.join(builtin.scores_dir(), "荒.json")
        self.assertTrue(os.path.isfile(path), path)
        score = load_score(path)
        self.assertGreater(score.playable_count, 80)
        self.assertEqual(score.unmapped_count, 0)
        self.assertEqual(score.fmt, "内置")
        # 指法直存：每个音都必须带 key，mods 只能是 keymap 的三个 token
        for note in score.notes:
            self.assertIsNotNone(note.key, note)
            self.assertTrue(set(note.mods) <= {"LMB", "RMB", "MMB"}, note.mods)

    def test_key_alias_and_mods_alias(self):
        import json
        import tempfile

        data = {"name": "别名测试", "notes": [
            {"t": 0.0, "d": 0.2, "key": "Z", "n": 60},
            {"t": 0.3, "d": 0.2, "key": "i", "mods": ["right_hold", "mmb"]},
            {"t": 0.6, "d": 0.2, "key": ",", "mods": ["RMB"]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alias.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            score = load_score(path)
        self.assertEqual([n.key for n in score.notes], ["Z", ",", ","])
        self.assertEqual(score.notes[0].mods, ())
        self.assertEqual(score.notes[1].mods, ("RMB", "MMB"))


class EnsureBuiltinTest(unittest.TestCase):
    def setUp(self):
        # 用户副本目录落到临时目录，别把测试数据写进真实的 %APPDATA%
        self._tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.object(builtin, "_user_dir",
                                        return_value=self._tmp.name)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(self._tmp.cleanup)

    def _cfg(self):
        # 真实存在的用户侧同名谱，才能验证「内置不顶掉用户版本」
        import tempfile as _tf
        d = _tf.mkdtemp()
        lua = os.path.join(d, "荒.lua")
        with open(lua, "w", encoding="utf-8") as fh:
            fh.write("-- test")
        return AppConfig(library=[lua, "C:/keep/我的谱.mid"])

    def test_keeps_user_version_with_same_stem(self):
        """用户自己导的同名曲谱优先：内置包不能把它顶掉（这正是「导入的谱第二天没了」）"""
        cfg = self._cfg()
        with mock.patch.object(builtin, "scores_dir", return_value=builtin.scores_dir()):
            added = builtin.ensure_builtin(cfg)
        self.assertEqual(added, len(builtin.BUILTINS) - 1)   # 荒 与用户同名，跳过
        self.assertEqual(cfg.builtin_version, builtin.BUILTIN_VERSION)
        self.assertTrue(cfg.library[0].endswith("荒.lua"), cfg.library[0])
        self.assertEqual(cfg.library[1], "C:/keep/我的谱.mid")
        stems = [os.path.splitext(os.path.basename(p))[0] for p in cfg.library]
        self.assertEqual(len(stems), len(set(stems)))        # 无重复

    def test_points_at_user_copy(self):
        """曲库指向 %APPDATA% 下的副本，而不是安装目录里的原件"""
        cfg = AppConfig()
        builtin.ensure_builtin(cfg)
        self.assertTrue(cfg.library)
        for path in cfg.library:
            self.assertEqual(os.path.dirname(path), self._tmp.name, path)
            self.assertTrue(os.path.isfile(path), path)

    def test_idempotent_after_version_bump(self):
        cfg = AppConfig()
        builtin.ensure_builtin(cfg)
        before = list(cfg.library)
        self.assertEqual(builtin.ensure_builtin(cfg), 0)     # 同版本不再播种
        self.assertEqual(cfg.library, before)

    def test_reseed_when_paths_broken(self):
        """换安装目录后旧路径全断：版本没变也要把曲库修回来"""
        cfg = AppConfig()
        builtin.ensure_builtin(cfg)
        cfg.library = ["D:/gone/别的安装目录/荒.json", "D:/keep/我的谱.mid"]
        builtin.ensure_builtin(cfg)
        self.assertNotIn("D:/gone/别的安装目录/荒.json", cfg.library)
        self.assertTrue(os.path.isfile(cfg.library[0]), cfg.library[0])


if __name__ == "__main__":
    unittest.main()
