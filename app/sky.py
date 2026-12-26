"""知识星空图自动化数据构建（无 AI 依赖）。

基于现有 SQLite 中的课程、已就绪文档、章节与学习记录（阅读、笔记、滚动进度、
理解自评）自动生成球面节点与前置连线，不修改数据库结构，也不调用模型接口。
"""

import hashlib
import json
import re
from typing import Any

from . import api_config, llm, store

# 单门课程最多展示的节点数（含 0 号中心节点），避免球面标签过密影响交互。
_MAX_COURSE_NODES = 36
_MAX_CHAPTERS_PER_DOC = 12

# 过滤无语义的自动页码/幻灯片章节名，避免把「第 1 页」直接当知识概念展示。
_GENERIC_CHAPTER_RE = re.compile(
    r"^(?:第\s*\d+\s*[页张节]|page\s*\d+|slide\s*\d+|幻灯片\s*\d+|正文|未命名章节)$",
    re.IGNORECASE,
)


def _clean_label(text: str, fallback: str = "未命名") -> str:
    """规范化节点显示名称并限制长度，防止 3D 标签过长重叠。"""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        cleaned = fallback
    return cleaned if len(cleaned) <= 18 else cleaned[:17] + "…"


def _load_signals() -> dict[str, Any]:
    """一次性加载阅读、笔记、位置与理解检查信号，供进度水位估算复用。"""
    with store._conn() as conn:
        read_map = {
            row["document_id"]: {
                "read_count": int(row["read_count"] or 0),
                "self_level": (row["self_level"] or "").strip(),
            }
            for row in conn.execute(
                "SELECT document_id, read_count, self_level FROM read_records"
            ).fetchall()
        }
        note_map = {
            row["document_id"]: len((row["content"] or "").strip())
            for row in conn.execute("SELECT document_id, content FROM notes").fetchall()
        }
        pos_map = {
            row["document_id"]: {
                "block_id": row["block_id"] or "",
                "scroll_ratio": float(row["scroll_ratio"] or 0.0),
            }
            for row in conn.execute(
                "SELECT document_id, block_id, scroll_ratio FROM reading_positions"
            ).fetchall()
        }
        doc_checks: dict[str, list[str]] = {}
        block_checks: dict[str, list[str]] = {}
        for row in conn.execute(
            "SELECT document_id, block_id, self_level FROM understanding_checks ORDER BY created_at ASC"
        ).fetchall():
            level = (row["self_level"] or "").strip()
            if not level:
                continue
            doc_checks.setdefault(row["document_id"], []).append(level)
            if row["block_id"]:
                block_checks.setdefault(row["block_id"], []).append(level)
    return {
        "read": read_map,
        "notes": note_map,
        "pos": pos_map,
        "doc_checks": doc_checks,
        "block_checks": block_checks,
    }


def _estimate_node_progress(
    doc_id: str,
    block_ids: list[str],
    signals: dict[str, Any],
    chapter_ratio: float = 0.0,
) -> tuple[int, bool]:
    """根据已有学习记录计算节点进度百分比（0~100）与是否已掌握。"""
    read_info = signals["read"].get(doc_id) or {}
    note_len = signals["notes"].get(doc_id, 0)
    pos_info = signals["pos"].get(doc_id) or {}
    scroll_ratio = float(pos_info.get("scroll_ratio") or 0.0)

    # 优先使用该章节关联块的自评，其次回退到文档级自评。
    levels: list[str] = []
    for bid in block_ids:
        levels.extend(signals["block_checks"].get(bid) or [])
    if not levels:
        levels = list(signals["doc_checks"].get(doc_id) or [])
    if read_info.get("self_level"):
        levels.append(read_info["self_level"])

    if "理解" in levels:
        return 100, True
    if levels and all(lv in ("模糊", "不会") for lv in levels):
        return 45, False

    read_count = int(read_info.get("read_count") or 0)
    if read_count <= 0 and note_len <= 0 and scroll_ratio <= 0.01:
        return 0, False

    score = 25 if read_count > 0 else 0
    if note_len >= 40:
        score += 35
    elif note_len > 0:
        score += 18

    # 滚动位置超过当前章节所处文档位置时，认为已读过该章节。
    if scroll_ratio >= max(0.85, chapter_ratio + 0.05):
        score += 40
    elif scroll_ratio >= max(0.15, chapter_ratio * 0.7):
        score += 20

    progress = min(100, max(10, score))
    return progress, False


