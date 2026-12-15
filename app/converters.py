"""把 DOCX / PPTX 转成 PDF，供阅读页直接播放。

Windows 下优先使用本机 Microsoft Office（Word / PowerPoint）；
Linux/macOS 下如安装了 LibreOffice（soffice），则自动走无头转换兜底。
缺少转换引擎时抛出 ConvertError，由调用方决定失败提示，绝不静默。
"""

import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

_lock = threading.Lock()

WORD_PDF_FORMAT = 17
POWERPOINT_PDF_FORMAT = 32


class ConvertError(Exception):
    """Office 转 PDF 失败。"""


def _libreoffice_bin() -> str:
    """查找可用的 LibreOffice 无头转换可执行文件。"""
    return shutil.which("soffice") or shutil.which("libreoffice") or ""


def office_available() -> bool:
    if sys.platform != "win32":
        return bool(_libreoffice_bin())
    try:
        import win32com.client  # noqa: F401
    except ImportError:
        return False
    return True


def _libreoffice_to_pdf(soffice: str, source: Path, target: Path) -> None:
    """使用 LibreOffice 无头模式把 DOCX/PPTX 转成 PDF，并原子落盘到目标路径。"""
    with tempfile.TemporaryDirectory(prefix="hci-lo-") as tmp_dir:
        out_dir = Path(tmp_dir)
        proc = subprocess.run(
            [
                soffice,
                "--headless",
                "--nologo",
                "--nofirststartwizard",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(source.resolve()),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:300]
            raise ConvertError(f"LibreOffice 转换失败：{detail or proc.returncode}")
        generated = out_dir / (source.stem + ".pdf")
        if not generated.is_file() or generated.stat().st_size == 0:
            raise ConvertError("LibreOffice 没有生成有效的 PDF")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        shutil.copyfile(generated, tmp)
        tmp.replace(target)


def _word_to_pdf(source: Path, target: Path) -> None:
    import win32com.client

    word = win32com.client.DispatchEx("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    try:
        document = word.Documents.Open(str(source), ReadOnly=True)
        try:
            document.SaveAs(str(target), FileFormat=WORD_PDF_FORMAT)
        finally:
            document.Close(False)
    finally:
        word.Quit()


def _powerpoint_to_pdf(source: Path, target: Path) -> None:
    import win32com.client

    powerpoint = win32com.client.DispatchEx("PowerPoint.Application")
    try:
        presentation = powerpoint.Presentations.Open(str(source), WithWindow=False)
        try:
            presentation.SaveAs(str(target), POWERPOINT_PDF_FORMAT)
        finally:
            presentation.Close()
    finally:
        powerpoint.Quit()


def convert_to_pdf(source: Path, target: Path) -> Path:
    """把 DOCX/PPTX 转成 PDF；返回生成的 PDF 路径。"""
    source = Path(source)
    target = Path(target)
    suffix = source.suffix.lower()
    if suffix not in (".docx", ".pptx"):
        raise ConvertError("只有 DOCX / PPTX 需要转 PDF")
    if not source.is_file():
        raise ConvertError("原文件不存在，无法转换")
    if sys.platform != "win32":
        soffice = _libreoffice_bin()
        if not soffice:
            raise ConvertError("当前系统没有 LibreOffice 或 Microsoft Office，无法转换 DOCX/PPTX；请安装 LibreOffice 或在 Windows + Office 环境导入")
        with _lock:
            _libreoffice_to_pdf(soffice, source, target)
        return target
    try:
        import pythoncom
    except ImportError as exc:
        raise ConvertError("缺少 pywin32，无法调用本机 Office 转换") from exc

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    with _lock:
        pythoncom.CoInitialize()
        try:
            if suffix == ".docx":
                _word_to_pdf(source.resolve(), tmp.resolve())
            else:
                _powerpoint_to_pdf(source.resolve(), tmp.resolve())
        except ConvertError:
            raise
        except Exception as exc:
            raise ConvertError(f"Office 转换失败：{exc}") from exc
        finally:
            pythoncom.CoUninitialize()
    if not tmp.is_file() or tmp.stat().st_size == 0:
        raise ConvertError("Office 没有生成有效的 PDF")
    tmp.replace(target)
    return target
