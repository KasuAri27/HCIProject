"""验证主对话与跨资料问答的 SSE 流式事件、引用校验与错误隔离。"""

import json
import unittest
from unittest.mock import patch

from app import llm, store
from test_phase2 import BaseTest


def _parse_sse(raw: str) -> list[dict]:
    """解析标准 SSE 响应文本中的 JSON 事件列表。"""
    events = []
    for line in raw.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


class ChatAndAskStreamTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.doc_id = self.upload(
            "linalg.md",
            "# 特征值\n\n特征值满足 Av = λv，用于描述线性变换的伸缩比例。".encode(),
        ).get_json()["document_id"]
        blocks = store.get_document_content(self.doc_id)["blocks"]
        self.block_id = blocks[-1]["id"]

    def test_chat_stream_emits_stages_deltas_and_persists(self):
        def fake_stream(*_args, **_kwargs):
            yield "特征值表示"
            yield f"伸缩比例 [cite:{self.block_id}]。"

        with patch("app.llm.chat_stream", side_effect=fake_stream):
            response = self.client.post(
                "/api/chat",
                json={"doc_id": self.doc_id, "question": "什么是特征值", "stream": True},
                buffered=False,
            )
            events = _parse_sse(response.get_data(as_text=True))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/event-stream")
        self.assertTrue(events[0].get("started"))
        self.assertEqual([e["stage"] for e in events if "stage" in e], ["retrieving", "generating"])
        self.assertIn("特征值表示伸缩比例", "".join(e.get("delta", "") for e in events))
        done = [e for e in events if e.get("done")]
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["citations"][0]["block_id"], self.block_id)
        self.assertEqual(len(store.get_chat(self.doc_id)), 2)

    def test_chat_stream_error_event_does_not_persist(self):
        def failing_stream(*_args, **_kwargs):
            raise llm.LLMError("未配置 API Key")
            yield  # pragma: no cover

        with patch("app.llm.chat_stream", side_effect=failing_stream):
            response = self.client.post(
                "/api/chat",
                json={"doc_id": self.doc_id, "question": "什么是特征值", "stream": True},
                buffered=False,
            )
            events = _parse_sse(response.get_data(as_text=True))
        self.assertEqual([e["error"] for e in events if "error" in e], ["未配置 API Key"])
        self.assertEqual(store.get_chat(self.doc_id), [])

    def test_ask_stream_emits_answer_and_sources(self):
        def fake_stream(*_args, **_kwargs):
            yield f"根据资料，特征值满足 Av = λv [cite:{self.block_id}]。"

        with patch("app.llm.chat_stream", side_effect=fake_stream):
            response = self.client.post(
                "/api/ask",
                json={"query": "特征值", "stream": True},
                buffered=False,
            )
            events = _parse_sse(response.get_data(as_text=True))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/event-stream")
        done = [e for e in events if e.get("done")]
        self.assertEqual(len(done), 1)
        self.assertIn("特征值", done[0]["answer"])
        self.assertEqual(done[0]["sources"][0]["document_id"], self.doc_id)

    def test_chat_stream_with_page_param_uses_document_content_blocks(self):
        """回归测试：传入 PDF 页码参数时不应因调用不存在的 store.list_blocks 崩溃。"""
        def fake_stream(*_args, **_kwargs):
            yield f"本页介绍了特征值 [cite:{self.block_id}]。"

        with patch("app.llm.chat_stream", side_effect=fake_stream):
            response = self.client.post(
                "/api/chat",
                json={"doc_id": self.doc_id, "question": "讲讲这一页", "page": 1, "stream": True},
                buffered=False,
            )
            events = _parse_sse(response.get_data(as_text=True))
        self.assertEqual(response.status_code, 200)
        self.assertFalse([e for e in events if e.get("error")])
        done = [e for e in events if e.get("done")]
        self.assertEqual(len(done), 1)
        self.assertIn("特征值", done[0]["reply"])


if __name__ == "__main__":
    unittest.main()
