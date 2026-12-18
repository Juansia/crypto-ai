"""Compare the human factual-support ratings of frozen verdict explanations."""
from collections import Counter
import json
from pathlib import Path
import re

import numpy as np

from app.engines.verify import REDACTED
from app.stage_a_artifacts import digest
from experiments import stage_a_claims


FOCAL = "debate_fused"
BASELINES = ("debate_market", "single_fused")
COUNTS = (*sorted(stage_a_claims.LABELS), "masked", "pending")


def _unique_keys(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("Duplicate key in claim review")
    return doc


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_keys)


def review_id(cid, arm, packet, salt):
    # Previously archived runs used unkeyed filenames.
    return digest([cid, arm, packet] if salt is None else [salt, cid, arm, packet])


def alias(cid, arm, salt):
    return digest(["blind explanation", salt, cid, arm])


def explanation(run, directory, cid, arm, blind_id, salt):
    """Recompute from the bound human labels. Partial coverage is never a score."""
    name = blind_id + ".json"
    source = run / "claim-review" / name
    path = directory / name
    if not source.is_file():
        if path.exists() and directory != run / "claim-forms":
            raise ValueError("Submitted labels have no matching claim packet")
        return {"status": "unavailable", "support_rate": None}
    packet = _read(source)
    blinded = packet.get("schema_version") == stage_a_claims.BLINDED_VERSION
    expected = alias(cid, arm, salt) if blinded else cid
    if packet["snapshot_id"] != expected or review_id(cid, arm, packet, salt) != blind_id:
        raise ValueError("Claim packet does not match this case and method")
    claims = {c["claim_id"]: c for c in packet["claims"]}
    if len(claims) != len(packet["claims"]) or any(c["snapshot_id"] != expected for c in claims.values()):
        raise ValueError("Duplicate claim or mismatched snapshot")
    labels = {}
    if path.exists():
        form = _read(path)
        if not isinstance(form, dict) or form.get("packet_hash") != digest(packet):
            raise ValueError("Claim labels refer to a different packet")
        submitted = form.get("labels")
        if (not isinstance(submitted, dict) or not submitted.keys() <= claims.keys()
                or not all(isinstance(v, str) for v in submitted.values())):
            raise ValueError("Invalid claim labels or IDs")
        labels = {k: v for k, v in submitted.items() if v != ""}
    masked = {key for key, c in claims.items() if REDACTED in c["text"]}
    for key in masked:
        if labels.pop(key, "nonfactual") != "nonfactual":
            raise ValueError("Masked claims cannot be given a factual rating")
    visible = [c for key, c in claims.items() if key not in masked]
    audit = stage_a_claims.audit({"claims": visible}, labels)
    counts = dict.fromkeys(COUNTS, 0)
    counts.update(Counter(labels.values()), masked=len(masked), pending=audit["pending"])
    rate = None if audit["pending"] else audit["supported_rate"]
    status = "pending" if audit["pending"] else "no_factual_claims" if rate is None else "scored"
    return {"review_id": blind_id, "status": status, "counts": counts,
            "factual_labeled": audit["factual_labeled"], "support_rate": rate}


def _paired_mean(pairs, key):
    """Give each matched case equal weight, keeping assets on a date together."""
    dates, indices = np.unique([p["date"] for p in pairs], return_inverse=True)
    delta = np.array([p[key] for p in pairs])
    interval = None
    if len(dates) > 1:
        draws = np.random.default_rng(0).multinomial(len(dates), np.full(len(dates), 1 / len(dates)), size=2000)
        weights = draws[:, indices]
        interval = np.quantile((weights @ delta) / weights.sum(axis=1), [.025, .975]).tolist()
    return {"scored_pairs": len(pairs), "sampling_units": len(dates),
            "difference": float(delta.mean()) if pairs else None, "interval_95": interval}


def _contrast(rows, baseline, verdicts):
    pairs = []
    for row in rows:
        rates = [row["explanations"].get(a, {}).get("support_rate") for a in (FOCAL, baseline)]
        if None in rates:
            continue
        case = verdicts[row["case"]]
        accuracy = None
        if case["reference"] is not None:
            accuracy = (int(case["predictions"][FOCAL] == case["reference"])
                        - int(case["predictions"][baseline] == case["reference"]))
        pairs.append({"case": row["case"], "date": row["date"], FOCAL: rates[0],
                      baseline: rates[1], "difference": rates[0] - rates[1], "accuracy_difference": accuracy})
    joint = [p for p in pairs if p["accuracy_difference"] is not None]
    return {**_paired_mean(pairs, "difference"), "pairs": pairs,
            "joint": {"case_ids": [p["case"] for p in joint],
                      "accuracy": _paired_mean(joint, "accuracy_difference"),
                      "support": _paired_mean(joint, "difference"),
                      "errors_corrected": sum(p["accuracy_difference"] == 1 for p in joint),
                      "errors_introduced": sum(p["accuracy_difference"] == -1 for p in joint)}}


def compare(run, planned, rows, review_ids, claim_labels=None, salt=None):
    """Join by frozen case, excluding the fixed rule (no generated explanation)."""
    directory = Path(claim_labels) if claim_labels is not None else run / "claim-labels"
    if (claim_labels is not None or directory.exists()) and not directory.is_dir():
        raise ValueError("Provide a directory of completed claim forms")
    arms = [a for a in planned if a != "rules"]
    ids = [value for value in review_ids.values() if value is not None]
    if any(not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) for key in ids):
        raise ValueError("Invalid claim review ID")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate claim review ID")
    if not directory.exists():
        # A failed prediction may have left an unused blank template. Only
        # matching templates are relevant when no separate submissions exist.
        directory = run / "claim-forms"
    elif any(p.stem not in ids for p in directory.glob("*.json")):
        raise ValueError("Unexpected claim form for this run")
    cases = []
    for row in rows:
        explanations = {}
        for arm in arms:
            if arm not in row["predictions"]:
                continue
            key = review_ids.get((row["case"], arm))
            # Old predictions without a packet cannot contribute factual ratings.
            if key is None:
                explanations[arm] = {"status": "unavailable", "support_rate": None}
            else:
                explanations[arm] = explanation(run, directory, row["case"], arm, key, salt)
        cases.append({"case": row["case"], "date": row["date"], "explanations": explanations})
    summary = {}
    for arm in arms:
        items = [r["explanations"][arm] for r in cases if arm in r["explanations"]]
        rates = [item["support_rate"] for item in items if item["support_rate"] is not None]
        counts = Counter(dict.fromkeys(COUNTS, 0))
        for item in items:
            counts.update(item.get("counts", {}))
        summary[arm] = {"explanations": len(items), "scored": len(rates),
                        "statuses": dict(Counter(item["status"] for item in items)), "counts": dict(counts),
                        "mean_support_rate": sum(rates) / len(rates) if rates else None}
    verdicts = {row["case"]: row for row in rows}
    return {"by_method": summary, "rows": cases,
            "paired_differences": {arm: _contrast(cases, arm, verdicts)
                                   for arm in BASELINES if arm in arms and FOCAL in arms},
            "method": "Supported / (supported + contradicted + insufficiently evidenced) per fully reviewed "
                      "explanation with factual claims. Exclude masks and nonfactual passages. "
                      "Mean paired difference, debate_fused minus each comparator, on jointly scorable cases. "
                      "Primary comparator is debate_market. Bootstrap UTC dates, 2000 draws, seed 0. "
                      "No interval for a single date. The joint comparison also requires a reference verdict "
                      "and uses the very same cases for both outcomes."}