def _load_ready_documents() -> dict[str, dict[str, Any]]:
    """加载所有解析就绪文档及其当前版本的章节与首个内容块。"""
    with store._conn() as conn:
        docs = conn.execute(
            """
            SELECT d.id, d.title, d.current_version_id
            FROM documents d
            JOIN document_versions v ON v.id = d.current_version_id
            WHERE v.status = 'ready'
            ORDER BY d.updated_at DESC, d.title ASC
            """
        ).fetchall()
        if not docs:
            return {}
        version_ids = [row["current_version_id"] for row in docs]
        placeholders = ",".join("?" for _ in version_ids)
        chapter_rows = conn.execute(
            f"""
            SELECT id, document_id, version_id, idx, title
            FROM chapters
            WHERE version_id IN ({placeholders})
            ORDER BY version_id, idx ASC
            """,
            version_ids,
        ).fetchall()
        block_rows = conn.execute(
            f"""
            SELECT id, version_id, chapter_id, idx
            FROM blocks
            WHERE version_id IN ({placeholders})
            ORDER BY version_id, idx ASC
            """,
            version_ids,
        ).fetchall()

    blocks_by_chapter: dict[str, list[str]] = {}
    first_block_by_version: dict[str, str] = {}
    for row in block_rows:
        blocks_by_chapter.setdefault(row["chapter_id"], []).append(row["id"])
        first_block_by_version.setdefault(row["version_id"], row["id"])

    chapters_by_version: dict[str, list[dict[str, Any]]] = {}
    for row in chapter_rows:
        chapters_by_version.setdefault(row["version_id"], []).append(
            {
                "id": row["id"],
                "title": (row["title"] or "").strip(),
                "block_ids": blocks_by_chapter.get(row["id"], []),
            }
        )

    out: dict[str, dict[str, Any]] = {}
    for row in docs:
        ver_id = row["current_version_id"]
        out[row["id"]] = {
            "id": row["id"],
            "title": (row["title"] or "未命名资料").strip(),
            "version_id": ver_id,
            "first_block_id": first_block_by_version.get(ver_id, ""),
            "chapters": chapters_by_version.get(ver_id, []),
        }
    return out


def _course_fingerprint(doc_list: list[dict[str, Any]]) -> str:
    parts = sorted(f"{d['id']}:{d.get('version_id', '')}" for d in doc_list)
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _hydrate_ai_graph(
    course_id: str,
    course_name: str,
    doc_list: list[dict[str, Any]],
    signals: dict[str, Any],
    cached: dict[str, Any],
) -> dict[str, Any] | None:
    """用最新学习进度实时回填 AI 缓存图谱，保证阅读/笔记增长后节点状态同步点亮。"""
    raw_nodes = (cached.get("payload") or {}).get("nodes")
    if not isinstance(raw_nodes, list) or len(raw_nodes) <= 1:
        return None
    doc_map = {d["id"]: d for d in doc_list}
    nodes: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_nodes[:_MAX_COURSE_NODES]):
        doc_id = str(item.get("doc_id") or "")
        doc = doc_map.get(doc_id) or doc_list[0]
        block_id = str(item.get("block_id") or doc["first_block_id"])
        prereqs = [
            p for p in (item.get("prereqs") or [])
            if isinstance(p, int) and 0 <= p < len(raw_nodes) and p != idx
        ]
        if idx == 0:
            progress, mastered = 0, False
        else:
            progress, mastered = _estimate_node_progress(
                doc["id"], [block_id] if block_id else [], signals
            )
        nodes.append(
            {
                "name": _clean_label(str(item.get("name") or ""), doc["title"]),
                "summary": str(item.get("summary") or "").strip()[:160],
                "prereqs": prereqs,
                "progress": progress,
                "mastered": mastered,
                "doc_id": doc["id"],
                "doc_title": doc["title"],
                "block_id": block_id,
                "kind": "course" if idx == 0 else "concept",
            }
        )
    child_nodes = nodes[1:]
    nodes[0]["progress"] = round(sum(n["progress"] for n in child_nodes) / len(child_nodes))
    nodes[0]["mastered"] = all(n["mastered"] for n in child_nodes)
    return {
        "id": course_id,
        "name": _clean_label(course_name, "未命名课程"),
        "source": "library",
        "mode": "ai",
        "ai_updated_at": cached.get("updated_at") or "",
        "stale": cached.get("fingerprint") != _course_fingerprint(doc_list),
        "nodes": nodes,
    }


