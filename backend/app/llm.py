"""LLM and embedding access for Gemini, OpenAI, or mock mode.

Gemini and OpenAI are both used through LangChain, so the agents call the same
interface (`get_chat().with_structured_output(...)`) whichever provider is set.
Mock mode (no API key): a hashed bag-of-words embedding, and the agents fall
back to rule-based logic.
"""
import hashlib
import math
import re
import time
import warnings

from app.config import get_settings

settings = get_settings()
# Some Gemini models ignore temperature and warn on every call; noted in the model card instead.
warnings.filterwarnings("ignore", message=".*uses fixed sampling defaults.*")


def get_chat(strong: bool = False, effort: bool = True):
    if settings.provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        use = effort and settings.gemini_reasoning_effort
        extra = {"reasoning_effort": settings.gemini_reasoning_effort} if use else {}
        return ChatGoogleGenerativeAI(
            model=settings.gemini_model_strong if strong else settings.gemini_model_fast,
            google_api_key=settings.google_api_key,
            temperature=0.2 if strong else 0,
            max_output_tokens=settings.gemini_max_output_tokens,
            **extra,
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.llm_model_strong if strong else settings.llm_model_fast,
        api_key=settings.openai_api_key,
        temperature=0.2 if strong else 0,
    )


class QuotaExceeded(RuntimeError):
    """Gemini/OpenAI refused the call for quota reasons even after waiting and retrying."""

    def __init__(self, message: str, daily: bool):
        super().__init__(message)
        self.daily = daily


RATE_LIMIT_RETRIES = 3   # attempts after the first one, for per-minute limits only
MAX_WAIT_SECONDS = 30    # never wait longer than this between attempts


def is_rate_limit(exc: BaseException) -> bool:
    text = str(exc)
    return isinstance(exc, QuotaExceeded) or "429" in text or "RESOURCE_EXHAUSTED" in text or "rate_limit" in text.lower()


def _is_daily(text: str) -> bool:
    return "PerDay" in text or "per day" in text.lower() or "daily" in text.lower()


def _wait_seconds(text: str, attempt: int) -> float:
    """Use the delay the API suggests ("retryDelay": "37s") when it gives one, else back off 5, 10, 20 s."""
    m = re.search(r"retry[_ ]?delay\W+(\d+(?:\.\d+)?)s", text, re.IGNORECASE) or \
        re.search(r"retry in (\d+(?:\.\d+)?)\s*s", text, re.IGNORECASE)
    wait = float(m.group(1)) + 1 if m else 5 * (2 ** attempt)
    return min(wait, MAX_WAIT_SECONDS)


def with_rate_limit_retry(fn, *args, sleep=time.sleep, **kwargs):
    """Call fn; on a per-minute rate limit (HTTP 429) wait and retry a few times.
    A daily quota is not retried: waiting would not help. Either way, a quota failure
    is raised as QuotaExceeded with a short, readable message."""
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            return fn(*args, **kwargs)
        except QuotaExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - provider SDKs raise various types
            if not is_rate_limit(exc):
                raise
            text = str(exc)
            if _is_daily(text):
                raise QuotaExceeded("Gemini daily quota reached for this model; it resets at midnight Pacific time.",
                                    daily=True) from exc
            if attempt == RATE_LIMIT_RETRIES:
                raise QuotaExceeded("Gemini rate limit or quota reached (still refused after waiting and retrying). "
                                    "If this keeps happening, the daily quota is used up.", daily=False) from exc
            sleep(_wait_seconds(text, attempt))


class _Retrying:
    """Structured-output model whose .invoke() rides out short rate limits. On Gemini, if the
    model rejects the reasoning-effort setting, it retries once with the model's default thinking
    (a rate limit never triggers that second call, so it does not spend extra quota)."""

    def __init__(self, primary, fallback=None):
        self._primary, self._fallback = primary, fallback

    def invoke(self, *args, **kwargs):
        try:
            return with_rate_limit_retry(self._primary.invoke, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if self._fallback is None or is_rate_limit(exc):
                raise
            return with_rate_limit_retry(self._fallback.invoke, *args, **kwargs)


def structured(schema, strong: bool = False, include_raw: bool = False):
    """Chat model that returns `schema` (see _Retrying for retries and the effort fallback).
    include_raw=True returns {"raw": AIMessage, "parsed": schema, "parsing_error": ...}
    so callers can read token usage."""
    primary = get_chat(strong).with_structured_output(schema, include_raw=include_raw)
    fallback = None
    if settings.provider == "gemini" and settings.gemini_reasoning_effort:
        fallback = get_chat(strong, effort=False).with_structured_output(schema, include_raw=include_raw)
    return _Retrying(primary, fallback)


def usage_of(raw) -> dict:
    """Token counts from an AIMessage (LangChain usage_metadata), or zeros."""
    meta = getattr(raw, "usage_metadata", None) or {}
    return {"input_tokens": int(meta.get("input_tokens", 0) or 0), "output_tokens": int(meta.get("output_tokens", 0) or 0)}


def model_name(strong: bool = False) -> str:
    if settings.provider == "gemini":
        return settings.gemini_model_strong if strong else settings.gemini_model_fast
    if settings.provider == "openai":
        return settings.llm_model_strong if strong else settings.llm_model_fast
    return "mock-rules"


_TOKEN = re.compile(r"[a-z]{3,}")


def _mock_embed(text: str) -> list[float]:
    vec = [0.0] * settings.embedding_dim
    for tok in _TOKEN.findall(text.lower()):
        idx = int(hashlib.md5(tok.encode()).hexdigest(), 16) % settings.embedding_dim
        vec[idx] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def embed(texts: list[str], kind: str = "document") -> list[list[float]]:
    """Embed texts. kind is "document" (policy chunks) or "query" (search text)."""
    if settings.provider == "gemini":
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        client = GoogleGenerativeAIEmbeddings(
            model=settings.gemini_embedding_model, google_api_key=settings.google_api_key
        )
        vectors = client.embed_documents(
            texts,
            task_type="RETRIEVAL_QUERY" if kind == "query" else "RETRIEVAL_DOCUMENT",
            output_dimensionality=settings.embedding_dim,
        )
        # Truncated (non-3072) Gemini embeddings should be re-normalized for cosine search.
        return [_normalize(list(v)) for v in vectors]
    if settings.provider == "openai":
        from langchain_openai import OpenAIEmbeddings

        client = OpenAIEmbeddings(
            model=settings.embedding_model, api_key=settings.openai_api_key, dimensions=settings.embedding_dim
        )
        return client.embed_documents(texts)
    return [_mock_embed(t) for t in texts]
