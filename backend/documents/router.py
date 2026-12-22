import asyncio
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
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
_MULTIPART = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}
_UPLOAD_RESPONSES = {
    200: {"description": "Identical version already exists", "model": VersionMetadata},
    400: {"description": "Invalid multipart upload"},
    408: {"description": "Upload timed out"},
    404: {"description": "Project or document not found"},
    413: {"description": "Upload is too large"},
    415: {"description": "Unsupported file format"},
    422: {"description": "Invalid, damaged or unreadable document"},
    503: {"description": "Document database or parser unavailable"},
}


class _UploadTooLarge(MultiPartException):
    pass


class _UploadTimeout(MultiPartException):
    pass


def _service() -> DocumentService:
    try:
        settings = load_settings()
    except (OSError, ValueError):
        raise DocumentError(500, "Document storage configuration is invalid") from None
    return DocumentService(settings, FileDocumentStorage(settings.storage_root))


Service = Annotated[DocumentService, Depends(_service)]


async def _limited_body(request: Request, maximum: int) -> AsyncIterator[bytes]:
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


@router.post("", status_code=201, responses=_UPLOAD_RESPONSES, openapi_extra=_MULTIPART)
def upload_document(
    project_id: UUID, upload: Upload, response: Response, service: Service
) -> VersionMetadata:
    version, created = service.upload(project_id, *upload)
    if not created:
        response.status_code = 200
    return version


@router.get("")
def list_documents(project_id: UUID, service: Service) -> list[DocumentMetadata]:
    return service.list_documents(project_id)


@router.get("/{document_id}")
def get_document(
    project_id: UUID, document_id: UUID, service: Service
) -> DocumentMetadata:
    return service.get_document(project_id, document_id)


@router.post(
    "/{document_id}/versions",
    status_code=201,
    responses=_UPLOAD_RESPONSES,
    openapi_extra=_MULTIPART,
)
def upload_version(
    project_id: UUID,
    document_id: UUID,
    upload: Upload,
    response: Response,
    service: Service,
) -> VersionMetadata:
    version, created = service.upload(project_id, *upload, document_id=document_id)
    if not created:
        response.status_code = 200
    return version


@router.get("/{document_id}/versions")
def list_versions(
    project_id: UUID, document_id: UUID, service: Service
) -> list[VersionMetadata]:
    return service.list_versions(project_id, document_id)
