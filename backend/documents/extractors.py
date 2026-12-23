"""Извлечение текста из PDF, DOCX, TXT и Markdown в дочернем процессе."""

import io
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import PurePosixPath
from threading import BoundedSemaphore
from zipfile import ZipFile

from backend.documents.chunking import Segment
from backend.documents.config import MIB
from backend.documents.exceptions import DocumentError

_MAX_TEXT = 2_000_000
_MAX_SEGMENTS = 10_000
_MAX_DOCX_BYTES = 64 * MIB
_MAX_DOCX_MEMBER = 32 * MIB
_PARSER_SLOTS = BoundedSemaphore(2)
_PARSER_TIMEOUT = 15
_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"


def extract(data: bytes, format: str) -> list[Segment]:
    """Извлечь упорядоченные сегменты из байтов data указанного format.

    Формат передаётся как pdf, docx, txt или md. Возвращает сегменты
    с координатами источника. DocumentError сообщает о недоступности
    парсера или о документе, который не удалось обработать в заданных пределах.
    """
    if not _PARSER_SLOTS.acquire(blocking=False):
        raise DocumentError(503, "Document parsers are busy")
    try:
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "LANG"}
        }
        process = subprocess.run(
            [sys.executable, "-m", "backend.documents.extractors", format],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            timeout=_PARSER_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise DocumentError(422, "Document processing timed out") from None
    except OSError:
        raise DocumentError(503, "Document parser is unavailable") from None
    finally:
        _PARSER_SLOTS.release()

    if process.returncode:
        raise DocumentError(422, "Document could not be parsed within resource limits")
    result = json.loads(process.stdout)
    if "error" in result:
        raise DocumentError(422, result["error"])
    return [Segment(**item) for item in result["segments"]]


def _pdf_segments(data: bytes) -> Iterator[Segment]:
    from pypdf import PdfReader

    if not data.startswith(_PDF_MAGIC):
        raise DocumentError(422, "Invalid PDF signature")
    with io.BytesIO(data) as stream:
        reader = PdfReader(stream, strict=True)
        if reader.is_encrypted:
            raise DocumentError(422, "Encrypted PDFs are not supported")
        if len(reader.pages) > 2000:
            raise DocumentError(422, "PDF contains too many pages")
        for page_number, page in enumerate(reader.pages, start=1):
            yield Segment(
                page.extract_text() or "", {"kind": "pdf", "page": page_number}
            )


def _validate_docx_archive(data: bytes) -> None:
    """Проверить структуру и предельный распакованный размер архива DOCX."""
    if not data.startswith(_ZIP_MAGIC):
        raise DocumentError(422, "Invalid DOCX signature")
    with ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 2048 or sum(e.file_size for e in entries) > _MAX_DOCX_BYTES:
            raise DocumentError(422, "DOCX archive exceeds unpacked limits")
        names: set[str] = set()
        for entry in entries:
            name = entry.filename
            path = PurePosixPath(name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in name
                or name in names
            ):
                raise DocumentError(422, "Invalid DOCX archive paths")
            names.add(name)
            if entry.flag_bits & 1:
                raise DocumentError(422, "Encrypted DOCX entries are not supported")
            if entry.file_size > _MAX_DOCX_MEMBER:
                raise DocumentError(422, "DOCX archive member is too large")
            if name.lower().endswith((".xml", ".rels")):
                payload = archive.read(entry).replace(b"\x00", b"")
                if b"<!DOCTYPE" in payload or b"<!ENTITY" in payload:
                    raise DocumentError(422, "DOCX XML declarations are not supported")
        if not {"[Content_Types].xml", "_rels/.rels"} <= names:
            raise DocumentError(422, "Invalid DOCX package structure")


def _docx_segments(data: bytes) -> Iterator[Segment]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    _validate_docx_archive(data)
    document = Document(io.BytesIO(data))

    def walk(
        parts: Iterator[Paragraph | Table], table_path: tuple[dict[str, int], ...] = ()
    ) -> Iterator[Segment]:
        paragraph = table = 0
        for part in parts:
            if isinstance(part, Paragraph):
                paragraph += 1
                locator = {"kind": "docx", "paragraph": paragraph}
                if table_path:
                    locator["cells"] = list(table_path)
                yield Segment(part.text, locator)
                continue
            table += 1
            seen = set()
            for row, row_data in enumerate(part.rows, start=1):
                for column, cell in enumerate(
                    row_data.cells, start=row_data.grid_cols_before + 1
                ):
                    if cell._tc in seen:
                        continue
                    seen.add(cell._tc)
                    address = {"table": table, "row": row, "column": column}
                    yield from walk(cell.iter_inner_content(), (*table_path, address))

    yield from walk(document.iter_inner_content())


def _text_segments(data: bytes, format: str) -> Iterator[Segment]:
    if data.startswith((_PDF_MAGIC, _ZIP_MAGIC, b"PK\x05\x06", b"\xd0\xcf\x11\xe0")):
        raise DocumentError(422, "File content does not match the text format")
    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    if any(
        (ord(char) < 32 and char not in "\t\n") or ord(char) == 127 for char in text
    ):
        raise DocumentError(422, "File contains binary control characters")
    yield Segment(text, {"kind": format})


def _extract_segments(data: bytes, format: str) -> list[Segment]:
    """Выбрать парсер для format и ограничить объём извлечённых сегментов."""
    if format == "pdf":
        segments = _pdf_segments(data)
    elif format == "docx":
        segments = _docx_segments(data)
    else:
        segments = _text_segments(data, format)

    result = []
    length = 0
    for segment in segments:
        if not segment.text.strip():
            continue
        if "\x00" in segment.text:
            raise DocumentError(422, "Extracted text contains invalid characters")
        length += len(segment.text) + 1
        if length > _MAX_TEXT or len(result) >= _MAX_SEGMENTS:
            raise DocumentError(422, "Extracted text exceeds the processing limits")
        result.append(segment)
    if not result:
        detail = (
            "PDF has no extractable text layer" if format == "pdf" else "No text found"
        )
        raise DocumentError(422, detail)
    return result


def _run_worker() -> None:
    """Прочитать оригинал из stdin и записать результат разбора в stdout как JSON."""
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (512 * MIB, 512 * MIB))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))

    try:
        segments = _extract_segments(sys.stdin.buffer.read(), sys.argv[1])
        output = {"segments": [asdict(segment) for segment in segments]}
    except DocumentError as error:
        output = {"error": str(error)}
    except UnicodeDecodeError:
        output = {"error": "Invalid UTF-8 text file"}
    except Exception:
        output = {"error": "Invalid or damaged document"}
    print(json.dumps(output))


if __name__ == "__main__":
    _run_worker()
