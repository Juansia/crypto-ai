"""Offline GraphSense address attribution, deliberately independent of the scoring policy."""
from hashlib import sha256

import pytest

from app import flow_labels


CAPTURE = "2026-12-18T00:00:00Z"
EARLY = "2026-12-17T23:59:59.999999Z"
SOURCE = "https://example.invalid/reserves"
EVM = "0x" + "0"*38 + "aB"
SOL = "So11111111111111111111111111111111111111112"
HEADER = f"""title: Example reserve wallets
creator: Research fixture
confidence: service_data
category: exchange
source: {SOURCE}
lastmod: 2026-12-17
actor: exchange-1
tags:
"""
ROW = f"""- address: {EVM}
  label: Reserve account
  currency: ETH
"""


def load(tmp_path, rows=ROW, header=HEADER, **options):
    path = tmp_path/"labels.yaml"
    path.write_text(header+rows, encoding="utf-8")
    defaults = dict(expected_sha256=sha256(path.read_bytes()).hexdigest(),
                    available_at=CAPTURE, trusted_sources=[SOURCE])
    return flow_labels.load_tagpack(path, **{**defaults, **options})


def test_header_defaults_currency_and_explicit_scope(tmp_path):
    index = load(tmp_path, ROW + f"""- address: '{EVM.lower()}'
  network: eip155:999
  currency: USDC
  actor: exchange-2
  label: Deposit address
- address: {SOL}
  currency: SOL
  label: Solana account
- address: '{EVM}'
  currency: MATIC
  label: Polygon account
""")
    assert index.lookup("ethereum", EVM.lower(), CAPTURE) == dict(
        status="matched", entity_id="exchange-1", label="Reserve account", category="exchange",
        sources=[SOURCE], confidence=["service_data"])
    assert index.lookup("hyperevm", EVM, CAPTURE)["entity_id"] == "exchange-2"
    assert index.lookup("solana", SOL, CAPTURE)["entity_id"] == "exchange-1"
    assert index.lookup("solana", SOL.lower(), CAPTURE)["entity_id"] is None
    assert index.lookup("ethereum", SOL, CAPTURE)["status"] == "invalid"
    assert index.lookup("ethereum", "0x"+"0"*40, CAPTURE)["status"] == "invalid"
    assert index.metadata["counts"] == {"accepted": 3, "out_of_scope": 1}


def test_capture_clock_and_missing_scope(tmp_path):
    index = load(tmp_path)
    assert index.lookup("ethereum", EVM, EARLY)["status"] == "late"
    assert index.lookup("ethereum", "0x"+"ab"*20, EARLY)["status"] == "late"
    assert index.lookup("hyperevm", EVM, CAPTURE)["status"] == "unknown"
    assert index.lookup("ethereum", EVM, "2026-12-18T08:00:00+08:00")["status"] == "matched"
    assert index.metadata["sha256"] == sha256((tmp_path/"labels.yaml").read_bytes()).hexdigest()


@pytest.mark.parametrize("extra,status", [
    ("confidence: heuristic", "untrusted"), ("confidence: unknown", "untrusted"),
    (f"source: {SOURCE}/other", "untrusted"), ("tag_type: event", "unknown"),
    ("address_validation: skip", "unknown"), ("tx_hash: abc", "unknown"),
    ("network: BTC", "unknown"), ("lastmod: 2026-12-18", "late"),
    ("lastmod: '2026-12-18T00:00:00.000001Z'", "late"), ("lastmod: unavailable", "invalid"),
    ("lastmod: 2026-12-18T00:00:00.000000001Z", "invalid"), ("actor: unknown", "invalid"),
    ("actor: 'unverified actor'", "invalid"),
])
def test_excluded_rows_never_label_or_group(tmp_path, extra, status):
    index = load(tmp_path, ROW + "  " + extra + "\n")
    tag = index.lookup("ethereum", EVM, CAPTURE)
    assert tag["status"] == status
    assert tag["label"] is tag["category"] is tag["entity_id"] is None


def test_conflicts_and_label_only_rows(tmp_path):
    for extra in ("actor: exchange-2", "category: bridge"):
        result = load(tmp_path, ROW + ROW + f"  {extra}\n").lookup("ethereum", EVM, CAPTURE)
        assert result["status"] == "conflict" and result["entity_id"] is None
    result = load(tmp_path, ROW+ROW.replace("Reserve account", "USDC deposits")).lookup("ethereum", EVM, CAPTURE)
    assert result["label"] == result["entity_id"] == "exchange-1"
    no_actor = HEADER.replace("actor: exchange-1\n", "")
    tag = load(tmp_path, ROW, no_actor).lookup("ethereum", EVM, CAPTURE)
    assert tag["status"] == "matched" and tag["entity_id"] is None
    result = load(tmp_path, ROW+ROW.replace("Reserve account", "Other"), no_actor)
    assert result.lookup("ethereum", EVM, CAPTURE)["status"] == "conflict"


@pytest.mark.parametrize("bad", [
    {"expected_sha256": "1"*64}, {"trusted_sources": []}, {"trusted_sources": SOURCE},
    {"available_at": None}, {"available_at": "2026-12-18T00:00:00"},
])
def test_pinning_and_capture_required(tmp_path, bad):
    with pytest.raises(ValueError):
        load(tmp_path, **bad)


@pytest.mark.parametrize("rows", [ROW + "  label: Tampered\n", "!include some-local-file", "[]",
                                  ROW + "---\nother: pack\n", "- &one {label: Test}\n- *one"])
def test_no_aliases_includes_or_duplicate_keys(tmp_path, rows):
    with pytest.raises(ValueError):
        load(tmp_path, rows)
