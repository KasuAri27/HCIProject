"""英语词汇拆解与入库：由 AI 解析划选文本中的英文单词（读音、词性、词根词缀、释义与例句）。"""

from __future__ import annotations

import json
import re

from . import api_config, llm, store

SYSTEM_PROMPT = (
    "你是一位英语词汇导师。用户会发给你一个或多个英文单词、短语，或包含生词的英文段落。\n"
    "请提取其中值得背诵的核心英文单词或固定短语（最多 8 个），只输出严格 JSON 数组，不要输出任何额外解释。\n"
    "数组每个元素必须是对象，包含以下字段：\n"
    '  "word": 英文原形单词或短语,\n'
    '  "phonetic": 国际音标（如 /ˌɪntəˈækʃn/）,\n'
    '  "part_of_speech": 词性（如 n. / v. / adj.）,\n'
    '  "roots": 词根词缀分解与记忆线索（用简洁中文说明）,\n'
    '  "meaning": 核心中文释义,\n'
    '  "example": 一句简短地道英文例句及中文翻译\n'
)


def _extract_json_array(raw: str) -> list[dict]:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        text = text[start : end + 1]
    else:
        # 兼容部分模型查询单个单词时直接返回 JSON 对象 {...} 的情况
        obj_start = text.find("{")
        obj_end = text.rfind("}")
        if obj_start != -1 and obj_end > obj_start:
            text = text[obj_start : obj_end + 1]
    data = json.loads(text)
    if isinstance(data, dict):
        if isinstance(data.get("items"), list):
            data = data["items"]
        elif str(data.get("word") or "").strip():
            data = [data]
    if not isinstance(data, list):
        raise ValueError("AI 返回的词汇格式不是数组")
    return [item for item in data if isinstance(item, dict) and str(item.get("word") or "").strip()]


def extract_and_save_vocab(
    text: str,
    source_doc_id: str = "",
    source_quote: str = "",
) -> dict:
    """调用当前配置的大模型解析英文词汇并写入 SQLite 词库。"""
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("请先划选或输入需要解析的英文单词或片段")
    if len(cleaned) > 1500:
        cleaned = cleaned[:1500]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"请拆解以下内容中的核心英语词汇：\n{cleaned}"},
    ]
    if not api_config.is_configured():
        raise ValueError("请先在设置中配置 API Key")
    reply = llm.chat(messages, **{**api_config.llm_kwargs(), "temperature": 0.2})
    try:
        parsed = _extract_json_array(reply)
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"AI 返回词汇解析结果格式异常：{exc}") from exc
    if not parsed:
        raise RuntimeError("未能从所选文本中提取到有效英文词汇")
    enriched = []
    for item in parsed[:8]:
        enriched.append(
            {
                "word": item.get("word") or "",
                "phonetic": item.get("phonetic") or "",
                "part_of_speech": item.get("part_of_speech") or "",
                "roots": item.get("roots") or "",
                "meaning": item.get("meaning") or "",
                "example": item.get("example") or "",
                "source_doc_id": source_doc_id or "",
                "source_quote": (source_quote or cleaned)[:300],
            }
        )
    added = store.upsert_vocab_items(enriched)
    return {"added": added, "items": store.list_vocab()}
