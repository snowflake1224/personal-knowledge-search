from app.core import embeddings, hamming, sha256, simhash
from app.services import cache_key, chunk_text, highlight, parse_content, reciprocal_rank_fusion


def test_parser_markdown_and_bookmarks():
    text, meta = parse_content(b"# Heading\nUseful knowledge", "note.md")
    assert text.startswith("# Heading") and meta == []
    html = b'<!DOCTYPE NETSCAPE-Bookmark-file-1><a href="https://example.com">Example</a>'
    text, links = parse_content(html, "bookmarks.html")
    assert "https://example.com" in text and links[0]["title"] == "Example"
    chrome = b'{"roots":{"bookmark_bar":{"children":[{"name":"Docs","url":"https://docs.test"}]}}}'
    text, links = parse_content(chrome, "bookmarks.json")
    assert text == "Docs https://docs.test" and links[0]["url"] == "https://docs.test"


def test_parser_does_not_infer_pdf_from_note_title():
    text, metadata = parse_content(
        b"plain note content", "misleading.pdf", source_type="note"
    )
    assert text == "plain note content"
    assert metadata == []


def test_pdf_requires_a_valid_signature():
    try:
        parse_content(b"not a pdf", "upload.pdf", source_type="pdf")
    except ValueError as exc:
        assert "signature" in str(exc)
    else:
        raise AssertionError("invalid PDF was accepted")


def test_chunking_preserves_heading_and_overlap():
    chunks = chunk_text("# A\n" + " ".join(f"w{x}" for x in range(500)), 100, 20)
    assert len(chunks) == 6
    assert all(x["heading"] == "A" for x in chunks)
    assert chunks[0]["content"].split()[-20:] == chunks[1]["content"].split()[:20]


def test_exact_and_near_duplicate_primitives():
    assert sha256(b"same") == sha256(b"same")
    a = simhash("the quick brown fox jumps over the dog")
    b = simhash("the quick brown fox jumps over a dog")
    assert hamming(a, a) == 0
    assert hamming(a, b) < 20
    assert simhash("") == 0


def test_rrf_is_deterministic_and_rewards_consensus():
    ranked = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a", "d"]])
    assert [x[0] for x in ranked[:2]] == ["a", "b"]
    assert ranked == reciprocal_rank_fusion([["a", "b", "c"], ["b", "a", "d"]])


def test_highlights_safely_bounded_snippet():
    result = highlight("alpha " * 200 + "needle " + "omega " * 200, "needle")
    assert "<mark>needle</mark>" in result and len(result) < 400
    hostile = highlight('<script>alert("x")</script> needle', "needle")
    assert "<script>" not in hostile
    assert "&lt;script&gt;" in hostile


def test_highlight_skips_stop_words():
    result = highlight("How the cache and the queue share a lease", "how does the cache work")
    assert "<mark>cache</mark>" in result
    assert "<mark>" not in result.replace("<mark>cache</mark>", "")
    assert "<mark>" not in highlight("the and of", "the and")


def test_deterministic_embedding(monkeypatch):
    monkeypatch.setattr("app.core.embedder", lambda: None)
    assert embeddings(["search quality"])[0] == embeddings(["search quality"])[0]
    assert len(embeddings(["x"])[0]) == 384


def test_cache_key_is_owner_scoped_and_canonical():
    one = cache_key("owner-a", "query", "hybrid", {"source_type": ["pdf"]})
    two = cache_key("owner-b", "query", "hybrid", {"source_type": ["pdf"]})
    assert one.startswith("search:owner-a:") and one != two
