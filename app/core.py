from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+asyncpg://sd4:sd4-local-only@localhost:45432/sd4"
    redis_url: str = "redis://localhost:46379/0"
    jwt_secret: str = "local-dev-change-this-secret"
    blob_dir: str = "./data/blobs"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: str = "./data/models"
    deterministic_embeddings: bool = False
    cors_origins: str = "http://localhost:43100"
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    # The refresh cookie is scoped to /auth. "strict" works while the UI and API share a site
    # (localhost on two ports counts as one site); a cross-site deployment needs "none" + secure.
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: Literal["strict", "lax", "none"] = "strict"
    rate_limit_search_per_minute: int = 120
    rate_limit_writes_per_minute: int = 120
    rate_limit_login_per_minute: int = 10


settings = Settings()


@lru_cache(maxsize=1)
def embedder():
    if settings.deterministic_embeddings:
        return None
    from fastembed import TextEmbedding

    return TextEmbedding(
        model_name=settings.embedding_model,
        cache_dir=settings.embedding_cache_dir,
    )


def embeddings(texts: list[str], dimensions: int = 384) -> list[list[float]]:
    model = embedder()
    if model:
        return [x.tolist() for x in model.embed(texts)]
    # Stable, dependency-free test fallback. Not used in production.
    result = []
    for text in texts:
        vector = [0.0] * dimensions
        for token in re.findall(r"\w+", text.lower()):
            digest = hashlib.sha256(token.encode()).digest()
            vector[int.from_bytes(digest[:2], "big") % dimensions] += 1.0
        norm = sum(x * x for x in vector) ** 0.5 or 1
        result.append([x / norm for x in vector])
    return result


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def simhash(text: str) -> int:
    weights = [0] * 64
    tokens = re.findall(r"\w+", text.lower())
    if not tokens:
        return 0
    for token in tokens:
        value = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "big")
        for i in range(64):
            weights[i] += 1 if value & (1 << i) else -1
    unsigned = sum(1 << i for i, weight in enumerate(weights) if weight >= 0)
    return unsigned - (1 << 64) if unsigned >= (1 << 63) else unsigned


def hamming(a: int, b: int) -> int:
    return ((a & ((1 << 64) - 1)) ^ (b & ((1 << 64) - 1))).bit_count()


os.makedirs(settings.blob_dir, exist_ok=True)
os.makedirs(settings.embedding_cache_dir, exist_ok=True)
