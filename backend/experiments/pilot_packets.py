"""Prepare review materials from a frozen pilot. Only give reviewers the relevant packet directory."""
import argparse
import csv
import json
from pathlib import Path
from uuid import uuid4

from app import entry
from experiments.five_coin_pilot import COINS, save


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare(root):
    out = root / "review_materials"
    out.mkdir(exist_ok=False)
    code_key, summary = {}, []
    for symbol in COINS:
        folder = root / "observations" / symbol
        snap = load(folder / "snapshot.json").get("data", {})
        selected = load(folder / "lending.json").get("data", {})
        cases = selected.get("cases", [])
        wallets = load(folder / "wallets.json").get("data", []) if (folder / "wallets.json").exists() else []
        cohort = entry.freeze(symbol, cases) if len(cases) == entry.SIZE else None
        daily = snap.get("technical", {}).get("1d", {})
        market = {"levels": {k: daily.get(v) for k, v in [
            ("reference_entry", "entry"), ("stop_loss", "stop_loss"), ("take_profit", "take_profit")]}}
        for profile in ("combined", "economy"):
            note = load(folder / (profile + ".json"))
            if note["status"] != "ok":
                continue
            report = dict(note["events"])["synthesis"]
            code = uuid4().hex[:12]
            code_key[code] = {"symbol": symbol, "profile": profile}
            save(out / "claim_review" / (code + ".json"), {
                "note_id": code, "question": note["question"], "facts": snap,
                "text": {k: report[k] for k in ("bull_case", "bear_case", "answer", "risk_notes")}})
            if profile == "economy":
                market["trade_decision"] = report["trade_decision"]
                market["paper_plan"] = report["paper_plan"]
        result = entry.decision(market, cases, wallets)
        save(out / "coordinator_only" / (symbol + ".json"), result)
        save(out / "replay" / (symbol + ".json"), {"symbol": symbol, "snapshot_time": snap.get("as_of"),
             "market_verdict": market.get("trade_decision"), "levels": market.get("paper_plan") or market["levels"],
             "cases": [{k: c.get(k) for k in ("case_id", "account", "tx_hash", "asset_contract",
                        "event_time", "pre_state_exact", "review_final")} for c in cases],
             "wallets": [{k: w.get(k) for k in ("case_id", "account", "usable", "level", "debt_free")} for w in wallets]})
        summary.append({"symbol": symbol, "cases": len(cases), "accounts": len({c["account"] for c in cases}),
            "usable_wallets": result["usable_wallets"], "exact_positions": sum(c.get("pre_state_exact") is True for c in cases),
            "final_reviews": sum(c.get("review_final") is True for c in cases), "eligible_cases": result["reviewed_cases"],
            "decision": result["decision"], "score": result["score"], "missing": result["missing"],
            "archive_supplements": sum(bool(c.get("archived_at")) for c in cases), "cohort": cohort})
    save(out / "coordinator_only" / "claim_key.json", code_key)
    save(root / "pilot_summary.json", summary)
    with (out / "replay" / "response.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["coin", "A_points", "B_points", "C_points", "score_or_withheld", "decision", "reasons"])
        writer.writerows([[s, "", "", "", "", "", ""] for s in COINS])
    if code_key:
        with (out / "claim_review" / "response.csv").open("w", newline="", encoding="utf-8") as file:
            csv.writer(file).writerow(["note_id", "claim_text", "supported_contradicted_or_insufficient", "snapshot_field", "rationale"])
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    prepare(parser.parse_args().root)
