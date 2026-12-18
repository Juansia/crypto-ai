import { useEffect, useRef, useState } from "react";
import { entryCases, freezeCases, runEntry } from "./api.js";
import { usd } from "./format.js";
import MarketGrade from "./MarketGrade.jsx";
import StageCFlows from "./StageCFlows.jsx";
import RiskReview, { DebateMode } from "./RiskReview.jsx";
import TokenUsage from "./TokenUsage.jsx";

const ROUTES = { ETH: "Aave V3 · Ethereum · WETH", AAVE: "Aave V3 · Ethereum · AAVE",
  UNI: "Aave V3 · Ethereum · UNI", SOL: "Kamino · Solana · wrapped SOL", HYPE: "HyperLend · HyperEVM · wrapped HYPE" };
const initial = new URLSearchParams(window.location.search);
const short = (value) => value ? value.slice(0, 6) + "…" + value.slice(-4) : "—";
const button = "rounded-md border border-rule px-3 py-2 text-sm font-semibold disabled:opacity-50";

function WalletRisk({ risk, result }) {
  const row = result?.wallet_breakdown?.[risk.case_id];
  const position = risk.account_data?.position;
  const worst = risk.obligations?.find(o => o.address === risk.worst_obligation);
  const ratio = position?.health_factor ?? risk.health_factor;
  const boundary = worst?.liquidation_status ?? risk.account_data?.liquidation_status;
  const available = risk.usable && (!result || !!row);
  const level = available ? (risk.debt_free ? "Debt-free" : risk.level + " risk") : "Unavailable";
  return <li className="border-t border-rule py-2 text-sm leading-6">
    <div className="flex flex-wrap justify-between gap-1 font-semibold">
      <span title={risk.account}>{short(risk.account)}</span>
      <span className="capitalize">{level}{row?.points != null && ` · ${row.points}/6`}</span>
    </div>
    {!available && <p>{risk.usable ? "Account or case could not be matched uniquely." :
      (typeof risk.details === "string" ? risk.details : "Incomplete account evidence.")}</p>}
    {available && position && <>
      <p>Collateral {usd(position.collateral_usd)} · Debt {usd(position.debt_usd)}</p>
      <p>Liquidation threshold {position.liquidation_threshold_pct}% · Block {risk.observation?.block}</p>
      {risk.recent_leverage && <p>Recent leverage increased the risk tier.</p>}
      {risk.details?.reasons?.map(reason => <p key={reason}>{reason}</p>)}
    </>}
    {risk.slot != null && <p>Finalized slot {risk.slot} · {risk.obligation_count} obligations</p>}
    {available && worst && <>
      <p>Weakest obligation · {short(worst.address)}</p>
      <p>Adjusted debt {usd(Number(worst.api_adjusted_usd))} · Liquidation limit {usd(Number(worst.api_limit_usd))}</p>
      {worst.stale && <p>Stored valuation is older or marked stale. The tier uses refreshed Kamino figures.</p>}
    </>}
    {available && Number.isFinite(ratio) && <p>{worst ? "Kamino headroom" : "Pool health factor"} {ratio.toFixed(4)}</p>}
    {row?.reason && <p>{row.reason}</p>}
    {available && !risk.debt_free && boundary && <p>{boundary.replaceAll("_", " ")} · Liquidation boundary 1.0</p>}
    {risk.chain_time && <p className="text-xs text-ink-2">Chain time {risk.chain_time} · {risk.chain_age_seconds}s old at check</p>}
  </li>;
}

