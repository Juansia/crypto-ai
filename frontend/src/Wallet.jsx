import { useEffect, useState } from "react";
import { fetchWallet } from "./api.js";
import FlowGraph from "./FlowGraph.jsx";
import { num, usd } from "./format.js";
import { Stat } from "./ui.jsx";

// Status colours never carry meaning alone: each comes with a glyph and a label.
const LEVEL = {
  none: { glyph: "■", color: "text-ink-3", label: "No debt" },
  low: { glyph: "●", color: "text-good", label: "Low" },
  elevated: { glyph: "▲", color: "text-warning", label: "Elevated" },
  high: { glyph: "▲", color: "text-critical", label: "High" },
};
const INTENT = {
  leverage_expansion: "Leverage expansion",
  refinancing: "Refinancing",
  repaid: "Repaid within a day",
  unclassified: "Unclassified",
};
const SHOWN_ACTIONS = 30;
const TX_INTENT = {
  leverage: "Leverage step",
  refinancing: "Refinancing",
  deleverage: "Deleveraging",
  borrow: "Borrow",
  add_collateral: "Collateral added",
  remove_collateral: "Collateral taken out",
  repay_debt: "Debt repaid",
  trade: "Trade",
  transfer_out: "Sent out",
  transfer_in: "Received",
};

const when = (seconds) => new Date(seconds * 1000).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
const short = (hash) => `${hash.slice(0, 6)}…${hash.slice(-4)}`;

function Level({ value }) {
  const level = LEVEL[value];
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <span aria-hidden="true" className={`text-xs ${level.color}`}>{level.glyph}</span>
      {level.label}
    </span>
  );
}

function Tx({ hash }) {
  return (
    <a href={`https://etherscan.io/tx/${hash}`} target="_blank" rel="noreferrer" className="underline decoration-rule underline-offset-2 hover:decoration-ink">
      {short(hash)}
    </a>
  );
}

