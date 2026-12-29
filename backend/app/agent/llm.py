"""LLM client factory with cached keep-alive clients, Gemini primary, Groq fallback, and 429 retry."""

from functools import lru_cache
import logging
import time
from typing import Any, Callable, Tuple, TypeVar

from app.core.config import get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T")


@lru_cache(maxsize=8)
def _build_gemini(model: str, api_key: str, temperature: float = 0.0):
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=model,
        google_api_key=api_key,
        temperature=temperature,
    )


@lru_cache(maxsize=8)
def _build_groq(model: str, api_key: str, temperature: float = 0.0):
    from langchain_groq import ChatGroq

    return ChatGroq(
        model=model,
        api_key=api_key,
        temperature=temperature,
    )


def get_llm_candidates(temperature: float = 0.0) -> list[Tuple[str, Any]]:
    """Return cached LLM instances in priority order (Gemini -> Groq)."""
    settings = get_settings()
    candidates: list[Tuple[str, Any]] = []
    if settings.gemini_api_key:
        candidates.append(
            ("gemini", _build_gemini(settings.llm_model, settings.gemini_api_key, temperature))
        )
    if settings.groq_api_key:
        candidates.append(
            ("groq", _build_groq(settings.groq_model, settings.groq_api_key, temperature))
        )
    if not candidates:
        raise RuntimeError(
            "No LLM API key configured. Set GEMINI_API_KEY (or GROQ_API_KEY) in backend/.env."
        )
    return candidates


def invoke_with_retry_and_fallback(
    fn: Callable[[Any], T],
    *,
    temperature: float = 0.0,
    max_attempts: int = 2,
) -> T:
    """Invoke an LLM call with exponential backoff on 429 errors and fast provider fallback."""
    candidates = get_llm_candidates(temperature=temperature)
    provider_errors: list[str] = []

    for provider_name, llm in candidates:
        for attempt in range(1, max_attempts + 1):
            try:
                return fn(llm)
            except Exception as exc:
                msg = str(exc).lower()
                is_rate_limit = "429" in msg or "rate limit" in msg or "quota" in msg or "resource_exhausted" in msg
                if is_rate_limit and attempt < max_attempts:
                    wait_sec = min(2 ** attempt, 4)
                    logger.warning(
                        "%s rate limit (attempt %d/%d); retrying in %ds",
                        provider_name,
                        attempt,
                        max_attempts,
                        wait_sec,
                    )
                    time.sleep(wait_sec)
                    continue
                logger.warning("%s call failed (attempt %d/%d): %s", provider_name, attempt, max_attempts, exc)
                provider_errors.append(f"{provider_name}: {exc}")
                break

    raise RuntimeError("All LLM providers failed:\n" + "\n".join(provider_errors))
