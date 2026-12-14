# Stage A grading for seven-day paper longs

## Zones v3 (website default)

The 50 points consist of a starting point, 20 for the risk manager, 16 for the four specialist views, 5 for daily trend and 8 for support and resistance. The daily trend uses the v2 formula below with 5 replacing 13. Reject still blocks entry. The overall threshold remains 80. These are experimental design choices. The zones and weights have no demonstrated predictive accuracy.

**Weight rationale and sensitivity.** Equal steps of 0, 2 and 4 give neutral views the midpoint and treat each specialist equally. The manager uses the same midpoint convention at 0, 10 and 20. Its maximum exceeds the combined 16 specialist points because it integrates risk across views. The five-point trend cap limits overlap with the technical specialist and leaves eight points for observed zone behavior. The constant one point makes the complete scale run from 1 to 50. Missing data still yields a null score. The offset effectively lowers the required contribution from the other components by one point.

In the synthetic boundary test in `backend/tests/test_price_zones.py`, the risk_v4 components are 50 + 15 + 15. Reducing approval credit from 20 to 19 alone moves the total from 80 (ENTER) to 79 (WAIT). This demonstrates sensitivity at the threshold. It does not estimate how often that happens in the pilot.

**Market data.** Use the latest Hyperliquid hourly candle price for proximity. It may differ from the CoinPaprika quote and the daily reference entry. Only closed candles can establish swings or confirm price action. The displayed timestamp is the hourly feed retrieval time. A cached debate can be older than the Markets view.

**Zones.** Search up to 168 hourly, 84 four-hour and 60 daily closed candles. A swing must strictly exceed both neighboring highs on each side or fall below both neighboring lows. Group prices within the smaller of 0.25 four-hour ATR and 0.8% of the last hourly close. Keep higher-timeframe swings and clusters with multiple observations. Multiple timeframes may capture the same move. Expand narrow groups into bands, trimming overlaps at the midpoint. A zone becomes eligible for confirmation only after its latest pivot is known.

The last settled side outside a band determines its role. A swing low above price can become resistance, and a swing high below price can become support. Discard bands that switch sides more than twice in the available hourly window after confirmation. Show up to three nearby bands per side. Keep the 30-day extremes separately for context.

**Scoring.** Near means within the smaller of 0.35 four-hour ATR and 1.2% of the hourly quote. A live move below support earns 0 pending confirmation. A live move above resistance earns 2. A closed move through support earns 0. Nearby resistance earns 1 and takes precedence over a bullish signal. A close through the whole resistance band in the last three completed hours earns 6 if subsequent closes remain above it. A later successful retest earns 8. A bullish hourly candle that touches established support from above and closes back above earns 7. These positive confirmations must still be within three proximity distances of the upper edge. Testing support earns 5. Otherwise award 4. Withhold v3 when hourly evidence or usable zones are unavailable.

Use the replay instructions below with a v3 download. Saved bands and the last four completed hourly bars allow the score to be recomputed. Rebuilding the original pivot search independently would also require the historical candle feeds. The API accepts policy_version=zones_v3. Earlier scoring policies remain selectable, but new debates can see the new zone evidence. Keep historical comparisons separate.

## Graded v2 (previous website default)

Graded v2 uses the formula below. Ask now displays v3 on its own debate, which may use a different question and snapshot. Pilot v1 remains available for the original experiment. Existing records and the separate risk-gate policy retain their definitions. The API defaults to Pilot v1 for older clients. Send `policy_version=graded_v2` for the v2 policy.

## What the sources establish

[Barebone AI's developer description](https://apps.apple.com/gb/app/barebone-ai-stock-research/id6737490098) describes four dimensions of company quality covering growth, business quality, financial health and valuation. I could not verify a published formula assigning 1–50 crypto points. Those company measures do not map directly to these tokens.

[TradingView Technical Ratings](https://www.tradingview.com/support/solutions/43000614331-technical-ratings/) documents combining directional indicator votes into a numerical rating. That provides a precedent for aggregating signals. The [OECD/JRC handbook](https://doi.org/10.1787/9789264043466-en) discusses normalization, weighting and sensitivity checks for composite indicators.

The following weights, bounds and entry rule are project design choices. None of these sources validates them for crypto returns.

## Reproduce the grade

| Input | Points | Reason |
|---|---:|---|
| Scale minimum | 1 | Gives the weakest complete setup a score of 1 |
| Risk manager | 0 reject, 10 reduce, 20 approve | Gives the final debate judgment the largest individual weight |
| Macro, technical, on-chain and sentiment | Each 0 bearish, 2 neutral, 4 bullish | Treats the four perspectives equally |
| Daily trend | 0–13 | Measures how far price is above or below its recent average in units of volatility |

Use the daily reference entry P, 20-day simple moving average M and 14-day average true range R from the same snapshot. Clamp (P − M) / R to [−2, 2], calling the result z. Trend points equal floor(13 × (z + 2) / 4 + 0.5). The cap limits the influence of extreme moves. A higher trend score assumes continuation and may overrate extended rallies. At the average the trend earns 7 points.

Add all components. For example, approval, two bullish views, two neutral views and price at the average give 1 + 20 + 12 + 7 = **40/50**. Five qualifying wallets and three qualifying reviews give 40 + 30 + 12 = **82/100**. This constructed example would enter if all required inputs are valid.

A rejection always blocks entry, even at 80. Reduce retains the existing reduced allocation. Stages B and C still contribute up to 30 and 20. The total needs valid levels, five usable wallet readings and at least one exact position with a final review. Missing grade inputs withhold the grade. A complete Stage A grade can still be displayed when the overall score is withheld.

Use **Download run for replay**. The JSON includes the policy, grade inputs and component points. From the backend directory, recompute a downloaded run with Python.

```python
import json
from pathlib import Path
from app.entry import decision

run = json.loads(Path("run.json").read_text(encoding="utf-8"))
r = run["result"]
replayed = decision(run["market"], r["cases"], run["wallets"] or [], r["policy_version"])
for key in ("market_points", "wallet_points", "coverage_points", "score", "decision"):
    assert replayed[key] == r[key]
```

## Validation before thesis use

The grade measures directional support. It has no calibrated probability interpretation. The manager sees the specialists and the technical specialist sees market prices, so these inputs overlap. The four roles also share a model. A one-point difference has no demonstrated economic significance.

Keep v2 exploratory. Freeze the formula before collecting new observations. Compare both policies on identical dated snapshots, debates, wallets and reviews across all five coins. Report missing scores separately, grade distributions, decision changes and seven-day simulated outcomes after explicit costs. Use later dates for evaluation and account for overlapping seven-day windows. Check sensitivity to manager weight, the trend cap and the 80-point threshold. Include an ablation without the trend component to assess double counting. Never infer missing historical specialist views from the final verdict.

## Retrospective check on 7 December 2026

A read-only recalculation used the saved specialist stances, verdict and daily indicators of 39 local analysis records with a trade decision. These include 26 ETH, 12 SOL and one AAVE record. HYPE and UNI have no observations here. Records may share snapshots or come from development runs. This checks arithmetic and distribution only.

| Original verdict | Records | Distinct v2 scores observed |
|---|---:|---|
| Reject | 13 | 1, 3, 7 |
| Reduce | 24 | 11, 13, 15, 17, 18, 22 |
| Approve | 2 | 21, 23 |

There were 11 distinct grades. Even the highest would reach only 73 with perfect B and C. No record could clear the inherited 80 threshold under v2. This is a material change in selectivity. Evaluate that threshold prospectively before adopting it as a research standard. The software tests demonstrate mathematical reachability of every integer, not its frequency in practice.
