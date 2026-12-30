"""LLM client factory with cached keep-alive clients, zero hidden retries, low-latency thinking caps, and instant failover."""

from functools import lru_cache
import logging
import time
from typing import Any, Callable, Tuple, TypeVar

from app.core.config import get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T")

# Remember at runtime if a provider/model rejects thinking_budget or reasoning_effort
_gemini_thinking_supported: bool = True
_groq_reasoning_supported: bool = True


@lru_cache(maxsize=16)
def _build_gemini(
    model: str,
    api_key: str,
    temperature: float,
    timeout_s: float,
    disable_thinking: bool,
):
    from langchain_google_genai import ChatGoogleGenerativeAI

    kwargs: dict[str, Any] = {
        "model": model,
        "google_api_key": api_key,
        "temperature": temperature,
        # Disable LangChain's hidden 6x retry loop & unlimited timeout so failover is instant!
        "max_retries": 0,
        "timeout": timeout_s,
    }
    if disable_thinking:
        kwargs["thinking_budget"] = 0
    return ChatGoogleGenerativeAI(**kwargs)


@lru_cache(maxsize=16)
def _build_groq(
    model: str,
    api_key: str,
    temperature: float,
    timeout_s: float,
    low_reasoning: bool,
):
    from langchain_groq import ChatGroq

    kwargs: dict[str, Any] = {
        "model": model,
        "api_key": api_key,
        "temperature": temperature,
        "max_retries": 0,
        "request_timeout": timeout_s,
    }
    if low_reasoning:
        kwargs["reasoning_effort"] = "low"
    return ChatGroq(**kwargs)


def get_llm_candidates(temperature: float = 0.0) -> list[Tuple[str, Any]]:
    """Return cached LLM instances in priority order (controlled by LLM_PROVIDER)."""
    settings = get_settings()
    timeout_s = max(4.0, float(settings.llm_timeout_seconds))
    candidates: list[Tuple[str, Any]] = []

    def _add_gemini() -> None:
        if settings.gemini_api_key:
            candidates.append(
                (
                    "gemini",
                    _build_gemini(
                        settings.llm_model,
                        settings.gemini_api_key,
                        temperature,
                        timeout_s,
                        _gemini_thinking_supported,
                    ),
                )
            )

    def _add_groq() -> None:
        if settings.groq_api_key:
            candidates.append(
                (
                    "groq",
                    _build_groq(
                        settings.groq_model,
                        settings.groq_api_key,
                        temperature,
                        min(timeout_s, 10.0),
                        _groq_reasoning_supported,
                    ),
                )
            )

    pref = settings.llm_provider
    if pref == "groq":
        _add_groq()
        _add_gemini()
    elif pref == "gemini":
        _add_gemini()
    else:
        _add_gemini()
        _add_groq()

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
    """Invoke an LLM call with instant provider failover (no stalled sleep when backup exists)."""
    global _gemini_thinking_supported, _groq_reasoning_supported

    settings = get_settings()
    timeout_s = max(4.0, float(settings.llm_timeout_seconds))
    candidates = get_llm_candidates(temperature=temperature)
    has_backup = len(candidates) > 1
    provider_errors: list[str] = []

    for provider_name, llm in candidates:
        # When a fast backup provider is configured, fail over immediately on error/429/timeout!
        attempts_for_provider = 1 if has_backup else max_attempts

        for attempt in range(1, attempts_for_provider + 1):
            t0 = time.perf_counter()
            try:
                result = fn(llm)
                logger.info(
                    "LLM %s succeeded in %dms",
                    provider_name,
                    int((time.perf_counter() - t0) * 1000),
                )
                return result
            except Exception as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                msg = str(exc).lower()

                # Auto-adapt once if a model rejects thinking_budget=0 or reasoning_effort='low'
                if (
                    provider_name == "gemini"
                    and _gemini_thinking_supported
                    and ("thinking" in msg or "budget" in msg or "unsupported" in msg)
                ):
                    logger.info("Gemini model rejected thinking_budget=0; retrying without it.")
                    _gemini_thinking_supported = False
                    llm = _build_gemini(
                        settings.llm_model,
                        settings.gemini_api_key or "",
                        temperature,
                        timeout_s,
                        False,
                    )
                    try:
                        result = fn(llm)
                        logger.info("LLM gemini (default thinking) succeeded in %dms", int((time.perf_counter() - t0) * 1000))
                        return result
                    except Exception as inner_exc:
                        exc = inner_exc
                        msg = str(inner_exc).lower()

                if (
                    provider_name == "groq"
                    and _groq_reasoning_supported
                    and ("reasoning" in msg or "invalid_request_error" in msg or "unrecognized" in msg)
                ):
                    logger.info("Groq model rejected reasoning_effort='low'; retrying without it.")
                    _groq_reasoning_supported = False
                    llm = _build_groq(
                        settings.groq_model,
                        settings.groq_api_key or "",
                        temperature,
                        min(timeout_s, 10.0),
                        False,
                    )
                    try:
                        result = fn(llm)
                        logger.info("LLM groq (default reasoning) succeeded in %dms", int((time.perf_counter() - t0) * 1000))
                        return result
                    except Exception as inner_exc:
                        exc = inner_exc
                        msg = str(inner_exc).lower()

                is_rate_limit = "429" in msg or "rate limit" in msg or "quota" in msg or "resource_exhausted" in msg
                if is_rate_limit and not has_backup and attempt < attempts_for_provider:
                    wait_sec = min(2 ** attempt, 4)
                    logger.warning(
                        "%s rate limit (attempt %d/%d, %dms); retrying in %ds",
                        provider_name,
                        attempt,
                        attempts_for_provider,
                        elapsed_ms,
                        wait_sec,
                    )
                    time.sleep(wait_sec)
                    continue

                logger.warning(
                    "%s call failed (attempt %d/%d, %dms): %s",
                    provider_name,
                    attempt,
                    attempts_for_provider,
                    elapsed_ms,
                    exc,
                )
                provider_errors.append(f"{provider_name}: {exc}")
                break

    raise RuntimeError("All LLM providers failed:\n" + "\n".join(provider_errors))
