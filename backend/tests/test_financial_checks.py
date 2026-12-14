import pytest
from app.engines.financial_checks import screen
from app.stage_a_schemas import checked
from experiments.minicheck_audit import prepare


FIELDS = {"technical.1d.entry": 2100, "technical.1d.sma_20": 2000,
          "technical.4h.entry": 2100, "technical.4h.sma_20": 2200,
          "market.change_24h_pct": -2.35, "technical.1d.rsi_14": 45}


@pytest.mark.parametrize("sentence", [
    "Daily reference entry is below SMA20.", "4h price is above its SMA20.",
    "Daily SMA20 is $2,200.", "Daily entry is 2100%.", "Daily RSI(14) is 54.",
    "24h price change is +2.35%.", "24h change: -0.0235%.", "24h price rose 2.35%.",
])
def test_conflicts_are_removed_before_reuse(sentence):
    text, reasons = screen(sentence + " Other evidence is mixed.", FIELDS, set(FIELDS))
    assert text == "[unverified] Other evidence is mixed." and reasons


@pytest.mark.parametrize("sentence", [
    "Daily reference entry is above SMA20.", "4h price is below its SMA20.",
    "Daily SMA20 is $2K.", "Daily entry is $2,100.", "Daily RSI(14) is 45.",
    "24h price change is −2.35%.", "24h price fell by 2.3%.",
    "If daily price is below SMA20, reassess.",
])
def test_valid_or_conditional_statement_survives(sentence):
    assert screen(sentence, FIELDS, set(FIELDS)) == (sentence, [])


def test_rejected_claim_cannot_supply_numbers_to_another_field():
    claim = dict(claim_text="Daily entry is $2100.", snapshot_field_paths=["technical.4h.entry"],
                 cited_values=["2100"], unit_or_window="4h")
    clean, diff = checked(dict(claims=[claim], argument="The reference is $2100."),
                          {"technical": {"4h": {"entry": 2100}}}, {}, financial=True)
    assert clean["claims"][0]["snapshot_field_paths"] == []
    assert "2100" not in clean["argument"]
    assert len(diff) == 2


def test_semantic_audit_includes_new_roles():
    review = dict(research={"thesis": "Weak trend."}, reconsider_if="A breakout.",
                  reviewers={"neutral": {"warning": "Funding increased."}},
                  evidence={"roles": {"risk_manager": [{"claim": "Momentum weakened."}]}})
    packet = prepare(dict(id=1, symbol="ETH", mode="paper", model="fixture", created_at="today",
                          facts={"as_of": "today", "headlines": []}, specialists={}, debate=[],
                          report={"risk_review": review}))
    assert set(packet["passages"]) == {"research.thesis", "manager.reconsider_if",
                                      "review.neutral.warning", "citation.risk_manager.0"}


def test_multiple_financial_errors_and_conditional_boundary():
    fields = {**FIELDS, "technical.1d.sma_50": 2000, "technical.1d.sma_200": 2200}
    sentence = "If momentum improves, daily price remains below SMA50 and daily SMA200 sits at $12."
    assert len(screen(sentence, fields, fields)[1]) == 2
    assert screen("We should check daily entry is $12.", fields, fields)[1]
    assert screen("24h change fell by 5.2%.", fields, fields)[1]
    fields["market.change_24h_pct"] = 0.001
    assert screen("24h change fell by 0.00%.", fields, fields)[1]
