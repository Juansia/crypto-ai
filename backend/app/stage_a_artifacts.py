"""Canonical Stage A artifacts and atomic, incremental checkpoint publication."""
import hashlib
import json
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import subprocess
import tempfile

SCHEMA = "stage_a_v2"


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@lru_cache(maxsize=1)
def commit():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent,
                                       stderr=subprocess.DEVNULL, text=True, timeout=4).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def stamp(timestamp):
    return {"schema_version": SCHEMA, "implementation_commit": commit(), "utc_timestamp": timestamp}


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical(value)
    # Model output and exception strings are untrusted. Never serialize a configured key.
    from .config import KEY_NAMES
    if any(secret in data for name in KEY_NAMES.values() if (secret := os.environ.get(name)) and len(secret) >= 6):
        raise ValueError("Credential detected in artifact")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write((data+"\n").encode())
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def leaves(obj, prefix=""):
    if isinstance(obj, (dict, list)):
        items = obj.items() if isinstance(obj, dict) else enumerate(obj)
        for k,v in items:
            yield from leaves(v, f"{prefix}.{k}" if prefix else str(k))
    else:
        yield prefix, obj
