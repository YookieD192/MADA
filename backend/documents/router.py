"""REST API документов с потоковой проверкой multipart и ограничением размера."""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from backend.documents.config import load_settings
from backend.documents.exceptions import DocumentError
from backend.documents.schemas import DocumentMetadata, VersionMetadata
from backend.documents.service import DocumentService
from backend.documents.storage import FileDocumentStorage

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])
ProjectId = Annotated[
    UUID, Path(description="UUID проекта, которому принадлежат файлы.")
]
DocumentId = Annotated[UUID, Path(description="UUID документа в указанном проекте.")]
_MULTIPART = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": (
                                "Один файл PDF, DOCX, TXT или Markdown. "
                                "Лимит по умолчанию составляет 20 МиБ."
                            ),
                        },
                    },
                }
            }
        },
    }
}
_UPLOAD_RESPONSES = {
    200: {"description": "Найдена идентичная версия.", "model": VersionMetadata},
    400: {"description": "Некорректный multipart-запрос."},
    408: {"description": "Истекло время приёма файла."},
    404: {"description": "Проект или документ не найден."},
    409: {"description": "Конкурентное изменение документа. Повторите загрузку."},
    413: {"description": "Превышен допустимый размер файла или тела запроса."},
    415: {"description": "Тип запроса или формат файла не поддерживается."},
    422: {
        "description": "Неверные параметры, пустой, повреждённый или нечитаемый файл."
    },
    500: {"description": "Ошибка настройки или записи файлового хранилища."},
    503: {"description": "PostgreSQL или парсер недоступен."},
}
_READ_RESPONSES = {
    404: {"description": "Проект или документ не найден в выбранной области."},
    500: {"description": "Некорректная конфигурация подсистемы документов."},
    503: {"description": "PostgreSQL недоступен."},
}


class _UploadTooLarge(MultiPartException):
    pass


class _UploadTimeout(MultiPartException):
    pass


def _service() -> DocumentService:
    """Создать сервис документов с актуальной конфигурацией файлового хранилища."""
    try:
        settings = load_settings()
    except (OSError, ValueError):
        raise DocumentError(500, "Document storage configuration is invalid") from None
    return DocumentService(settings, FileDocumentStorage(settings.storage_root))


Service = Annotated[DocumentService, Depends(_service)]


async def _limited_body(request: Request, maximum: int) -> AsyncIterator[bytes]:
    """Выдать части тела request в пределах maximum байт и общего таймаута."""
    size = 0
    stream = request.stream()
    clock = asyncio.get_running_loop().time
    deadline = clock() + 30
    try:
        while True:
            data = await asyncio.wait_for(anext(stream), deadline - clock())
            size += len(data)
            if size > maximum:
                raise _UploadTooLarge("HTTP request exceeds the upload limit")
            yield data
    except StopAsyncIteration:
        return
    except TimeoutError:
        raise _UploadTimeout("Upload timed out") from None
    except ClientDisconnect:
        raise MultiPartException("Upload interrupted") from None


async def _upload(request: Request, service: Service) -> tuple[str, bytes]:
    """Прочитать имя и содержимое файла с учётом лимита service."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if content_type.lower() != "multipart/form-data":
        raise DocumentError(415, "Expected multipart/form-data with a file field")

    limit = service.settings.max_file_bytes
    parser = MultiPartParser(
        request.headers,
        _limited_body(request, limit + 64 * 1024),
        max_files=1,
        max_fields=0,
    )
    try:
        form = await parser.parse()
    except _UploadTooLarge as error:
        raise DocumentError(413, str(error)) from None
    except _UploadTimeout as error:
        raise DocumentError(408, str(error)) from None
    except (MultiPartException, MultipartParseError):
        raise DocumentError(400, "Invalid multipart upload") from None
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile) or not file.filename:
            raise DocumentError(422, "Upload must contain one file field")
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise DocumentError(413, "File exceeds the upload limit")
        return file.filename, data
    finally:
        await form.close()


Upload = Annotated[tuple[str, bytes], Depends(_upload)]


@router.post(
    "",
    status_code=201,
    summary="Загрузить документ",
    responses=_UPLOAD_RESPONSES,
    openapi_extra=_MULTIPART,
)
def upload_document(
    project_id: ProjectId, upload: Upload, response: Response, service: Service
) -> VersionMetadata:
    """Сохранить оригинал и вернуть метаданные версии в проекте project_id.

    Извлекает текст и формирует фрагменты. HTTP 201 означает новую версию,
    HTTP 200 возвращает метаданные существующей версии с теми же байтами.
    """
    version, created = service.upload(project_id, *upload)
    if not created:
        response.status_code = 200
    return version


@router.get("", summary="Получить список документов", responses=_READ_RESPONSES)
def list_documents(project_id: ProjectId, service: Service) -> list[DocumentMetadata]:
    """Вернуть документы project_id с последними версиями в порядке создания."""
    return service.list_documents(project_id)


@router.get("/{document_id}", summary="Получить документ", responses=_READ_RESPONSES)
def get_document(
    project_id: ProjectId, document_id: DocumentId, service: Service
) -> DocumentMetadata:
    """Вернуть метаданные document_id и последней версии внутри project_id."""
    return service.get_document(project_id, document_id)


@router.post(
    "/{document_id}/versions",
    status_code=201,
    summary="Загрузить версию документа",
    responses=_UPLOAD_RESPONSES,
    openapi_extra=_MULTIPART,
)
def upload_version(
    project_id: ProjectId,
    document_id: DocumentId,
    upload: Upload,
    response: Response,
    service: Service,
) -> VersionMetadata:
    """Добавить версию к document_id в проекте project_id.

    Возвращает HTTP 201 с новой версией. Если байты уже загружались
    в этот документ, возвращает HTTP 200 с существующей версией.
    """
    version, created = service.upload(project_id, *upload, document_id=document_id)
    if not created:
        response.status_code = 200
    return version


@router.get(
    "/{document_id}/versions",
    summary="Получить версии документа",
    responses=_READ_RESPONSES,
)
def list_versions(
    project_id: ProjectId, document_id: DocumentId, service: Service
) -> list[VersionMetadata]:
    """Вернуть версии document_id в проекте project_id по возрастанию номера."""
    return service.list_versions(project_id, document_id)
