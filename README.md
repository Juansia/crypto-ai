# Crypto AI

[Stage B wallet analysis and scoring](STAGE_B_WALLET.md)

[Stage C transaction reconstruction](STAGE_C_REPLAY.md)

A research website for seven-day simulated long positions in ETH, SOL, HYPE, AAVE and UNI. No real orders are placed.

## Run locally

Install Docker Compose, Python 3.10 or newer and a current Node.js LTS. Copy .env.example to .env and enter a provider key and supported model. Keep credentials local. The Compose database credentials are for local development only.

From the repository root run these commands in PowerShell.

```powershell
docker compose up -d
cd backend
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m uvicorn app.main:app
```

In a second terminal run `cd frontend`, `npm ci`, then `npm run dev`. Open http://localhost:5173.

## Workflow

Ask runs a two-round market debate. Full risk review adds a research lead, three risk opinions and citation checks. The roles share one model. Economy uses fewer requests. Provider fees may apply.

Paper trade combines market analysis, five lending account checks and historical transaction reviews. Missing evidence can withhold a score or produce WAIT. See [Stage A grading](STAGE_A_GRADING.md). Scores are experimental and do not measure the probability of profit.

This source snapshot excludes private labels, historical runs, local model weights, credentials and thesis documents. Archive-dependent experiments and some tests need separate datasets and provider access. Start with the offline checks below from backend.

```powershell
.venv/Scripts/python -m pytest tests/test_financial_checks.py tests/test_risk_review.py tests/test_price_zones.py
```



![Paper entry, claim verification and independent evaluation](figures/thesis-system-architecture.svg)

Paper entry now reads the selected lending cohort before the debate. Stage A receives counts of linked cases, usable and high-risk wallets, exact historical positions, documented distress and rule-derived leverage flags. Unknown counts stay null. The saved snapshot retains the case IDs, transactions, available read times and block references underlying those counts. Independent intent labels remain reserved for historical review. Full risk reviewers and the manager must cite a checked lending field when a cohort exists. The claim verifier binds explicitly worded counts to the corresponding field even if an unrelated market value happens to match. These checks cover the supported wording and leave interpretation for independent review.

#### Paired evaluation of the paper verdict

The supplementary experiment compares four verdicts for each frozen coin and cutoff. A deterministic baseline rejects an invalid daily bracket or an observed high-risk wallet, reduces exposure with incomplete wallet coverage or a missing daily SMA20, and otherwise approves only above SMA20. A single model assesses the combined facts in one role. Two full debates use the same market observation and model, one with lending evidence and one without. All arms use the same three verdicts and invalid-plan gate. The evaluand is agreement with analysts on a seven-day paper decision. Realized returns are evaluated separately by `experiments.debate_outcomes`.

Run from `backend`. Supply a fresh output directory for each preparation or prediction run. Repeat `--pilot` to include multiple dates, or pass saved fused Stage A artifacts with `--snapshot PATH`. For an archived pilot the joint cutoff is the latest completed input capture. The snapshot retains its original market timestamp.

```powershell
python -m experiments.debate_risk_eval prepare study --pilot experiments/results/five_coin_pilot_01
python -m experiments.debate_risk_eval predict study study/rules --rules-only
python -m experiments.debate_risk_eval predict study study/all-arms
python -m experiments.debate_risk_eval submit study A reviewer-a.json
python -m experiments.debate_risk_eval submit study B reviewer-b.json
python -m experiments.debate_risk_eval report study study/all-arms
```

The all-arms prediction uses the configured provider for 21 logical calls per observation before retries. Give each analyst only `review.json` and a copy of `submission-template.json`. Each records a distinct reviewer identity, a verdict and an evidence-based reason for every case. Resolve disagreements with `adjudicate study CASE_ID LABEL "reason" "adjudicator"`. The report exposes completion by arm and computes accuracy differences over cases with all four predictions and a finalized reference. Successful model arms also export checked manager passages to `claim-review/` and matching blank forms to `claim-forms/` for the existing `experiments.stage_a_claims import` workflow.

##### November pilot results

The five frozen observations came from one collection window. The rules-only replay gave two rejections and three reductions. The December 11, 2026 Z.AI runs completed three single-LLM verdicts across two model versions.

| Coin | Rules | Single LLM with lending evidence | Market-only debate | Debate with lending evidence |
| --- | --- | --- | --- | --- |
| ETH | Reduce | — | — | — |
| SOL | Reduce | — | — | — |
| HYPE | Reject | Reduce (GLM-4.7-Flash) | — | — |
| AAVE | Reject | Reduce (GLM-4.5-Flash) | — | — |
| UNI | Reduce | Reject (GLM-4.7-Flash) | — | — |

