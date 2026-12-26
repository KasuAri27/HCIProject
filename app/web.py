"""Flask 学习应用后端。

文档、版本、章节、内容块、标注、阅读位置和全部学习记录都在 SQLite；
导入与解析在后台任务中执行，前端轮询进度。PDF/DOCX/PPTX 以 PDF 版面
播放，Markdown/TXT 渲染正文。
"""

import base64
from collections import deque
import json
import mimetypes
import os
import threading
import time
from io import BytesIO
from pathlib import Path

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_file, send_from_directory, url_for

from . import (
    api_config,
    chapter_chat,
    chat_suggestions,
    config,
    explainer,
    imports,
    llm,
    migrate,
    notes,
    prereq,
    progress,
    render,
    search,
    sky,
    source,
    store,
    tutor,
    vocab,
)

mimetypes.add_type("text/javascript", ".mjs")
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_MB * 1024 * 1024

_db_lock = threading.Lock()
_db_ready_path = ""
_rate_lock = threading.Lock()
_ai_request_times: deque[float] = deque()

# 演示/公网模式下受限的 AI 调用入口，防止被脚本刷爆 API 额度。
_AI_RATE_PATHS = frozenset({
    "/api/chat",
    "/api/chat/spot",
    "/api/ask",
    "/api/notes/draft",
    "/api/notes/suggest",
    "/api/selection/action",
    "/api/exercise",
    "/api/exercise/submit",
    "/api/prereq",
    "/api/understanding",
    "/api/vocab/extract",
    "/api/sky/generate",
})


def _settings_locked() -> bool:
    """开启 LEARN_LOCK_SETTINGS=1 时锁定公网修改 API 配置与清空学习数据。"""
    return (os.environ.get("LEARN_LOCK_SETTINGS") or "").strip().lower() in ("1", "true", "yes", "on")


def _ai_rate_limit() -> int:
    """每分钟允许的 AI 请求上限；未设置时，锁定模式默认 20 次/分，本地默认 0（不限）。"""
    raw = (os.environ.get("LEARN_AI_RATE_LIMIT") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return 20 if _settings_locked() else 0
    return 20 if _settings_locked() else 0


@app.before_request
def _enforce_deploy_guards():
    """公网调研模式保护：阻止篡改 API 配置或清空全站数据，并对 AI 路由施加基础限流。"""
    path = request.path
    if _settings_locked() and request.method not in ("GET", "HEAD", "OPTIONS"):
        if (
            path == "/api/config"
            or path == "/api/providers"
            or path.startswith("/api/providers/")
            or path == "/api/active-model"
            or path == "/api/reset"
        ):
            return jsonify({"error": "当前演示环境已锁定 API 配置与数据重置"}), 403
    limit = _ai_rate_limit()
    if limit > 0 and request.method == "POST" and path in _AI_RATE_PATHS:
        now = time.monotonic()
        with _rate_lock:
            while _ai_request_times and now - _ai_request_times[0] >= 60.0:
                _ai_request_times.popleft()
            if len(_ai_request_times) >= limit:
                return jsonify({"error": "AI 请求过于频繁，请稍候片刻再试"}), 429
            _ai_request_times.append(now)
    return None


def _ensure_db() -> None:
    global _db_ready_path
    path = str(store.DB_PATH)
    if _db_ready_path == path:
        return
    with _db_lock:
        if _db_ready_path != path:
            store.init_db()
            _db_ready_path = path


@app.before_request
def _before_request():
    _ensure_db()


# ------------------------------------------------------------
# 页面与静态资源
# ------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.get("/sky")
def sky_page():
    """知识星空页：优先从 /api/sky 读取真实课程与章节图谱，空库时前端回退内置样例。"""
    return render_template("sky.html")


@app.get("/api/sky")
def api_sky():
    """只读返回由本地课程、章节、AI 缓存与学习记录生成的知识星空数据。"""
    return jsonify(sky.build_sky_data())


@app.post("/api/sky/generate")
def api_sky_generate():
    """触发 AI 跨章节整书知识点抽取并缓存，返回最新知识星空数据。"""
    data = request.get_json(silent=True) or {}
    course_id = str(data.get("course_id") or "").strip()
    try:
        return jsonify(sky.generate_ai_sky_graph(course_id))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except llm.LLMError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.get("/tools")
def tools_page():
    return render_template("tools.html")


@app.get("/api/vocab")
def api_vocab_list():
    """返回英语词汇本全部词条。"""
    return jsonify({"items": store.list_vocab()})


@app.post("/api/vocab/extract")
def api_vocab_extract():
    """将用户划选或输入的英文文本交由 AI 拆解词根、词性、音标与释义并入库。"""
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "请先划选或输入需要解析的英文单词或片段"}), 400
    try:
        result = vocab.extract_and_save_vocab(
            text,
            source_doc_id=str(data.get("doc_id") or "").strip(),
            source_quote=str(data.get("quote") or "").strip(),
        )
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except llm.LLMError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/vocab/<vocab_id>", methods=["PATCH", "DELETE"])
def api_vocab_item(vocab_id: str):
    """更新单词掌握状态或删除词条。"""
    if request.method == "DELETE":
        if not store.delete_vocab_item(vocab_id):
            return jsonify({"error": "词条不存在"}), 404
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    if "mastered" not in data or not isinstance(data.get("mastered"), bool):
        return jsonify({"error": "缺少有效的 mastered 状态"}), 400
    updated = store.update_vocab_item(vocab_id, mastered=data["mastered"])
    if updated is None:
        return jsonify({"error": "词条不存在"}), 404
    return jsonify({"item": updated})


@app.route("/user")
def page_user():
    return redirect(url_for("index", panel="user"))


