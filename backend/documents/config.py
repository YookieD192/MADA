"""Настройки загрузки и разбиения документов, общие для FastAPI и Streamlit."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIB = 1024 * 1024


@dataclass(frozen=True)
class DocumentSettings:
    """Путь к оригиналам, предельный размер файла и параметры фрагментации.

    Размер файла задан в байтах. Размер фрагмента и перекрытие заданы
    в символах. Недопустимые границы приводят к ValueError.
    """

    storage_root: Path
    max_file_bytes: int = 20 * MIB
    chunk_size: int = 1000
    chunk_overlap: int = 150

    def __post_init__(self) -> None:
        if not 1 <= self.max_file_bytes <= 100 * MIB:
            raise ValueError("MADA_MAX_FILE_BYTES must be between 1 and 100 MiB")
        if not 1 <= self.chunk_size <= 10_000:
            raise ValueError("MADA_CHUNK_SIZE must be between 1 and 10000")
        if not 0 <= self.chunk_overlap < self.chunk_size:
            raise ValueError("MADA_CHUNK_OVERLAP must be smaller than the chunk size")


def load_settings() -> DocumentSettings:
    """Прочитать настройки из корневого .env и окружения процесса.

    Значения окружения имеют приоритет. Возвращает DocumentSettings.
    Ошибки чтения файла и недопустимые числовые настройки передаются вызывающему.
    """
    values = {**dotenv_values(_PROJECT_ROOT / ".env"), **os.environ}
    return DocumentSettings(
        storage_root=_PROJECT_ROOT
        / (values.get("MADA_DOCUMENT_STORAGE") or ".mada-data"),
        max_file_bytes=int(values.get("MADA_MAX_FILE_BYTES") or 20 * MIB),
        chunk_size=int(values.get("MADA_CHUNK_SIZE") or 1000),
        chunk_overlap=int(values.get("MADA_CHUNK_OVERLAP") or 150),
    )
