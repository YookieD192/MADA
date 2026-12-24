import io
from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from backend.documents import extractors, router
from backend.documents.chunking import Segment, chunk_text
from backend.documents.config import DocumentSettings
from backend.documents.exceptions import DocumentError
from backend.documents.extractors import extract
from backend.documents.repository import DocumentRepository
from backend.documents.schemas import VersionMetadata
from backend.documents.service import DocumentService
from backend.documents.storage import FileDocumentStorage
from backend.main import app


def _pdf(
    *, text: bool = False, encrypted: bool = False, scanned: bool = False
) -> bytes:
    writer = PdfWriter()
    first_page = writer.add_blank_page(width=100, height=100)
    if scanned:
        image = DecodedStreamObject()
        image.set_data(b"\xff")
        image.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(1),
                NameObject("/Height"): NumberObject(1),
                NameObject("/ColorSpace"): NameObject("/DeviceGray"),
                NameObject("/BitsPerComponent"): NumberObject(8),
            }
        )
        first_page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/XObject"): DictionaryObject(
                    {NameObject("/Im1"): writer._add_object(image)}
                )
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(b"q 100 0 0 100 0 0 cm /Im1 Do Q")
        first_page[NameObject("/Contents")] = writer._add_object(stream)
    if text:
        page = writer.add_blank_page(width=100, height=100)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 50 Td (Page two) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("test-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _docx() -> bytes:
    document = Document()
    document.add_paragraph()
    document.add_paragraph("Paragraph two")
    table = document.add_table(rows=2, cols=2)
    table.cell(1, 1).text = "Table cell"
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


@pytest.mark.parametrize(
    ("format", "content", "expected"),
    [
        ("txt", b"alpha\r\nbeta", [Segment("alpha\nbeta", {"kind": "txt"})]),
        (
            "md",
            b"# Heading\nParagraph",
            [Segment("# Heading\nParagraph", {"kind": "md"})],
        ),
        ("pdf", _pdf(text=True), [Segment("Page two", {"kind": "pdf", "page": 2})]),
        (
            "docx",
            _docx(),
            [
                Segment("Paragraph two", {"kind": "docx", "paragraph": 2}),
                Segment(
                    "Table cell",
                    {
                        "kind": "docx",
                        "paragraph": 1,
                        "cells": [{"table": 1, "row": 2, "column": 2}],
                    },
                ),
            ],
        ),
    ],
)
def test_upload_extracts_real_source_positions(
    format, content, expected, tmp_path, monkeypatch
):
    settings = DocumentSettings(tmp_path)
    storage = FileDocumentStorage(tmp_path)
    service = DocumentService(settings, storage)
    document_id = uuid4()
    repository = Mock(spec=DocumentRepository)
    repository.create_document.return_value = (document_id, True)
    repository.version_by_hash.return_value = None

    def persist(doc_id, item, key):
        assert (item.text, item.chunks) == chunk_text(expected, settings)
        assert (storage.root / key).read_bytes() == content
        return VersionMetadata(
            id=uuid4(),
            document_id=doc_id,
            version_number=1,
            original_filename=item.filename,
            format=item.format,
            size_bytes=item.size_bytes,
            sha256=item.sha256,
            chunk_count=len(item.chunks),
            created_at=datetime.now(UTC),
        )

    repository.insert_version.side_effect = persist
    monkeypatch.setattr(service, "repository", lambda: nullcontext(repository))
    monkeypatch.setitem(app.dependency_overrides, router._service, lambda: service)
    with TestClient(app) as client:
        response = client.post(
            f"/projects/{uuid4()}/documents",
            files={"file": (f"file.{format}", content, "application/octet-stream")},
        )
    assert response.status_code == 201
    assert response.json()["format"] == format


@pytest.mark.parametrize(
    ("format", "content", "message"),
    [
        ("pdf", _pdf(scanned=True), "no extractable text layer"),
        ("pdf", _pdf(encrypted=True), "Encrypted PDFs"),
        ("pdf", b"%PDF-1.7\nbroken", "Invalid or damaged"),
        ("docx", b"PK\x03\x04broken", "Invalid or damaged"),
        ("txt", b"\x00\x01", "control characters"),
        ("md", b" \n", "No text"),
        ("txt", _pdf(), "does not match"),
    ],
)
def test_invalid_document_content(format, content, message):
    with pytest.raises(DocumentError, match=message):
        extract(content, format)


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("word/document.xml", "unpacked limits"),
        ("../document.xml", "archive paths"),
    ],
)
def test_docx_archive_is_checked_before_parsing(monkeypatch, name, message):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(name, "A" * 2048)
    if not name.startswith(".."):
        monkeypatch.setattr(extractors, "_MAX_DOCX_BYTES", 1024)
    with pytest.raises(DocumentError, match=message):
        extractors._validate_docx_archive(buffer.getvalue())