@app.route("/api-config")
def page_api_config():
    return redirect(url_for("index", panel="api", provider=request.args.get("provider") or None))


@app.route("/settings")
def page_settings():
    return redirect(url_for("index", panel="reading"))


@app.route("/library-assets/<path:filename>")
def library_assets(filename: str):
    path = source.resolve_asset(filename)
    if path is None:
        abort(404)
    return send_file(path, conditional=True)


@app.errorhandler(413)
def _too_large(_error):
    return jsonify({"error": f"文件超过 {config.MAX_UPLOAD_MB} MB 限制"}), 413


# ------------------------------------------------------------
# 辅助
# ------------------------------------------------------------

def _llm_error(exc: Exception) -> tuple:
    return jsonify({"error": str(exc)}), 502


def _brief(doc: dict | None) -> dict | None:
    if not doc:
        return None
    return {
        "id": doc.get("id"),
        "title": doc.get("title") or "",
        "source_name": doc.get("source_name") or "",
        "source_format": doc.get("source_format") or "",
        "origin": doc.get("origin") or "",
        "source_path": doc.get("source_path") or "",
        "version_no": doc.get("version_no"),
        "version_status": doc.get("version_status") or "",
        "version_error": doc.get("version_error") or "",
        "read_level": doc.get("read_level") or "",
        "updated_at": doc.get("updated_at") or "",
    }


def _library_payload() -> dict:
    documents = store.list_document_summaries()
    latest_jobs: dict[str, dict] = {}
    for job in store.list_jobs(active_only=False):
        latest_jobs.setdefault(job.get("document_id") or "", job)
    for doc in documents:
        doc["job"] = latest_jobs.get(doc["id"])
    status = source.library_status()
    warnings = [
        w
        for w in status.get("warnings", [])
        if not (documents and "资料库为空" in w)
    ]
    return {
        "documents": documents,
        "courses": store.list_courses(),
        "threads": store.list_threads(),
        "overview": store.overview(),
        "library": {
            "path": status.get("path") or "",
            "exists": status.get("exists", False),
            "writable": status.get("writable", False),
            "warnings": warnings,
        },
        "jobs": store.list_jobs(active_only=True),
    }


def _session_payload() -> dict:
    doc_id = store.get_selected_document_id()
    doc = store.get_document(doc_id) if doc_id else None
    if doc_id and doc is None:
        store.set_selected_document_id(None)
        doc_id = None
    selected = _brief(doc)
    exercise = (
        progress.get_exercise(doc_id)
        if doc_id
        else {"question": "", "generated_at": "", "difficulty": ""}
    )
    last = (
        progress.get_last_submission(doc_id)
        if doc_id
        else {
            "rel": "",
            "title": "",
            "question": "",
            "code": "",
            "review": "",
            "submitted_at": "",
        }
    )
    return {
        "selected_document": selected,
        "selected_thread_id": store.selected_thread(doc_id) if doc_id else None,
        "exercise": exercise,
        "last_submission": last,
        "overview": store.overview(),
        "llm_configured": api_config.is_configured(),
        "settings_locked": _settings_locked(),
        "active_jobs": store.list_jobs(active_only=True),
        "library": source.library_status(),
    }


def _asset_dir(doc: dict) -> str:
    raw = doc.get("source_path") or ""
    if not raw:
        return ""
    try:
        rel = Path(raw).resolve().relative_to(source.LIBRARY_DIR.resolve())
    except (OSError, ValueError):
        return ""
    parent = rel.parent.as_posix()
    return "" if parent == "." else parent


def _playable_pdf(version: dict | None) -> Path | None:
    """返回当前版本可播放的 PDF：PDF 用原文件，DOCX/PPTX 用转换产物。"""
    if not version:
        return None
    fmt = (version.get("source_format") or "").lower()
    if fmt == "pdf":
        path = Path(version.get("source_path") or "")
    elif fmt in ("docx", "pptx"):
        path = Path(version.get("rendered_path") or "")
    else:
        return None
    return path if path.is_file() else None


def _annotations_with_locators(doc_id: str, version_id: str, blocks: list[dict]) -> list[dict]:
    locators = {b.get("id"): b.get("locator_label") or "" for b in blocks}
    rows = store.list_annotations(doc_id, version_id)
    for row in rows:
        row["locator_label"] = locators.get(row.get("block_id"), "")
    return rows


# ------------------------------------------------------------
# 会话 / 资料库 / 导入
# ------------------------------------------------------------

@app.route("/api/health")
def api_health():
    return jsonify({"ok": True, "app": "local-learning-assistant"})


@app.route("/api/session")
def api_session():
    source.ensure_library()
    return jsonify(_session_payload())


@app.route("/api/library")
def api_library():
    source.ensure_library()
    return jsonify(_library_payload())


@app.route("/api/library/scan", methods=["POST"])
def api_library_scan():
    result = imports.scan_library(background=True)
    payload = _library_payload()
    payload["scan"] = {
        "registered": result.get("registered", 0),
        "jobs": len(result.get("jobs") or []),
    }
    return jsonify(payload)


@app.route("/api/import", methods=["POST"])
def api_import():
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "缺少文件"}), 400
    try:
        course_id = (request.form.get("course_id") or "").strip()
        if course_id and store.get_course(course_id) is None:
            return jsonify({"error": "课程不存在"}), 400
        result = imports.import_upload(uploaded)
        if course_id:
            store.link_course_document(course_id, result["document_id"])
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, **result, "library": _library_payload()})


@app.route("/api/imports")
def api_imports():
    active = request.args.get("active") in ("1", "true", "yes")
    return jsonify({"jobs": store.list_jobs(active_only=active)})


