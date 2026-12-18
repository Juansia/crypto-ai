# Stage C transaction reconstruction

1. Choose a coin under Paper trade and select **Inspect lending cases**.
2. When five distinct accounts are available, select **Reconstruct five transactions**. For an existing cohort, save its ID if you want to return to it.
3. Expand each account. Check the transaction index, evidence and any missing data. The detailed evidence section includes the underlying records.
4. Complete the independent reviews and resolve disagreements. Run analysis again to score the saved cases with fresh market and wallet readings.

Reconstruction is available under every policy. Changed evidence creates a separate review set. Identical evidence can reopen an existing set. Scoring rules are unchanged. A successful replay alone earns no review points. Legacy policies still accept researcher-supplied positions under their original rules. The proposed risk gate requires exact replay evidence and final risk reviews for all five cases.

## Transfer evidence

For a new observation, select **Reconstruct five transactions**. Expand a case to compare the account movements with the **Balance check**. Reviewers see the same transfer evidence. Select **Download Stage C replay** before leaving the page. The file contains addresses and transaction identifiers. Keep it with the coordinator. The same format is available from `python -m experiments.stage_c_replay`. The server records the completion time and hashes the contents. Reopening a cohort does not create a new completion time.

A supplier may deposit funds on behalf of another account. Stage C records the supplier, the account and the address used to check transaction order separately.

