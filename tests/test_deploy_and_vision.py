"""验证多模态页面截图提问、公网安全锁、AI 限流与 Linux LibreOffice 转换兜底。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import converters, web
from test_phase2 import BaseTest


class DeployGuardsAndVisionTests(BaseTest):
    def setUp(self):
        super().setUp()
        web._ai_request_times.clear()
        self.doc_id = self.upload(
            "vision.md",
            "# 图表分析\n\n这里是一份包含图表的课件。".encode(),
        ).get_json()["document_id"]

    def tearDown(self):
        web._ai_request_times.clear()
        super().tearDown()

    def test_chat_accepts_page_screenshot_and_builds_multimodal_message(self):
        captured = {}

        def fake_chat(messages, **_kwargs):
            captured["messages"] = messages
            return "图中红框标出的曲线表示收敛趋势。"

        sample_img = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/"
        with patch("app.llm.chat", side_effect=fake_chat):
            res = self.client.post(
                "/api/chat",
                json={
                    "doc_id": self.doc_id,
                    "question": "红框里画的是什么？",
                    "image_data_url": sample_img,
                },
            )
        self.assertEqual(res.status_code, 200)
        last_msg = captured["messages"][-1]
        self.assertIsInstance(last_msg["content"], list)
        self.assertEqual(last_msg["content"][1]["type"], "image_url")
        self.assertEqual(last_msg["content"][1]["image_url"]["url"], sample_img)

    def test_rejects_invalid_image_data_url(self):
        res = self.client.post(
            "/api/chat",
            json={
                "doc_id": self.doc_id,
                "question": "看看图",
                "image_data_url": "https://evil.example/a.png",
            },
        )
        self.assertEqual(res.status_code, 400)

    def test_settings_lock_blocks_config_write_and_reset(self):
        with patch.dict(os.environ, {"LEARN_LOCK_SETTINGS": "1"}):
            session = self.client.get("/api/session").get_json()
            self.assertTrue(session["settings_locked"])
            self.assertEqual(
                self.client.post("/api/config", json={"api_base": "https://x.com", "model": "m"}).status_code,
                403,
            )
            self.assertEqual(
                self.client.post("/api/providers", json={"name": "hack"}).status_code,
                403,
            )
            self.assertEqual(
                self.client.post("/api/active-model", json={"provider_id": "deepseek", "model": "m"}).status_code,
                403,
            )
            self.assertEqual(self.client.post("/api/reset", json={}).status_code, 403)

    def test_ai_rate_limit_blocks_burst_requests(self):
        with patch.dict(os.environ, {"LEARN_AI_RATE_LIMIT": "2"}), patch(
            "app.llm.chat", return_value="回答"
        ):
            r1 = self.client.post("/api/chat", json={"doc_id": self.doc_id, "question": "一"})
            r2 = self.client.post("/api/chat", json={"doc_id": self.doc_id, "question": "二"})
            r3 = self.client.post("/api/chat", json={"doc_id": self.doc_id, "question": "三"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r3.status_code, 429)


class LinuxConverterTests(unittest.TestCase):
    def test_linux_libreoffice_fallback_invokes_soffice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "slides.pptx"
            src.write_bytes(b"pptx-bytes")
            dst = root / "rendered" / "slides.pdf"

            def fake_libreoffice(_bin, _source, target):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"%PDF-1.4\nlibreoffice")

            with (
                patch.object(sys, "platform", "linux"),
                patch("app.converters._libreoffice_bin", return_value="/usr/bin/soffice"),
                patch("app.converters._libreoffice_to_pdf", side_effect=fake_libreoffice) as run_lo,
            ):
                out = converters.convert_to_pdf(src, dst)
            run_lo.assert_called_once()
            self.assertEqual(out, dst)
            self.assertTrue(dst.read_bytes().startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
