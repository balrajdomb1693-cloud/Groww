"""Tests for the slim deployment profile (ONNX encoder + NumPy store)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import config
from config import EMBED_DIM
from rag.memory_store import MemoryCollection, MemoryStoreError


# --------------------------------------------------------------------------- #
# Backend selection
# --------------------------------------------------------------------------- #
def test_resolvers_honour_explicit_choices(monkeypatch) -> None:
    monkeypatch.setattr(
        config,
        "SETTINGS",
        SimpleNamespace(embed_backend="onnx", store_backend="numpy"),
    )
    assert config.resolve_embed_backend() == "onnx"
    assert config.resolve_store_backend() == "numpy"


def test_resolvers_reject_unknown_values(monkeypatch) -> None:
    monkeypatch.setattr(
        config,
        "SETTINGS",
        SimpleNamespace(embed_backend="tensorflow", store_backend="faiss"),
    )
    with pytest.raises(ValueError):
        config.resolve_embed_backend()
    with pytest.raises(ValueError):
        config.resolve_store_backend()


# --------------------------------------------------------------------------- #
# NumPy store
# --------------------------------------------------------------------------- #
def _write_fixture(tmp_path: Path) -> tuple[Path, Path]:
    rows = [
        ("c1", "flexi_cap", [1.0, 0.0, 0.0]),
        ("c2", "large_cap", [0.0, 1.0, 0.0]),
        ("c3", None, [0.0, 0.0, 1.0]),
    ]
    chunks_path = tmp_path / "chunks.jsonl"
    with chunks_path.open("w", encoding="utf-8") as handle:
        for chunk_id, scheme, _ in rows:
            handle.write(
                json.dumps(
                    {
                        "chunk_id": chunk_id,
                        "url": "https://groww.in/mutual-funds/test",
                        "page_title": "Test page",
                        "scheme_name": scheme,
                        "section": "expense_ratio",
                        "text": f"text for {chunk_id}",
                        "last_updated": "2026-01-01",
                    }
                )
                + "\n"
            )

    matrix = np.zeros((len(rows), EMBED_DIM), dtype=np.float32)
    for index, (_, _, vector) in enumerate(rows):
        matrix[index, : len(vector)] = vector
    embeddings_path = tmp_path / "embeddings.npy"
    np.save(embeddings_path, matrix)
    return embeddings_path, chunks_path


def _unit(axis: int) -> list[float]:
    vector = np.zeros(EMBED_DIM, dtype=np.float32)
    vector[axis] = 1.0
    return vector.tolist()


def test_memory_store_ranks_by_cosine(tmp_path) -> None:
    embeddings_path, chunks_path = _write_fixture(tmp_path)
    collection = MemoryCollection(embeddings_path, chunks_path)
    assert collection.count() == 3

    result = collection.query([_unit(1)], n_results=2)
    assert result["ids"][0] == ["c2", "c1"] or result["ids"][0][0] == "c2"
    assert result["documents"][0][0] == "text for c2"
    assert result["distances"][0][0] == pytest.approx(0.0, abs=1e-6)


def test_memory_store_applies_scheme_filter(tmp_path) -> None:
    embeddings_path, chunks_path = _write_fixture(tmp_path)
    collection = MemoryCollection(embeddings_path, chunks_path)

    result = collection.query(
        [_unit(1)], n_results=5, where={"scheme_name": "flexi_cap"}
    )
    assert result["ids"][0] == ["c1"]


def test_memory_store_rejects_shape_mismatch(tmp_path) -> None:
    embeddings_path, chunks_path = _write_fixture(tmp_path)
    np.save(embeddings_path, np.zeros((2, EMBED_DIM), dtype=np.float32))
    with pytest.raises(MemoryStoreError):
        MemoryCollection(embeddings_path, chunks_path)


# --------------------------------------------------------------------------- #
# ONNX encoder
# --------------------------------------------------------------------------- #
def _onnx_assets() -> tuple[Path, Path]:
    model = Path(config.SETTINGS.onnx_model_path)
    tokenizer = Path(config.SETTINGS.onnx_tokenizer_path)
    return model, tokenizer


def _onnx_available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
    except ImportError:
        return False
    model, tokenizer = _onnx_assets()
    return model.exists() and tokenizer.exists()


@pytest.mark.skipif(not _onnx_available(), reason="ONNX assets not built locally")
def test_onnx_encoder_normalises_output() -> None:
    from rag.onnx_encoder import OnnxEncoder

    model, tokenizer = _onnx_assets()
    encoder = OnnxEncoder(model, tokenizer)
    matrix = encoder.encode(
        ["expense ratio", "exit load"], normalize_embeddings=True
    )
    assert matrix.shape == (2, EMBED_DIM)
    norms = np.linalg.norm(matrix, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


@pytest.mark.skipif(not _onnx_available(), reason="ONNX assets not built locally")
def test_onnx_matches_torch_encoder() -> None:
    pytest.importorskip("sentence_transformers")
    from sentence_transformers import SentenceTransformer

    from rag.onnx_encoder import OnnxEncoder

    model_path, tokenizer_path = _onnx_assets()
    texts = [
        "What is the expense ratio of HDFC Flexi Cap Fund?",
        "ELSS lock-in period",
    ]
    onnx_vectors = OnnxEncoder(model_path, tokenizer_path).encode(
        texts, normalize_embeddings=True
    )
    torch_model = SentenceTransformer(
        config.SETTINGS.embed_model, revision=config.SETTINGS.embed_revision
    )
    torch_vectors = torch_model.encode(
        texts, normalize_embeddings=True, convert_to_numpy=True
    )
    cosine = np.sum(onnx_vectors * torch_vectors, axis=1)
    assert float(cosine.min()) > 0.999
