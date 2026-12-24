"""Ошибки загрузки, обработки и хранения документов."""


class DocumentError(Exception):
    """Представляет ошибку документов с HTTP-статусом и текстом для клиента."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
