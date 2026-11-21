from pathlib import Path

from app.core import embeddings
from app.services import chunk_text, parse_content, reciprocal_rank_fusion


def test_fixture_parse_chunk_embed_rank(monkeypatch):
    monkeypatch.setattr("app.core.embedder", lambda: None)
    path = Path(__file__).parent / "fixtures" / "knowledge.md"
    text, _ = parse_content(path.read_bytes(), path.name)
    chunks = chunk_text(text, target_words=35, overlap=5)
    vectors = embeddings([x["content"] for x in chunks])
    assert chunks and all(len(vector) == 384 for vector in vectors)
    keyword = [str(i) for i, x in enumerate(chunks) if "reciprocal" in x["content"].lower()]
    semantic = sorted(range(len(vectors)), key=lambda i: -sum(vectors[i]))[:3]
    fused = reciprocal_rank_fusion([keyword, [str(x) for x in semantic]])
    assert fused and chunks[int(fused[0][0])]
