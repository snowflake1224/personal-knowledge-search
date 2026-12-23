"""
Retrieval evaluation: indexes eval/corpus.json into a fresh database and scores keyword, semantic
and hybrid search on eval/queries.json with document-level Recall@5 and MRR@10.

    python scripts/evaluate.py                    # real FastEmbed model (downloads ~130 MB once)
    python scripts/evaluate.py --deterministic    # hashing embeddings, no model download

Writes eval/results.md. Needs the compose Postgres (pgvector) running.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url",
                        default="postgresql+asyncpg://sd4:sd4-local-only@localhost:45432/sd4_eval")
    parser.add_argument("--deterministic", action="store_true")
    parser.add_argument("--output", default=str(ROOT / "eval" / "results.md"))
    return parser.parse_args()


ARGS = parse_args()
os.environ["DATABASE_URL"] = ARGS.database_url
os.environ["DETERMINISTIC_EMBEDDINGS"] = "true" if ARGS.deterministic else "false"
os.environ["BLOB_DIR"] = tempfile.mkdtemp(prefix="sd4-eval-")

import asyncpg

from app import indexing, search
from app.core import settings, sha256, simhash
from app.db import Document, Session, User, create_schema, engine


async def recreate_database(url: str) -> None:
    admin_url, name = url.replace("postgresql+asyncpg://", "postgresql://").rsplit("/", 1)
    conn = await asyncpg.connect(f"{admin_url}/postgres")
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


async def load_corpus(corpus: list[dict]) -> tuple[object, dict[str, str]]:
    """Returns the owner id and a map from document uuid to corpus id."""
    async with Session() as db:
        user = User(email="eval@example.test", password_hash="-")
        db.add(user)
        await db.flush()
        ids = {}
        for item in corpus:
            data = item["text"].encode()
            path = Path(settings.blob_dir) / f"{item['id']}.md"
            path.write_bytes(data)
            doc = Document(owner_id=user.id, title=item["title"], source_type="markdown",
                           blob_path=str(path), sha256=sha256(data), simhash=simhash(item["text"]),
                           metadata_={})
            db.add(doc)
            await db.flush()
            ids[str(doc.id)] = item["id"]
        await db.commit()
        owner = user.id
    for doc_id in ids:
        async with Session() as db:
            assert await indexing.index_document(db, doc_id) == "indexed"
    return owner, ids


def score(ranked: list[str], relevant: set[str]) -> tuple[float, float]:
    recall = len(set(ranked[:5]) & relevant) / len(relevant)
    rr = next((1 / i for i, doc in enumerate(ranked[:10], 1) if doc in relevant), 0.0)
    return recall, rr


async def run() -> None:
    corpus = json.loads((ROOT / "eval" / "corpus.json").read_text(encoding="utf-8"))
    queries = json.loads((ROOT / "eval" / "queries.json").read_text(encoding="utf-8"))
    await recreate_database(ARGS.database_url)
    await create_schema(engine)
    owner, ids = await load_corpus(corpus)

    variants = {
        "keyword (all terms, the `keyword` mode)":
            lambda db, q: search.search(db, owner, q, "keyword", search.Filters(), 30),
        "keyword (any term)":
            lambda db, q: search.keyword_search(db, owner, q, search.Filters(), 30, "any"),
        "semantic": lambda db, q: search.search(db, owner, q, "semantic", search.Filters(), 30),
        "hybrid, all-terms keyword leg (the `hybrid` mode)":
            lambda db, q: search.search(db, owner, q, "hybrid", search.Filters(), 30, "all"),
        "hybrid, any-term keyword leg":
            lambda db, q: search.search(db, owner, q, "hybrid", search.Filters(), 30, "any"),
    }
    groups = ["all", *dict.fromkeys(q["type"] for q in queries)]
    rows: dict[tuple[str, str], list[tuple[float, float]]] = {}
    misses: dict[str, list[str]] = {name: [] for name in variants}
    for query in queries:
        for name, run_variant in variants.items():
            async with Session() as db:
                hits = await run_variant(db, query["q"])
            ranked = list(dict.fromkeys(ids[h.document_id] for h in hits))
            result = score(ranked, set(query["relevant"]))
            for group in ("all", query["type"]):
                rows.setdefault((name, group), []).append(result)
            if result[0] < 1:
                misses[name].append(query["q"])
    await engine.dispose()

    def cells(name: str, group: str) -> str:
        values = rows[(name, group)]
        recall = sum(r for r, _ in values) / len(values)
        mrr = sum(m for _, m in values) / len(values)
        return f"{recall:.2f} | {mrr:.2f}"

    counts = {g: sum(1 for q in queries if g in ("all", q["type"])) for g in groups}
    model = "deterministic hashing (test fallback)" if ARGS.deterministic else settings.embedding_model
    lines = [
        "# Retrieval evaluation",
        "",
        (f"Corpus: {len(corpus)} documents (`eval/corpus.json`), several of them deliberate look-alikes "
        f"of others. Queries: {counts['all']} (`eval/queries.json`): {counts['exact']} reuse the "
        f"document's own terms, {counts['paraphrase']} are paraphrases that avoid them, and "
        f"{counts['identifier']} are rare identifiers such as config names. Embeddings: `{model}`."),
        "",
        ("Metrics are document-level. Recall@5 is the share of relevant documents in the top 5. "
        "MRR@10 is the mean of 1/rank of the first relevant document (0 if not in the top 10)."),
        "",
        "| Variant | " + " | ".join(f"{g} ({counts[g]}): Recall@5 | {g}: MRR@10" for g in groups) + " |",
        "|---|" + "---|---|" * len(groups),
    ]
    for name in variants:
        lines.append(f"| {name} | " + " | ".join(cells(name, g) for g in groups) + " |")
    lines += ["", "## Queries whose relevant document was not in the top 5", ""]
    for name in variants:
        missed = ", ".join(f'"{q}"' for q in misses[name]) or "none"
        lines.append(f"- **{name}** ({len(misses[name])}): {missed}")
    lines += [
        "",
        "## Caveats",
        "",
        ("- The corpus and queries were written by the project author, and each query has one relevant "
        "document, so this measures whether the pipeline works as designed, not quality on real notes."),
        (f"- With {counts['all']} queries, one query moves overall Recall@5 by "
        f"{1 / counts['all']:.3f}; small differences between variants are not significant."),
        ("- All-terms keyword matching is per chunk: a query whose terms fall in different chunks of "
        "the same document does not match (see the `Idempotency-Key header 409` miss)."),
    ]
    Path(ARGS.output).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    asyncio.run(run())
