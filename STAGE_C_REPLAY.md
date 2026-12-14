# Stage C transaction reconstruction

1. Choose a coin under Paper trade and select **Inspect lending cases**.
2. When five distinct accounts are available, select **Reconstruct five transactions**. For an existing cohort, save its ID if you want to return to it.
3. Expand each account. Check the transaction index, evidence and any missing data. The detailed evidence section includes the underlying records.
4. Complete the independent reviews and resolve disagreements. Run analysis again to score the saved cases with fresh market and wallet readings.

Reconstruction is available under every policy. Changed evidence creates a separate review set. Identical evidence can reopen an existing set. Scoring rules are unchanged. A successful replay alone earns no review points. Legacy policies still accept researcher-supplied positions under their original rules. The proposed risk gate requires exact replay evidence and final risk reviews for all five cases.

## Independent reviewer agreement

Have two people review the same frozen cases separately. After both submit, open **Agreement and adjudication**. Download the JSON report to retain the round ID, number of paired cases, original matches, disagreements, label matrix, Cohen’s kappa and nominal Krippendorff’s alpha. Adjudication changes final labels only. The local reviewer links identify roles by convention. Use separate Argilla accounts and restricted workspaces for account-level separation.

Each case contributes equally. In a five-case round, one changed match moves raw agreement by 20 percentage points. Kappa uses each reviewer’s label frequencies. Alpha uses pooled label frequencies with a finite-sample correction via [fast-krippendorff](https://github.com/pln-fing-udelar/fast-krippendorff). When both reviewers use a single identical category throughout, raw agreement is 100% and both chance-adjusted coefficients are undefined. Agreement measures consistency and adds no trading points.

### Optional Argilla 2.8 workflow

From `backend`, prepare the archived pilot for independent review with:

```powershell
python -m experiments.stage_c_review prepare-review experiments/results/stage_c_v1 experiments/results/stage_c_review_ready
```

`review_index.json` lists the linked, exact, prepared and deferred counts for each cohort. Each prepared asset folder contains the frozen review manifest and an `argilla.json` file for both reviewers. Use that folder in the import step below. Mixed cohorts are exported in full so both reviewers cover the original round. Only cohorts with zero exact cases are deferred. Initial agreement in RQ2 covers usable exact cases. Finalized counts require a completed round.

Run commands from the backend directory. Replace the example symbol, cohort ID, timestamp, workspace names and reviewer IDs. Use the project Python environment for stage_c_review. Use a separate Python environment with `pip install argilla==2.8.0` for argilla_review and configure ARGILLA_API_URL and ARGILLA_API_KEY for your server.

1. Export a reconstructed risk-codebook cohort with `python -m experiments.stage_c_review export ETH COHORT_ID 2026-12-10T00:00:00Z review`.
2. Give each reviewer access to their own workspace. The create command uploads the frozen evidence to your configured server. Run `python -m experiments.argilla_review create workspace-a review-a review/argilla.json` and repeat with workspace-b and review-b.
3. After submission, download each dataset with `python -m experiments.argilla_review download workspace-a review-a alice.json` and repeat for workspace-b, review-b and bob.json.
4. Import with `python -m experiments.stage_c_review import review A alice.json status-a --argilla-user ALICE_USER_ID` and `python -m experiments.stage_c_review import review B bob.json status-b --argilla-user BOB_USER_ID`. Use the accounts’ actual Argilla user IDs. The importer checks the frozen evidence, complete submissions and distinct identities.
5. Open `status-b/agreement.json` or use the website to review disagreements. Keep the downloaded responses private to the review team.

## Ethereum and HyperEVM

Stage C checks the chain, successful receipt, linked pool event and canonical transaction index. It requests positions immediately before and after execution with eth_callMany, with indexed debug_traceCall as a fallback. A reserve balance change must match a nonzero receipt transfer delta for a participant or direct counterparty. The witness verifies the transaction boundary. It may be a different address from the borrower. The health boundary uses the full integer value even when the displayed number rounds to 1.0000.

Configure AAVE_PRESTATE_RPC_URL or the HyperEVM RPC used by the project if the default provider lacks historical calls. Missing data or inconsistent ordering leaves replay unverified.

### Optional Foundry and storage checks

The panel supplies a [Foundry cast run](https://getfoundry.sh/cast/reference/run/) command for each EVM transaction. Run it locally with ETH_RPC_URL pointing to the correct chain. Avoid quick mode because it can skip earlier transactions in the block. The website does not execute shell commands.

For compiler storage metadata, build the trusted implementation source with the original compiler settings and `forge build --extra-output storageLayout`. Set STAGE_C_LAYOUT_DIR on the backend to a local directory of Foundry JSON artifacts named after the runtime Keccak hash, including the 0x prefix and .json extension. Restart the API and reconstruct again. Stage C reads the EIP-1967 implementation slot and runtime code at block end. It attaches layout fields only when the artifact runtime matches byte for byte. A same-block upgrade can change that implementation. Layout metadata provides context and never establishes an exact position by itself.

## Solana

Following the [DeRisk Kamino parser](https://github.com/CarmineOptions/derisk-solana), Stage C examines outer and inner instructions in execution order. It checks the frozen owner, reserve, obligation and finalized signature order. Raw instruction arguments can use different units or special values. The separate wrapped SOL vault reconciliation compares parsed transfers with the whole transaction's balance change in lamports. Several accounts can contribute.

Finalized order and matching transfers cannot establish a historical obligation valuation. Without ordered obligation, reserve and oracle versions, Stage C leaves that position unverified. This can prevent a recommendation.

Run the focused tests from backend with `python -m pytest tests/test_transaction_reconstruction.py tests/test_coin_entry.py`.

## Offline sensitivity

Run the following commands from the backend directory, replacing the paths with a matching pilot and replay.

```
python -m experiments.stage_c_policy_replay export PILOT REPLAY.json risk_v4 OUT/packet.json
python -m experiments.stage_c_policy_replay run OUT/packet.json OUT/sensitivity.json
```

The named results reproduce each policy with its original defaults. Pilot v1 needs at least one completed exact review. Risk v4 normally requires five. The experimental grid recomputes the selected policy at minimums of one, three and five. Each completed review keeps its original point cap. Unreviewed cases earn no credit. Proposed v1 has no numerical threshold. The grid additionally requires approval and vetoes high wallet risk, recorded liquidation and finalized distress or unresolved-risk labels across policies. These extra restrictions can make a pilot variant differ from its original named result even at the same threshold. Missing historical zones or specialist views remain missing.

Review packets and analytical reports are immutable. The queue, finalized cases and agreement files are replaceable status snapshots. Use one status directory per cohort.

### Interpreting partial coverage

For risk_v4, lowering the minimum changes eligibility only. Each verified and reviewed case can contribute up to four points. The unreviewed share remains unearned because extrapolating from a single case would assign the same potential credit as a complete cohort. With 50 market and 30 wallet points available, the ceiling is 80 + 4r for r completed reviews. Exactly one review caps the score at 84, making the 85 threshold infeasible even with perfect evidence elsewhere. A minimum of one still permits two or more reviews. Treat a structurally unreachable threshold separately from a safety veto when interpreting WAIT counts.

The proposed_v1 gate and the sensitivity grid also veto health factors below 1.1, historical positions at or below the liquidation boundary, and finalized INSUFFICIENT labels. Proposed_v1 additionally vetoes elevated wallet risk. A missing input does not hide an observed veto. The adjudication reason is the written justification for an unresolved-risk decision.
