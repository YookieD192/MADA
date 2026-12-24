"""Ошибки индексации, семантического поиска и локальной модели."""


class RagError(Exception):
    """Представляет ошибку RAG с HTTP-статусом и сообщением для клиента."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class EmbeddingUnavailable(RagError):
    """Модель эмбеддингов недоступна или её результат некорректен."""

    def __init__(self) -> None:
        super().__init__(503, "Embedding model is unavailable")


class QueryTooLong(RagError):
    """Запрос не помещается в поддерживаемую моделью длину окна."""

    def __init__(self) -> None:
        super().__init__(422, "Query exceeds the model limit of 512 tokens")