@app.route("/api/imports/<job_id>")
def api_import_job(job_id: str):
    job = store.get_job(job_id)
    if job is None:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify(job)


@app.route("/api/imports/<job_id>/retry", methods=["POST"])
def api_import_retry(job_id: str):
    job = imports.retry_job(job_id)
    if job is None:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({"ok": True, "job": job})


# ------------------------------------------------------------
# 文档内容 / 原文件 / 位置 / 标注
# ------------------------------------------------------------

@app.route("/api/documents/<doc_id>")
def api_document(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    brief = _brief(doc)
    version_id = doc.get("current_version_id")
    versions = store.list_versions(doc_id)
    if not version_id:
        return jsonify(
            {
                "document": brief,
                "versions": versions,
                "status": "queued",
                "html": "",
                "blocks": [],
                "chapters": [],
                "annotations": [],
                "position": None,
                "view_mode": "markdown",
                "pdf_url": "",
                "pdf_missing": False,
                "original_url": f"/api/documents/{doc_id}/original",
            }
        )
    version = store.get_version(version_id)
    if version is None or version.get("status") != "ready":
        job = store.find_job_by_version(version_id)
        return jsonify(
            {
                "document": brief,
                "version": {
                    "id": version_id,
                    "number": (version or {}).get("version_no"),
                    "source_format": (version or {}).get("source_format"),
                },
                "versions": versions,
                "status": (version or {}).get("status") or "queued",
                "error": (version or {}).get("error") or "",
                "job": job,
                "html": "",
                "blocks": [],
                "chapters": [],
                "annotations": [],
                "position": None,
                "view_mode": "markdown",
                "pdf_url": "",
                "pdf_missing": False,
                "original_url": f"/api/documents/{doc_id}/original",
            }
        )

    content = store.get_document_content(doc_id)
    rendered = render.render_content(content, asset_dir=_asset_dir(doc))
    annotations = _annotations_with_locators(doc_id, version_id, rendered["blocks"])
    position = store.get_position(doc_id)
    if position and position.get("version_id") != version_id:
        position = None
    pdf_path = _playable_pdf(version)
    pdf_url = (
        f"/api/documents/{doc_id}/pdf?v={version_id}" if pdf_path is not None else ""
    )
    source_format = (version.get("source_format") or "").lower()
    return jsonify(
        {
            "document": brief,
            "version": rendered["version"],
            "versions": versions,
            "status": "ready",
            "html": rendered["html"],
            "blocks": rendered["blocks"],
            "chapters": rendered["chapters"],
            "annotations": annotations,
            "position": position,
            "view_mode": "pdf" if pdf_path is not None else "markdown",
            "pdf_url": pdf_url,
            "pdf_missing": source_format in ("pdf", "docx", "pptx") and pdf_path is None,
            "original_url": f"/api/documents/{doc_id}/original",
        }
    )


@app.route("/api/documents/<doc_id>", methods=["DELETE"])
def api_document_delete(doc_id: str):
    """删除资料及其学习记录（不删除磁盘原文件），并返回最新资料库。"""
    if not store.delete_document(doc_id):
        return jsonify({"error": "资料不存在"}), 404
    return jsonify({"ok": True, "library": _library_payload()})


@app.route("/api/courses/<course_id>", methods=["DELETE"])
def api_course_delete(course_id: str):
    """删除课程本身并解除文档关联（保留资料本身），返回最新资料库。"""
    if not store.delete_course(course_id):
        return jsonify({"error": "课程不存在"}), 404
    return jsonify({"ok": True, "library": _library_payload()})


@app.route("/api/documents/<doc_id>/open", methods=["POST"])
def api_document_open(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    store.set_selected_document_id(doc_id)
    if (doc.get("version_status") or "") == "ready":
        store.mark_read(doc_id, doc.get("title") or "")
    return jsonify(
        {
            "ok": True,
            "document": _brief(doc),
            "overview": store.overview(),
        }
    )


def _original_path(doc: dict) -> Path | None:
    raw = doc.get("source_path") or ""
    if not raw:
        return None
    try:
        path = Path(raw).resolve()
    except OSError:
        return None
    if not path.is_file():
        return None
    allowed = [config.ORIGINALS_DIR.resolve(), source.LIBRARY_DIR.resolve()]
    if not any(path.is_relative_to(root) for root in allowed):
        return None
    return path


@app.route("/api/documents/<doc_id>/pdf")
def api_document_pdf(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    version = store.get_version(doc.get("current_version_id") or "")
    path = _playable_pdf(version)
    if path is None:
        return jsonify({"error": "播放文件不存在，请重新解析或转换"}), 404
    name = Path(doc.get("source_name") or path.name).stem + ".pdf"
    response = send_file(
        path,
        mimetype="application/pdf",
        as_attachment=False,
        download_name=name,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/documents/<doc_id>/original")
def api_document_original(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    path = _original_path(doc)
    if path is None:
        return jsonify({"error": "原文件不存在"}), 404
    suffix = path.suffix.lower()
    return send_file(
        path,
        as_attachment=suffix in (".docx", ".pptx"),
        download_name=doc.get("source_name") or path.name,
    )


@app.route("/api/documents/<doc_id>/assets/<path:name>")
def api_document_asset(doc_id: str, name: str):
    if store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    folder = config.ORIGINALS_DIR / doc_id / "assets"
    if not folder.is_dir():
        return jsonify({"error": "图片不存在"}), 404
    return send_from_directory(str(folder), name)


@app.route("/api/documents/<doc_id>/position", methods=["GET", "POST"])
def api_document_position(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    if request.method == "GET":
        return jsonify(store.get_position(doc_id) or {})
    data = request.get_json(silent=True) or {}
    version_id = (data.get("version_id") or doc.get("current_version_id") or "").strip()
    block_id = (data.get("block_id") or "").strip()
    if not version_id or not block_id:
        return jsonify({"error": "缺少 version_id 或 block_id"}), 400
    if version_id != doc.get("current_version_id"):
        return jsonify({"error": "阅读位置对应的版本已过期"}), 400
    if store.get_block(doc_id, block_id, version_id) is None:
        return jsonify({"error": "内容块不存在"}), 400
    try:
        block_offset = float(data.get("block_offset") or 0)
        scroll_ratio = float(data.get("scroll_ratio") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "位置参数必须是数字"}), 400
    store.save_position(
        doc_id,
        version_id,
        block_id,
        max(0.0, min(1.0, block_offset)),
        max(0.0, min(1.0, scroll_ratio)),
    )
    return jsonify({"ok": True})


def _sanitize_anchor(raw) -> dict | None:
    """校验并清洗批注高亮锚点（类型 text/box/table/image、页码与归一化矩形列表）。"""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "text").strip().lower()
    if kind not in {"text", "box", "table", "image"}:
        kind = "text"
    cleaned: dict = {"kind": kind}
    page = raw.get("page")
    if isinstance(page, int) and page >= 1:
        cleaned["page"] = page
    rects = raw.get("rects")
    if isinstance(rects, list):
        safe_rects = []
        for item in rects[:60]:
            if not isinstance(item, dict):
                continue
            try:
                x = max(0.0, min(1.0, float(item.get("x", 0))))
                y = max(0.0, min(1.0, float(item.get("y", 0))))
                w = max(0.0, min(1.0, float(item.get("w", 0))))
                h = max(0.0, min(1.0, float(item.get("h", 0))))
            except (TypeError, ValueError):
                continue
            if w > 0 and h > 0:
                safe_rects.append({"x": round(x, 5), "y": round(y, 5), "w": round(w, 5), "h": round(h, 5)})
        if safe_rects:
            cleaned["rects"] = safe_rects
    return cleaned


@app.route("/api/documents/<doc_id>/annotations", methods=["GET", "POST"])
def api_document_annotations(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    version_id = request.args.get("version_id") or doc.get("current_version_id")
    if request.method == "GET":
        return jsonify({"annotations": store.list_annotations(doc_id, version_id)})

    data = request.get_json(silent=True) or {}
    block_id = (data.get("block_id") or "").strip()
    quote = (data.get("quote") or "").strip()
    try:
        start = int(data.get("start_offset"))
        end = int(data.get("end_offset"))
    except (TypeError, ValueError):
        return jsonify({"error": "标注范围必须是整数"}), 400
    if not block_id or not quote:
        return jsonify({"error": "缺少内容块或引文"}), 400
    if not version_id:
        return jsonify({"error": "资料尚未解析完成"}), 400
    anchor = _sanitize_anchor(data.get("anchor"))
    try:
        annotation = store.create_annotation(
            doc_id,
            version_id,
            block_id,
            start,
            end,
            quote,
            note=(data.get("note") or "").strip(),
            color=(data.get("color") or "amber").strip(),
            anchor=anchor,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "annotation": annotation})


@app.route("/api/annotations/<annotation_id>", methods=["PATCH", "DELETE"])
def api_annotation(annotation_id: str):
    if request.method == "DELETE":
        if not store.delete_annotation(annotation_id):
            return jsonify({"error": "标注不存在"}), 404
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    note = data.get("note")
    color = data.get("color")
    if note is not None and not isinstance(note, str):
        return jsonify({"error": "note 必须是字符串"}), 400
    try:
        updated = store.update_annotation(annotation_id, note=note, color=color)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if updated is None:
        return jsonify({"error": "标注不存在"}), 404
    return jsonify({"ok": True, "annotation": updated})


# ------------------------------------------------------------
# 对话 / 笔记
# ------------------------------------------------------------

@app.route("/api/courses", methods=["GET", "POST"])
def api_courses():
    if request.method == "GET":
        return jsonify({"courses": store.list_courses()})
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("title"), str):
        return jsonify({"error": "请填写课程名称"}), 400
    try:
        course = store.create_course(data["title"])
        return jsonify({"course": course, "library": _library_payload()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/courses/<course_id>/documents", methods=["POST"])
def api_course_document(course_id: str):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("doc_id"), str):
        return jsonify({"error": "缺少 doc_id"}), 400
    try:
        store.link_course_document(course_id, data["doc_id"])
        return jsonify({"library": _library_payload()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/documents/<doc_id>/move", methods=["POST"])
def api_document_move(doc_id: str):
    """把资料迁移到目标课程；course_id 为空串表示移入未分组资料。"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("course_id", ""), str):
        return jsonify({"error": "请指定目标课程"}), 400
    try:
        store.set_document_course(doc_id, data.get("course_id", "").strip())
        return jsonify({"ok": True, "library": _library_payload()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/threads", methods=["GET", "POST"])
def api_threads():
    if request.method == "GET":
        doc_id = request.args.get("doc_id", "")
        if not doc_id or store.get_document(doc_id) is None:
            return jsonify({"error": "资料不存在"}), 400
        return jsonify({"threads": store.list_threads(doc_id)})
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("doc_id"), str) or not isinstance(data.get("title", ""), str):
        return jsonify({"error": "请指定资料与对话名称"}), 400
    try:
        thread = store.create_thread(data["doc_id"], data.get("title") or "新对话")
        store.select_thread(data["doc_id"], thread["id"])
        return jsonify({"thread": thread, "library": _library_payload()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/threads/<thread_id>/open", methods=["POST"])
def api_open_thread(thread_id: str):
    thread = store.get_thread(thread_id)
    if thread is None:
        return jsonify({"error": "对话不存在"}), 404
    store.select_thread(thread["document_id"], thread_id)
    store.set_selected_document_id(thread["document_id"])
    return jsonify({**chapter_chat.get(thread["document_id"], thread_id), "thread": thread})


@app.route("/api/chat", methods=["GET"])
def api_chat_get():
    doc_id = (request.args.get("doc_id") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    try:
        return jsonify(chapter_chat.get(doc_id, request.args.get("thread_id") or None))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


def _sse_response(events):
    """将事件生成器包装为标准 SSE 响应，客户端断开时主动关闭生成器释放上游连接。"""
    def generate():
        try:
            yield 'data: {"started":true}\n\n'
            for payload in events:
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        except (ValueError, llm.LLMError) as exc:
            yield f"data: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'error': f'生成过程出现内部异常：{exc}'}, ensure_ascii=False)}\n\n"
        finally:
            events.close()
    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.route("/api/chat", methods=["POST"])
def api_chat_post():
    raw = request.get_json(silent=True)
    parsed, err = chapter_chat.parse_body(raw)
    if err:
        return jsonify({"error": err}), 400
    if isinstance(raw, dict) and raw.get("stream") is True:
        return _sse_response(
            chapter_chat.chat_stream(
                parsed["doc_id"],
                parsed["title"],
                parsed["question"],
                parsed["quote"],
                parsed["block_id"],
                parsed.get("thread_id"),
                parsed.get("image_data_url", ""),
                parsed.get("page", 0),
            )
        )
    try:
        result = chapter_chat.chat(
            parsed["doc_id"],
            parsed["title"],
            parsed["question"],
            parsed["quote"],
            parsed["block_id"],
            parsed.get("thread_id"),
            parsed.get("image_data_url", ""),
            parsed.get("page", 0),
        )
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    return jsonify(result)


@app.route("/api/chat/spot", methods=["POST"])
def api_chat_spot():
    parsed, err = chapter_chat.parse_body(request.get_json(silent=True))
    if err:
        return jsonify({"error": err}), 400
    try:
        result = chapter_chat.spot(
            parsed["doc_id"],
            parsed["title"],
            parsed["question"],
            parsed["quote"],
            parsed["block_id"],
            parsed.get("thread_id"),
            parsed.get("image_data_url", ""),
        )
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    return jsonify(result)


@app.route("/api/chat/suggestions", methods=["POST"])
def api_chat_suggestions():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求体必须是 JSON 对象"}), 400
    for key in ("doc_id", "quote", "block_id", "thread_id"):
        if not isinstance(data.get(key, ""), str):
            return jsonify({"error": f"{key} 必须是字符串"}), 400
    page = data.get("page", 0)
    if type(page) is not int or not 0 <= page <= 1_000_000:
        return jsonify({"error": "page 必须是非负整数"}), 400
    try:
        if data.get("thread_id"):
            store.resolve_thread(data.get("doc_id", ""), data["thread_id"])
        return jsonify(chat_suggestions.suggest(
            data.get("doc_id", "").strip(), data.get("quote", "")[:2000],
            data.get("block_id", "").strip(), page,
            data.get("thread_id") or None,
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/notes", methods=["GET"])
def api_notes_get():
    doc_id = (request.args.get("doc_id") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    if store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    return jsonify(notes.get(doc_id))


@app.route("/api/notes", methods=["PUT"])
def api_notes_put():
    parsed, err = notes.parse_put_body(request.get_json(silent=True))
    if err:
        return jsonify({"error": err}), 400
    try:
        result = notes.put(parsed["doc_id"], parsed["content"], title=parsed.get("title"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    result["overview"] = store.overview()
    return jsonify(result)


@app.route("/api/notes/suggest", methods=["POST"])
def api_notes_suggest():
    parsed, err = notes.parse_suggest_body(request.get_json(silent=True))
    if err:
        return jsonify({"error": err}), 400
    try:
        result = notes.suggest(parsed["doc_id"], parsed.get("quote") or "", parsed.get("thread_id"))
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    return jsonify(result)


@app.route("/api/notes/draft", methods=["POST"])
def api_notes_draft():
    parsed, err = notes.parse_draft_body(request.get_json(silent=True))
    if err:
        return jsonify({"error": err}), 400
    if request.get_json().get("stream") is True:
        def generate():
            chunks = notes.draft_stream(parsed["doc_id"], parsed.get("instruction") or "", parsed.get("quote") or "", parsed.get("thread_id"))
            try:
                yield 'data: {"started":true}\n\n'
                for text in chunks:
                    yield f"data: {json.dumps({'delta': text}, ensure_ascii=False)}\n\n"
                yield 'data: {"done":true}\n\n'
            except (ValueError, llm.LLMError) as exc:
                yield f"data: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"
            finally:
                chunks.close()
        return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    try:
        result = notes.draft(
            parsed["doc_id"],
            parsed.get("instruction") or "",
            parsed.get("quote") or "",
            parsed.get("thread_id"),
        )
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    return jsonify(result)


# ------------------------------------------------------------
# 划段 AI 动作 / 理解检查 / 学习证据
# ------------------------------------------------------------

def _ready_doc(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return None, (jsonify({"error": "资料不存在"}), 404)
    if (doc.get("version_status") or "") != "ready":
        return None, (jsonify({"error": "资料尚未解析完成"}), 400)
    return doc, None


@app.route("/api/search")
def api_search():
    query = (request.args.get("q") or "").strip()
    doc_id = (request.args.get("doc_id") or "").strip()
    try:
        limit = int(request.args.get("limit") or 20)
    except ValueError:
        return jsonify({"error": "limit 必须是数字"}), 400
    if doc_id and store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    if not query:
        return jsonify({"query": "", "keywords": [], "count": 0, "results": []})
    return jsonify(search.search(query, limit=limit, doc_id=doc_id))


@app.route("/api/ask", methods=["POST"])
def api_ask():
    data = request.get_json(silent=True) or {}
    query = (data.get("query") or "").strip()
    doc_id = (data.get("doc_id") or "").strip()
    if not query:
        return jsonify({"error": "请输入问题"}), 400
    if doc_id and store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    try:
        limit = int(data.get("limit") or 10)
    except (TypeError, ValueError):
        limit = 10
    if data.get("stream") is True:
        return _sse_response(search.ask_stream(query, doc_id=doc_id, limit=limit))
    try:
        result = search.ask(query, doc_id=doc_id, limit=limit)
    except llm.LLMError as exc:
        return _llm_error(exc)
    return jsonify(result)


@app.route("/api/selection/action", methods=["POST"])
def api_selection_action():
    data = request.get_json(silent=True) or {}
    doc_id = (data.get("doc_id") or "").strip()
    mode = (data.get("mode") or "").strip()
    quote = (data.get("quote") or "").strip()
    block_id = (data.get("block_id") or "").strip()
    question = (data.get("question") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    if mode not in tutor.MODE_TASKS:
        return jsonify({"error": "不支持的动作"}), 400
    if not quote and not question:
        return jsonify({"error": "缺少划选内容"}), 400
    doc, error = _ready_doc(doc_id)
    if error:
        return error
    if block_id and store.get_block(doc_id, block_id, doc.get("current_version_id")) is None:
        return jsonify({"error": "内容块不存在或版本已过期"}), 400
    try:
        result = tutor.selection_action(doc_id, mode, quote, block_id, question)
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    return jsonify({**result, "doc_id": doc_id})


@app.route("/api/understanding", methods=["POST"])
def api_understanding():
    data = request.get_json(silent=True) or {}
    doc_id = (data.get("doc_id") or "").strip()
    block_id = (data.get("block_id") or "").strip()
    quote = (data.get("quote") or "").strip()
    question = (data.get("question") or "").strip()
    answer = (data.get("answer") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    if not question or not answer:
        return jsonify({"error": "检查题和回答都不能为空"}), 400
    doc, error = _ready_doc(doc_id)
    if error:
        return error
    if block_id and store.get_block(doc_id, block_id, doc.get("current_version_id")) is None:
        return jsonify({"error": "内容块不存在或版本已过期"}), 400
    try:
        result = tutor.evaluate_understanding(doc_id, block_id, quote, question, answer)
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    check_id = store.save_understanding(
        doc_id,
        doc.get("current_version_id") or "",
        block_id,
        quote,
        question,
        answer,
        result["feedback"],
        result["verdict"],
    )
    return jsonify({**result, "id": check_id, "doc_id": doc_id, "self_level": ""})


@app.route("/api/understanding/<check_id>", methods=["PATCH"])
def api_understanding_level(check_id: str):
    data = request.get_json(silent=True) or {}
    level = (data.get("self_level") or "").strip()
    if level not in store.READ_LEVELS:
        return jsonify({"error": "自评只能是：理解 / 模糊 / 不会"}), 400
    row = store.set_understanding_self_level(check_id, level)
    if row is None:
        return jsonify({"error": "理解检查不存在"}), 404
    return jsonify({"ok": True, "understanding": row})


@app.route("/api/exercise-evidence/<evidence_id>", methods=["PATCH"])
def api_exercise_evidence_level(evidence_id: str):
    data = request.get_json(silent=True) or {}
    level = (data.get("self_level") or "").strip()
    if level not in store.READ_LEVELS:
        return jsonify({"error": "自评只能是：理解 / 模糊 / 不会"}), 400
    row = store.set_exercise_self_level(evidence_id, level)
    if row is None:
        return jsonify({"error": "练习记录不存在"}), 404
    return jsonify({"ok": True, "evidence": row})


@app.route("/api/documents/<doc_id>/read-level", methods=["POST"])
def api_document_read_level(doc_id: str):
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    data = request.get_json(silent=True) or {}
    level = (data.get("self_level") or "").strip()
    if level not in ("", *store.READ_LEVELS):
        return jsonify({"error": "自评只能是：理解 / 模糊 / 不会"}), 400
    store.set_read_level(doc_id, level)
    return jsonify({"ok": True, "read_level": level})


@app.route("/api/documents/<doc_id>/learning")
def api_document_learning(doc_id: str):
    if store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    return jsonify(
        {
            "understanding": store.list_understanding(doc_id),
            "practice": store.list_exercise_evidence(doc_id),
        }
    )


# ------------------------------------------------------------
# 出题 / 前置自评
# ------------------------------------------------------------

@app.route("/api/exercise", methods=["POST"])
def api_exercise():
    data = request.get_json(silent=True) or {}
    doc_id = (data.get("doc_id") or store.get_selected_document_id() or "").strip()
    if not doc_id:
        return jsonify({"error": "请先打开一份资料"}), 400
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    difficulty = (data.get("difficulty") or "").strip()
    if difficulty not in ("", "入门", "中等", "进阶"):
        return jsonify({"error": "难度参数仅支持：入门 / 中等 / 进阶"}), 400
    try:
        question, citations = explainer.generate_exercise(
            doc_id,
            source_title=doc.get("title") or "",
            difficulty=difficulty,
            prior_questions=progress.get_exercise_history(doc_id),
            chat_messages=store.get_chat(doc_id),
            last_submission=progress.get_last_submission(doc_id),
        )
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    progress.set_exercise(doc_id, question, difficulty)
    progress.append_exercise_history(doc_id, question)
    return jsonify(
        {
            "question": question,
            "citations": citations,
            "doc_id": doc_id,
            "difficulty": difficulty,
        }
    )


@app.route("/api/exercise/submit", methods=["POST"])
def api_exercise_submit():
    data = request.get_json(silent=True) or {}
    doc_id = (data.get("doc_id") or store.get_selected_document_id() or "").strip()
    if not doc_id:
        return jsonify({"error": "请先打开一份资料"}), 400
    doc = store.get_document(doc_id)
    if doc is None:
        return jsonify({"error": "资料不存在"}), 404
    answer = (data.get("code") or "").strip()
    if not answer:
        return jsonify({"error": "解答不能为空"}), 400
    exercise = progress.get_exercise(doc_id)
    question = (exercise.get("question") or "").strip()
    if not question:
        return jsonify({"error": "请先出题"}), 400
    try:
        review, citations = explainer.review_submission(
            doc_id,
            source_title=doc.get("title") or "",
            question=question,
            code=answer,
        )
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    progress.set_last_submission(doc_id, doc.get("title") or "", question, answer, review)
    evidence_id = store.add_exercise_evidence(
        doc_id,
        doc.get("current_version_id") or "",
        question,
        answer,
        review,
    )
    return jsonify(
        {
            "review": review,
            "citations": citations,
            "evidence_id": evidence_id,
            "doc_id": doc_id,
            "title": doc.get("title") or "",
        }
    )


@app.route("/api/prereq", methods=["GET"])
def api_prereq_get():
    doc_id = (request.args.get("doc_id") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    if store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    cached = prereq.get(doc_id)
    if cached is not None:
        return jsonify({**cached, "doc_id": doc_id, "cached": True})
    return jsonify(
        {"doc_id": doc_id, "focus": "", "questions": [], "answers": {}, "cached": False}
    )


@app.route("/api/prereq", methods=["POST"])
def api_prereq_post():
    data = request.get_json(silent=True) or {}
    doc_id = (data.get("doc_id") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    if store.get_document(doc_id) is None:
        return jsonify({"error": "资料不存在"}), 404
    cached = prereq.get(doc_id)
    if cached is not None:
        return jsonify({**cached, "doc_id": doc_id, "cached": True})
    try:
        entry = prereq.generate(doc_id)
    except (ValueError, llm.LLMError) as exc:
        return _llm_error(exc)
    return jsonify({**entry, "doc_id": doc_id, "cached": False})


@app.route("/api/prereq/answer", methods=["POST"])
def api_prereq_answer():
    data = request.get_json(silent=True) or {}
    doc_id = (data.get("doc_id") or "").strip()
    if not doc_id:
        return jsonify({"error": "缺少 doc_id"}), 400
    try:
        updated = prereq.save_answers(doc_id, data.get("answers"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if updated is None:
        return jsonify({"error": "该资料尚未生成前置题"}), 400
    return jsonify({**updated, "doc_id": doc_id, "cached": True})


# ------------------------------------------------------------
# 配置 / 重置
# ------------------------------------------------------------

def _profile_payload() -> dict:
    try:
        profile = json.loads(store.get_state("user_profile", "{}") or "{}")
    except (TypeError, ValueError):
        profile = {}
    if not isinstance(profile, dict):
        profile = {}
    avatar = store.get_state("user_avatar", "") or ""
    if not avatar.startswith("data:image/"):
        avatar = ""
    return {
        "display_name": str(profile.get("display_name") or ""),
        "goal": str(profile.get("goal") or ""),
        "avatar": avatar,
    }


@app.route("/api/profile", methods=["GET", "POST"])
def api_profile():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        display_name = str(data.get("display_name") or "").strip()
        goal = str(data.get("goal") or "").strip()
        if len(display_name) > 40:
            return jsonify({"error": "称呼不超过 40 个字"}), 400
        if len(goal) > 200:
            return jsonify({"error": "学习目标不超过 200 个字"}), 400
        profile = {"display_name": display_name, "goal": goal}
        store.set_state("user_profile", json.dumps(profile, ensure_ascii=False))
        return jsonify({"ok": True, "profile": _profile_payload()})
    return jsonify({"profile": _profile_payload()})


@app.route("/api/profile/avatar", methods=["POST", "DELETE"])
def api_profile_avatar():
    if request.method == "DELETE":
        store.set_state("user_avatar", "")
        return jsonify({"ok": True, "avatar": ""})

    uploaded = request.files.get("file")
    if uploaded is None:
        return jsonify({"error": "缺少头像文件"}), 400
    data = uploaded.read()
    if not data:
        return jsonify({"error": "头像文件为空"}), 400
    if len(data) > 2 * 1024 * 1024:
        return jsonify({"error": "头像不能超过 2 MB"}), 400
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return jsonify({"error": "缺少 Pillow，无法处理头像"}), 400
    try:
        image = Image.open(BytesIO(data))
        image.load()
        if image.width * image.height > 50_000_000:
            return jsonify({"error": "头像尺寸过大"}), 400
        image = ImageOps.exif_transpose(image)
        image.thumbnail((256, 256))
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert(
                "RGBA" if "transparency" in image.info else "RGB"
            )
        output = BytesIO()
        image.save(output, format="PNG", optimize=True)
    except Exception:
        return jsonify({"error": "头像需要是 PNG、JPEG 或 WebP 图片"}), 400
    avatar = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode(
        "ascii"
    )
    store.set_state("user_avatar", avatar)
    return jsonify({"ok": True, "avatar": avatar})


@app.route("/api/config", methods=["GET"])
def api_config_get():
    data = api_config.public()
    data["settings_locked"] = _settings_locked()
    return jsonify(data)


@app.route("/api/providers")
def api_providers():
    data = api_config.public_state()
    data["settings_locked"] = _settings_locked()
    return jsonify(data)


@app.route("/api/providers", methods=["POST"])
def api_provider_save():
    data = request.get_json(silent=True) or {}
    try:
        provider = api_config.upsert_provider(data)
    except api_config.APIError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {"ok": True, "provider": provider, "state": api_config.public_state()}
    )


@app.route("/api/providers/<provider_id>", methods=["DELETE"])
def api_provider_delete(provider_id: str):
    try:
        deleted = api_config.delete_provider(provider_id)
    except api_config.APIError as exc:
        return jsonify({"error": str(exc)}), 400
    if not deleted:
        return jsonify({"error": "服务不存在"}), 404
    return jsonify({"ok": True, "state": api_config.public_state()})


@app.route("/api/providers/<provider_id>/scan", methods=["POST"])
def api_provider_scan(provider_id: str):
    try:
        provider = api_config.scan_models(provider_id)
    except api_config.APIError as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify(
        {"ok": True, "provider": provider, "state": api_config.public_state()}
    )


@app.route("/api/providers/<provider_id>/models", methods=["PATCH"])
def api_provider_model(provider_id: str):
    data = request.get_json(silent=True) or {}
    model_id = str(data.get("model") or "").strip()
    if not model_id or "enabled" not in data:
        return jsonify({"error": "缺少 model 或 enabled"}), 400
    try:
        provider = api_config.set_model_enabled(
            provider_id, model_id, bool(data.get("enabled"))
        )
    except api_config.APIError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {"ok": True, "provider": provider, "state": api_config.public_state()}
    )


@app.route("/api/active-model", methods=["POST"])
def api_active_model():
    data = request.get_json(silent=True) or {}
    provider_id = str(data.get("provider_id") or "").strip()
    model = str(data.get("model") or "").strip()
    try:
        active = api_config.set_active(provider_id, model)
    except api_config.APIError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "ok": True,
            "active": active,
            "state": api_config.public_state(),
            "llm_configured": api_config.is_configured(),
        }
    )


@app.route("/api/models")
def api_models():
    state = api_config.public_state()
    state["llm_configured"] = api_config.is_configured()
    state["active_provider"] = api_config.effective()["provider_name"]
    return jsonify(state)


@app.route("/api/config", methods=["POST"])
def api_config_post():
    data = request.get_json(silent=True) or {}
    api_base = (data.get("api_base") or "").strip()
    api_key = (data.get("api_key") or "").strip()
    model = (data.get("model") or "").strip()
    clear_key = bool(data.get("clear_key"))
    if not api_base.startswith(("http://", "https://")):
        return jsonify({"error": "API 地址必须以 http:// 或 https:// 开头"}), 400
    if api_key.startswith(("http://", "https://")):
        return jsonify({"error": "API Key 是密钥，请不要把 API 地址填到 Key 框"}), 400
    if clear_key and api_key:
        return jsonify({"error": "不能同时清除并填写新的 API Key"}), 400
    try:
        raw_timeout = data.get("timeout")
        raw_temperature = data.get("temperature")
        timeout = float(raw_timeout) if raw_timeout not in (None, "") else 180.0
        temperature = (
            float(raw_temperature) if raw_temperature not in (None, "") else 0.7
        )
    except (TypeError, ValueError):
        return jsonify({"error": "超时与温度必须是数字"}), 400
    if timeout <= 0:
        return jsonify({"error": "超时必须大于 0"}), 400
    if not 0 <= temperature <= 2:
        return jsonify({"error": "温度必须在 0~2 之间"}), 400
    try:
        api_config.save(
            {
                "api_base": api_base,
                "api_key": api_key,
                "model": model or api_config.DEFAULT_CONFIG["model"],
                "timeout": timeout,
                "temperature": temperature,
            },
            clear_key=clear_key,
        )
    except api_config.APIError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "configured": api_config.is_configured(), "config": api_config.public()})


@app.route("/api/reset", methods=["POST"])
def api_reset():
    store.reset_learning()
    return jsonify({"ok": True})


# ------------------------------------------------------------
# 启动
# ------------------------------------------------------------

def bootstrap() -> dict:
    source.ensure_library()
    store.init_db()
    migration = migrate.migrate_if_needed()
    normalized = migrate.normalize_markdown()
    recovered = store.recover_interrupted_jobs()
    scan = imports.scan_library(background=True)
    renders = migrate.ensure_render_paths()
    stats = store.overview()
    print(f"学习数据库：{config.DB_PATH}")
    print(f"资料库：{config.LIBRARY_DIR}（{stats['document_count']} 份文档）")
    if migration.get("migrated"):
        print(f"已迁移旧数据；备份：{migration.get('backup') or '（无旧文件）'}")
    if normalized:
        print(f"已为 {normalized} 个旧版本补齐 Markdown 预览")
    if recovered:
        print(f"恢复了 {recovered} 个中断的解析任务")
    if scan.get("jobs"):
        print(f"正在解析 {len(scan['jobs'])} 个资料任务")
    if renders.get("updated"):
        print(f"已补齐 {renders['updated']} 份资料的 PDF 播放文件")
    for failure in renders.get("failed") or []:
        print(f"PDF 播放文件未生成：{failure}")
    return {"migration": migration, "scan": scan, "renders": renders, "overview": stats}


def run(host: str = "127.0.0.1", port: int = 5000, debug: bool = False) -> None:
    bootstrap()
    print(f"学习助手已启动：http://{host}:{port}")
    print("按 Ctrl+C 停止服务。")
    app.run(host=host, port=port, debug=debug)


if __name__ == "__main__":
    run()
