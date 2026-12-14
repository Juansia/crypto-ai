import { useEffect, useState } from "react";
import { DebateMode } from "./RiskReview.jsx";
import { analyze, fetchAssets, fetchFacts, fetchHistory } from "./api.js";
import { num, pct, usd } from "./format.js";
import PriceZones from "./PriceZones.jsx";
import PriceChart from "./PriceChart.jsx";
import ResearchNote from "./ResearchNote.jsx";
import { Change, Section, Stance, Stat, Toggle, Trend } from "./ui.jsx";
import Wallet from "./Wallet.jsx";
import EntryWorkflow from "./EntryWorkflow.jsx";

const FLAGS = {
  low_float: "Low circulating share: under half of the maximum supply is in circulation, so future unlocks can dilute holders.",
  high_fdv_to_tvl: "High valuation against locked value: the fully diluted valuation is large relative to TVL.",
};
const COINS = [
  { symbol: "ETH", name: "Ethereum" },
  { symbol: "SOL", name: "Solana" },
  { symbol: "HYPE", name: "Hyperliquid" },
  { symbol: "AAVE", name: "Aave" },
  { symbol: "UNI", name: "Uniswap" },
];

function mentionedCoins(question) {
  const words = new Set(question.toLowerCase().match(/[a-z]+/g));
  return COINS.filter(({ symbol, name }) => words.has(symbol.toLowerCase()) || words.has(name.toLowerCase()));
}

const IDLE = { status: "idle" };

