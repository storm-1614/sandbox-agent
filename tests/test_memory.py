"""自学习记忆层本地测试（不访问比赛平台）。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import memory


class MemoryLearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.work = base / "self_learning"
        self.work.mkdir()
        (self.work / "episodes.jsonl").write_text("", encoding="utf-8")
        (self.work / "CHANGELOG.md").write_text("# 变更\n\n", encoding="utf-8")
        seed = [
            {
                "title": "报表先试算再提交",
                "trigger": "每年末报表",
                "action": "先核对平衡再提交",
                "avoid": "未平衡直接提交",
                "tags": ["报表", "风控"],
                "confidence": 0.9,
                "status": "active",
                "evidence": ["规则"],
            }
        ]
        (self.work / "lessons.json").write_text(
            json.dumps({"version": 1, "lessons": [dict(x, id="L000001", observations=1) for x in seed]}, ensure_ascii=False),
            encoding="utf-8",
        )
        rules = [
            {"topic": "报表", "keywords": ["报表", "结账"], "files": ["README.md"]},
            {"topic": "第一年", "keywords": ["第一年"], "files": ["10_第一年打法研究.md"]},
        ]
        (self.work / "rules_map.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        patches = {
            "WORKDIR": self.work,
            "EPISODES_PATH": self.work / "episodes.jsonl",
            "LESSONS_PATH": self.work / "lessons.json",
            "RULES_PATH": self.work / "rules_map.json",
            "CARD_PATH": self.work / "memory_card.md",
            "PLAYBOOK_PATH": self.work / "playbook.md",
            "CHANGELOG_PATH": self.work / "CHANGELOG.md",
            "STATUS_PATH": self.work / "status.json",
        }
        for name, value in patches.items():
            p = patch.object(memory, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_retrieve_returns_rules_and_active_lessons(self):
        result = memory.retrieve(1, 4, "结账", ["报表", "现金"], limit=5)
        self.assertTrue(result["rules"])
        self.assertTrue(result["lessons"])
        self.assertEqual(result["lessons"][0]["id"], "L000001")
        md = memory.render_retrieve_markdown(result)
        self.assertIn("报表先试算再提交", md)

    def test_record_adds_episode_and_repeated_lesson_promotes(self):
        step = {
            "year": 1, "quarter": 4, "stage": "结账", "summary": "完成年报",
            "tags": ["报表", "Q4"],
            "observation": {"cash": 385}, "decision": "先试算", "expected": {"ok": True},
            "actual": {"ok": True}, "verification": {"ok": True, "evidence": "回读 txbb 消失"},
            "lessons": [{
                "title": "跨年留存要核对台账",
                "trigger": "跨年填写下年报表",
                "action": "核对正式报表净利润与台账",
                "tags": ["报表", "跨年"],
                "confidence": 0.69,
                "evidence": ["本步验证"],
            }],
        }
        out = memory.record_episode(step)
        self.assertTrue(out["ok"])
        self.assertEqual(out["episodes_total"], 1)
        self.assertEqual(len(out["lessons_created"]), 1)
        lessons = memory.load_lessons()
        new_lesson = next(x for x in lessons if x["id"] == out["lessons_created"][0])
        self.assertEqual(new_lesson["status"], "candidate")
        self.assertEqual(new_lesson["confidence"], 0.69)
        # 同一条经验再次验证：证据累积、置信度上升并转为 active
        step["lessons"][0]["confidence"] = 0.69
        out2 = memory.record_episode(step)
        self.assertEqual(out2["lessons_updated"], [new_lesson["id"]])
        again = next(x for x in memory.load_lessons() if x["id"] == new_lesson["id"])
        self.assertGreater(again["confidence"], 0.69)
        self.assertEqual(again["status"], "active")
        self.assertEqual(again["observations"], 2)
        self.assertTrue((self.work / "memory_card.md").exists())
        self.assertIn("跨年留存要核对台账", (self.work / "playbook.md").read_text(encoding="utf-8"))
        line = json.loads((self.work / "episodes.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(line["id"], "E000001")
        self.assertEqual(line["lesson_ids"], [new_lesson["id"]])

    def test_record_validation_and_retire(self):
        with self.assertRaises(ValueError):
            memory.record_episode({"year": 9, "quarter": 1, "summary": "bad"})
        with self.assertRaises(ValueError):
            memory.record_episode({"year": 1, "quarter": 1})
        memory.update_lesson("L000001", status="retired")
        result = memory.retrieve(1, 4, "结账", ["报表"], limit=5)
        self.assertFalse(any(x["id"] == "L000001" for x in result["lessons"]))
        summary = memory.summary()
        self.assertEqual(summary["retired"], 1)

class WorkspaceDataTests(unittest.TestCase):
    def test_seed_workspace_data_is_valid(self):
        # 使用真实工作区数据只做只读检查（不套用临时目录补丁）
        lessons = memory.load_lessons()
        self.assertGreaterEqual(len(lessons), 12)
        for lesson in lessons:
            self.assertIn(lesson["status"], memory.VALID_STATUS)
            self.assertTrue(0 <= float(lesson["confidence"]) <= 1)
            self.assertTrue(lesson["title"] and lesson["action"])
        result = memory.retrieve(1, 1, "决策", ["第一年", "厂房"], limit=5)
        self.assertTrue(result["rules"])


if __name__ == "__main__":
    unittest.main()
