"""Local, bounded PDF text recognition. No writes, OCR or remote model calls."""

import hashlib
import re
from io import BytesIO

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from backend.app.errors import AppError

MAX_BYTES = 8 * 1024 * 1024
MAX_PAGES = 12
MAX_TEXT = 120_000
DAY = re.compile(r"(?:星期|周)([一二三四五六日天1-7])")
DATE = re.compile(r"(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?")
CLOCK = re.compile(r"(?<!\d)([012]?\d)[:：]([0-5]\d)\s*[-–—~～至到]\s*([012]?\d)[:：]([0-5]\d)")


def recognize_text(text: str) -> dict:
    """Only explicit day/date + clock pairs become candidates; incomplete rows stay visible."""
    entries, unresolved = [], []
    for page, section in enumerate(text.split("\f"), 1):
        headers = []
        for raw in section.splitlines():
            line = raw.rstrip()
            if not line.strip():
                continue
            days = list(DAY.finditer(line))
            if len(days) >= 3:
                headers = [(match.start(), match.group()) for match in days]
                continue
            # Layout text may contain several weekday columns on a single visual row.
            cells = [(line, "")]
            if headers and not days and CLOCK.search(line):
                starts = [max(0, position - 2) for position, _ in headers]
                cells = [
                    (line[start : starts[i + 1] if i + 1 < len(starts) else None], label)
                    for i, (start, (_, label)) in enumerate(zip(starts, headers, strict=True))
                ]
                prefix = line[: starts[0]].strip()
                if prefix:
                    unresolved.append({"page": page, "text": prefix[:400]})
            for cell, label in cells:
                row = (label + " " + cell.strip()).strip()
                if not row:
                    continue
                times, dates, weekdays = (
                    list(CLOCK.finditer(row)),
                    list(DATE.finditer(row)),
                    list(DAY.finditer(row)),
                )
                if len(times) != 1 or len(dates) + len(weekdays) != 1:
                    if CLOCK.search(row) or re.search(r"节|周|课|[0-9][:：][0-9]", row):
                        unresolved.append({"page": page, "text": row[:400]})
                    continue
                match = times[0]
                start, end = int(match[1]) * 60 + int(match[2]), int(match[3]) * 60 + int(match[4])
                title = DAY.sub(
                    "", DATE.sub("", row[: match.start()] + " " + row[match.end() :])
                ).strip(" |｜,，;；-:：")
                # Week numbers/odd-even rules and period-only tables need human interpretation.
                if (
                    start >= end
                    or end > 1440
                    or not title
                    or re.search(r"\d+\s*[-–~～]\s*\d+\s*周|[单双]周|第\s*\d+\s*周", title)
                ):
                    unresolved.append({"page": page, "text": row[:400]})
                    continue
                local_date = ""
                if dates:
                    from datetime import date

                    try:
                        local_date = date(*map(int, dates[0].groups())).isoformat()
                    except ValueError:
                        unresolved.append({"page": page, "text": row[:400]})
                        continue
                day = (
                    None
                    if not weekdays
                    else "一二三四五六日".find(weekdays[0][1].replace("天", "日"))
                )
                if weekdays and weekdays[0][1].isdigit():
                    day = int(weekdays[0][1]) - 1
                entries.append(
                    {
                        "id": len(entries),
                        "title": title[:160],
                        "date": local_date,
                        "weekday": day,
                        "start": f"{start // 60:02}:{start % 60:02}",
                        "end": f"{end // 60:02}:{end % 60:02}",
                        "page": page,
                        "original": row[:400],
                    }
                )
                if len(entries) > 200:
                    raise AppError("PDF_LIMIT", "识别项目超过 200 条，请按学期或范围拆分 PDF。")
    return {
        "entries": entries,
        "unresolved": unresolved[:200],
        "text": text,
        "warnings": [
            "只识别明确日期或星期、起止钟点；节次、教学周、单双周及跨日安排请补全后逐项核对。",
            "识别结果尚未保存，也不代表已识别全部课程；空白日期不自动视为空闲。",
        ],
    }


def recognize_pdf(payload: bytes) -> dict:
    if len(payload) > MAX_BYTES:
        raise AppError("PDF_TOO_LARGE", "PDF 超过 8 MB，请导出较小的课表文件。", 413)
    if not payload.startswith(b"%PDF-"):
        raise AppError("PDF_INVALID", "这不是有效的 PDF 文件，请重新导出。")
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(payload), strict=True)
        if reader.is_encrypted:
            raise AppError("PDF_ENCRYPTED", "请先在本机导出不带密码的 PDF，再导入。")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise AppError("PDF_LIMIT", "一次支持 1–12 页，请仅导出课表相关页面。")
        texts = []
        for page in reader.pages:
            contents = page.get("/Contents")
            streams = [] if contents is None else contents.get_object()
            streams = streams if isinstance(streams, list) else [streams]
            if len(streams) > 128:
                raise AppError("PDF_LIMIT", "PDF 页面内容过于复杂，请重新导出课表。")
            expanded = 0
            for stream in streams:
                expanded += len(stream.get_object().get_data())
                if expanded > 4 * 1024 * 1024:
                    raise AppError("PDF_LIMIT", "PDF 页面内容过大，请导出简化的文字版课表。")
            text = page.extract_text(extraction_mode="layout")
            texts.append(text)
            if sum(map(len, texts)) > MAX_TEXT:
                raise AppError("PDF_LIMIT", "PDF 文字过多，请仅导出课表相关页面。")
        if not any(text.strip() for text in texts):
            raise AppError(
                "PDF_OCR_REQUIRED",
                "这份 PDF 是扫描图片或没有可读取文字。"
                "请导出文字版或先进行 OCR，未导入任何课程。",
            )
        return {
            **recognize_text("\f".join(texts)),
            "pages": len(texts),
            "document_digest": hashlib.sha256(payload).hexdigest(),
        }
    except AppError:
        raise
    except Exception:
        raise AppError("PDF_INVALID", "PDF 无法完整读取，请重新导出。原课表保持不变。") from None


def pdf_timetable_router() -> APIRouter:
    router = APIRouter()

    @router.post("/api/calendar-pdf/recognize")
    async def recognize(request: Request):
        if request.headers.get("content-type", "").split(";")[0] not in {
            "application/pdf",
            "application/octet-stream",
        }:
            raise AppError("PDF_INVALID", "请选择 PDF 课表文件。", 415)
        length = request.headers.get("content-length")
        if length is not None and (
            not length.isdecimal() or len(length) > 10 or int(length) > MAX_BYTES
        ):
            raise AppError("PDF_TOO_LARGE", "PDF 上传长度无效或超过 8 MB。", 413)
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > MAX_BYTES:
                raise AppError("PDF_TOO_LARGE", "PDF 超过 8 MB。", 413)
            payload.extend(chunk)
        if length is not None and len(payload) != int(length):
            raise AppError("PDF_INVALID", "PDF 上传未完成，请重新选择文件。")
        return await run_in_threadpool(recognize_pdf, bytes(payload))

    return router
