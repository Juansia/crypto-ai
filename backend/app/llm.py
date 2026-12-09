"""Chat client for OpenRouter (the app) and other OpenAI-compatible providers (experiments).

One call = one request against the provider's limit (OpenRouter free tier: 50 a day).
"""
import asyncio
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

import httpx

from . import config

URL = "https://openrouter.ai/api/v1/chat/completions"
ATTEMPTS = 2  # the free endpoint fails some requests, and JSON output is not enforced
REFUSED = (400, 401, 402, 403, 404, 413, 429)  # bad request, key or model, no credit, too large, limit
MAX_WAIT, MAX_WAITS = 60, 8  # a per-minute limit that names a short Retry-After is waited out, not failed
log = logging.getLogger(__name__)


@dataclass
class TokenUsage:
    """Provider usage for one note, including replies that had to be retried."""
    calls: int = 0
    completed_calls: int = 0
    attempts: int = 0
    _reports: list[dict[str, int]] = field(default_factory=list, repr=False)

    def record(self, usage):
        if not isinstance(usage, dict):
            return
        report = {}
        # Cache and reasoning details are subsets of the top-level counts.
        for source, name in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"),
                             ("total_tokens", "total_tokens")):
            count = usage.get(source)
            if type(count) is int and count >= 0:
                report[name] = count
        if "input_tokens" in report and "output_tokens" in report:
            report.setdefault("total_tokens", report["input_tokens"] + report["output_tokens"])
        if report:
            self._reports.append(report)

    def summary(self):
        """Partial counts cover only reported fields. Missing counts stay null."""
        status = "none"
        if self._reports:
            complete = len(self._reports) == self.attempts and all(len(report) == 3 for report in self._reports)
            status = "complete" if complete else "partial"
        totals = {}
        for name in ("input_tokens", "output_tokens", "total_tokens"):
            counts = [report[name] for report in self._reports if name in report]
            totals[name] = sum(counts) if counts else None
        return {"status": status, "calls": self.calls, "completed_calls": self.completed_calls,
                "attempts": self.attempts, "reported_attempts": len(self._reports), **totals}


_current_usage: ContextVar[TokenUsage | None] = ContextVar("llm_token_usage", default=None)


@contextmanager
def track_usage(usage=None):
    """Track concurrent child calls in this request, isolated from other requests."""
    if usage is None:
        usage = TokenUsage()
    token = _current_usage.set(usage)
    try:
        yield usage
    finally:
        _current_usage.reset(token)


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None


def safe_status(status):
    return {400:"Invalid request",401:"Authentication failed",402:"Insufficient credit",403:"Access denied",
            404:"Model Not Exist or unavailable",429:"Quota or rate limit reached"}.get(status,"Provider error")


class LLMError(Exception):
    pass


async def chat_json(http: httpx.AsyncClient, system: str, user: str, required: tuple[str, ...],
                    provider: str = "openrouter") -> dict:
    """Ask for a JSON object containing the `required` keys. Retries once on an unusable reply."""
    from .stage_a_roles import active_role
    if active_role.get() is not None:
        from .stage_a_transport import structured_chat
        return await structured_chat(http, system, user, provider, *active_role.get())
    usage = _current_usage.get()
    if usage is not None:
        usage.calls += 1
    settings = config.PROVIDERS[provider]
    options = dict(settings["extra"])
    if provider == "glm":
        options.update(response_format={"type": "json_object"},
                       max_tokens=192 if required == ("argument",) else 1024)
        user += "\nReturn one concise JSON object. Required top-level keys: " + ", ".join(required)
        if "headlines" in required:
            user += ". Include headlines as an array, even when empty."
    if not settings["key"]:
        raise LLMError(f"No API key for {provider}: add {config.KEY_NAMES[provider]}=... to D:\\Thesis\\.env")
    problem, attempts, waits = None, 0, 0
    while attempts < ATTEMPTS:
        attempts += 1
        if usage is not None:
            usage.attempts += 1
        try:
            response = await http.post(
                settings["base_url"].rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {settings['key']}"},
                json={"model": settings["model"], "temperature": 0.2, **options,
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": user}]},
                timeout=180,
            )
            try:
                body = response.json()
            except ValueError:
                if response.is_success:
                    raise
                body = None
            if usage is not None and isinstance(body, dict):
                usage.record(body.get("usage"))
            delay = _retry_after(response) if response.status_code == 429 else None
            if delay is not None and delay <= MAX_WAIT and waits < MAX_WAITS:
                waits, attempts = waits + 1, attempts - 1   # waiting out a per-minute limit is not a failed attempt
                log.warning("%s asked to wait %.0f s (per-minute limit)", provider, delay)
                await asyncio.sleep(delay)
                continue
            if response.status_code in REFUSED:
                raise LLMError(f"{provider} refused the request ({response.status_code}): {safe_status(response.status_code)}")
            response.raise_for_status()
            content = body["choices"][0]["message"]["content"] or ""
            data, end = json.JSONDecoder().raw_decode(content, content.index("{"))  # the first JSON object
            extra = content[end:].strip().strip("`").strip()
            if extra:  # some models add text after the object; record what was dropped
                log.warning("Ignored trailing content after JSON reply")
            missing = [key for key in required if key not in data]
            if not missing:
                if usage is not None:
                    usage.completed_calls += 1
                return data
            problem = f"reply is missing {missing}"
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            problem = type(error).__name__
    raise LLMError(f"The model gave no usable reply after {ATTEMPTS} attempts: {problem}")
