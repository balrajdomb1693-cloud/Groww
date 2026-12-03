"""Phase 3 tests — embedding cache, vector contract, and Chroma indexing.

Embedder tests inject a deterministic fake encoder, so they do not download the
MiniLM weights. Indexer tests use a temporary Chroma directory and a unique
collection name, so they never touch the demo index.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import numpy as np
import pytest

from config import ALLOWLIST, EMBED_DIM
from ingest import embedder, indexer
from ingest.schema import Chunk


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
class FakeEncoder:
    """Deterministic, dependency-free stand-in for SentenceTransformer."""

    def __init__(self) -> None:
        self.calls = 0

    def get_sentence_embedding_dimension(self) -> int:
        return EMBED_DIM

    def encode(self, texts, **_kwargs) -> np.ndarray:
        self.calls += 1
        rows = []
        for text in texts:
            seed = sum(ord(character) for character in text) % (2**32)
            rng = np.random.default_rng(seed)
            rows.append(rng.standard_normal(EMBED_DIM).astype(np.float32))
        return np.asarray(rows, dtype=np.float32)


def make_chunk(
    index: int = 0,
    *,
    text: str = "The expense ratio of HDFC Flexi Cap is 0.74%.",
    section: str = "expense_ratio",
    scheme: str | None = "flexi_cap",
) -> Chunk:
    if scheme is None:
        url = ALLOWLIST["amc"]
        title = "HDFC Mutual Fund — AMC Overview"
    else:
        url = ALLOWLIST[scheme]
        title = f"HDFC {scheme} Direct Plan Growth"
    return Chunk(
        chunk_id=f"{index:040x}",
        url=url,
        page_title=title,
        scheme_name=scheme,
        section=section,  # type: ignore[arg-type]
        text=text,
        last_updated="2026-12-01",
    )


def unit_vectors(count: int, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    matrix = rng.standard_normal((count, EMBED_DIM)).astype(np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix


@pytest.fixture()
def collection(tmp_path: Path):
    client = indexer.get_client(tmp_path / "chroma")
    name = f"test_{uuid.uuid4().hex}"
    return indexer.get_collection(client, name=name)


# --------------------------------------------------------------------------- #
# Embedding
# --------------------------------------------------------------------------- #
def test_embedding_shape_and_unit_norm(tmp_path: Path) -> None:
    chunks = [make_chunk(i, text=f"Chunk number {i} with a distinct fact.") for i in range(3)]
    vectors, stats = embedder.embed_chunks(
        chunks, cache_dir=tmp_path, model=FakeEncoder()
    )
    assert vectors.shape == (3, EMBED_DIM)
    norms = np.linalg.norm(vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)
    assert stats.embedded == 3
    assert stats.cached == 0


def test_second_embed_uses_cache(tmp_path: Path) -> None:
    chunks = [make_chunk(i, text=f"Unique text {i} for the cache test.") for i in range(4)]
    first, first_stats = embedder.embed_chunks(
        chunks, cache_dir=tmp_path, model=FakeEncoder()
    )
    second, second_stats = embedder.embed_chunks(
        chunks, cache_dir=tmp_path, model=FakeEncoder()
    )
    assert first_stats.summary() == "embedded 4 new / 0 cached"
    assert second_stats.summary() == "embedded 0 new / 4 cached"
    assert np.array_equal(first, second)


def test_cache_file_is_sha1(tmp_path: Path) -> None:
    key = embedder.cache_key("some text")
    assert len(key) == 40
    assert all(character in "0123456789abcdef" for character in key)
    assert embedder.cache_path("some text", tmp_path).name == f"{key}.npy"


def test_corrupt_cache_is_recomputed(tmp_path: Path) -> None:
    chunk = make_chunk(0, text="A fact that will have a corrupted cache file.")
    path = embedder.cache_path(chunk.text, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    np.save(path, np.zeros(10, dtype=np.float32))  # wrong shape

    vectors, stats = embedder.embed_chunks(
        [chunk], cache_dir=tmp_path, model=FakeEncoder()
    )
    assert stats.embedded == 1
    assert vectors.shape == (1, EMBED_DIM)
    assert np.isclose(np.linalg.norm(vectors[0]), 1.0, atol=1e-5)


def test_changed_text_invalidates_cache(tmp_path: Path) -> None:
    original = make_chunk(0, text="The exit load is 1% within 1 year.")
    edited = make_chunk(0, text="The exit load is Nil.")
    assert embedder.cache_key(original.text) != embedder.cache_key(edited.text)

    embedder.embed_chunks([original], cache_dir=tmp_path, model=FakeEncoder())
    _, stats = embedder.embed_chunks([edited], cache_dir=tmp_path, model=FakeEncoder())
    assert stats.summary() == "embedded 1 new / 0 cached"


# --------------------------------------------------------------------------- #
# Indexing
# --------------------------------------------------------------------------- #
def test_index_roundtrip(collection) -> None:
    chunks = [make_chunk(i) for i in range(3)]
    vectors = unit_vectors(3)
    result = indexer.index_chunks(chunks, vectors, collection=collection)

    assert result == {"upserted": 3, "deleted": 0, "count": 3}
    stored = collection.get(include=["metadatas", "documents"])
    assert set(stored["ids"]) == {chunk.chunk_id for chunk in chunks}
    for metadata in stored["metadatas"]:
        assert all(isinstance(value, str) for value in metadata.values())


def test_reindex_is_idempotent(collection) -> None:
    chunks = [make_chunk(i) for i in range(3)]
    vectors = unit_vectors(3)
    indexer.index_chunks(chunks, vectors, collection=collection)
    result = indexer.index_chunks(chunks, vectors, collection=collection)
    assert result["count"] == 3
    assert result["deleted"] == 0


def test_stale_ids_are_deleted(collection) -> None:
    chunks = [make_chunk(i) for i in range(3)]
    indexer.index_chunks(chunks, unit_vectors(3), collection=collection)

    result = indexer.index_chunks(chunks[:2], unit_vectors(2), collection=collection)
    assert result["count"] == 2
    assert result["deleted"] == 1
    assert set(collection.get()["ids"]) == {chunk.chunk_id for chunk in chunks[:2]}


def test_index_rejects_vector_count_mismatch(collection) -> None:
    with pytest.raises(indexer.IndexError):
        indexer.index_chunks([make_chunk()], unit_vectors(2), collection=collection)


def test_amc_metadata_omits_scheme_name(collection) -> None:
    chunk = make_chunk(0, scheme=None, section="overview")
    indexer.index_chunks([chunk], unit_vectors(1), collection=collection)
    metadata = collection.get(include=["metadatas"])["metadatas"][0]
    assert "scheme_name" not in metadata
    assert metadata["source_type"] == "amc_overview"


# --------------------------------------------------------------------------- #
# index_meta.json
# --------------------------------------------------------------------------- #
def test_meta_payload_and_lookup(tmp_path: Path) -> None:
    chunks = [
        make_chunk(0, scheme="elss", section="lock_in"),
        make_chunk(1, scheme="flexi_cap"),
        make_chunk(2, scheme=None, section="overview"),
    ]
    path = tmp_path / "index_meta.json"
    meta = indexer.write_meta(
        chunks, path=path, built_at="2026-12-02T00:00:00Z"
    )

    assert meta["built_at"] == "2026-12-02T00:00:00Z"
    assert meta["chunk_count"] == 3
    assert meta["model"] == embedder.SETTINGS.embed_model
    assert meta["urls"] == list(ALLOWLIST.values())
    assert meta["last_updated"][ALLOWLIST["elss"]] == "2026-12-01"

    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["chunk_count"] == 3
    assert indexer.last_updated_for(ALLOWLIST["elss"], on_disk) == "2026-12-01"
    assert indexer.last_updated_for("https://groww.in/other", on_disk) == ""


def test_meta_lookup_supports_legacy_list(tmp_path: Path) -> None:
    payload = {
        "urls": [ALLOWLIST["elss"], ALLOWLIST["mid_cap"]],
        "last_updated": ["2026-11-30", "2026-12-01"],
    }
    assert indexer.last_updated_for(ALLOWLIST["mid_cap"], payload) == "2026-12-01"
