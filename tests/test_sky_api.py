"""验证知识星空自动化只读接口 /api/sky：空库降级、章节节点映射与学习进度水位。"""

import unittest

from app import notes, store
from test_phase2 import BaseTest


class SkyApiTests(BaseTest):
    def test_empty_library_returns_empty_courses(self):
        res = self.client.get("/api/sky")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["source"], "empty")
        self.assertEqual(data["courses"], [])

    def test_courses_chapters_and_progress_are_mapped(self):
        course = self.client.post("/api/courses", json={"title": "高等数学"}).get_json()["course"]
        doc_id = self.upload(
            "calculus.md",
            "# 极限与连续\n\n极限定义。\n\n# 导数与微分\n\n导数是变化率。\n\n# 定积分\n\n定积分表示面积。".encode(),
        ).get_json()["document_id"]
        link = self.client.post(f"/api/courses/{course['id']}/documents", json={"doc_id": doc_id})
        self.assertEqual(link.status_code, 200)

        # 未读时进度应为 0。
        first = self.client.get("/api/sky").get_json()
        self.assertEqual(first["source"], "library")
        self.assertEqual(len(first["courses"]), 1)
        math_course = first["courses"][0]
        self.assertEqual(math_course["name"], "高等数学")
        names = [node["name"] for node in math_course["nodes"]]
        self.assertEqual(names[0], "高等数学")
        self.assertIn("极限与连续", names)
        self.assertIn("导数与微分", names)
        self.assertIn("定积分", names)
        self.assertEqual(math_course["nodes"][1]["progress"], 0)
        self.assertEqual(math_course["nodes"][1]["doc_id"], doc_id)
        self.assertTrue(math_course["nodes"][1]["block_id"])

        # 打开阅读并写笔记后，进度水位应提升。
        self.client.post(f"/api/documents/{doc_id}/open")
        notes.put(doc_id, "极限与导数是微积分的核心基础概念，这里记录一段超过四十个字的学习笔记以触发进度增长。")
        second = self.client.get("/api/sky").get_json()
        node1 = second["courses"][0]["nodes"][1]
        self.assertGreater(node1["progress"], 0)
        self.assertFalse(node1["mastered"])

        # 自评为「理解」后，节点标记为已掌握（100%）。
        check_id = store.save_understanding(
            doc_id=doc_id,
            version_id=store.get_document(doc_id)["current_version_id"],
            block_id=node1["block_id"],
            quote="极限定义。",
            question="什么是极限？",
            answer="趋近值",
            feedback="正确",
            verdict="掌握",
        )
        store.set_understanding_self_level(check_id, "理解")
        third = self.client.get("/api/sky").get_json()
        node1_after = third["courses"][0]["nodes"][1]
        self.assertEqual(node1_after["progress"], 100)
        self.assertTrue(node1_after["mastered"])


if __name__ == "__main__":
    unittest.main()
