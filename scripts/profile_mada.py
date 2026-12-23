"""Измерить операции MADA на синтетических документах без обращения к DeepSeek."""

import argparse
import cProfile
import gc
import io
import json
import os
import platform
import pstats
import sys
import tracemalloc
from array import array
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch
from uuid import uuid4

from docx import Document
from psycopg import sql
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.database import connect, load_database_config
from backend.documents import service as documents
from backend.documents.chunking import chunk_text
from backend.documents.config import DocumentSettings
from backend.documents.extractors import _extract_segments, extract
from backend.documents.storage import FileDocumentStorage
from backend.migrations import migrate
from backend.rag import service as rag
from backend.rag.schemas import SearchRequest

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "_build" / "profiling"
Operation = Callable[[], object]


def _fixtures() -> dict[str, bytes]:
    text = "".join(
        f"Запись {index:05d}. Журнал хранится три года. Проверка архива выполнена.\r\n"
        for index in range(4000)
    )
    word = Document()
    for index in range(120):
        word.add_paragraph(f"Запись {index}. " + "Проверка учётных документов. " * 12)
    table = word.add_table(rows=8, cols=3)
    for index, cell in enumerate(cell for row in table.rows for cell in row.cells):
        cell.text = f"Синтетическое значение {index}"
    docx = io.BytesIO()
    word.save(docx)

    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for number in range(6):
        page = writer.add_blank_page(width=595, height=842)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        lines = "".join(
            f"(Synthetic record {number}-{line} retained for three years.) Tj T*\n"
            for line in range(40)
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 14 TL 35 800 Td\n{lines}ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    pdf = io.BytesIO()
    writer.write(pdf)
    return {"txt": text.encode(), "docx": docx.getvalue(), "pdf": pdf.getvalue()}


def _elapsed(operation: Operation) -> int:
    start = perf_counter_ns()
    operation()
    return perf_counter_ns() - start


def _memory(operation: Operation, repeats: int, output: Path, name: str) -> dict:
    gc.collect()
    readings = array("q", [0]) * (3 * repeats)
    tracemalloc.start(1)
    try:
        before = tracemalloc.take_snapshot()
        baseline = tracemalloc.get_traced_memory()[0]
        for index in range(repeats):
            tracemalloc.reset_peak()
            result = operation()
            current, peak = tracemalloc.get_traced_memory()
            readings[3 * index] = current
            readings[3 * index + 1] = peak
            del result
            gc.collect()
            readings[3 * index + 2] = tracemalloc.get_traced_memory()[0]
        after = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()
    before.dump(str(output / f"{name}.before.snapshot"))
    after.dump(str(output / f"{name}.after.snapshot"))
    return {
        "baseline_bytes": baseline,
        "live_bytes": list(readings[0::3]),
        "peak_bytes": list(readings[1::3]),
        "retained_bytes": list(readings[2::3]),
    }


def _measure(operation: Operation, name: str, output: Path, samples: int, repeats: int):
    operation()
    ordinary = [_elapsed(operation) for _ in range(samples)]
    profiler = cProfile.Profile()
    profiled = [_elapsed(lambda: profiler.runcall(operation)) for _ in range(samples)]
    profiler.dump_stats(str(output / f"{name}.prof"))
    with (output / f"{name}.pstats.txt").open("w", encoding="utf-8") as file:
        stats = pstats.Stats(profiler, stream=file)
        stats.strip_dirs().sort_stats("cumulative").print_stats(30)
        stats.sort_stats("time").print_stats(30)
    return {
        "ordinary_ns": ordinary,
        "profiled_ns": profiled,
        "memory": _memory(operation, repeats, output, name),
    }


@contextmanager
def _rag_operations() -> Iterator[tuple[dict[str, Operation], dict]]:
    # Set before the first import of the model provider. A cold cache fails offline.
    os.environ["HF_HUB_OFFLINE"] = "1"
    from backend.rag.e5 import E5Provider

    config = load_database_config()
    schema = sql.Identifier(f"mada_profile_{uuid4().hex}")
    with connect(config) as admin:
        server = admin.execute("SHOW server_version").fetchone()[0]
        extension = admin.execute(
            "SELECT extversion FROM pg_extension "
            "WHERE extname = 'vector' AND extnamespace = 'public'::regnamespace"
        ).fetchone()
        if extension is None:
            raise RuntimeError("The benchmark requires pgvector installed in public.")
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

    def scoped_connection(settings):
        connection = connect(settings)
        try:
            connection.execute(sql.SQL("SET search_path TO {}, public").format(schema))
            connection.commit()
        except Exception:
            connection.close()
            raise
        return connection

    try:
        with (
            TemporaryDirectory(prefix="mada-profile-") as directory,
            patch.object(documents, "connect", scoped_connection),
            patch.object(rag, "connect", scoped_connection),
        ):
            with scoped_connection(config) as db:
                migrate(db)
                project = db.execute(
                    "INSERT INTO projects (name) VALUES (%s) RETURNING id",
                    ("Synthetic profiling project",),
                ).fetchone()[0]
            local = Path(directory)
            service = documents.DocumentService(
                DocumentSettings(local), FileDocumentStorage(local)
            )
            samples = {
                "archive.txt": "Архив и журнал регистрации хранятся три года. ",
                "recipe.txt": "Яблочный пирог выпекается из муки, яблок и масла. ",
            }
            corpus = {
                name: service.upload(project, name, (sentence * 140).encode())[0]
                for name, sentence in samples.items()
            }
            retrieval = rag.RagService(E5Provider())
            for item in corpus.values():
                retrieval.index_version(project, item.id)
            target = corpus["archive.txt"].id
            request = SearchRequest(
                query="Сколько лет хранится архив?",
                version_ids=[item.id for item in corpus.values()],
                limit=5,
            )
            check = retrieval.search(project, request)
            if len(check.hits) != request.limit or check.hits[0].version_id != target:
                raise RuntimeError("Unexpected ranking in the synthetic RAG workload.")
            yield (
                {
                    "rag_index": lambda: retrieval.index_version(project, target),
                    "rag_search": lambda: retrieval.search(project, request),
                },
                {
                    "postgresql": server,
                    "pgvector": extension[0],
                    "model_id": retrieval.provider.model_id,
                    "corpus": [
                        {
                            "file": name,
                            "bytes": item.size_bytes,
                            "chunks": item.chunk_count,
                        }
                        for name, item in corpus.items()
                    ],
                    "query": request.query,
                    "limit": request.limit,
                },
            )
    finally:
        with connect(config) as admin:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def main() -> None:
    """Записать обычное время, статистику cProfile и серии tracemalloc."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rag", action="store_true", help="use local PostgreSQL and E5"
    )
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--memory-repeats", type=int, default=10)
    options = parser.parse_args()
    if options.samples < 1 or options.memory_repeats < 2:
        parser.error("Use at least one time sample and two memory repetitions.")

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S-%fZ")
    output = OUTPUT / timestamp
    output.mkdir(parents=True)
    fixtures = _fixtures()
    settings = DocumentSettings(output)
    segments = {kind: _extract_segments(data, kind) for kind, data in fixtures.items()}
    operations: dict[str, Operation] = {
        "txt_extract_process": lambda: extract(fixtures["txt"], "txt"),
        "txt_chunk": lambda: chunk_text(segments["txt"], settings),
    }
    for kind, data in fixtures.items():
        operations[f"{kind}_parse"] = lambda data=data, kind=kind: _extract_segments(
            data, kind
        )
    report = {
        "timestamp_utc": timestamp,
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_cpus": os.cpu_count(),
            "packages": {
                name: version(name)
                for name in (
                    "pypdf",
                    "python-docx",
                    "psycopg",
                    "onnxruntime",
                    "tokenizers",
                )
            },
        },
        "documents": {
            kind: {
                "bytes": len(data),
                "characters": sum(len(segment.text) for segment in segments[kind]),
                "segments": len(segments[kind]),
                "chunks": len(chunk_text(segments[kind], settings)[1]),
            }
            for kind, data in fixtures.items()
        },
        "time_samples": options.samples,
        "memory_repeats": options.memory_repeats,
        "operations": {},
    }

    def record(batch: dict[str, Operation]) -> None:
        for name, operation in batch.items():
            result = _measure(
                operation, name, output, options.samples, options.memory_repeats
            )
            report["operations"][name] = result
            print(f"{name}: {median(result['ordinary_ns']) / 1e6:.3f} ms", flush=True)

    record(operations)
    if options.rag:
        with _rag_operations() as (batch, metadata):
            report["rag"] = metadata
            record(batch)
    (output / "measurements.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(output.relative_to(ROOT))


if __name__ == "__main__":
    main()
