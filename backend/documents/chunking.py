"""Разбиение извлечённого текста с сохранением привязки к оригиналу."""

from bisect import bisect_right
from dataclasses import dataclass

from backend.documents.config import DocumentSettings
from backend.documents.exceptions import DocumentError

MAX_CHUNKS = 10_000
_MAX_CHUNK_CHARACTERS = 8_000_000


@dataclass(frozen=True)
class Segment:
    """Текстовый блок и его исходное положение, например страница PDF или абзац DOCX."""

    text: str
    locator: dict


@dataclass(frozen=True)
class Chunk:
    """Фрагмент текста и локатор с диапазонами символов и, для TXT и Markdown, строк."""

    content: str
    locator: dict


def chunk_text(
    segments: list[Segment], settings: DocumentSettings
) -> tuple[str, list[Chunk]]:
    """Разбить segments на фрагменты с перекрытием из settings.

    Возвращает сшитый текст и список фрагментов в исходном порядке.
    Смещения символов отсчитываются от нуля, конец диапазона исключён.
    Номера строк отсчитываются от единицы. При превышении лимита числа
    фрагментов или их суммарной длины возбуждается DocumentError со статусом 422.
    """
    chunks: list[Chunk] = []
    document_offset = 0
    chunk_characters = 0
    for segment in segments:
        text = segment.text
        line_starts = [0]
        if segment.locator["kind"] in {"txt", "md"}:
            line_starts.extend(i + 1 for i, char in enumerate(text) if char == "\n")
        start = 0
        while start < len(text):
            end = min(start + settings.chunk_size, len(text))
            locator = segment.locator | {
                "source_start": start,
                "source_end": end,
                "text_start": document_offset + start,
                "text_end": document_offset + end,
            }
            if segment.locator["kind"] in {"txt", "md"}:
                locator["line_start"] = bisect_right(line_starts, start)
                locator["line_end"] = bisect_right(line_starts, end - 1)
            chunk_characters += end - start
            if len(chunks) >= MAX_CHUNKS or chunk_characters > _MAX_CHUNK_CHARACTERS:
                raise DocumentError(422, "Document exceeds the chunking limits")
            chunks.append(Chunk(text[start:end], locator))
            if end == len(text):
                break
            start = end - settings.chunk_overlap
        document_offset += len(text) + 1
    return "\n".join(segment.text for segment in segments), chunks
