class RagError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class EmbeddingUnavailable(RagError):
    def __init__(self) -> None:
        super().__init__(503, "Embedding model is unavailable")


class QueryTooLong(RagError):
    def __init__(self) -> None:
        super().__init__(422, "Query exceeds the model limit of 512 tokens")