function Dashboard({ facts }) {
  const [timeframe, setTimeframe] = useState("1d");
  const { market, tokenomics, defi, perp, sentiment } = facts;
  const tech = facts.technical[timeframe];
  const daily = facts.technical["1d"];

  return (
    <div className="rounded-lg bg-surface">
      <div className="px-5 py-6 sm:px-7">
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <h2 className="text-2xl font-bold">{facts.name}</h2>
          <span className="text-ink-2">{facts.symbol}</span>
        </div>
        <div className="mt-2 flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <span className="text-5xl font-bold tracking-tight tabular-nums">{usd(market.price)}</span>
          <span className="text-lg font-semibold"><Change value={market.change_24h_pct} /> <span className="font-normal text-ink-2">in 24 hours</span></span>
        </div>
        <dl className="mt-6 grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-5">
          <Stat label="Market cap">{usd(market.market_cap)}</Stat>
          <Stat label="24-hour volume">{usd(market.volume_24h)}</Stat>
          <Stat label="7 days"><Change value={market.change_7d_pct} /></Stat>
          <Stat label="30 days"><Change value={market.change_30d_pct} /></Stat>
          <Stat label="From all-time high"><Change value={market.from_ath_pct} /></Stat>
        </dl>
      </div>

      <Section title="Support and resistance">
        <PriceZones data={facts.zones} />
      </Section>
      <Section title="Price, last 180 days">
        {facts.zones?.state && <p className="mb-2 text-xs text-ink-2">Current zones across the chart · <span className="text-emerald-800">Green support</span> · <span className="text-amber-900">Amber resistance</span></p>}
        <PriceChart zones={facts.zones} data={facts.chart} stop={daily.stop_loss} target={daily.take_profit} />
      </Section>

      <Section
        title="Technical indicators"
        aside={<Toggle label="Candle timeframe" value={timeframe} onChange={setTimeframe} options={[["1d", "Daily"], ["4h", "4-hour"]]} />}
      >
        <dl className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-4">
          <Stat label="Trend"><Trend value={tech.trend} /></Stat>
          <Stat label="RSI(14)" note={tech.rsi_state}>{num(tech.rsi_14, 1)}</Stat>
          <Stat label="MACD histogram" note={tech.macd_state}>{num(tech.macd_hist, 3)}</Stat>
          <Stat label="ATR(14)" note={tech.atr_pct == null ? null : `${pct(tech.atr_pct)} of price`}>{usd(tech.atr_14)}</Stat>
          <Stat label="SMA20">{usd(tech.sma_20)}</Stat>
          <Stat label="SMA50">{usd(tech.sma_50)}</Stat>
          <Stat label="SMA200">{usd(tech.sma_200)}</Stat>
        </dl>
        <h3 className="mb-3 mt-6 text-sm font-bold">Levels for a long position</h3>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-5">
          <Stat label="Entry">{usd(tech.entry)}</Stat>
          <Stat label="Stop-loss" note="ATR-based">{usd(tech.stop_loss)}</Stat>
          <Stat label="Take-profit" note="ATR-based">{usd(tech.take_profit)}</Stat>
          <Stat label="Range low" note="30 closed candles">{usd(tech.support)}</Stat>
          <Stat label="Range high" note="30 closed candles">{usd(tech.resistance)}</Stat>
        </dl>
      </Section>

      <Section title="Tokenomics and protocol fundamentals">
        <dl className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-4">
          <Stat label="Circulating supply">{num(tokenomics.circulating_supply, 0)}</Stat>
          <Stat label="Circulating share" note={tokenomics.float_pct == null ? "No maximum supply" : "of maximum supply"}>{pct(tokenomics.float_pct, 1)}</Stat>
          <Stat label="Fully diluted valuation">{usd(tokenomics.fdv)}</Stat>
          <Stat label="Total value locked">{usd(defi.tvl)}</Stat>
          <Stat label="Market cap to TVL">{num(tokenomics.mcap_to_tvl)}</Stat>
          <Stat label="FDV to TVL">{num(tokenomics.fdv_to_tvl)}</Stat>
          <Stat label="Fees, 30 days">{usd(defi.fees_30d)}</Stat>
          <Stat label="Fees, 1 year">{usd(defi.fees_1y)}</Stat>
          {defi.dex_volume_30d != null && <Stat label="DEX volume, 30 days">{usd(defi.dex_volume_30d)}</Stat>}
        </dl>
        <h3 className="mb-2 mt-6 text-sm font-bold">Risk flags</h3>
        {tokenomics.flags.length === 0 ? (
          <p className="text-sm text-ink-2">None raised. Checked: circulating share and FDV to TVL.</p>
        ) : (
          <ul className="space-y-1.5 text-sm">
            {tokenomics.flags.map((flag) => (
              <li key={flag} className="flex gap-2">
                <span aria-hidden="true" className="text-warning">▲</span>
                {FLAGS[flag] ?? flag}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Perpetual futures and market mood">
        {facts.headlines_status === "unavailable" && <p className="mb-3 text-sm text-ink-2">CoinDesk headlines are unavailable for this snapshot.</p>}
        <dl className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-4">
          <Stat label="Funding rate" note="annualised">{perp.funding_apr_pct < 0 ? "−" : ""}{pct(perp.funding_apr_pct)}</Stat>
          <Stat label="Open interest">{usd(perp.open_interest_usd)}</Stat>
          <Stat label="Perp volume, 24 hours">{usd(perp.perp_volume_24h_usd)}</Stat>
          <Stat label="Fear and greed index" note={sentiment.fear_greed_label}>{sentiment.fear_greed}</Stat>
        </dl>
      </Section>
    </div>
  );
}

function RiskMonitor({ assets, factsBySymbol, selected, onSelect }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[44rem] text-left text-sm tabular-nums">
        <thead className="text-ink-2">
          <tr className="border-b border-rule">
            {["Asset", "Price", "24 hours", "30 days", "Daily volatility", "RSI(14)", "Trend", "Funding, annualised", "Risk flags"].map((heading) => (
              <th key={heading} scope="col" className="px-3 py-2 font-medium first:pl-0">{heading}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {assets.map(({ symbol, name }) => {
            const facts = factsBySymbol[symbol];
            const daily = facts?.technical["1d"];
            return (
              <tr key={symbol} className={`border-b border-rule ${selected === symbol ? "font-semibold" : ""}`}>
                <th scope="row" className="py-2.5 pr-3 font-[inherit]">
                  <button type="button" onClick={() => onSelect(symbol)} className="underline decoration-rule underline-offset-2 hover:decoration-ink">
                    {name}
                  </button>
                </th>
                {facts ? (
                  <>
                    <td className="px-3">{usd(facts.market.price)}</td>
                    <td className="px-3"><Change value={facts.market.change_24h_pct} /></td>
                    <td className="px-3"><Change value={facts.market.change_30d_pct} /></td>
                    <td className="px-3">{pct(daily.atr_pct)}</td>
                    <td className="px-3">{num(daily.rsi_14, 1)}</td>
                    <td className="px-3"><Trend value={daily.trend} /></td>
                    <td className="px-3">{facts.perp.funding_apr_pct < 0 ? "−" : ""}{pct(facts.perp.funding_apr_pct)}</td>
                    <td className="px-3">{facts.tokenomics.flags.length || "None"}</td>
                  </>
                ) : (
                  <td colSpan={8} className="px-3 text-ink-3">Loading</td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function History({ rows }) {
  if (rows.length === 0) return <p className="text-sm text-ink-2">No notes yet. Notes you request are saved here.</p>;
  return (
    <ul className="divide-y divide-rule text-sm">
      {rows.map((row) => (
        <li key={row.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 py-2.5">
          <span className="w-36 text-ink-2 tabular-nums">{new Date(row.created_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}</span>
          <span className="min-w-0 flex-1">{row.question}</span>
          <Stance value={row.verdict} />
          <span className="text-ink-2 tabular-nums">{row.masked_passages != null && `${row.masked_passages} passages masked · `}{row.audit_removed_figures != null && `${row.audit_removed_figures} figures removed · `}{row.ungrounded} verification flags · {(row.latency_ms / 1000).toFixed(1)}s</span>
        </li>
      ))}
    </ul>
  );
}

export default function App() {
  const [assets, setAssets] = useState([]);
  const [view, setView] = useState(() => new URLSearchParams(location.search).has("entry") ? "Paper trade" : "Ask");
  const [factsBySymbol, setFactsBySymbol] = useState({});
  const [selected, setSelected] = useState(() => {
    const symbol = new URLSearchParams(window.location.search).get("entry");
    return ["ETH", "SOL", "HYPE", "AAVE", "UNI"].includes(symbol) ? symbol : "ETH";
  });
  const [question, setQuestion] = useState("");
  const [chosen, setChosen] = useState("");
  const [attempted, setAttempted] = useState(false);
  const mentioned = mentionedCoins(question);
  const coin = chosen || mentioned[0]?.symbol || "";
  const issue = mentioned.length > 1 || (chosen && mentioned.length && mentioned[0].symbol !== chosen)
    ? "Ask about one coin at a time. Match the selected coin to your question."
    : !coin ? "Choose one of the five supported coins above or type its name or ticker." : "";
  const showIssue = !!issue && (attempted || mentioned.length > 0);
  const [mode, setMode] = useState("debate");
  const [profile, setProfile] = useState("trading_agents");
  const [analysis, setAnalysis] = useState(IDLE);
  const [history, setHistory] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [walletRequest, setWalletRequest] = useState(null);
  const [tradeAsset, setTradeAsset] = useState(selected);
  const [marketsOpened, setMarketsOpened] = useState(false);

  function openMarket(symbol) {
    setSelected(symbol);
    setView("Markets");
    window.scrollTo(0, 0);
  }

  useEffect(() => {
    fetchHistory().then(setHistory).catch(() => {});
    fetchAssets().then(setAssets).catch(error => setLoadError(error.message));
  }, []);

  useEffect(() => {
    if (view === "Markets") setMarketsOpened(true);
  }, [view]);

  useEffect(() => {
    if (!marketsOpened) return;
    for (const { symbol } of assets) {
      fetchFacts(symbol)
        .then(facts => setFactsBySymbol(all => ({ ...all, [symbol]: facts })))
        .catch(error => setLoadError(error.message));
    }
  }, [marketsOpened, assets]);

  async function submit(event) {
    event.preventDefault();
    if (!question.trim() || analysis.status === "running") return;
    setAttempted(true);
    if (issue) return;
    setAttempted(false);
    const asked = mentioned.length ? question.trim() : coin + " — " + question.trim();
    setAnalysis({ status: "running", stage: 0, question: asked });
    try {
      await analyze(asked, (name, data) => {
        if (name === "facts") {
          // Show exactly the data the note is checked against.
          setFactsBySymbol((all) => ({ ...all, [data.symbol]: data }));
          setSelected(data.symbol);
          setAnalysis((a) => ({ ...a, stage: 1, symbol: data.symbol, headlines: data.headlines }));
        } else if (name === "specialists") {
          setAnalysis((a) => ({ ...a, stage: 2, specialists: data }));
        } else if (name === "debate") {
          setAnalysis((a) => ({ ...a, stage: 2 + data.round, debate: [...(a.debate ?? []), data] }));
        } else if (name === "review_progress") {
          setAnalysis(a => ({ ...a, reviewProgress: data.message }));
        } else if (name === "synthesis") {
          setChosen(current => current === chosen ? "" : current);
          setQuestion(current => current === question ? "" : current);
          setAnalysis((a) => ({ ...a, status: "done", report: data }));
        } else {
          setAnalysis((a) => ({ ...a, status: "error", error: data.message }));
        }
      }, mode, profile);
      fetchHistory().then(setHistory).catch(() => {});
    } catch (error) {
      setAnalysis((a) => ({ ...a, status: "error", error: error.message }));
    }
  }

  const facts = factsBySymbol[selected];

  const trading = view === "Paper trade";
  return (
    <main className="mx-auto max-w-6xl px-4 pb-16 sm:px-8">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-rule py-4">
        <span className="text-xl font-bold tracking-tight">Crypto AI</span>
        <nav aria-label="Tools" className="flex flex-wrap gap-1">
          {["Ask", "Markets", "Paper trade", "Wallet", "History"].map(item =>
            <button key={item} aria-pressed={view === item} onClick={() => setView(item)}
              className={`rounded-full px-3 py-2 text-sm font-semibold ${view === item ? "bg-ink text-surface" : "text-ink-2 hover:bg-surface"}`}>
              {item}
            </button>)}
        </nav>
      </header>

      <section hidden={view !== "Ask"} className={`mx-auto max-w-3xl ${analysis.status === "idle" ? "pt-[10vh]" : "pt-8"}`}>
        <h1 className="text-center text-3xl font-semibold tracking-tight sm:text-4xl">Ask about a coin</h1>
        <p id="coin-scope" className="mt-2 text-center text-ink-2">Only these five coins are supported. Ask about one at a time.</p>
        <div role="group" aria-label="Supported coins" className="my-6 flex flex-wrap justify-center gap-2">
          {COINS.map(({ symbol, name }) => (
            <button key={symbol} type="button" aria-pressed={coin === symbol && mentioned.length < 2}
              onClick={() => {
                setChosen(chosen === symbol ? "" : symbol);
                setAttempted(false);
                document.getElementById("question").focus();
              }}
              className="min-w-24 rounded-xl border border-rule bg-surface px-4 py-2 hover:border-ink-2 aria-pressed:border-ink aria-pressed:bg-ink aria-pressed:text-surface sm:flex-1">
              <span className="block font-bold">{symbol}</span>
              <span className="block text-sm">{name}</span>
            </button>
          ))}
        </div>
        <form onSubmit={submit} className="rounded-2xl border border-rule bg-surface p-4 shadow-sm focus-within:border-ink-2">
          <label htmlFor="question" className="sr-only">Ask about one cryptocurrency</label>
          <textarea id="question" rows={2} value={question} onChange={e => setQuestion(e.target.value)}
            onKeyDown={e => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                e.currentTarget.form.requestSubmit();
              }
            }}
            aria-describedby={showIssue ? "coin-scope coin-error" : "coin-scope"} aria-invalid={showIssue}
            placeholder={coin ? "What is driving " + coin + " today?" : "Ask a question, e.g. What are the risks for SOL?"}
            className="block w-full resize-y p-1 text-lg placeholder:text-ink-3 focus-visible:outline-none" />
          {showIssue && <p id="coin-error" role="alert" className="mt-2 text-sm text-critical">{issue}</p>}
          <DebateMode value={profile} onChange={setProfile} disabled={analysis.status === "running"} />
          <div className="mt-3 flex items-center justify-between gap-3">
            <label className="flex items-center gap-2 text-sm text-ink-2">
              <input type="checkbox" checked={mode === "paper"} disabled={analysis.status === "running"}
                onChange={e => setMode(e.target.checked ? "paper" : "debate")} />
              Include paper trade plan
            </label>
            <button type="submit" disabled={!question.trim() || analysis.status === "running"}
              className="rounded-full bg-ink px-5 py-2 font-semibold text-surface disabled:opacity-50">
              {analysis.status === "running" ? "Analyzing…" : coin && !issue ? "Ask about " + coin : "Ask"}
            </button>
          </div>
        </form>
        {analysis.status !== "idle" && <article className="mt-8 break-words font-serif text-lg">
          <ResearchNote analysis={analysis} />
          {analysis.symbol && <button className="mt-4 font-sans text-sm underline" onClick={() => openMarket(analysis.symbol)}>View {analysis.symbol} chart</button>}
        </article>}
      </section>

      {(trading || view === "Markets") && <>
        <nav aria-label="Assets" className="mt-6 flex flex-wrap gap-2">
          {assets.map(({ symbol }) =>
            <button key={symbol} aria-pressed={(trading ? tradeAsset : selected) === symbol}
              onClick={() => trading ? setTradeAsset(symbol) : setSelected(symbol)}
              className="rounded-md bg-surface px-4 py-2 font-semibold aria-pressed:bg-ink aria-pressed:text-surface">{symbol}</button>)}
        </nav>
        {loadError && <p role="alert" className="mt-3 text-critical">{loadError}</p>}
      </>}
      <div hidden={!trading}><EntryWorkflow key={tradeAsset} symbol={tradeAsset} /></div>
      {view === "Markets" && <section className="mt-5">
        {facts ? <Dashboard key={selected} facts={facts} /> : !loadError && <p>Loading market data…</p>}
        <h2 className="mb-3 mt-8 font-bold">Risk monitor</h2>
        <RiskMonitor assets={assets} factsBySymbol={factsBySymbol} selected={selected} onSelect={openMarket} />
      </section>}
      <div hidden={view !== "Wallet"}>
        <Wallet request={walletRequest} onLookup={address => setWalletRequest({ address })} onMarket={openMarket} />
      </div>
      {view === "History" && <section className="mt-8">
        <h2 className="mb-3 font-bold">Recent questions</h2>
        <History rows={history} />
      </section>}
    </main>
  );
}
