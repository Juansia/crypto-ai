"""Serial GLM admission per shared HTTP client. Never persist free-form provider errors."""
import asyncio
from asyncio import sleep
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import os
import random
import re
import time
from weakref import WeakKeyDictionary


def retry_after(value):
    if not value:
        return None
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return None
            return max(0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None


def error_code(body):
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    code = str(code if code is not None else body.get("code"))
    return code if re.fullmatch(r"[0-9]{3,5}", code) else None


# https://docs.z.ai/api-reference/api-code
REASONS = {
    "1113": "balance_or_package", "1302": "request_limit", "1305": "overload",
    "1308": "usage_limit", "1310": "usage_limit",
    **{str(i): "usage_limit" for i in range(1316, 1322)},
    **{str(i): "account_restriction" for i in (1309, 1311, 1313, 1314, 1315)},
}


class Gate:
    def __init__(self):
        self.interval = float(os.getenv("STAGE_A_GLM_INTERVAL_SECONDS", "10"))
        if not 0 <= self.interval <= 120:
            raise ValueError("STAGE_A_GLM_INTERVAL_SECONDS must be between 0 and 120")
        self.lock = asyncio.Lock()
        self.ready = 0
        self.stopped = None

    async def wait(self):
        delay = self.ready - time.monotonic()
        if delay > 0:
            await sleep(delay)
        self.ready = time.monotonic() + self.interval

    def retry(self, attempt, retries):
        reason = REASONS.get(attempt["provider_code"], "unspecified_429")
        attempt["limit_reason"] = reason
        delay = max(attempt["retry_after_seconds"] or 0, 15 * 2**retries + random.random())
        if reason not in ("request_limit", "overload", "unspecified_429"):
            self.stopped = reason
        elif retries >= 2:
            self.stopped = "retry_budget_exhausted"
        elif delay > 120:
            self.stopped = "retry_after_exceeds_budget"
        else:
            attempt["retry_delay_seconds"] = delay
            self.ready = max(self.ready, time.monotonic() + delay)
            return True
        attempt["stop_reason"] = self.stopped
        return False


_gates = WeakKeyDictionary()


def gate_for(client):
    if client not in _gates:
        _gates[client] = Gate()
    return _gates[client]
