"""第二轮调研增强功能单测：批注高亮锚点、AI 英语词汇拆解入库、AI 跨章节知识星空抽取。"""

import json
import unittest
from unittest.mock import patch

from test_phase2 import BaseTest

from app import store


class Round2EnhancementTests(BaseTest):
    def test_annotation_anchor_roundtrip_for_text_and_box(self):
        doc_id = self.upload("guide.md", "# 章节\n\n机器学习是核心课程。".encode()).get_json()["document_id"]
        doc = self.client.get(f"/api/documents/{doc_id}").get_json()
        block_id = doc["blocks"][0]["id"]

        res = self.client.post(
            f"/api/documents/{doc_id}/annotations",
            json={
                "block_id": block_id,
                "quote": "机器学习",
                "start_offset": 0,
                "end_offset": 4,
                "note": "重点概念",
                "anchor": {
                    "kind": "box",
                    "page": 2,
                    "rects": [{"x": 0.1, "y": 0.2, "w": 0.4, "h": 0.15}],
                },
            },
        )
        self.assertEqual(res.status_code, 200)
        ann = res.get_json()["annotation"]
        self.assertEqual(ann["anchor"]["kind"], "box")
        self.assertEqual(ann["anchor"]["page"], 2)
        self.assertEqual(len(ann["anchor"]["rects"]), 1)

        listed = self.client.get(f"/api/documents/{doc_id}/annotations").get_json()["annotations"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["anchor"]["kind"], "box")

    def test_vocab_extract_upsert_toggle_and_delete(self):
        ai_reply = json.dumps(
            [
                {
                    "word": "ephemeral",
                    "phonetic": "/ɪˈfemərəl/",
                    "part_of_speech": "adj.",
                    "roots": "epi-(在…上) + hemera(一天) → 只持续一天的",
                    "meaning": "短暂的，转瞬即逝的",
                    "example": "Fame can be ephemeral. 名声可能转瞬即逝。",
                }
            ],
            ensure_ascii=False,
        )
        with (
            patch("app.api_config.is_configured", return_value=True),
            patch("app.api_config.llm_kwargs", return_value={"api_base": "https://example.com", "api_key": "k", "model": "m", "timeout": 10}),
            patch("app.llm.chat", return_value=f"```json\n{ai_reply}\n```"),
        ):
            res = self.client.post("/api/vocab/extract", json={"text": "ephemeral"})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(len(data["added"]), 1)
        item = data["added"][0]
        self.assertEqual(item["word"], "ephemeral")
        self.assertFalse(item["mastered"])

        patched = self.client.patch(f"/api/vocab/{item['id']}", json={"mastered": True})
        self.assertEqual(patched.status_code, 200)
        self.assertTrue(patched.get_json()["item"]["mastered"])

        listed = self.client.get("/api/vocab").get_json()["items"]
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["mastered"])

        deleted = self.client.delete(f"/api/vocab/{item['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get("/api/vocab").get_json()["items"], [])

    def test_sky_ai_generate_breaks_cycles_and_caches(self):
        course = self.client.post("/api/courses", json={"title": "机器学习"}).get_json()["course"]
        doc_id = self.upload(
            "ml.md",
            "# 第一章 线性回归\n\n介绍损失函数与梯度下降。\n\n# 第二章 神经网络\n\n介绍反向传播与激活函数。".encode(),
        ).get_json()["document_id"]
        self.client.post(f"/api/courses/{course['id']}/documents", json={"doc_id": doc_id})

        # 构造带环路的 AI 返回（k1 -> k2 -> k1），验证后端 DAG 去环校验。
        ai_payload = {
            "nodes": [
                {"key": "k1", "name": "损失函数", "summary": "衡量预测误差", "prereqs": ["k2"], "doc_index": 0, "chapter_index": 0},
                {"key": "k2", "name": "梯度下降", "summary": "迭代优化参数", "prereqs": ["k1"], "doc_index": 0, "chapter_index": 0},
                {"key": "k3", "name": "反向传播", "summary": "跨章节结合链式法则求梯度", "prereqs": ["k2"], "doc_index": 0, "chapter_index": 1},
            ]
        }
        with (
            patch("app.api_config.is_configured", return_value=True),
            patch("app.api_config.llm_kwargs", return_value={"api_base": "https://example.com", "api_key": "k", "model": "m", "timeout": 10}),
            patch("app.llm.chat", return_value=json.dumps(ai_payload, ensure_ascii=False)),
        ):
            res = self.client.post("/api/sky/generate", json={"course_id": course["id"]})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["source"], "library")
        ai_course = next(c for c in body["courses"] if c["id"] == course["id"])
        self.assertEqual(ai_course["mode"], "ai")
        names = [n["name"] for n in ai_course["nodes"]]
        self.assertIn("反向传播", names)
        self.assertIsNotNone(store.get_sky_graph(course["id"]))

        # 再次调用 GET /api/sky 应直接命中 AI 缓存，无需再调模型。
        with patch("app.llm.chat", side_effect=AssertionError("GET /api/sky 不应调用模型")):
            cached_res = self.client.get("/api/sky").get_json()
        cached_course = next(c for c in cached_res["courses"] if c["id"] == course["id"])
        self.assertEqual(cached_course["mode"], "ai")

    def test_vocab_extract_accepts_single_json_object(self):
        """回归测试：部分模型查单个词返回 JSON 对象而非数组时也应正常入库。"""
        single_obj = json.dumps(
            {
                "word": "ubiquitous",
                "phonetic": "/juːˈbɪkwɪtəs/",
                "part_of_speech": "adj.",
                "roots": "ubique(处处) + -ous → 无处不在的",
                "meaning": "普遍存在的",
                "example": "Smartphones are ubiquitous.",
            },
            ensure_ascii=False,
        )
        with (
            patch("app.api_config.is_configured", return_value=True),
            patch("app.api_config.llm_kwargs", return_value={"api_base": "https://example.com", "api_key": "k", "model": "m", "timeout": 10}),
            patch("app.llm.chat", return_value=single_obj),
        ):
            res = self.client.post("/api/vocab/extract", json={"text": "ubiquitous"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["added"][0]["word"], "ubiquitous")


if __name__ == "__main__":
    unittest.main()
