import pytest

from app.engines.verify import check, fact_values, gate

FACTS = {
    "market": {"price": 3412.5372, "market_cap": 411_800_000_000.0, "change_24h_pct": -5.21},
    "defi": {"tvl": 1_234_000_000.0},
    "technical": {"rsi_14": 45.3, "trend": "up", "sma_200": None},
    "perp": {"funding_rate_pct": 0.0125},
    "headlines": [{"title": "Banks commit $270 million to stablecoin venture"}],
}
VALUES = fact_values(FACTS)


def test_fact_values_collects_numbers_and_headline_figures():
    assert sorted(VALUES) == sorted(
        [3412.5372, 411_800_000_000.0, -5.21, 1_234_000_000.0, 45.3, 0.0125, 270e6])


@pytest.mark.parametrize("text", [
    "ETH trades at $3,412.54.",
    "ETH trades at $3,413, with RSI at 45.3.",
    "Price is roughly $3.4K and market cap $411.8B.",
    "TVL stands at 1.2 billion dollars.",
    "It fell 5.2% over the last 24h.",
    "The 24h change is -5.21%.",
    "Change (-5.2%) with funding at 0.0125%.",
    "RSI(14) is 45, below the 200-day average; MACD (12, 26, 9) is positive on SMA50.",
    "Price sits below the 20, 50, and 200-day simple moving averages.",   # a list of periods, from a live note
    "Below the 20 and 50-day averages, and the 20-, 50- or 200-day ones.",
    "1. Price is $3,413\n2. RSI is 45.3",
    "As an ERC-20 token on an L2, Aave v3 is unaffected.",
    "Banks are committing $270 million to a stablecoin venture.",
    "No figures here at all.",
])
def test_grounded_text_passes(text):
    assert check(text, VALUES) == (text, [])


@pytest.mark.parametrize("text, bad", [
    ("ETH trades at $3,500.", ["$3,500"]),
    ("ETH trades at about $3,400.", ["$3,400"]),             # trailing zeros are significant
    ("RSI is 85, which is overbought.", ["85"]),
    ("Market cap is $500B and price $3,413.", ["$500B"]),
    ("TVL is $1.2M.", ["$1.2M"]),                            # right digits, wrong scale
    ("The 24h change is -45.3%.", ["-45.3"]),                # 45.3 is a fact, but not a negative one
    ("Range of $3,100-3,413.", ["$3,100"]),
    ("Price target of $4,000 within 30 days.", ["$4,000"]),
    ("RSI is 85, 14 days after the peak.", ["85"]),          # a comma alone does not make a period list
    ("It fell to $3,500, 20 and 50 days ago.", ["$3,500"]),
    ("It fell to 3,500, 20 and 50 days ago.", ["3,500"]),
])
def test_invented_numbers_are_caught(text, bad):
    assert check(text, VALUES)[1] == bad


def test_check_redacts_only_the_invented_figure():
    text, bad = check("Price is $3,413 but could reach $9,999 soon.", VALUES)
    assert text == "Price is $3,413 but could reach [unverified] soon."
    assert bad == ["$9,999"]


def test_gate_walks_nested_response_and_leaves_non_strings_alone():
    response = {"analysis": "RSI is 85.", "stance": "bullish",
                "headlines": [{"index": 0, "score": 7, "note": "TVL is $1.2B"}]}
    clean, bad = gate(response, VALUES)
    assert clean == {"analysis": "RSI is [unverified].", "stance": "bullish",
                     "headlines": [{"index": 0, "score": 7, "note": "TVL is $1.2B"}]}
    assert bad == ["85"]


def test_indicator_names_with_unicode_hyphens_are_not_figures():
    # Seen live from gpt-oss-120b on Groq (2026-11-12): "SMA‑20" with a non-breaking hyphen (U+2011).
    text = "Price is below SMA‑20, SMA‐50 and SMA-200."
    assert check(text, []) == (text, [])


SNAPSHOT = {**FACTS, "technical": {"1d": {"rsi_14": 45.37}, "4h": {"rsi_14": 52.85}},
            "sentiment": {"fear_greed": 29}}
SNAPSHOT_VALUES = fact_values(SNAPSHOT)


@pytest.mark.parametrize("sentence", [
    "Daily RSI(14) is 45.4 and the 4-hour RSI is 52.85.",
    "RSI(14) at 45.37 on the daily chart; RSI on the four-hour timeframe is 52.8.",
    "The Fear & Greed Index is 29 (Fear).",
    "RSI is 52.85. Market cap stands at $411.8B.",
    "TVL is about 1.23 billion dollars. The 24-hour price change is -5.2%.",
    "If daily RSI is 29, the bullish case weakens.",  # a threshold, not a current reading
    "Daily RSI could fall to 29.",  # forecasts still go through the generic gate
    "Daily RSI is above 29, while the index reads 29.",
    "FDV to TVL is 29.",  # a ratio depends on both fields
    "The change in market cap is $1.2B.",
])
def test_metric_binding_preserves_correct_values_and_unbound_phrasing(sentence):
    assert check(sentence, SNAPSHOT_VALUES, evidence=SNAPSHOT) == (sentence, [])


@pytest.mark.parametrize("sentence,wrong", [
    ("Daily RSI(14) is 29 and Fear & Greed reads 45.37.", ["29", "45.37"]),
    ("On the 4h chart, RSI is 45.37.", ["45.37"]),
    ("RSI(14) on the daily chart sits at 52.85.", ["52.85"]),
    ("RSI(14) at 45.37 on the four-hour chart.", ["45.37"]),
    ("Fear and greed is 30.", ["30"]),  # adjacent integer is outside the reported precision
    ("Daily RSI is $45.37.", ["$45.37"]),
    ("Fear & Greed Index is 29%.", ["29"]),
    ("The 24h change is 5.21%.", ["5.21"]),
    ("The 24h change is -5.21 bps.", ["-5.21"]),
    ("TVL is $411.8B.", ["$411.8B"]),
    ("Market cap is $1.234B.", ["$1.234B"]),
])
def test_metric_binding_catches_wrong_labels_scopes_signs_and_units(sentence, wrong):
    assert gate({"report": [sentence]}, SNAPSHOT_VALUES, evidence=SNAPSHOT)[1] == wrong


def test_metric_binding_checks_original_field_even_if_value_occurs_in_headline():
    missing = {**SNAPSHOT, "technical": {"1d": {"rsi_14": None}, "4h": {"rsi_14": 52.85}},
               "headlines": [{"title": "Daily RSI is 29"}]}
    assert check("Daily RSI is 29.", fact_values(missing), evidence=missing)[1] == ["29"]
    assert check("Daily RSI is 29.", fact_values(missing))[1] == []


def test_decimal_boundary_sign_and_structural_numbers():
    assert check("Price $3,412.", VALUES)[1] == ["$3,412"]
    assert check("Price 3.41", [3.415])[1] == []
    assert check("Price 3.41", [3.41501])[1] == ["3.41"]
    assert check("SMA 20:−3.41, change=$-3.41", [3.41])[1] == ["−3.41", "$-3.41"]
    marker = "[kalshi.rate@2026-11-11T09:42:00Z]"
    assert check(marker, []) == (marker, [])
    assert fact_values({"timestamp": 123, "as_of": "2026-11-11", "text": marker, "price": 5}) == [5]


def test_lending_paths_survive_nested_gate():
    evidence = {"lending": {"linked_cases": 5}}
    assert gate({"rows": ["linked cases: 5"]}, [5], evidence=evidence, cited_paths=[])[1] == ["5"]
