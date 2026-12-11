import csv

import pytest

from app import entry, entry_hype, onchain
from experiments.cryo_discovery import audit


@pytest.mark.parametrize("symbol,chain,pool", [("ETH", 1, onchain.AAVE_POOL), ("HYPE", 999, entry_hype.POOL)])
def test_cryo_funnel(tmp_path, symbol, chain, pool):
    network, protocol, reserve = entry.ROUTES[symbol]
    path = tmp_path / "logs.csv"
    rows = []
    for index, owner in enumerate([1, 2, 3, 4, 5, 6, 6, 7]):
        rows.append(dict(chain_id=chain, block_number=100, log_index=index, address=pool,
                         transaction_hash=f"0x{index:064x}", topic0=next(iter(onchain.EVENTS)),
                         topic1=onchain._topic(reserve), topic2=f"0x{owner:064x}"))
    rows[-1]["topic1"] = "0x" + "0" * 64
    rows += [rows[1].copy(), {**rows[1], "log_index": 8, "topic0": ""}]

    def dump():
        with path.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    dump()
    cases = [dict(network=network, protocol=protocol, asset_contract=reserve, block=100,
                  account=f"0x{6:040x}", tx_hash=rows[6]["transaction_hash"])]
    result = audit(symbol, path, 100, 100, cases)
    assert [result[k] for k in ("input_rows", "duplicate_rows", "other_logs", "found",
                                "excluded", "selected", "linked")] == [10, 1, 1, 8, 3, 5, 1]
    assert result["exclusion_reasons"] == {"other_reserve": 1, "repeat_account": 1, "cohort_limit": 1}
    assert result["cases"][0]["linked"]
    with pytest.raises(ValueError, match="outside"):
        audit(symbol, path, 0, 99, cases)
    rows[-2]["transaction_hash"] = rows[-1]["topic1"]
    dump()
    with pytest.raises(ValueError, match="Conflicting"):
        audit(symbol, path, 100, 100, cases)
