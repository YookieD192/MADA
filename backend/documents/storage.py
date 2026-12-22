import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol
from uuid import uuid4


class DocumentStorage(Protocol):
    def save(self, data: bytes) -> str: ...

    def delete(self, key: str) -> None: ...


class FileDocumentStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def save(self, data: bytes) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        key = uuid4().hex
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=self.root, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(data)
                temporary.flush()
                os.fsync(temporary.fileno())
            temporary_path.replace(self.root / key)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        return key

    def delete(self, key: str) -> None:
        if re.fullmatch(r"[a-f0-9]{32}", key) is None:
            raise ValueError("Invalid storage key")
        (self.root / key).unlink(missing_ok=True)
