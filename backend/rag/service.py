"""Оркестрация индексации и поиска в заданном проекте через E5 и pgvector."""

from collections.abc import Iterator
from contextlib import contextmanager
from itertools import batched
from uuid import UUID

import psycopg

from backend.database import DatabaseConfigError, connect, load_database_config
from backend.rag.embeddings import (
    BATCH_SIZE,
    EmbeddingProvider,
    Vector,
    checked_embeddings,
)
from backend.rag.exceptions import RagError
from backend.rag.repository import RagRepository
from backend.rag.schemas import IndexResult, SearchRequest, SearchResult


class RagService:
    """Семантический поиск с переданным провайдером эмбеддингов provider."""

    def __init__(self, provider: EmbeddingProvider) -> None:
        self.provider = provider

    @contextmanager
    def _repository(self) -> Iterator[RagRepository]:
        """Открыть транзакцию поиска и преобразовать сбой PostgreSQL в RagError."""
        try:
            with connect(load_database_config()) as connection:
                connection.execute("SET LOCAL statement_timeout = '30s'")
                yield RagRepository(connection)
        except (DatabaseConfigError, psycopg.Error):
            raise RagError(503, "Retrieval database is unavailable") from None

    def index_version(self, project_id: UUID, version_id: UUID) -> IndexResult:
        """Построить индекс выбранной version_id внутри project_id.

        Возвращает IndexResult с моделью и числом фрагментов. Повторный запуск
        заменяет векторы текущей модели. Неизвестная версия, неполные исходные
        фрагменты и сбой базы или модели приводят к RagError.
        """
        model_id = self.provider.model_id
        with self._repository() as repository:
            document_id, expected = repository.require_version(project_id, version_id)
            chunks = repository.chunks(version_id)
        if len(chunks) != expected:
            raise RagError(409, "Document version is missing source chunks")

        embeddings: list[tuple[UUID, Vector]] = []
        for batch in batched(chunks, BATCH_SIZE):
            chunk_ids, texts = zip(*batch, strict=True)
            vectors = checked_embeddings(self.provider, texts, "passage")
            embeddings.extend(zip(chunk_ids, vectors, strict=True))

        # Serialize writes per version and publish all vectors in one transaction.
        with self._repository() as repository:
            repository.require_version(project_id, version_id, lock=True)
            repository.store(model_id, embeddings)
        return IndexResult(
            document_id=document_id,
            version_id=version_id,
            model_id=model_id,
            indexed_chunks=len(embeddings),
        )

    def search(self, project_id: UUID, request: SearchRequest) -> SearchResult:
        """Найти релевантные фрагменты по request среди выбранных версий project_id.

        Возвращает совпадения и список версий с неполным индексом.
        Неизвестная версия, выход за границы проекта, слишком длинный запрос
        или недоступность модели и PostgreSQL приводят к RagError.
        """
        model_id = self.provider.model_id
        version_ids = list(dict.fromkeys(request.version_ids))
        with self._repository() as repository:
            statuses = repository.indexed_versions(project_id, version_ids, model_id)
        if len(statuses) != len(version_ids):
            raise RagError(404, "One or more versions were not found in this project")

        ready = [version_id for version_id in version_ids if statuses[version_id]]
        pending = [version_id for version_id in version_ids if not statuses[version_id]]
        hits = []
        if ready:
            (vector,) = checked_embeddings(self.provider, [request.query], "query")
            with self._repository() as repository:
                hits = repository.search(
                    project_id,
                    ready,
                    model_id,
                    vector,
                    request.limit,
                    request.min_similarity,
                )
        return SearchResult(model_id=model_id, hits=hits, unindexed_version_ids=pending)