def _build_course_graph(
    course_id: str,
    course_name: str,
    doc_list: list[dict[str, Any]],
    signals: dict[str, Any],
) -> dict[str, Any] | None:
    """将一门课程下的文档与语义章节映射为星空球面节点数组；若存在 AI 缓存则优先使用。"""
    if not doc_list:
        return None

    cached = store.get_sky_graph(course_id)
    if cached:
        hydrated = _hydrate_ai_graph(course_id, course_name, doc_list, signals, cached)
        if hydrated:
            return hydrated

    # 0 号节点固定为课程中心枢纽，其余节点依次追加。
    nodes: list[dict[str, Any]] = [
        {
            "name": _clean_label(course_name, "课程"),
            "prereqs": [],
            "progress": 0,
            "mastered": False,
            "doc_id": doc_list[0]["id"],
            "doc_title": doc_list[0]["title"],
            "block_id": doc_list[0]["first_block_id"],
            "kind": "course",
        }
    ]

    for doc in doc_list:
        if len(nodes) >= _MAX_COURSE_NODES:
            break
        semantic_chapters = [
            ch
            for ch in doc["chapters"]
            if ch["title"] and not _GENERIC_CHAPTER_RE.match(ch["title"])
        ]
        # 有多个语义章节时按章节展开并顺序连线；否则以文档本身作为单个节点。
        if len(semantic_chapters) >= 2:
            chosen = semantic_chapters[:_MAX_CHAPTERS_PER_DOC]
            prev_idx = 0
            total = len(chosen)
            for idx, ch in enumerate(chosen):
                if len(nodes) >= _MAX_COURSE_NODES:
                    break
                block_ids = ch["block_ids"]
                progress, mastered = _estimate_node_progress(
                    doc["id"], block_ids, signals, chapter_ratio=idx / max(1, total)
                )
                node_idx = len(nodes)
                nodes.append(
                    {
                        "name": _clean_label(ch["title"], doc["title"]),
                        "prereqs": [prev_idx],
                        "progress": progress,
                        "mastered": mastered,
                        "doc_id": doc["id"],
                        "doc_title": doc["title"],
                        "block_id": block_ids[0] if block_ids else doc["first_block_id"],
                        "kind": "chapter",
                    }
                )
                prev_idx = node_idx
        else:
            all_blocks = [bid for ch in doc["chapters"] for bid in ch["block_ids"]]
            progress, mastered = _estimate_node_progress(doc["id"], all_blocks, signals)
            nodes.append(
                {
                    "name": _clean_label(doc["title"], "未命名资料"),
                    "prereqs": [0],
                    "progress": progress,
                    "mastered": mastered,
                    "doc_id": doc["id"],
                    "doc_title": doc["title"],
                    "block_id": doc["first_block_id"],
                    "kind": "document",
                }
            )

    if len(nodes) <= 1:
        return None

    child_nodes = nodes[1:]
    avg_progress = round(sum(n["progress"] for n in child_nodes) / len(child_nodes))
    all_mastered = all(n["mastered"] for n in child_nodes)
    nodes[0]["progress"] = avg_progress
    nodes[0]["mastered"] = all_mastered
    return {
        "id": course_id,
        "name": _clean_label(course_name, "未命名课程"),
        "source": "library",
        "mode": "auto",
        "nodes": nodes,
    }


def build_sky_data() -> dict[str, Any]:
    """汇总当前资料库中的全部真实课程知识星空；空库时返回空列表供前端降级样例。"""
    ready_docs = _load_ready_documents()
    if not ready_docs:
        return {"source": "empty", "courses": []}

    signals = _load_signals()
    courses_out: list[dict[str, Any]] = []
    assigned_doc_ids: set[str] = set()

    for course in store.list_courses():
        doc_ids = [did for did in (course.get("document_ids") or []) if did in ready_docs]
        if not doc_ids:
            continue
        assigned_doc_ids.update(doc_ids)
        graph = _build_course_graph(
            course["id"],
            course["title"],
            [ready_docs[did] for did in doc_ids],
            signals,
        )
        if graph:
            courses_out.append(graph)

    unassigned = [doc for did, doc in ready_docs.items() if did not in assigned_doc_ids]
    if unassigned:
        graph = _build_course_graph("unassigned", "未分组资料", unassigned, signals)
        if graph:
            courses_out.append(graph)

    return {
        "source": "library" if courses_out else "empty",
        "courses": courses_out,
    }


