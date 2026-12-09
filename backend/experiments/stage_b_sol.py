"""Retain both sources for offline comparison. API refresh time is not slot-pinned."""
from app import stage_b_sol as sol
from app.stage_a_artifacts import now


async def collect_sol(http,cases):
    rows = []
    for case in cases:
        started = now()
        packet = await sol.observe(http,case)
        rows.append(dict(case_id=case["case_id"],selection_tx=case["tx_hash"],started=started,ended=now(),**packet))
    return rows


def summarize(rows):
    results = [sol.assess(row) for row in rows]
    usable = sum(r["usable"] for r in results)
    return dict(wallets=len(rows),usable=usable,results=results,
                wallet_points=6*sum(r["level"]=="low" or r["debt_free"] for r in results)
                if usable==len(rows)==5 else None)
