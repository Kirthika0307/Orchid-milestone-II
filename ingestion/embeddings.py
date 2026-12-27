"""Record embeddings for semantic search (task P3.1, architecture.md §5.6).

- Each record's `search_text` (built in ingestion/normalise/record.py) is embedded and
  stored in `approval_records.embedding`, with the model name in `embedding_model`.
- Only records that need it are embedded: no vector yet, or a vector from another model.
  The store clears a record's vector when its `search_text` changes, so edited records
  are picked up on the next run.
- A record without a vector is still found by structured and full-text search
  (EC-P3A-12). Vectors from different models are never compared (EC-P3A-13): search uses
  only vectors whose `embedding_model` is the configured one.
- The database column is vector(384). A model with another dimension needs a migration;
  `load_embedder` refuses it rather than writing vectors of the wrong size.

    python -m ingestion.embeddings            # embed what is missing or stale
    python -m ingestion.embeddings --rebuild  # embed every record again
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# bge models expect this prefix on queries (not on the stored passages).
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class EmbeddingUnavailable(RuntimeError):
    """The configured embedding backend cannot be used (not installed, wrong dimension)."""


class Embedder(Protocol):
    name: str
    dim: int

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


@dataclass
class HashingEmbedder:
    """Deterministic bag-of-words vectors: for tests and offline development only.

    It finds records that share words with the query, like a weak keyword search. It does
    not understand meaning, so it is never the production backend.
    """

    dim: int = 384
    name: str = "hashing-v1"

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dim
            vector[index] += 1.0 if digest[4] % 2 else -1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class SentenceTransformerEmbedder:
    """`sentence-transformers` model, normalised so cosine distance works directly."""

    def __init__(self, model_name: str):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise EmbeddingUnavailable(
                "sentence-transformers is not installed (pip install -e '.[embeddings]')"
            ) from exc
        self.name = model_name
        self._model = SentenceTransformer(model_name)
        dim = self._model.get_sentence_embedding_dimension()
        self.dim = int(dim) if dim else 0
        self._query_prefix = BGE_QUERY_PREFIX if "bge" in model_name.lower() else ""

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._model.encode(list(texts), normalize_embeddings=True, batch_size=64)
        return [[float(x) for x in v] for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        vector = self._model.encode([self._query_prefix + text], normalize_embeddings=True)[0]
        return [float(x) for x in vector]


def _build(backend: str, model_name: str, dim: int) -> Embedder:
    if backend == "none":
        raise EmbeddingUnavailable("embeddings are turned off (EMBEDDING_BACKEND=none)")
    embedder: Embedder
    if backend == "hashing":
        embedder = HashingEmbedder(dim=dim)
    else:
        embedder = SentenceTransformerEmbedder(model_name)
    if embedder.dim != dim:
        raise EmbeddingUnavailable(
            f"{embedder.name} makes {embedder.dim}-dimensional vectors but the database column "
            f"holds {dim}; add a migration for the new size first (EC-P3A-13)"
        )
    return embedder


@lru_cache(maxsize=4)
def _cached(backend: str, model_name: str, dim: int) -> Embedder:
    return _build(backend, model_name, dim)


def load_embedder(backend: str, model_name: str, dim: int) -> Embedder:
    """The embedder for these settings, loaded once per process. Raises EmbeddingUnavailable."""
    return _cached(backend, model_name, dim)


@lru_cache(maxsize=4)
def try_load_embedder(backend: str, model_name: str, dim: int) -> Embedder | None:
    """Like load_embedder, but logs once and returns None, so search goes on without vectors."""
    try:
        return load_embedder(backend, model_name, dim)
    except EmbeddingUnavailable as exc:
        logger.warning("Vector search is off: %s", exc)
    except Exception:  # a broken model download must not break search
        logger.exception("Vector search is off: the embedding model failed to load")
    return None


def embed_records(
    session: Session, embedder: Embedder, *, rebuild: bool = False, batch_size: int = 128
) -> int:
    """Embed records with no vector, or a vector from another model. Returns the count."""
    from app.core.models import ApprovalRecord

    if rebuild:
        session.execute(update(ApprovalRecord).values(embedding=None, embedding_model=None))
    stale = or_(
        ApprovalRecord.embedding.is_(None),
        ApprovalRecord.embedding_model.is_distinct_from(embedder.name),
    )
    done = 0
    while True:
        rows = session.execute(
            select(ApprovalRecord.id, ApprovalRecord.search_text)
            .where(stale)
            .order_by(ApprovalRecord.id)
            .limit(batch_size)
        ).all()
        if not rows:
            break
        vectors = embedder.embed_passages([text for _, text in rows])
        for (record_id, _), vector in zip(rows, vectors, strict=True):
            session.execute(
                update(ApprovalRecord)
                .where(ApprovalRecord.id == record_id)
                .values(embedding=vector, embedding_model=embedder.name)
            )
        session.commit()
        done += len(rows)
    return done


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Embed approval records for semantic search.")
    parser.add_argument("--rebuild", action="store_true", help="Embed every record again.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from app.core.config import get_settings
    from app.core.db import get_engine

    settings = get_settings()
    try:
        embedder = load_embedder(
            settings.embedding_backend, settings.embedding_model, settings.embedding_dim
        )
    except EmbeddingUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    with Session(bind=get_engine()) as session:
        count = embed_records(session, embedder, rebuild=args.rebuild)
    print(f"Embedded {count} record(s) with {embedder.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