function saveJson(filename, data) {
  const content = typeof data === "string" ? data : JSON.stringify(data, null, 2);
  const url = URL.createObjectURL(new Blob([content], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function downloadEvidence(symbol, cohort, cases) {
  const records = cases.map(item => ({
    case_id: item.case_id, network: item.network, protocol: item.protocol, asset_contract: item.asset_contract,
    account: item.account, tx_hash: item.tx_hash, boundary: "immediately_before_transaction",
    block_or_slot: item.slot ?? item.block ?? null,
    transaction_index: item.pre_state_tx_index ?? item.evidence?.pre_state_tx_index ?? null,
    source: "", method: "", position: { collateral_usd: null, debt_usd: null },
  }));
  saveJson(`${symbol}-${cohort.slice(0, 8)}-prestate-template.json`, records);
}

function Stage({ letter, title, max, points, current, children }) {
  return <li id={`entry-${letter}`} className={`entry-stage stage-${letter}`} aria-current={current ? "step" : undefined}>
    <div className="flex items-center justify-between gap-2">
      <h3 className="flex items-center gap-2 font-bold"><span className="stage-letter">{letter}</span>{title}</h3>
      <span className="text-xs font-semibold tabular-nums">{max == null ? "" : points == null ? `Max ${max} pts` : `${points} / ${max} pts`}</span>
    </div>
    <div className="mt-3 space-y-2 text-sm">{children}</div>
    {current && <span className="mt-3 inline-block text-xs font-bold">In progress</span>}
  </li>;
}

function BalanceCheck({ account, witness }) {
  if (!witness?.owner) return null;
  const sameAccount = witness.owner.toLowerCase() === account?.toLowerCase();
  const scope = sameAccount ? "Lending account" :
    witness.scope === "other_participant" ? "Other pool participant" :
    witness.scope === "direct_counterparty" ? "Direct counterparty" : "Other address";
  return <div className="my-2 rounded-md border border-rule p-3 text-sm">
    <p className="font-semibold">Balance check · {scope}</p>
    <p title={witness.owner}>{short(witness.owner)} · Net change {witness.receipt_delta_in_base_units} base units</p>
    {!sameAccount && <p className="mt-1 text-ink-2">This balance helps verify transaction order. It does not establish who controls either address.</p>}
    {witness.movements?.length ? <details className="mt-1">
      <summary className="cursor-pointer">Inspect reserve transfers ({witness.movements.length})</summary>
      <p>Balance in base units · {witness.before_atomic} → {witness.after_atomic}</p>
      <ul>{witness.movements.map(m => <li key={m.receipt_position} title={m.peer}>
        {m.log_index == null ? `Receipt position ${m.receipt_position}` : `Log ${m.log_index}`} · {m.delta_atomic.startsWith("-")
          ? `Sent ${m.delta_atomic.slice(1)} to` : `Received ${m.delta_atomic} from`} {short(m.peer)}
      </li>)}</ul>
    </details> : <p className="text-ink-2">The archived check has no transfer list for independent verification.</p>}
  </div>;
}

function Reconstruction({ item, score }) {
  const audit = item.provenance;
  const trace = audit?.trace;
  const sol = item.network === "solana";
  const label = audit?.state_status === "exact" ? "Verified replay" :
    audit?.ordered_instructions ? "Order verified" : item.archival_prestate ? "Manual archive" :
    item.pre_state_exact ? "Provider position" : audit ? "Incomplete" : "Awaiting replay";
  return <details className="border-t border-rule pt-2 break-words">
    <summary className="cursor-pointer">{short(item.account)} · {label} · {item.review_final ? "Reviewed" : "Review pending"}
      {score && <strong> · {score.points ?? "Pending"}/4</strong>}</summary>
    {score && <p>{score.reason}</p>}
    <p className="break-all">{item.tx_hash}</p>
    <p>{sol ? "Slot" : "Block"} {item.slot ?? item.block ?? "unknown"} · Transaction index {audit?.tx_index ?? audit?.reserve_flow?.transaction_index ?? "unknown"}</p>
    <StageCFlows item={item} />
    {trace?.before && trace?.after && <>
      <p>{trace.method ?? "Indexed replay"} · {audit.post_tx_receipt_delta_match === true ? "Receipt delta matched" : "Receipt delta unverified"}</p>
      <BalanceCheck account={item.account} witness={trace.stage_c_trace} />
      <table className="w-full text-left text-xs tabular-nums"><thead><tr><th>Position</th><th>Before</th><th>After</th></tr></thead>
        <tbody>{[["Collateral", "collateral_usd"], ["Debt", "debt_usd"], ["Health", "health_factor"]].map(([name, key]) =>
          <tr key={key}><th>{name}</th>{["before", "after"].map(side => {
            const v = trace[side][key];
            return <td key={side}>{v == null ? "—" : key === "health_factor" ? v.toFixed(4) : usd(v)}</td>;
          })}</tr>)}</tbody></table>
      {trace.before_boundary && <p>Before trade · {trace.before_boundary.replaceAll("_", " ")}</p>}
      <p>Block-end storage layout · {trace.block_end_layout?.status ?? "unavailable"}</p>
    </>}
    {audit?.ordered_instructions?.map((ix, i) => <p key={i}>Instruction {ix.outer_instruction_index}
      {ix.inner_instruction_index != null && "." + ix.inner_instruction_index} · {ix.action}
      {ix.instruction_amount_raw != null && " · raw argument " + ix.instruction_amount_raw}</p>)}
    {audit?.ordered_instructions && !audit.vault_flow && <p>Whole transaction · Reserve vault change {audit.vault_net_lamports == null ? "unknown" : audit.vault_net_lamports + " lamports"}</p>}
    {audit?.ordered_instructions && <p>Vault transfers · {audit.vault_transfers_match == null ? "Insufficient evidence" : audit.vault_transfers_match ? "Matched the balance change" : "Balance mismatch"}. This check covers the whole vault and cannot establish the borrower’s position.</p>}
    {audit?.failure_reason && <p>{audit.failure_reason}</p>}
    {!sol && /^0x[0-9a-f]{64}$/i.test(item.tx_hash) && <p>Optional Foundry check with ETH_RPC_URL set to the correct chain<br/><code className="break-all">cast run {item.tx_hash}</code></p>}
  </details>;
}

export function CaseEvidence({ item }) {
  return <div className="mt-3 rounded-md border border-rule p-3 text-sm">
    <p className="font-semibold">{item.protocol} · {item.network} · {item.event_time}</p>
    <p className="mt-1 break-all">Account {item.account}</p>
    <p className="break-all">Transaction {item.tx_hash}</p>
    <StageCFlows item={item} />
    <p className="mt-1">Pre-transaction position {item.archival_prestate ? "supplied by the archive researcher" : item.pre_state_exact || item.provenance?.state_status === "exact" ? "available from the provider" : "unverified"}</p>
    {item.source_url?.startsWith("https://") && <a className="underline" href={item.source_url} target="_blank" rel="noreferrer">Open source transaction</a>}
    <details className="mt-2"><summary className="cursor-pointer">Source evidence and identifiers</summary>
      <pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(item, null, 2)}</pre>
    </details>
  </div>;
}

export default function EntryWorkflow({ symbol }) {
  const storageKey = "entry-cohort-" + symbol;
  const [cohort, setCohort] = useState(() => (initial.get("entry") === symbol && initial.get("cohort")) || localStorage.getItem(storageKey));
  const [selection, setSelection] = useState(null);
  const [replayFile, setReplayFile] = useState(null);
  const [policy, setPolicy] = useState("risk_v4");
  const [profile, setProfile] = useState("trading_agents");
  const variable = policy === "risk_v4";
  const graded = variable || policy === "graded_v2" || policy === "zones_v3";
  const proposed = policy === "proposed_v1";
  const [market, setMarket] = useState(null);
  const [result, setResult] = useState(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const active = useRef(null);
  useEffect(() => () => active.current?.abort(), []);

  function remember(id) {
    setCohort(id);
    if (id) localStorage.setItem(storageKey, id);
    else localStorage.removeItem(storageKey);
    if (initial.get("entry") === symbol) {
      initial.delete("cohort");
      if (id) initial.set("cohort", id);
      window.history.replaceState(null, "", "?" + initial.toString());
    }
  }
  async function run(action) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const { signal } = controller;
    setError("");
    const replay = action === "replay" || (action === "freeze" && proposed);
    setStatus(replay ? "C · Checking transaction order and historical positions…" : action === "freeze" ? "Saving this cohort…" : "Loading evidence…");
    try {
      if (action === "freeze" || replay) {
        const saved = await freezeCases(symbol, cohort || selection.discovery_id, signal, policy, replay);
        if (!signal.aborted) {
          remember(saved.cohort);
          setReplayFile(saved.replay_json ? { symbol, cohort: saved.cohort, text: saved.replay_json } : null);
          setResult(null);
          setSelection(null);
          setMarket(null);
        }
        const data = await entryCases(symbol, saved.cohort, signal);
        if (!signal.aborted) setSelection(data);
      } else if (action === "cases") {
        setResult(null);
        setMarket(null);
        setSelection(null);
        const data = await entryCases(symbol, cohort, signal);
        if (!signal.aborted) setSelection(data);
      } else {
        setMarket(null);
        setSelection(null);
        setResult(null);
        let finished = false;
        await runEntry(symbol, cohort, signal, (name, data) => {
          if (signal.aborted) return;
          if (name === "progress") setStatus(data.stage + " · " + data.message);
          if (name === "market") setMarket(data);
          if (name === "lending") setSelection(data);
          if (name === "result") { setResult(data); finished = true; }
        }, policy, profile);
        if (!signal.aborted && !finished) throw new Error("The analysis stream ended early. Run the workflow again.");
      }
    } catch (failure) {
      if (!signal.aborted) setError(failure.message);
    } finally {
      active.current = null;
      if (!signal.aborted) setStatus("");
    }
  }
  const cases = result?.cases ?? selection?.cases ?? [];
  const levels = market?.paper_plan ?? market?.levels;
  const scope = "?" + new URLSearchParams({ asset: symbol, cohort: cohort ?? "" });
  return <section className="mt-4 rounded-lg border border-rule bg-surface p-5 sm:p-7" aria-label="Paper-entry workflow">
    <h2 className="text-2xl font-bold">{symbol} paper trade</h2>
    <p className="mt-1 text-sm text-ink-2">{ROUTES[symbol]}</p>
    <div className="mt-4 flex flex-wrap items-center gap-2">
      <label>Entry policy <select disabled={!!status} value={policy} onChange={e => {setPolicy(e.target.value); setResult(null); setMarket(null); setError("");}}><option value="risk_v4">Risk scoring v4 · Experimental</option><option value="zones_v3">Zones v3 · Experimental</option><option value="graded_v2">Graded v2</option><option value="pilot_v1">Pilot v1 · Original</option><option value="proposed_v1">Proposed risk gate v1</option></select></label>
      <DebateMode value={profile} disabled={!!status} onChange={value => {
        setProfile(value); setResult(null); setMarket(null); setError("");
      }} />
      <button className={button + " bg-ink text-surface"} disabled={!!status} onClick={() => run("score")}>Run analysis</button>
      <button className={button} disabled={!!status} onClick={() => run("cases")}>{cohort ? "Inspect frozen cases" : "Inspect lending cases"}</button>
    </div>
    {status && <p role="status" className="mt-3 text-sm">{status}</p>}
    {error && <p role="alert" className="mt-3 text-sm text-critical">{error}</p>}
    <ol aria-label="Analysis stages" className="mt-6 grid gap-3 lg:grid-cols-3">
      <Stage letter="A" title="Market analysis" max={proposed ? null : 50} points={graded ? market?.market_grade?.points : result?.market_points} current={status.startsWith("A ·")}>
        {graded ? <MarketGrade grade={result?.market_grade ?? market?.market_grade} version={variable ? "zones_v3" : policy} /> :
          <p className="font-semibold">{proposed ? "Approve required for entry" : "Approve 50 · Reduce 35 · Reject 0"}</p>}
        {market && <p>Risk manager verdict · {market.trade_decision ?? "Unavailable"}</p>}
        {levels && <p>Reference {usd(levels.reference_entry)} · Stop {usd(levels.stop_loss)} · Target {usd(levels.take_profit)}</p>}
        {market?.as_of && <p>Snapshot · <time>{market.as_of}</time></p>}
        {market?.headlines_status === "unavailable" && <p>Headlines unavailable for this snapshot.</p>}
        {market?.eth_prediction && <div className="mt-2 border-t border-rule pt-2">
          <p className="font-semibold">Kalshi ETH prediction market</p>
          {market.eth_prediction.quote ? <>
            <p>ETH {market.eth_prediction.quote.condition === "greater" ? "above" : "at or above"} {usd(market.eth_prediction.quote.strike_usd)} · closes {market.eth_prediction.quote.close_time}</p>
            <p>YES bid {market.eth_prediction.quote.yes_bid_cents}¢ · ask {market.eth_prediction.quote.yes_ask_cents}¢</p>
            {market.eth_prediction.quote.volume_24h_contracts != null && <p>24h volume · {market.eth_prediction.quote.volume_24h_contracts} contracts</p>}
            <p>{market.eth_prediction.quote.ticker} · observed {market.eth_prediction.observed_at}</p>
          </> : <p>{market.eth_prediction.status === "unavailable" ? "Feed unavailable." : "No eligible two-sided quote within the paper-trade horizon."}</p>}
        </div>}
        {market?.lending?.counts && <p>Debate evidence · {market.lending.counts.usable_wallets} usable wallet reads
          from {market.lending.counts.linked_cases} linked cases. Exact pre-states · {market.lending.counts.exact_pre_states ?? "unavailable"}.
          Recent leverage flags · {market.lending.counts.leverage_flags ?? "unavailable"} ({market.lending.counts.leverage_assessed} assessed).</p>}
        {market?.risk_notes && <p>Risk manager · {market.risk_notes}</p>}
        <RiskReview review={market?.risk_review} />
        {market?.error && <p className="break-words text-critical">{market.error}</p>}
        <TokenUsage usage={market?.token_usage} />
      </Stage>
      <Stage letter="B" title="Wallet risk" max={proposed ? null : 30} points={result?.wallet_points} current={status.startsWith("B ·")}>
        <p className="font-semibold">{variable ? "0–6 points per wallet" : proposed ? "All five accounts must be low risk or verified debt-free" : "6 points per low-risk or verified debt-free account"}</p>
        {variable && <p>Points rise with the health ratio from 1 to 2. Debt-free wallets earn 6. Elevated risk caps points at 3. High risk blocks entry.</p>}
        {selection && <p>{cases.length} / 5 accounts linked{result && ` · ${result.usable_wallets} / 5 usable wallet reads`}</p>}
        {selection && <p>{selection.message || selection.reason || selection.error}</p>}
        {!!selection?.wallets?.length && <>
          <p className="mt-2 text-xs text-ink-2">These readings cover the selected lending accounts in this pool. Chain time does not establish the age of each oracle price. Ratios are rounded for display.</p>
          <ul className="mt-2">{selection.wallets.map((risk, i) =>
            <WalletRisk key={i} risk={risk} result={result} />)}</ul>
          {result?.freshness_warning && <p role="alert">Wallet readings expired during debate. Stage A used {result.freshness_warning.debated_usable} usable readings. Scoring retained {result.freshness_warning.decision_usable}. Refresh the cohort before relying on this result.</p>}
          {result && result.usable_wallets !== 5 && <p>Stage B is incomplete. All five distinct accounts need usable readings.</p>}
        </>}
      </Stage>
      <Stage letter="C" title="Transaction reconstruction" max={proposed ? null : 20} points={result?.coverage_points} current={status.startsWith("C ·")}>
        <p className="font-semibold">{variable ? "0–4 points per verified transaction" : proposed ? "Five finalized exact reviews required" : "4 points per exact pre-transaction position with a final label"}</p>
        {variable && <p>Liquidation headroom earns up to 1 point before the transaction and 3 after it. Debt-free positions earn full credit. The subtotal includes completed cases only.</p>}
        {selection && <p>{cases.filter(c => c.provenance?.state_status === "exact").length} verified replays · {cases.filter(c => c.review_final).length} final reviews</p>}
        {cases.length > 0 && <p>{cases.filter(c => c.provenance?.reserve_flow || c.provenance?.vault_flow).length} / {cases.length} cases have {symbol === "SOL" ? "vault" : "account"} transfer records</p>}
        {result && <p>{result.reviewed_cases} / 5 cases meet both requirements.</p>}
        {(cohort || selection?.discovery_id) && <>
          <button className={button} disabled={!!status} onClick={() => run("replay")}>Reconstruct five transactions</button>
          <p>Saves a review set. Earlier sets stay available by ID. Changed evidence needs fresh reviews.</p>
        </>}
        {!variable && !proposed && !cohort && selection?.discovery_id && <button className={button} disabled={!!status} onClick={() => run("freeze")}>Freeze without replay</button>}
        {cases.map(item => <Reconstruction key={item.case_id} item={item} score={result?.history_breakdown?.[item.case_id]} />)}
        {cohort && <>
          <p>Frozen cohort {cohort.slice(0, 8)}</p>
          {replayFile?.symbol === symbol && replayFile.cohort === cohort && <div>
            <button type="button" className="font-semibold underline" onClick={() =>
              saveJson(`${symbol}-${cohort.slice(0, 8)}-replay.json`, replayFile.text)}>Download Stage C replay</button>
            <p className="text-xs text-ink-2">Save before leaving this page for offline transfer checks. Contains account and transaction details.</p>
          </div>}
          <div className="flex flex-wrap gap-3">{["label-A", "label-B", "adjudicate"].map((page, index) =>
            <a className="underline" key={page} href={"#" + page + scope}>{["Reviewer A", "Reviewer B", "Agreement and adjudication"][index]}</a>)}</div>
          <button className={button} disabled={!!status} onClick={() => {
            remember(null); setReplayFile(null); setSelection(null); setMarket(null); setResult(null); setError("");
          }}>Use a fresh cohort</button>
        </>}
      </Stage>
    </ol>
    <div id="entry-decision" className="mt-4 rounded-lg bg-ink p-5 text-surface" aria-live="polite">
      <h3 className="text-xl font-bold">{result ? proposed ? result.decision + " · " + result.review_coverage + "% review coverage" : result.decision + " · " + (result.score == null ? "Score withheld" : result.score + " / 100 entry points") : "Paper-entry decision"}</h3>
      {variable && <p className="mt-1 text-sm">Entry requires manager approval, valid trade levels, at least 80/100, five usable wallets and five verified final reviews. High current risk, liquidation, unresolved risk or insufficient evidence forces WAIT.</p>}
      {!variable && !proposed && <p className="mt-1 text-sm">Entry requires at least {result?.threshold ?? 80}/100 points. {graded && "A rejection always means WAIT. "} Scoring requires a market verdict and valid price levels, five usable wallet reads, and at least one historical case with an exact position and a final review.</p>}
      {result?.decision === "ENTER" && Number.isFinite(market?.paper_plan?.allocation_pct) && <p className="mt-2">Paper allocation {market.paper_plan.allocation_pct.toFixed(2)}%</p>}
      {result?.missing.length > 0 && <ul className="mt-2 list-disc pl-5 text-sm">{result.missing.map(item => <li key={item}>{item}</li>)}</ul>}
      {result?.error && result.error !== selection?.error && <p className="mt-1 text-sm">{result.error}</p>}
      {result && <div className="mt-4 flex flex-wrap items-center gap-4 text-sm">
        <span>Decision time · <time>{result.decision_at}</time></span>
        <button className="underline" onClick={() => saveJson(`${symbol}-entry-${result.decision_at.replace(/:/g, "-")}.json`, {
          origin: "interactive", schema_version: "interactive_entry_v1",
          result, market, wallets: selection?.wallets, cohort: selection?.cohort ?? null, discovery_id: selection?.discovery_id ?? null,
          reserve: cases[0]?.asset_contract, lending_source: selection?.source, discovery_note: selection?.reason,
        })}>Download interactive run for replay</button>
      </div>}
    </div>
    {cases.length > 0 && <details className="mt-3 text-sm"><summary className="cursor-pointer font-semibold">Inspect case dates, wallet risk and review evidence</summary>
      {cohort && <details className="my-2"><summary className="cursor-pointer">Add an archived pre-transaction position</summary>
        <p className="mt-2">Fill in the verified transaction boundary, balances and archive source for each case you reconstructed. Remove unused records.</p>
        <button className="my-2 underline" onClick={() => downloadEvidence(symbol, cohort, cases)}>Download archival position template</button>
        <p>From the backend folder, create a new cohort for independent review.</p>
        <code className="break-all">python -m experiments.entry_prestate {symbol} {cohort} {symbol}-{cohort.slice(0, 8)}-prestate-template.json</code>
      </details>}
      {cases.map(item => {
        const risk = selection?.wallets?.find(r => r.case_id === item.case_id);
        return <details key={item.case_id} className="mt-2 border-t border-rule pt-2">
          <summary className="cursor-pointer">{short(item.account)} · {String(item.event_time).slice(0, 10)} · {risk ? (risk.usable ? risk.level : "risk unavailable") : "risk unchecked"} · {item.review_final ? "final review" : "review pending"}</summary>
          <CaseEvidence item={item} />
          {risk?.observation && <p>Whole-pool risk at block {risk.observation.block} · {risk.observation.as_of} · {risk.account_data?.method}. The reserve transaction selected this account.</p>}
          {risk?.slot != null && <p>Kamino Main Market · {risk.obligation_count} obligations at finalized slot {risk.slot}.
            {risk.stored_minimum != null && <> Scoring uses refreshed headroom {risk.health_factor.toFixed(3)}. The stored minimum was {risk.stored_minimum.toFixed(3)}{risk.obligations.some(o => o.stale) ? " and includes stale valuations" : ""}.</>}
          </p>}
          {risk && <pre className="mt-2 whitespace-pre-wrap break-all text-xs">{JSON.stringify(risk, null, 2)}</pre>}
        </details>;
      })}
    </details>}
  </section>;
}
