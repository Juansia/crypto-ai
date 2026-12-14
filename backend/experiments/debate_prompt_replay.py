"""Compare debate prompt lengths on saved ETH notes without generating new answers."""
import argparse
import asyncio
import json
from pathlib import Path

import asyncpg

from app import config, pipeline

COHORT = Path(__file__).parent / "results" / "debate_outcomes_eth_inputs.json"


async def measure(note, profile, tokenizer):
    turns = json.loads(note["debate"])
    replies = iter([json.loads(note["specialists"]),
                    *[{"argument": turn[side]} for turn in turns for side in ("bull", "bear")],
                    json.loads(note["report"])])
    calls = characters = tokens = 0

    async def replay(system, user, required):
        nonlocal calls, characters, tokens
        calls += 1
        for text in (system, user):
            characters += len(text)
            if tokenizer is not None:
                tokens += len(tokenizer.encode(text, add_special_tokens=False).ids)
        return next(replies)

    async for _ in pipeline.run_debate(replay, json.loads(note["facts"]), note["question"], profile=profile, legacy_replay=True):
        pass
    return calls, characters, tokens


async def run(cohort, vocab):
    tokenizer = None
    if vocab:
        from tokenizers import BertWordPieceTokenizer
        tokenizer = BertWordPieceTokenizer(str(vocab), lowercase=True)
    archive = json.loads(cohort.read_text(encoding="utf-8"))
    expected = {r["id"]: (r["snapshot"], r["model"]) for r in archive["records"] if r["mode"] == "debate"}
    conn = await asyncpg.connect(config.DATABASE_URL, timeout=10)
    try:
        notes = await conn.fetch("SELECT id, question, facts, facts->>'as_of' AS snapshot, model, specialists, debate, report "
                                 "FROM analyses WHERE id=ANY($1::int[]) AND symbol=$2 AND mode='debate' ORDER BY id",
                                 list(expected), archive["symbol"])
    finally:
        await conn.close()
    if not notes or {n["id"]: (n["snapshot"], n["model"]) for n in notes} != expected:
        raise ValueError("The cohort needs its original saved debate records in the local database.")
    results = {}
    # These archives have no research lead or risk reviewers to replay.
    for profile in pipeline.SIX_CALL_PROFILES:
        counts = [await measure(note, profile, tokenizer) for note in notes]
        calls, chars, tokens = map(sum, zip(*counts))
        results[profile] = {"calls": calls, "input_characters": chars, "input_wordpieces": tokens if tokenizer else None}
    return {"notes": len(notes), "vocabulary": str(vocab) if vocab else None, "profiles": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", type=Path, default=COHORT)
    parser.add_argument("--vocab", type=Path, help="Optional BERT WordPiece vocab.txt (requires tokenizers)")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.cohort, args.vocab)), indent=2))
