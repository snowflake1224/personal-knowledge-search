from __future__ import annotations

import json
import re
from collections import defaultdict
from html import escape
from io import BytesIO
from pathlib import Path

from bs4 import BeautifulSoup
from pypdf import PdfReader


def parse_content(
    data: bytes, filename: str, content_type: str = "", source_type: str = "file"
) -> tuple[str, list[dict]]:
    suffix = Path(filename).suffix.lower()
    is_pdf = source_type == "pdf" or (
        source_type == "file" and (suffix == ".pdf" or content_type == "application/pdf")
    )
    if is_pdf:
        if not data.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF signature")
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported")
        if len(reader.pages) > 2_000:
            raise ValueError("PDF exceeds the 2,000 page limit")
        pages, extracted_size = [], 0
        for page in reader.pages:
            page_text = page.extract_text() or ""
            extracted_size += len(page_text)
            if extracted_size > 20_000_000:
                raise ValueError("PDF extracted text exceeds the 20 MB limit")
            pages.append(page_text)
        return "\n\n".join(pages), [{"page": i + 1} for i in range(len(pages))]
    decoded = data.decode("utf-8", errors="replace")
    is_bookmark_html = source_type == "bookmark" or (
        source_type == "file" and suffix in {".html", ".htm"}
    )
    if is_bookmark_html and suffix != ".json":
        soup = BeautifulSoup(decoded, "html.parser")
        # Netscape bookmark exports become one searchable entry per anchor.
        links = [{"title": a.get_text(" ", strip=True), "url": a.get("href")} for a in soup.find_all("a")]
        if links:
            return "\n".join(f"{x['title']} {x['url']}" for x in links), links
        return soup.get_text("\n", strip=True), []
    if suffix == ".json" and source_type in {"bookmark", "file"}:
        try:
            payload = json.loads(decoded)
        except json.JSONDecodeError:
            return decoded, []
        links = []

        def collect(value, depth=0):
            if depth > 100:
                raise ValueError("Bookmark JSON nesting exceeds limit")
            if isinstance(value, dict):
                url = value.get("url") or value.get("href")
                if isinstance(url, str):
                    title = value.get("name") or value.get("title") or url
                    links.append({"title": str(title), "url": url})
                for child in value.values():
                    collect(child, depth + 1)
            elif isinstance(value, list):
                for child in value:
                    collect(child, depth + 1)

        collect(payload)
        if links:
            return "\n".join(f"{x['title']} {x['url']}" for x in links), links
    return decoded, []


def chunk_text(text: str, target_words: int = 220, overlap: int = 35) -> list[dict]:
    if not text.strip():
        return []
    sections: list[tuple[str | None, str]] = []
    heading = None
    buffer: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^\s{0,3}#{1,6}\s+(.+)", line)
        if match:
            if buffer:
                sections.append((heading, "\n".join(buffer)))
            heading, buffer = match.group(1).strip(), []
        else:
            buffer.append(line)
    if buffer:
        sections.append((heading, "\n".join(buffer)))
    chunks = []
    for heading, body in sections:
        words = body.split()
        step = max(1, target_words - overlap)
        for start in range(0, len(words), step):
            part = words[start : start + target_words]
            if part:
                chunks.append({"heading": heading, "content": " ".join(part), "token_count": len(part)})
            if start + target_words >= len(words):
                break
    return chunks


def reciprocal_rank_fusion(rankings: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    scores: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item] += 1 / (k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


# Postgres's built-in english stop list. Full-text search ignores these words, so marking them in a
# snippet would highlight words that played no part in the match.
STOP_WORDS = frozenset((
    "i", "me", "my", "myself", "we", "our", "ours", "ourselves", "you", "your", "yours", "yourself",
    "yourselves", "he", "him", "his", "himself", "she", "her", "hers", "herself", "it", "its",
    "itself", "they", "them", "their", "theirs", "themselves", "what", "which", "who", "whom",
    "this", "that", "these", "those", "am", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "having", "do", "does", "did", "doing", "a", "an", "the", "and", "but",
    "if", "or", "because", "as", "until", "while", "of", "at", "by", "for", "with", "about",
    "against", "between", "into", "through", "during", "before", "after", "above", "below", "to",
    "from", "up", "down", "in", "out", "on", "off", "over", "under", "again", "further", "then",
    "once", "here", "there", "when", "where", "why", "how", "all", "any", "both", "each", "few",
    "more", "most", "other", "some", "such", "no", "nor", "not", "only", "own", "same", "so",
    "than", "too", "very", "s", "t", "can", "will", "just", "don", "should", "now",
))


def highlight(text: str, query: str, radius: int = 180) -> str:
    terms = [x for x in re.findall(r"\w+", query) if len(x) > 1 and x.lower() not in STOP_WORDS]
    if not terms:
        return escape(text[: radius * 2])
    match = re.search("|".join(map(re.escape, terms)), text, re.IGNORECASE)
    start = max(0, (match.start() if match else 0) - radius)
    snippet = escape(text[start : start + radius * 2])
    for term in sorted(terms, key=len, reverse=True):
        safe_term = escape(term)
        snippet = re.sub(
            f"({re.escape(safe_term)})", r"<mark>\1</mark>", snippet, flags=re.IGNORECASE
        )
    return snippet


def cache_key(owner: str, query: str, mode: str, filters: dict) -> str:
    import hashlib

    raw = json.dumps([owner, query, mode, filters], sort_keys=True, default=str)
    return f"search:{owner}:" + hashlib.sha256(raw.encode()).hexdigest()