| Question | Evidence and scope |
|---|---|
| Which position changed? | Historical lending position for the account at the transaction boundary, when verified. |
| Who participated? | [Pool event fields](https://github.com/aave-dao/aave-v3-origin/blob/8305565ae342f1773c42cd2e4593f175fe5968a0/src/contracts/interfaces/IPool.sol) name a supplier, borrow initiator, withdrawal recipient, repayer or liquidator. The account may differ. Repayments record whether aTokens were used. |
| Which tokens moved? | `account_transfers_v1` retains direct reserve-token transfers involving the selected account inside that receipt. Amounts are exact decimal strings in reserve base units. Fields follow [Ethereum ETL](https://github.com/blockchain-etl/ethereum-etl/blob/develop/ethereumetl/mappers/token_transfer_mapper.py). |
| What confirms transaction order? | The indexed balance check may use a different address. When both ledgers record a shared transfer, its direction, amount, position and log index must agree. |
| What does the Solana record cover? | `solana_vault_v1` separates amounts received and sent, following the direction convention in [Dune Spellbook](https://github.com/duneanalytics/spellbook/blob/d99a0b936a97c1918319bf8c02db217a00f4b2f9/dbt_subprojects/solana/models/_sector/transfers/tokens_solana_net_transfers_daily_asset.sql). It records one transaction's wrapped SOL vault amounts in lamports. |

The EVM summary excludes zero-value and self-transfers. Transfers involving the zero address have separate totals. Wrap activity is flagged and may explain differences from the balance change. Net is received minus sent across nonzero peers. Equal observed amounts can produce a net of zero. A missing peer transfer list leaves net unknown. Pool event amounts, native currency, token swaps and other contracts are outside that calculation.

Stage C checks the event time against the chain and rejects inconsistent receipt boundaries. A valid receipt can survive an unavailable historical state query. The position stays unverified. A detected block change invalidates the receipt as well. Flow amounts and address labels add no points to the paper-entry score. A transfer cannot establish a sale or a trading motive.

### Run the offline audit

From `backend`, replace `REPLAY.json` with the saved file. Use a fresh output path. A byte-identical retry is safe. The first command inspects all available evidence at replay completion. The second illustrates how to specify the actual deadline of a study observation.

```powershell
python -m experiments.stage_c_flows REPLAY.json flows.json
python -m experiments.stage_c_flows REPLAY.json flows-at-cutoff.json --cutoff 2026-12-18T08:00:00Z
```

The report counts each unique receipt transfer once, even if both endpoints were sampled. A missing ledger, a captured receipt with no direct transfers and evidence received after the cutoff have distinct statuses. The RQ1 report shows acquisition coverage, distinct cases and coverage by the declared cutoff. A receipt hash detects changed contents against a saved digest. It cannot authenticate a provider or independently establish a wall-clock time.

### Optional GraphSense labels for EVM

Use a local single-file [GraphSense TagPack](https://github.com/graphsense/graphsense-tagpacks). Set the four PowerShell variables to the trusted checksum, documented acquisition time, exact approved source URL from the pack and observation cutoff. Repeat `--trust-source` for additional approved sources.

```powershell
python -m experiments.stage_c_flows REPLAY.json attributed.json --tagpack labels.yaml `
  --sha256 $expectedSha256 --available-at $capturedAt --trust-source $approvedSource --cutoff $cutoff
```

The importer checks the chain, source, confidence type, modification date and capture time. Only an explicit actor ID groups addresses. Same-actor moves are internal. Distinct attributed actors contribute to attributed net. Transfers with an unresolved endpoint remain separate. Unknown attributed net stays null. The report describes only the selected transactions under the labels available at the cutoff. It cannot estimate exchange-wide net flows or verify who controlled an address at transaction time. Never backdate a pack. Labels stay outside the model and reviewer inputs.

### Optional Cryo comparison for EVM

The checker accepts one or more complete block-based `erc20_transfers` CSV exports for the reserve. For a new export, use an appropriate RPC for that chain and preserve the source, version, block selection and capture time. The export step can consume RPC quota. The Python comparison runs offline. At the [reviewed Cryo revision](https://github.com/paradigmxyz/cryo/blob/80eedf5355ca7b141d48123126515e6c9dd7d290/crates/freeze/src/datasets/erc20_transfers.rs), the transaction filter tests the Approval signature. Use the block path and omit sender and recipient filters.

```powershell
cryo erc20_transfers --blocks BLOCK1 BLOCK2 --address RESERVE --csv --hex --include-columns block_hash --u256-types string
python -m experiments.stage_c_cryo REPLAY.json TRANSFERS.csv comparison.json
```

Use the actual block numbers, reserve contract and exported filenames. The report hashes each input and compares the replay witness and the lending account separately. Each match requires a consistent block hash, transaction position, log index, token, direction, peer and integer amount. Empty exports cannot prove the absence of movements. Record provider overlap before describing this as an independent check.

## Independent reviewer agreement

Have two people review the same frozen cases separately. Each must supply a distinct reviewer ID and a reason for every label. After both submit, a third person opens **Agreement and adjudication** and records reasons for resolving disagreements. Download the JSON report to retain the round ID, number of paired cases, original matches, disagreements, label matrix, Cohen’s kappa and nominal Krippendorff’s alpha. Adjudication changes final labels only. The local reviewer links identify roles by convention. Use separate Argilla accounts and restricted workspaces for account-level separation.

Each case contributes equally. In a five-case round, one changed match moves raw agreement by 20 percentage points. Kappa uses each reviewer’s label frequencies. Alpha uses pooled label frequencies with a finite-sample correction via [fast-krippendorff](https://github.com/pln-fing-udelar/fast-krippendorff). When both reviewers use a single identical category throughout, raw agreement is 100% and both chance-adjusted coefficients are undefined. Agreement measures consistency and adds no trading points.

### Optional Argilla 2.8 workflow

With the private pilot available, run this command from `backend` to prepare it for independent review:

```powershell
python -m experiments.stage_c_review prepare-review experiments/results/stage_c_v1 experiments/results/stage_c_review_ready
```

`review_index.json` lists the linked, exact, prepared and deferred counts for each cohort. Each prepared asset folder contains the frozen review manifest and an `argilla.json` file for both reviewers. Use that folder in the import step below. Mixed cohorts are exported in full so both reviewers cover the original round. Only cohorts with zero exact cases are deferred. RQ1 reports the earliest independent pair of initial labels on each distinct exact case. It counts finalized agreements and adjudicated disagreements separately from wallet availability.

Run commands from the backend directory. Replace the example symbol, cohort ID, timestamp, workspace names and reviewer IDs. Use the project Python environment for stage_c_review. Use a separate Python environment with `pip install argilla==2.8.0` for argilla_review and configure ARGILLA_API_URL and ARGILLA_API_KEY for your server.

1. Export a reconstructed risk-codebook cohort with `python -m experiments.stage_c_review export ETH COHORT_ID 2026-12-10T00:00:00Z review`.
2. Give each reviewer access to their own workspace. The create command uploads the frozen evidence to your configured server. Run `python -m experiments.argilla_review create workspace-a review-a review/argilla.json` and repeat with workspace-b and review-b.
3. After submission, download each dataset with `python -m experiments.argilla_review download workspace-a review-a alice.json` and repeat for workspace-b, review-b and bob.json.
4. Import with `python -m experiments.stage_c_review import review A alice.json status-a --argilla-user ALICE_USER_ID` and `python -m experiments.stage_c_review import review B bob.json status-b --argilla-user BOB_USER_ID`. Use the accounts’ actual Argilla user IDs. The importer checks the frozen evidence, complete submissions and distinct identities.
5. Open `status-b/agreement.json` or use the website to review disagreements. Keep the downloaded responses private to the review team.

## Ethereum and HyperEVM

Stage C checks the chain, successful receipt, linked pool event and canonical transaction index. It requests positions immediately before and after execution with eth_callMany, with indexed debug_traceCall as a fallback. A reserve balance change must match a nonzero receipt transfer delta for a participant or direct counterparty. The witness verifies the transaction boundary. It may be a different address from the borrower. The health boundary uses the full integer value even when the displayed number rounds to 1.0000.

### Whose balance was checked?

Open a reconstructed transaction in Stage C. **Balance check** identifies the address whose change in token balance corroborates the transaction order. The position table always refers to the lending account. A transfer between addresses cannot establish that they share an owner, prove intent or identify a person.

| Evidence shown | Selection rule |
| --- | --- |
| Lending account | Prefer the account being evaluated when it has a nonzero, verifiable balance change. |
| Other pool participant | Use another address named by a matching pool event when the lending account cannot supply the check. |
| Direct counterparty | Use a one-hop address only when all its nonzero, non-self transfers of this reserve in this receipt are with linked participants. Reject mixed flows and longer paths. |
| Other address in an archived replay | The old record permits a balance subtraction. Its transfer list is unavailable for reassessing the link. |

The `reserve_movements_v1` record retains the pool participants, signed movements for the selected address, receipt positions, available log indices and before/after token balances. All quantities are integer base units. The signed total must equal the measured change. A zero-value transfer or a self-transfer cannot establish a connection. Addresses with wrap or unwrap movements cannot serve as the balance check. Excluding ambiguous counterparties can reduce coverage. Report failed attempts alongside verified cases.

The RQ1 balance audit counts each linked observation, including repeats. It distinguishes archived balance deltas from versioned transfer lists and reports coverage for distinct cases separately.

With the private pilot data available, use a new output directory and repeat `--window` for each acquisition and replay pair. The JSON field `balance_checks_by_record` keeps these observations separate from distinct-case coverage. Keep raw receipts private and share only the coded analyst kit.

```powershell
python -m experiments.stage_c_report new-balance-audit --question rq1 --window experiments/results/five_coin_pilot_01 experiments/results/stage_c_v1 --window experiments/results/public_window_20261214_01 experiments/results/public_window_20261214_01/replays --window experiments/results/public_window_20261214_02 experiments/results/public_window_20261214_02/replays
```

### Historical RPC access

Configure AAVE_PRESTATE_RPC_URL or the HyperEVM RPC used by the project if the default provider lacks historical calls. Missing data or inconsistent ordering leaves replay unverified.

### Optional Foundry and storage checks

The panel supplies a [Foundry cast run](https://getfoundry.sh/cast/reference/run/) command for each EVM transaction. Run it locally with ETH_RPC_URL pointing to the correct chain. Avoid quick mode because it can skip earlier transactions in the block. The website does not execute shell commands.

For compiler storage metadata, build the trusted implementation source with the original compiler settings and `forge build --extra-output storageLayout`. Set STAGE_C_LAYOUT_DIR on the backend to a local directory of Foundry JSON artifacts named after the runtime Keccak hash, including the 0x prefix and .json extension. Restart the API and reconstruct again. Stage C reads the EIP-1967 implementation slot and runtime code at block end. It attaches layout fields only when the artifact runtime matches byte for byte. A same-block upgrade can change that implementation. Layout metadata provides context and never establishes an exact position by itself.

## Solana

Following the [DeRisk Kamino parser](https://github.com/CarmineOptions/derisk-solana), Stage C examines outer and inner instructions in execution order. It checks the frozen owner, reserve, obligation and finalized signature order. Raw instruction arguments can use different units or special values. The separate wrapped SOL vault reconciliation compares parsed transfers with the whole transaction's balance change in lamports. Several accounts can contribute.

The vault panel shows which transfers fall inside the linked instruction, which share an outer instruction with uncertain linkage and which occurred elsewhere. The peer owner check uses token account owners recorded before and after execution. A delegate can authorize a transfer. Missing or changing ownership remains explicit. Repeated cases for the same signature share a single count of vault movements in the audit.

Finalized order and matching transfers cannot establish a historical obligation valuation. Without ordered obligation, reserve and oracle versions, Stage C leaves that position unverified. This can prevent a recommendation.

Run the focused tests from `backend` with `python -m pytest tests/test_transaction_reconstruction.py tests/test_coin_entry.py tests/test_stage_c_flows.py tests/test_solana_flows.py tests/test_stage_c_cryo.py tests/test_flow_labels.py tests/test_stage_c_pool_audit.py`.

## Offline sensitivity

For the scheduled study, follow the [research workflow](README.md#3-replay-decisions-and-remove-evidence). A reconstruction uses its actual completion time for eligibility. The optional `--observed-at` value records metadata only. Keep raw exports, review evidence and coordinator mappings private.

Use the following commands only for historical pilots. Run them from the backend directory with a matching pilot and replay.

```
python -m experiments.stage_c_policy_replay export PILOT REPLAY.json risk_v4 OUT/packet.json
python -m experiments.stage_c_policy_replay run OUT/packet.json OUT/sensitivity.json
```

The named results reproduce each policy with its original defaults. Pilot v1 needs at least one completed exact review. Risk v4 normally requires five. The experimental grid recomputes the selected policy at minimums of one, three and five. Each completed review keeps its original point cap. Unreviewed cases earn no credit. Proposed v1 has no numerical threshold. The grid additionally requires approval and vetoes high wallet risk, recorded liquidation and finalized distress or unresolved-risk labels across policies. These extra restrictions can make a pilot variant differ from its original named result even at the same threshold. Missing historical zones or specialist views remain missing.

Review packets and analytical reports are immutable. The queue, finalized cases and agreement files are replaceable status snapshots. Use one status directory per cohort.

### Interpreting partial coverage

For risk_v4, lowering the minimum changes eligibility only. Each verified and reviewed case can contribute up to four points. The unreviewed share remains unearned because extrapolating from a single case would assign the same potential credit as a complete cohort. With 50 market and 30 wallet points available, the ceiling is 80 + 4r for r completed reviews. Exactly one review caps the score at 84, making the 85 threshold infeasible even with perfect evidence elsewhere. A minimum of one still permits two or more reviews. Treat a structurally unreachable threshold separately from a safety veto when interpreting WAIT counts.

The proposed_v1 gate and the sensitivity grid also veto health factors below 1.1, historical positions at or below the liquidation boundary, and finalized INSUFFICIENT labels. Proposed_v1 additionally vetoes elevated wallet risk. A missing input does not hide an observed veto. The adjudication reason is the written justification for an unresolved-risk decision.
