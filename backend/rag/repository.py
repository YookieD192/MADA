"""Запросы PostgreSQL и pgvector для индексов, поиска и локаторов."""

from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row

from backend.rag.embeddings import Vector
from backend.rag.exceptions import RagError
from backend.rag.schemas import SearchHit


class RagRepository:
    """Запросы RAG в транзакции переданного подключения PostgreSQL."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def require_version(
        self, project_id: UUID, version_id: UUID, *, lock: bool = False
    ) -> tuple[UUID, int]:
        """Вернуть UUID документа и число фрагментов version_id внутри project_id.

        lock=True блокирует версию для записи индекса. Версия вне проекта или
        отсутствующая версия приводит к RagError со статусом 404.
        """
        query = """
            SELECT d.id, v.chunk_count
            FROM document_versions AS v JOIN documents AS d ON d.id = v.document_id
            WHERE d.project_id = %s AND v.id = %s
            """
        if lock:
            query += " FOR UPDATE OF v"
        row = self.connection.execute(query, (project_id, version_id)).fetchone()
        if row is None:
            raise RagError(404, "Document version not found in this project")
        return row

    def chunks(self, version_id: UUID) -> list[tuple[UUID, str]]:
        """Вернуть пары UUID и текста фрагментов version_id в порядке номера."""
        return self.connection.execute(
            "SELECT id, content FROM document_chunks WHERE version_id = %s "
            "ORDER BY chunk_number",
            (version_id,),
        ).fetchall()

    def store(self, model_id: str, embeddings: list[tuple[UUID, Vector]]) -> None:
        """Записать пары UUID фрагмента и вектора из embeddings для model_id.

        При конфликте ключа фрагмента и модели заменить вектор в текущей транзакции.
        """
        with self.connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO chunk_embeddings (chunk_id, model_id, embedding)
                VALUES (%s, %s, %s::vector)
                ON CONFLICT (chunk_id, model_id) DO UPDATE
                SET embedding = EXCLUDED.embedding
                """,
                ((chunk_id, model_id, str(vector)) for chunk_id, vector in embeddings),
            )

    def indexed_versions(
        self, project_id: UUID, version_ids: list[UUID], model_id: str
    ) -> dict[UUID, bool]:
        """Вернуть признаки полноты индекса для запрошенных версий в проекте.

        Проверяет число фрагментов и число векторов модели model_id.
        Версии, отсутствующие в project_id, не включаются в результат.
        """
        rows = self.connection.execute(
            """
            SELECT v.id, count(c.id) = v.chunk_count
                         AND count(e.chunk_id) = v.chunk_count
            FROM document_versions AS v
            JOIN documents AS d ON d.id = v.document_id
            LEFT JOIN document_chunks AS c ON c.version_id = v.id
            LEFT JOIN chunk_embeddings AS e ON e.chunk_id = c.id AND e.model_id = %s
            WHERE d.project_id = %s AND v.id = ANY(%s)
            GROUP BY v.id
            """,
            (model_id, project_id, version_ids),
        )
        return dict(rows)

    def search(
        self,
        project_id: UUID,
        version_ids: list[UUID],
        model_id: str,
        vector: Vector,
        limit: int,
        min_similarity: float,
    ) -> list[SearchHit]:
        """Найти до limit фрагментов в указанных версиях проекта для модели model_id.

        Результаты сортируются по косинусной близости к vector и UUID фрагмента.
        В выдачу входят только совпадения с оценкой не ниже min_similarity.
        """
        with self.connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT document_id, version_id, chunk_id, content, source_locator,
                       1 - distance AS similarity
                FROM (
                    SELECT d.id AS document_id, v.id AS version_id, c.id AS chunk_id,
                           c.content, c.source_locator,
                           e.embedding <=> %s::vector AS distance
                    FROM documents AS d
                    JOIN document_versions AS v ON v.document_id = d.id
                    JOIN document_chunks AS c ON c.version_id = v.id
                    JOIN chunk_embeddings AS e ON e.chunk_id = c.id
                    WHERE d.project_id = %s AND v.id = ANY(%s) AND e.model_id = %s
                ) AS matches
                WHERE 1 - distance >= %s
                ORDER BY distance, chunk_id
                LIMIT %s
                """,
                (str(vector), project_id, version_ids, model_id, min_similarity, limit),
            )
            return [SearchHit.model_validate(row) for row in cursor]