A dash denotes a missing verdict. Z.AI returned repeated HTTP 429 responses with code `1305` (temporary overload), and the 4.7 Flash run also encountered connection failures. Zero cases completed both debate arms on the same model, so the effect of adding lending evidence to the debate remains unmeasured. Independent paper-verdict labels are still pending. [Z.AI error reference](https://docs.z.ai/api-reference/api-code)

The earlier market-only ETH archive contains 21 notes. Each model group covers two entry dates. All 15 simulated entries that filled lost money under the recorded five-basis-point fee per side.

The intent study also scores a deterministic transaction-rule baseline alongside the fitted M1–M4 and shuffled-history models on the same held-out cases. On the provisional single-AI reference, 40 test cases from 33 accounts yielded macro-F1 of 0.516 for rules and 0.937 for M3 (regularized logistic regression with unordered history features). This comparison uses the archived label-sheet evidence. Independent adjudicated intent evaluation retains its exact-state eligibility requirements.

#### Hallucination checks in evidence version 2

Full risk review adds local financial checks inspired by [FinVerify](https://github.com/FinVerify/Finverify) to the existing Instructor validation step. The code checks explicit daily and four-hour entry, stop, target, SMA20, ATR and RSI statements against cited fields. It checks direct entry versus SMA20 comparisons and selected 24-hour change expressions for direction, scale and units. Rejected claims cannot supply numbers to the same role’s narrative. Each role is checked before its output is reused. The original raw text stays in the local audit record.

Open **Why content was masked** to inspect flags by role. History reports masked passages separately from figures removed by the later number check. Counts can include the same underlying mistake in both a claim and its narrative. They measure interventions, not factual accuracy. Unrecognized phrasing, forecasts, source errors and qualitative interpretations can escape detection. The original Economy profile retains its previous checks for comparison.

The optional [MiniCheck](https://github.com/Liyan06/MiniCheck) offline audit now covers the research lead, risk reviewers, manager explanations and surviving cited claims. Run python -m experiments.minicheck_audit --help from backend. Keep these scores separate from the trading grade and compare review flags with human labels before reporting accuracy.

Open **Check agent sources** under Risk review in Ask or Paper trade. Each role lists claims with matching snapshot citations. Expand a role to inspect the original field, value, provider, unit, observation window and available source time. Unknown timestamps stay unknown. Shared fields are counted once across role outputs. A matching citation does not prove the interpretation or the quality of the underlying feed.

This adaptation uses the existing [Instructor](https://github.com/567-labs/instructor) validation pipeline, draws on [FinRobot](https://github.com/AI4Finance-Foundation/FinRobot) for separating computation from interpretation, and follows the sourced debate presentation in [Quorum](https://github.com/sidnov6/quorum-investment-committee). Python compares the daily and four-hour reference entries with each frame’s own SMA20 when available. Rebuttals receive opening citation paths. The manager receives the review paths and counts of passages masked during citation checks. Those counts differ from the older History metric, which counts figures caught by the subsequent narrative check.

The paper replay includes this record under `market.risk_review.evidence`. Use its version to distinguish these prompts from earlier full reviews. A role with no surviving citations is shown explicitly. The evidence display supplies no additional points. Older saved reports remain readable without the panel.

Ask and Paper trade start with **Full risk review**. Open **Research lead and three risk opinions** in a completed report to inspect the reasoning. Choose **Economy** for the original six-call workflow. Ask can add a topic check, retries can add calls and cached results can skip generation.

The design draws on the [TradingAgents paper](https://arxiv.org/abs/2412.20138) and its [risk assessment guidance](https://github.com/TauricResearch/TradingAgents/blob/647ae8b7dde9571767a466cae08fe4290ef58f22/specs/skills/risk-assessment/SKILL.md). This project implements the roles locally using the configured model and the same five-coin snapshot. No TradingAgents installation or brokerage connection is required.

1. One specialist request supplies four views. Bull and bear each give an opening and a rebuttal.
2. A research lead identifies the strongest case, remaining uncertainty and what would invalidate the thesis.
3. Aggressive, conservative and neutral reviewers each receive the same proposal without seeing each other's answers. Each gives a recommendation, rationale and warning.
4. The final manager resolves disagreement and states what would change the decision. These roles share one model and can make correlated errors. Their opinions add no points. The existing grading, position sizing and Stage B/C checks still apply.

The full workflow uses ten logical calls. The lead, each reviewer and the final manager must supply at least one claim with a usable snapshot citation. Matching a cited value does not establish that the interpretation is correct. Missing review evidence stops synthesis. Invalid daily levels block approval.

For reproducibility, pass `profile=trading_agents` explicitly to `/api/analyze` or `/api/entry/{symbol}`. Direct API calls keep the historical defaults when the parameter is omitted. The synthesis stores `debate_profile` and `risk_review`. Record both the debate profile and scoring policy when comparing decisions. The six-call historical replay has no archived reviewer responses and remains separate.

## Experiment audits

The RQ1 runners replay each supplemental snapshot using only records available before its decision cutoff. Audit records include both evidence hashes and counts of excluded records. In the single benchmark, inspect `cutoff_audits/SYMBOL.json`. Series runs embed `cutoff_audit` in each successful enriched input's run record. Batch summaries report usable pairs separately for verdicts, provider tokens and human claim support.

From `backend`, use `python -m experiments.debate_outcomes --inputs ARCHIVE.json` with a schema-1 decision and candle archive. Results include cash and always-approve comparisons, acceptance among evaluable candidates, simulated fills, opening gaps and exclusions.
