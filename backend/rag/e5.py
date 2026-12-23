"""Локальный вывод multilingual E5 через ONNX Runtime с ленивой загрузкой модели."""

import os
from collections.abc import Iterator, Sequence
from itertools import batched
from pathlib import Path
from threading import Lock

import numpy as np
import onnxruntime as ort
from dotenv import dotenv_values
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from backend.rag.embeddings import (
    BATCH_SIZE,
    DIMENSIONS,
    MAX_TOKENS,
    EmbeddingKind,
    Vector,
)
from backend.rag.exceptions import EmbeddingUnavailable, QueryTooLong

_ROOT = Path(__file__).resolve().parents[2]
_MODEL = "intfloat/multilingual-e5-small"
_REVISION = "ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3"


class E5Encoder:
    """Кодировщик на основе подготовленных токенизатора и сессии ONNX Runtime.

    Токенизатор работает без автоматического усечения. Отсутствие нужных
    служебных токенов приводит к EmbeddingUnavailable.
    """

    def __init__(self, tokenizer: Tokenizer, session: ort.InferenceSession) -> None:
        self.tokenizer = tokenizer
        tokenizer.no_truncation()
        tokenizer.no_padding()
        self.session = session
        self.inputs = {item.name for item in session.get_inputs()}
        self.start, self.end, self.pad = (
            tokenizer.token_to_id(token) for token in ("<s>", "</s>", "<pad>")
        )
        if None in (self.start, self.end, self.pad):
            raise EmbeddingUnavailable()

    def windows(
        self, texts: Sequence[str], kind: EmbeddingKind
    ) -> Iterator[tuple[int, list[int], int]]:
        """Преобразовать texts в окна токенов для типа ввода kind.

        Выдаёт тройки из индекса текста, идентификаторов токенов и веса окна.
        Длинный фрагмент делится на окна, длинный запрос вызывает QueryTooLong.
        Несовместимая токенизация префикса вызывает EmbeddingUnavailable.
        """
        prefix = f"{kind}:"
        prefix_ids = self.tokenizer.encode(prefix, add_special_tokens=False).ids
        capacity = MAX_TOKENS - len(prefix_ids) - 2
        for index, text in enumerate(texts):
            ids = self.tokenizer.encode(
                f"{prefix} {text}", add_special_tokens=False
            ).ids
            if len(ids) <= MAX_TOKENS - 2:
                yield index, [self.start, *ids, self.end], 1
                continue
            if kind == "query":
                raise QueryTooLong()
            if ids[: len(prefix_ids)] != prefix_ids:
                raise EmbeddingUnavailable()
            for window in batched(ids[len(prefix_ids) :], capacity):
                yield index, [self.start, *prefix_ids, *window, self.end], len(window)

    def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[Vector]:
        """Получить по одному нормализованному вектору E5 на текст из texts.

        kind различает запросы и фрагменты. Векторы окон усредняются
        с учётом их веса. Неожиданная форма или нулевая норма результата
        приводит к EmbeddingUnavailable.
        """
        totals = np.zeros((len(texts), DIMENSIONS), dtype=np.float64)
        for batch in batched(self.windows(texts, kind), BATCH_SIZE):
            width = max(len(ids) for _, ids, _ in batch)
            input_ids = np.full((len(batch), width), self.pad, dtype=np.int64)
            attention_mask = np.zeros_like(input_ids)
            for row, (_, ids, _) in enumerate(batch):
                input_ids[row, : len(ids)] = ids
                attention_mask[row, : len(ids)] = 1
            inputs = {"input_ids": input_ids, "attention_mask": attention_mask}
            if "token_type_ids" in self.inputs:
                inputs["token_type_ids"] = np.zeros_like(input_ids)
            (hidden,) = self.session.run(["last_hidden_state"], inputs)
            if hidden.shape != (*input_ids.shape, DIMENSIONS):
                raise EmbeddingUnavailable()
            for row, (index, ids, weight) in enumerate(batch):
                totals[index] += hidden[row, : len(ids)].mean(axis=0) * weight

        norms = np.linalg.norm(totals, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise EmbeddingUnavailable()
        return (totals / norms).tolist()


class E5Provider:
    # Changes to weights or pooling require a new identifier and reindexing.
    """Провайдер фиксированной ревизии E5 с ленивой загрузкой под блокировкой."""

    model_id = f"{_MODEL}@{_REVISION}:mean-v1"

    def __init__(self) -> None:
        self._encoder: E5Encoder | None = None
        self._lock = Lock()

    def _load(self) -> E5Encoder:
        values = {**dotenv_values(_ROOT / ".env"), **os.environ}
        cache = _ROOT / (values.get("MADA_MODEL_CACHE") or ".mada-models")

        def artifact(filename: str) -> str:
            return hf_hub_download(
                _MODEL,
                f"onnx/{filename}",
                revision=_REVISION,
                cache_dir=cache,
                token=False,
            )

        tokenizer = Tokenizer.from_file(artifact("tokenizer.json"))
        options = ort.SessionOptions()
        options.intra_op_num_threads = min(os.cpu_count() or 1, 4)
        session = ort.InferenceSession(
            artifact("model.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        return E5Encoder(tokenizer, session)

    def embed(self, texts: Sequence[str], kind: EmbeddingKind) -> list[Vector]:
        """Закодировать texts как запросы или фрагменты в зависимости от kind.

        Возвращает векторы в порядке входных текстов. При первом обращении
        загружает токенизатор и ONNX из кеша или Hugging Face Hub.
        Слишком длинный запрос вызывает QueryTooLong. Ошибки загрузки
        или вывода приводят к EmbeddingUnavailable.
        """
        try:
            with self._lock:
                if self._encoder is None:
                    self._encoder = self._load()
                return self._encoder.embed(texts, kind)
        except (EmbeddingUnavailable, QueryTooLong):
            raise
        except Exception:
            # Driver and download errors may include local paths or input details.
            raise EmbeddingUnavailable() from None


e5_provider = E5Provider()