def _collect_course_outline_text(doc_list: list[dict[str, Any]], budget: int = 8500) -> str:
    """跨文档、跨章节均匀采样整书纲要与核心段落，供 AI 做全局知识点抽取。"""
    per_doc_budget = max(800, budget // max(1, len(doc_list)))
    sections: list[str] = []
    with store._conn() as conn:
        for d_idx, doc in enumerate(doc_list):
            ver_id = doc.get("version_id") or ""
            chapters = doc.get("chapters") or []
            lines = [f"[文档 {d_idx}] {doc['title']}"]
            used = len(lines[0])
            if chapters:
                per_ch = max(140, per_doc_budget // max(1, min(len(chapters), 24)))
                step = max(1, len(chapters) // 24)
                for c_idx in range(0, len(chapters), step):
                    ch = chapters[c_idx]
                    row = conn.execute(
                        "SELECT text FROM blocks WHERE version_id = ? AND chapter_id = ? ORDER BY idx ASC LIMIT 2",
                        (ver_id, ch["id"]),
                    ).fetchall()
                    snippet = re.sub(r"\s+", " ", " ".join((r["text"] or "") for r in row)).strip()
                    snippet = snippet[:per_ch]
                    entry = f"  - (文档{d_idx}/章{c_idx}) {ch['title'] or '章节'}: {snippet}"
                    if used + len(entry) > per_doc_budget:
                        break
                    lines.append(entry)
                    used += len(entry)
            else:
                rows = conn.execute(
                    "SELECT text FROM blocks WHERE version_id = ? ORDER BY idx ASC LIMIT 8",
                    (ver_id,),
                ).fetchall()
                snippet = re.sub(r"\s+", " ", " ".join((r["text"] or "") for r in rows)).strip()
                lines.append(f"  - (文档{d_idx}/章0) 摘要: {snippet[:per_doc_budget]}")
            sections.append("\n".join(lines))
    return "\n\n".join(sections)[:budget]


def _break_cycles(edges_by_node: list[list[int]]) -> list[list[int]]:
    """对前置依赖执行 DFS 环检测并剔除回边，确保星空图是无环 DAG。"""
    n = len(edges_by_node)
    cleaned = [[] for _ in range(n)]

    def reaches(src: int, target: int) -> bool:
        seen = {src}
        stack = [src]
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            for nxt in cleaned[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    for node in range(n):
        for pre in edges_by_node[node]:
            if pre == node or not (0 <= pre < n):
                continue
            if pre in cleaned[node]:
                continue
            if reaches(pre, node):
                continue
            cleaned[node].append(pre)
    return cleaned


def _parse_ai_sky_json(raw: str) -> list[dict[str, Any]]:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        text = text[start : end + 1]
    data = json.loads(text)
    nodes = data.get("nodes") if isinstance(data, dict) else data
    if not isinstance(nodes, list):
        raise ValueError("AI 返回的知识图谱缺少 nodes 列表")
    return [n for n in nodes if isinstance(n, dict) and str(n.get("name") or "").strip()]


def generate_ai_sky_graph(course_id: str) -> dict[str, Any]:
    """调用大模型跨章节通读整门课程资料，生成知识体系节点、简介与前置关系并缓存。"""
    ready_docs = _load_ready_documents()
    if not ready_docs:
        raise ValueError("资料库中还没有解析完成的资料")

    target_id = (course_id or "").strip()
    course_name = "未分组资料"
    doc_list: list[dict[str, Any]] = []
    assigned_ids: set[str] = set()
    courses = store.list_courses()
    for c in courses:
        dids = [did for did in (c.get("document_ids") or []) if did in ready_docs]
        assigned_ids.update(dids)
        if c["id"] == target_id:
            course_name = c["title"]
            doc_list = [ready_docs[did] for did in dids]

    if not doc_list and target_id in ("", "unassigned"):
        unassigned = [doc for did, doc in ready_docs.items() if did not in assigned_ids]
        if unassigned:
            target_id = "unassigned"
            course_name = "未分组资料"
            doc_list = unassigned
        elif courses:
            for c in courses:
                dids = [did for did in (c.get("document_ids") or []) if did in ready_docs]
                if dids:
                    target_id = c["id"]
                    course_name = c["title"]
                    doc_list = [ready_docs[did] for did in dids]
                    break

    if not doc_list:
        raise ValueError("未找到该课程下的可用资料")

    outline = _collect_course_outline_text(doc_list)
    system_prompt = (
        "你是课程知识图谱架构师。请通读整门课程的跨章节大纲与摘录，提炼 10 到 24 个核心知识点，"
        "打破单一章节边界，建立真正的前置知识依赖关系（无环 DAG）。\n"
        "只输出严格 JSON 对象，格式如下，不要输出任何额外文字：\n"
        '{"nodes": [{"key": "k1", "name": "知识点名(12字内)", "summary": "一句话核心作用(45字内)", '
        '"prereqs": [], "doc_index": 0, "chapter_index": 0}]}\n'
        "要求：\n"
        "1. prereqs 填写前置知识点的 key 列表；最基础概念 prereqs 为 []。\n"
        "2. 鼓励识别跨章节、跨文档的前置关联。\n"
        "3. doc_index 和 chapter_index 指向该知识点最主要的来源文档编号和章节编号。"
    )
    if not api_config.is_configured():
        raise ValueError("请先在设置中配置 API Key")
    reply = llm.chat(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"课程名称：{course_name}\n\n课程资料全貌：\n{outline}"},
        ],
        **{**api_config.llm_kwargs(), "temperature": 0.25},
    )
    try:
        ai_nodes = _parse_ai_sky_json(reply)[: _MAX_COURSE_NODES - 1]
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"AI 生成星空图格式异常：{exc}") from exc
    if not ai_nodes:
        raise RuntimeError("AI 未能从课程资料中提取到有效知识点")

    key_to_idx: dict[str, int] = {}
    for offset, item in enumerate(ai_nodes):
        key = str(item.get("key") or f"k{offset + 1}").strip()
        key_to_idx[key] = offset + 1

    raw_prereqs: list[list[int]] = [[]]
    stored_nodes: list[dict[str, Any]] = [
        {
            "name": _clean_label(course_name, "课程"),
            "summary": f"{course_name} · AI 跨章节知识体系",
            "prereqs": [],
            "doc_id": doc_list[0]["id"],
            "block_id": doc_list[0]["first_block_id"],
        }
    ]
    for offset, item in enumerate(ai_nodes):
        try:
            d_idx = int(item.get("doc_index", 0))
        except (TypeError, ValueError):
            d_idx = 0
        doc = doc_list[d_idx] if 0 <= d_idx < len(doc_list) else doc_list[0]
        chapters = doc.get("chapters") or []
        try:
            c_idx = int(item.get("chapter_index", 0))
        except (TypeError, ValueError):
            c_idx = 0
        block_id = doc["first_block_id"]
        if 0 <= c_idx < len(chapters) and chapters[c_idx].get("block_ids"):
            block_id = chapters[c_idx]["block_ids"][0]
        mapped_pre = []
        for k in (item.get("prereqs") or []):
            idx = key_to_idx.get(str(k).strip())
            if idx and idx != offset + 1:
                mapped_pre.append(idx)
        if not mapped_pre:
            mapped_pre = [0]
        raw_prereqs.append(mapped_pre)
        stored_nodes.append(
            {
                "name": _clean_label(str(item.get("name") or ""), doc["title"]),
                "summary": str(item.get("summary") or "").strip()[:160],
                "prereqs": mapped_pre,
                "doc_id": doc["id"],
                "block_id": block_id,
            }
        )

    dag_prereqs = _break_cycles(raw_prereqs)
    for idx, node in enumerate(stored_nodes):
        node["prereqs"] = dag_prereqs[idx] if idx > 0 else []
        if idx > 0 and not node["prereqs"]:
            node["prereqs"] = [0]

    store.save_sky_graph(target_id, _course_fingerprint(doc_list), {"nodes": stored_nodes})
    return build_sky_data()
