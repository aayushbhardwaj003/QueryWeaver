"""QueryWeaver configuration and LLM/embedding provider factory."""

from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from typing import Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "QueryWeaver"
    environment: str = "development"

    # PostgreSQL connections
    database_admin_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/queryweaver"
    database_readonly_url: str = "postgresql+asyncpg://qw_readonly:qw_readonly_secret@localhost:5432/queryweaver"
    checkpoint_db_url: str = "postgresql://postgres:postgres@localhost:5432/queryweaver"
    readonly_db_password: str = "qw_readonly_secret"

    # LLM provider config
    llm_provider: Literal["auto", "openai", "anthropic", "deterministic"] = "auto"
    openai_api_key: Optional[str] = None
    openai_model: str = "gpt-4o-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    anthropic_api_key: Optional[str] = None
    anthropic_model: str = "claude-3-5-sonnet-latest"

    # Execution & guardrail thresholds
    statement_timeout_ms: int = 5000
    default_row_limit: int = 500
    seq_scan_row_threshold: int = 80000
    max_self_correct_retries: int = 3
    auto_seed_on_startup: bool = True
    allow_local_fallback: bool = True

    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
    ]

    def resolved_llm_provider(self) -> str:
        if self.llm_provider == "openai" and self.openai_api_key:
            return "openai"
        if self.llm_provider == "anthropic" and self.anthropic_api_key:
            return "anthropic"
        if self.llm_provider == "auto":
            if self.openai_api_key:
                return "openai"
            if self.anthropic_api_key:
                return "anthropic"
        return "deterministic"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_chat_model(temperature: float = 0.0):
    """Return configured LangChain chat model, or None when using deterministic fallback."""
    settings = get_settings()
    provider = settings.resolved_llm_provider()

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.openai_model,
            api_key=settings.openai_api_key,
            temperature=temperature,
        )

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=settings.anthropic_model,
            api_key=settings.anthropic_api_key,
            temperature=temperature,
        )

    return None


def deterministic_embedding(text: str, dims: int = 1536) -> list[float]:
    """Generate a normalized 1536-dim semantic hash embedding when OpenAI embeddings are unavailable."""
    vec = [0.0] * dims
    tokens = [tok.strip(".,:;()[]{}\"'").lower() for tok in text.split() if tok.strip()]
    if not tokens:
        return vec

    for token in tokens:
        # Also include 3-char subgrams for partial lexical overlap
        grams = [token] + [token[i : i + 3] for i in range(max(0, len(token) - 2))]
        for gram in grams:
            digest = hashlib.sha256(gram.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % dims
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            weight = 1.0 if gram == token else 0.35
            vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


async def get_embedding(text: str) -> list[float]:
    """Compute a 1536-dim embedding using OpenAI when configured, else deterministic hashing."""
    settings = get_settings()
    if settings.openai_api_key:
        try:
            from langchain_openai import OpenAIEmbeddings

            client = OpenAIEmbeddings(
                model=settings.openai_embedding_model,
                api_key=settings.openai_api_key,
            )
            return await client.aembed_query(text)
        except Exception:
            pass
    return deterministic_embedding(text, dims=1536)