function Overview({ overview }) {
  const total = overview.eth_usd == null ? null : overview.eth_usd + overview.tokens_usd;
  return (
    <>
      <h3 className="mb-3 mt-6 text-sm font-bold">Wallet overview</h3>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-5">
        <Stat label="Estimated value" note="ETH plus valued tokens">{usd(total)}</Stat>
        <Stat label="ETH balance" note={usd(overview.eth_usd)}>{num(overview.eth, 4)} ETH</Stat>
        <Stat label="Valued tokens" note={`${overview.tokens_not_valued}${overview.tokens_truncated ? " or more" : ""} other tokens not valued`}>
          {usd(overview.tokens_usd)}
        </Stat>
      </dl>
      {overview.tokens.length > 0 && (
        <table className="mt-4 w-full max-w-xl text-left text-sm tabular-nums">
          <thead className="text-ink-2">
            <tr className="border-b border-rule">
              {["Token", "Amount", "Value"].map((heading) => (
                <th key={heading} scope="col" className="px-3 py-2 font-medium first:pl-0">{heading}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {overview.tokens.map((token) => (
              <tr key={token.symbol} className="border-b border-rule">
                <th scope="row" className="py-2 pr-3 font-semibold">{token.symbol}</th>
                <td className="px-3">{num(token.amount, 4)}</td>
                <td className="px-3">{usd(token.usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="mt-2 max-w-3xl text-sm text-ink-2">
        A token is valued only when its market cap is at least $1M and the holding is worth at least $1, because wallets collect
        airdropped tokens nobody could sell at the quoted price. Prices are Blockscout's. Aave deposits count here only when
        Blockscout prices the deposit token; the lending section below has the full position.
      </p>

      <h3 className="mb-2 mt-7 text-sm font-bold">Latest transactions</h3>
      {overview.transactions.length === 0 ? (
        <p className="text-sm text-ink-2">None found.</p>
      ) : (
        <ul className="divide-y divide-rule text-sm">
          {overview.transactions.map((tx) => (
            <li key={tx.tx} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2">
              <span className="w-36 tabular-nums text-ink-2">{when(tx.t)}</span>
              <span className="w-10 font-semibold">{tx.direction === "out" ? "Out" : "In"}</span>
              <span className="w-32 tabular-nums">{num(tx.eth, 6)} ETH</span>
              <span className="min-w-0 flex-1 text-ink-2">
                {tx.direction === "out" ? "to" : "from"} {tx.counterparty_name ?? short(tx.counterparty)}
                {tx.method && ` · ${tx.method}`}
              </span>
              <Tx hash={tx.tx} />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function Lending({ wallet }) {
  const { position, alert, borrows, actions } = wallet;
  const latest = actions.slice(-SHOWN_ACTIONS).reverse();
  if (actions.length === 0 && position.collateral_usd === 0 && position.debt_usd === 0) {
    return (
      <p className="max-w-3xl text-sm">
        This wallet has no Aave V3 position and no Aave or Spark activity in the last {wallet.window_days} days, so there is no borrow
        to label and no alert to raise.
      </p>
    );
  }
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-5">
        <Stat label="Risk alert" note={`Health factor alone: ${LEVEL[alert.health_factor_only].label}`}><Level value={alert.level} /></Stat>
        <Stat label="Health factor" note="Liquidation below 1">{num(position.health_factor)}</Stat>
        <Stat label="Collateral on Aave">{usd(position.collateral_usd)}</Stat>
        <Stat label="Debt on Aave">{usd(position.debt_usd)}</Stat>
        <Stat label="Still borrowable">{usd(position.available_borrow_usd)}</Stat>
      </dl>
      {alert.reasons.length > 0 && (
        <ul className="mt-4 max-w-3xl space-y-1.5 text-sm">
          {alert.reasons.map((reason) => (
            <li key={reason} className="flex gap-2"><span aria-hidden="true" className="text-warning">▲</span>{reason}</li>
          ))}
        </ul>
      )}

      <h3 className="mb-2 mt-7 text-sm font-bold">Borrows and their likely purpose</h3>
      {borrows.length === 0 ? (
        <p className="text-sm text-ink-2">No Aave borrow in the last {wallet.window_days} days.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[44rem] text-left text-sm">
            <thead className="text-ink-2">
              <tr className="border-b border-rule">
                {["Time", "Borrowed", "Likely purpose", "What followed", "Transaction"].map((heading) => (
                  <th key={heading} scope="col" className="px-3 py-2 font-medium first:pl-0">{heading}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...borrows].reverse().map((borrow) => (
                <tr key={borrow.tx + borrow.asset} className="border-b border-rule align-top">
                  <td className="py-2.5 pr-3 tabular-nums text-ink-2">{when(borrow.t)}</td>
                  <td className="px-3 tabular-nums">{num(borrow.amount, 4)} {borrow.asset}</td>
                  <td className="px-3 font-semibold">
                    {INTENT[borrow.intent]}
                    {borrow.intent === "refinancing" && !borrow.verified && <span className="block font-normal text-ink-2">not verified</span>}
                  </td>
                  <td className="px-3">{borrow.reason}</td>
                  <td className="px-3"><Tx hash={borrow.tx} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h3 className="mb-2 mt-7 text-sm font-bold">Recent lending actions</h3>
      {latest.length === 0 ? (
        <p className="text-sm text-ink-2">No Aave or Spark activity in the last {wallet.window_days} days.</p>
      ) : (
        <ul className="divide-y divide-rule text-sm">
          {latest.map((action, index) => (
            <li key={index} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2">
              <span className="w-36 tabular-nums text-ink-2">{when(action.t)}</span>
              <span className="w-20 font-semibold capitalize">{action.kind}</span>
              <span className="w-44 tabular-nums">{num(action.amount, 4)} {action.asset}</span>
              <span className="min-w-0 flex-1 text-ink-2">
                {action.kind === "send" ? `to ${action.lender ?? action.to_name ?? short(action.to)}` : `on ${action.platform}`}
              </span>
              <Tx hash={action.tx} />
            </li>
          ))}
        </ul>
      )}
      {actions.length > SHOWN_ACTIONS && <p className="mt-2 text-sm text-ink-2">Showing the latest {SHOWN_ACTIONS} of {actions.length} actions.</p>}
    </>
  );
}

function Transactions({ wallet }) {
  const { transactions, transactions_since: since } = wallet;
  return (
    <>
      <h3 className="mb-1 mt-8 text-sm font-bold">What each transaction did, and why</h3>
      <p className="mb-2 max-w-3xl text-sm text-ink-2">
        Rules read each transaction's token and ETH movements: what the lending events explain is taken out, and what is left is a
        swap, a send or a receipt. A step is linked to the loan it served when it turns the loan into the asset supplied or repaid
        next. The label says what the transactions did together, not what the person meant.
        {since > 0 && ` Covers transactions since ${when(since)}.`}
      </p>
      {transactions.length === 0 ? (
        <p className="text-sm text-ink-2">No token movement found.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[48rem] text-left text-sm">
            <thead className="text-ink-2">
              <tr className="border-b border-rule">
                {["Time", "What it did", "Likely reason", "Transaction"].map((heading) => (
                  <th key={heading} scope="col" className="px-3 py-2 font-medium first:pl-0">{heading}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...transactions].reverse().map((tx) => (
                <tr key={tx.tx} className="border-b border-rule align-top">
                  <td className="whitespace-nowrap py-2.5 pr-3 tabular-nums text-ink-2">{when(tx.t)}</td>
                  <td className="px-3 py-2.5">{tx.what}</td>
                  <td className="px-3 py-2.5">
                    <span className="font-semibold">{TX_INTENT[tx.intent]}</span>
                    <span className="block text-ink-2">{tx.reason}</span>
                    {tx.linked_to && <span className="block text-ink-2">Part of: <Tx hash={tx.linked_to} /></span>}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5"><Tx hash={tx.tx} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

export default function Wallet({ request, onLookup, onMarket }) {
  const [address, setAddress] = useState("");
  const [state, setState] = useState({ status: "idle" });

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    setAddress(request.address);
    setState({ status: "loading" });
    fetchWallet(request.address, controller.signal)
      .then((wallet) => { if (!controller.signal.aborted) setState({ status: "done", wallet }); })
      .catch((error) => { if (!controller.signal.aborted) setState({ status: "error", error: error.message }); });
    return () => controller.abort();
  }, [request]);

  function submit(event) {
    event.preventDefault();
    const asked = address.trim();
    if (!asked || state.status === "loading") return;
    onLookup(asked);
  }

  return (
    <section id="wallet-panel" className="mt-12">
      <h2 className="mb-1 text-base font-bold">Wallet risk</h2>
      <p className="mb-3 max-w-3xl text-sm text-ink-2">
        Ethereum balances, transactions and Aave V3 lending activity.
      </p>
      <form onSubmit={submit} className="flex max-w-3xl gap-2">
        <label htmlFor="wallet" className="sr-only">Wallet address</label>
        <input
          id="wallet"
          required pattern="0x[0-9a-fA-F]{40}"
          value={address}
          onChange={(event) => setAddress(event.target.value)}
          placeholder="Ethereum address, 0x…"
          className="min-w-0 flex-1 rounded-md border border-rule bg-surface px-4 py-2 font-mono text-sm placeholder:text-ink-3"
        />
        <button type="submit" disabled={state.status === "loading"} className="rounded-md bg-ink px-5 py-2 font-semibold text-surface disabled:opacity-50">
          {state.status === "loading" ? "Reading" : "Look up"}
        </button>
      </form>
      {state.status === "error" && <p role="alert" className="mt-4 border-l-2 border-critical pl-3 text-sm">The wallet could not be read. {state.error}</p>}
      {state.status === "done" && (
        <>
          <Overview overview={state.wallet.overview} />
          {state.wallet.markets.map((symbol) => <button key={symbol} onClick={() => onMarket(symbol)}
            className="mr-4 mt-2 text-sm underline">Open {symbol} market chart</button>)}
          <FlowGraph wallet={state.wallet} />
          <h3 className="mb-3 mt-8 text-sm font-bold">Lending on Aave V3</h3>
          <Lending wallet={state.wallet} />
          <Transactions wallet={state.wallet} />
        </>
      )}
    </section>
  );
}
