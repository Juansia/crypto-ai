# Stage B wallet analysis

Open Paper trade, run an analysis and expand Stage B. Check the account, observation time, risk evidence and points for each wallet. A debt-free reading applies only to the lending markets checked. It says nothing about other protocols or the wallet owner's trading intentions.

The existing scoring rule requires five distinct wallet cases. Each qualifying low-risk or debt-free case earns six points, up to 30. Duplicate evidence cannot earn extra points. An incomplete check cannot establish that a wallet is debt-free. The additional risk review does not award points.

## How the checks work

- Ethereum (ETH, AAVE and UNI) and HyperEVM (HYPE) use [web3.py](https://github.com/ethereum/web3.py) to encode and decode read-only calls to Aave V3 or the compatible HyperLend pool. The checks validate debt, loan-to-value and liquidation thresholds. Risk comparisons use the full reported health factor before display rounding. See [Aave's account calculations](https://github.com/aave-dao/aave-v3-origin/blob/main/src/contracts/protocol/libraries/logic/GenericLogic.sol).
- Solana (SOL) follows the [Kamino SDK obligation calculations](https://github.com/Kamino-Finance/klend-sdk/blob/master/src/classes/obligation.ts) in Python. It cross-checks active borrowing against finalized account data. For borrowers, the lowest refreshed liquidation limit divided by risk-adjusted debt determines the weakest obligation. The panel distinguishes actual debt from risk-adjusted debt. The TypeScript SDK is a reference.

For live analysis, the app accepts chain observations up to 15 minutes old and allows 30 seconds of clock skew into the future. Missing or out-of-window timestamps prevent verification. This checks block or slot time. Oracle prices and external API data can have different update times. Historical replay uses archived evidence separately.

Run the focused checks from the backend directory with `python -m pytest tests/test_wallet_integrity.py`.
