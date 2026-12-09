"""Compact prompt copies. The original gated arguments and fact snapshot remain the audit record."""
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from threading import Lock

Compressor = Callable[[str], str]
LOG = logging.getLogger(__name__)
_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)
# Keep the entire sentence around a number, redaction, negation or conditional. Keeping just
# the marked word can detach a figure from its unit, or a qualification from its claim.
_PROTECTED = re.compile(
    r"\d|\[unverified\]|n['’]t\b|\b(?:not|no|never|neither|nor|cannot|without|unless|"
    r"if|only|except|although|despite|however|but|may|might|could|possibly|unlikely|"
    r"uncertain|unknown|unavailable|unconfirmed|unverified|insufficient|lack\w*)\b", re.I)


def compact_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def debate_argument(text: str, compress: Compressor | None = None) -> str:
    """Accept a shorter extractive candidate only if all protected sentences survive intact."""
    if not compress or not text:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    protected = [sentence for sentence in sentences if _PROTECTED.search(sentence)]
    if len(protected) == len(sentences):
        return text
    try:
        candidate = compress(text)
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        LOG.warning("Optional debate compression failed (%s); using full argument", type(error).__name__)
        return text
    if not isinstance(candidate, str) or not candidate.strip() or len(candidate) >= len(text):
        return text
    # Preserve repeated protected sentences, in their original order.
    offset = 0
    for sentence in protected:
        start = candidate.find(sentence, offset)
        if start < 0:
            return text
        offset = start + len(sentence)
    tokens = iter(_TOKEN.findall(text))
    if not all(word in tokens for word in _TOKEN.findall(candidate)):
        return text
    return candidate.strip()


def debate_panel(panel: dict, compress: Compressor | None = None) -> dict:
    """Copy once for downstream prompts. All four stances and every headline score survive."""
    result = dict(panel)
    for role in ("macro", "technical", "onchain", "sentiment"):
        section = panel.get(role)
        if isinstance(section, dict) and isinstance(section.get("analysis"), str):
            result[role] = {**section, "analysis": debate_argument(section["analysis"], compress)}
    scores = panel.get("headlines")
    columns = ["index", "score", "label"]
    if scores and all(isinstance(row, dict) and row.keys() == set(columns) for row in scores):
        table = {"columns": columns, "rows": [[row[c] for c in columns] for row in scores]}
        if len(compact_json(table)) < len(compact_json(scores)):
            result["headlines"] = table
    return result


def load_llmlingua2(model_path: str, rate: float = 0.65) -> Compressor:
    """Load an explicitly provisioned local LLMLingua-2 CPU model; called only in opt-in mode."""
    if not 0 < rate <= 1:
        raise ValueError("LLMLingua-2 retention rate must be greater than zero and at most one")
    path = Path(model_path).resolve()
    if not path.is_dir() or not any(name in str(path) for name in ("bert-base-multilingual-cased", "xlm-roberta-large")):
        raise ValueError("Use a local LLMLingua-2 model directory containing bert-base-multilingual-cased or xlm-roberta-large in its path")
    from llmlingua import PromptCompressor

    model = PromptCompressor(model_name=str(path), use_llmlingua2=True, device_map="cpu",
                             model_config={"local_files_only": True, "trust_remote_code": False})
    lock = Lock()

    def compress(text: str) -> str:
        with lock:
            result = model.compress_prompt(text, rate=rate, force_reserve_digit=True)
        return result["compressed_prompt"]

    return compress