def test_chunk_overlap_and_global_offsets(tmp_path):
    settings = DocumentSettings(tmp_path, chunk_size=5, chunk_overlap=2)
    text, chunks = chunk_text([Segment("abcd\nefgh", {"kind": "txt"})], settings)
    assert [chunk.content for chunk in chunks] == ["abcd\n", "d\nefg", "fgh"]
    assert [chunk.locator["line_start"] for chunk in chunks] == [1, 1, 2]
    assert [chunk.locator["line_end"] for chunk in chunks] == [1, 2, 2]
    for chunk in chunks:
        assert (
            text[chunk.locator["text_start"] : chunk.locator["text_end"]]
            == chunk.content
        )
    _, page_chunks = chunk_text(
        [
            Segment("abc", {"kind": "pdf", "page": 1}),
            Segment("def", {"kind": "pdf", "page": 3}),
        ],
        settings,
    )
    assert [chunk.locator["text_start"] for chunk in page_chunks] == [0, 4]
    assert [chunk.locator["page"] for chunk in page_chunks] == [1, 3]


def test_storage_key_is_generated_and_cannot_traverse(tmp_path):
    storage = FileDocumentStorage(tmp_path / "documents")
    key = storage.save(b"original")
    assert len(key) == 32
    assert (storage.root / key).read_bytes() == b"original"
    other_file = tmp_path / "keep.txt"
    other_file.write_text("keep")
    with pytest.raises(ValueError, match="Invalid storage key"):
        storage.delete("../keep.txt")
    assert other_file.read_text() == "keep"
    storage.delete(key)
    assert not (storage.root / key).exists()


def test_parser_timeout_releases_worker_slot(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(extractors, "_PARSER_TIMEOUT", 0)
        for _ in range(3):
            with pytest.raises(DocumentError, match="processing timed out") as error:
                extract(b"synthetic text", "txt")
            assert error.value.status_code == 422

    assert extract(b"synthetic text", "txt") == [
        Segment("synthetic text", {"kind": "txt"})
    ]


@pytest.mark.parametrize(
    ("filename", "data", "status", "detail"),
    [
        ("", b"", 422, "Invalid original filename"),
        ("a" * 252 + ".txt", b"", 422, "Invalid original filename"),
        (" file.txt", b"", 422, "Invalid original filename"),
        ("file.txt ", b"", 422, "Invalid original filename"),
        (".", b"", 422, "Invalid original filename"),
        ("..", b"", 422, "Invalid original filename"),
        ("bad\u200b.txt", b"", 422, "Invalid original filename"),
        ("file.exe", b"", 415, "Supported formats are PDF, DOCX, TXT and Markdown"),
        ("file.txt", b"", 422, "File is empty"),
        ("file.txt", b"a" * 129, 413, "File exceeds the upload limit"),
    ],
)
def test_prepare_validation_errors(tmp_path, filename, data, status, detail):
    settings = DocumentSettings(tmp_path, max_file_bytes=128)
    service = DocumentService(settings, FileDocumentStorage(tmp_path))

    with pytest.raises(DocumentError) as error:
        service._prepare(filename, data)
    assert (error.value.status_code, str(error.value)) == (status, detail)


def test_prepare_accepts_exact_limits(tmp_path):
    settings = DocumentSettings(tmp_path, max_file_bytes=128)
    service = DocumentService(settings, FileDocumentStorage(tmp_path))
    filename = "a" * 251 + ".TXT"

    prepared = service._prepare(filename, b"a" * 128)
    assert prepared.filename == filename
    assert prepared.format == "txt"


def test_upload_limits_actual_file_and_streamed_body(tmp_path):
    settings = DocumentSettings(tmp_path, max_file_bytes=128)
    service = DocumentService(settings, FileDocumentStorage(tmp_path))
    project = f"/projects/{uuid4()}/documents"
    app.dependency_overrides[router._service] = lambda: service
    try:
        with TestClient(app) as client:
            for name in ("../report.txt", r"..\report.txt", "C:report.txt"):
                response = client.post(project, files={"file": (name, b"valid")})
                assert response.status_code == 422
            assert (
                client.post(project, files={"file": ("file.txt", b"")}).status_code
                == 422
            )
            assert (
                client.post(
                    project, files={"file": ("file.txt", b"a" * 129)}
                ).status_code
                == 413
            )
            assert (
                client.post(
                    project, files={"file": ("file.exe", b"anything")}
                ).status_code
                == 415
            )
            response = client.post(
                project,
                headers={"Content-Type": "multipart/form-data; boundary=limit"},
                content=iter(
                    [
                        b'--limit\r\nContent-Disposition: form-data; name="file"; '
                        b'filename="file.txt"\r\n\r\n',
                        b"x" * (64 * 1024 + 128),
                        b"\r\n--limit--\r\n",
                    ]
                ),
            )
            assert response.status_code == 413
    finally:
        app.dependency_overrides.pop(router._service)
