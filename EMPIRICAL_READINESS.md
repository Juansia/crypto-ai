# Empirical readiness of the recommendation system
14 December 2026 · Two exploratory observation dates

The three research questions in Chapter 1 remain unchanged. The study can now quantify evidence loss and prepare independent assessments. The data do not yet establish that adding lending information improves model verdicts or that another analyst can reproduce a numeric score.

## RQ1   Can the inputs be verified?

| Acquisition | Market snapshots | Linked cases | Usable wallet reads | Exact historical replays | Both usable and exact |
|---|---:|---:|---:|---:|---:|
| 25 Nov, using later archived reconstruction | 5 | 25 | 25 | 20 | 20 |
| 14 Dec, first attempt | 5 | 15 | 8 | 7 | 4 |
| 14 Dec, AAVE and UNI retry | 2 | 10 | 10 | 0 | 0 |
| All attempts, before removing repeats | 12 | 50 | 43 | 27 | 24 |

**Distinct cases.** The 15 Ethereum transaction–owner pairs from November recur in December because the adapter draws on a bounded 2024 study. After deduplication by network, account and transaction, there are 35 cases, 28 with a usable reading and 22 with both a usable reading and exact state. Thus 22/35 (62.9%) meet both criteria, or 22/28 (78.6%) among usable cases. These are best available records across dates, not a success rate for a single live run. The count of wallet readings uses the live validator, which permits up to 30 seconds of clock skew. The verdict experiment applies a stricter cutoff.

| Reserve | Distinct | Usable | Exact among usable |
|---|---:|---:|---:|
| AAVE | 5 | 5 | 5 |
| ETH | 5 | 5 | 5 |
| HYPE | 10 | 7 | 7 |
| SOL | 10 | 6 | 0 |
| UNI | 5 | 5 | 5 |

**Why observations were lost.** AAVE and UNI timed out during initial discovery. The retry collected new snapshots after discovery with a 460-second limit. Thirteen December Ethereum replay attempts encountered HTTP 429. Five Solana cases lacked ordered historical obligation, reserve and oracle versions. Neither is evidence of a safe position. Three HYPE wallet reads lacked complete leverage histories. Four SOL reads failed the borrow consistency check. One other SOL reading was timestamped 0.251 seconds after the cutoff. The SOL packet remains in RQ1 and is excluded from RQ2. November discovery counts are unknown. December adapter counts are already subject to selection rules and cannot estimate raw chain event attrition.

**Source timing.** All nine eligible verdict snapshots contain the six fields sampled for this audit (spot price, daily entry, daily SMA20, daily ATR14, four-hour entry and annualized funding). November has 0/30 documented field-level source times. December has 20/24 at or before cutoff and 24/24 retrieval times. The four funding source times are unknown. Coverage reflects recording practices and cannot establish accuracy. This is a descriptive check selected after collection.

**Separate validation discrepancy.** A checksum-valid SOL packet in the older Stage B audit originally scored five usable, but the current validator accepts three. Two API borrow maps are empty despite positive debt in refreshed totals and finalized state. Keep the archived results separate. This check does not replace the November pilot readings. Validate the provider’s schema and reconcile reserve-level balances before changing the consistency rule.


## RQ2   What does lending evidence add?

Each row below is a fixed-rule verdict on the available snapshot. A verdict is distinct from the final Enter or Wait recommendation. Repeated attempts on the same asset and date contribute one observation.

| Asset | 25 Nov | 14 Dec |
|---|---|---|
| ETH | Reduce | Reduce |
| SOL | Reduce | Excluded by cutoff |
| HYPE | Reject | Reduce |
| AAVE | Reject | Reduce |
| UNI | Reduce | Reduce |

AAVE and HYPE changed, but both the market and wallet evidence changed across dates. These transitions cannot be attributed to lending information alone. HYPE had only two usable readings in December. The frozen rule reduces on incomplete coverage in the absence of a high-risk flag or an invalid plan.

**Available comparisons.** Four archived provider attempts on the five original cases produced no complete market-only versus lending-informed debate pair. There are zero independent reference verdicts. The four December packets have rule outputs only. No new external model call was made. The nine snapshots have no Approve predictions from the rule. Accuracy, severe-error differences and macro-F1 remain unestimated.

**Analysis plan for the next data collection.** Before observing additional outcomes, fix the asset list, sampling times, provider, model, settings, retry budget and exclusion criteria. Sample multiple UTC dates with the same five assets. Retain failed and incomplete attempts. Treat a retry as another attempt on its original case when evidence is identical. Keep a new cutoff under its own snapshot ID. Do not pool models or count retries as independent dates. The current pilot is exploratory and offers no basis for a confirmatory sample-size claim.

1. Primary comparison: run the two debate conditions on identical market facts, levels and role settings, varying only lending evidence. Report every observed paired verdict transition. Score only pairs with complete independent references. A failed secondary arm no longer discards a valid debate pair.
2. Secondary comparison: restrict the four-method comparison to cases with all four outputs and final references. Report the change in sample composition. Report severe Approve–Reject reversals separately from one-level differences.
3. Assess explanations using separate blinded claim packets from completed model calls. Report supported, contradicted, insufficient and pending counts. Keep masks and nonfactual claims separate. The decision form does not substitute for a claim audit.
4. For a single run spanning multiple dates, resample UTC dates as clusters, keeping assets and paired methods together. The evaluator suppresses single-date intervals. Two exploratory dates are insufficient for reliable inference. The separate rounds in this archive have not been pooled into a confidence interval.

## RQ3   How stable and reproducible is the final decision?

The five November packets were replayed under the pilot, proposed gate and risk-weighted policies. All 15 policy applications returned Wait. The proposed gate has no numeric score by design. All 45 risk-weighted sensitivity variants also returned Wait with the total withheld. Missing Stage A evidence and absent final historical reviews prevent scoring. This is an incomplete-input exercise, not evidence of stability under changing thresholds. Report decision changes separately for complete and withheld inputs. Exactly one completed review caps a score at 84.

The local analyst kit contains five inputs and an empty response sheet. It tests independent recovery of the action, withholding status and reason categories. Numeric agreement remains undefined until genuine scorable packets exist. The coordinator key and original outputs must stay hidden. Do not use this report as the analyst’s instructions.
