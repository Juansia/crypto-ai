# Stage C transaction reconstruction

1. Choose a coin under Paper trade and select **Inspect lending cases**.
2. When five distinct accounts are available, select **Reconstruct five transactions**. For an existing cohort, save its ID if you want to return to it.
3. Expand each account. Check the transaction index, evidence and any missing data. The detailed evidence section includes the underlying records.
4. Complete the independent reviews and resolve disagreements. Run analysis again to score the saved cases with fresh market and wallet readings.

Reconstruction is available under every policy. Changed evidence creates a separate review set. Identical evidence can reopen an existing set. Scoring rules are unchanged. A successful replay alone earns no review points. Legacy policies still accept researcher-supplied positions under their original rules. The proposed risk gate requires exact replay evidence and final risk reviews for all five cases.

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
