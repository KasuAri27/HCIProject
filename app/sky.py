"""知识星空图自动化数据构建（无 AI 依赖）。

基于现有 SQLite 中的课程、已就绪文档、章节与学习记录（阅读、笔记、滚动进度、
理解自评）自动生成球面节点与前置连线，不修改数据库结构，也不调用模型接口。
"""

import re
from typing import Any

from . import store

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
            "first_block_id": first_block_by_version.get(ver_id, ""),
            "chapters": chapters_by_version.get(ver_id, []),
        }
    return out


def _build_course_graph(
    course_id: str,
    course_name: str,
    doc_list: list[dict[str, Any]],
    signals: dict[str, Any],
) -> dict[str, Any] | None:
    """将一门课程下的文档与语义章节映射为星空球面节点数组。"""
    if not doc_list:
        return None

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
        graph = _build_course_graph("unassigned", "全部资料", unassigned, signals)
        if graph:
            courses_out.append(graph)

    return {
        "source": "library" if courses_out else "empty",
        "courses": courses_out,
    }
