import { pct, usd } from "./format.js";
import { Stance, Stat } from "./ui.jsx";
import MarketGrade from "./MarketGrade.jsx";
import RiskReview from "./RiskReview.jsx";
import TokenUsage from "./TokenUsage.jsx";

const SPECIALISTS = [
  ["macro", "Macro"],
  ["technical", "Technical"],
  ["onchain", "On-chain and tokenomics"],
  ["sentiment", "Sentiment"],
];
const STAGES = [
  "Checking your question and loading market data",
  "Specialists are writing",
  "Round 1: bull and bear open",
  "Round 2: bull and bear rebut",
  "Risk manager is deciding",
];
const DECISION = {
  approve: { glyph: "●", color: "text-good", label: "Approved as computed" },
  reduce: { glyph: "▲", color: "text-warning", label: "Approved at a smaller size" },
  reject: { glyph: "✕", color: "text-critical", label: "Rejected" },
};

function Debate({ rounds }) {
  return (
    <div className="border-t border-rule pt-5">
      <h3 className="mb-1 font-sans text-sm font-bold">Bull versus bear debate</h3>
      <p className="mb-3 font-sans text-sm text-ink-2">
        Two researchers argue from the same data. Round 2 answers the other side's round 1.
      </p>
      <div className="space-y-4">
        {rounds.map((turn) => (
          <div key={turn.round} className="grid gap-4 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
            {[["bull", "Bull"], ["bear", "Bear"]].map(([side, title]) => (
              <div key={side}>
                <h4 className="mb-1 font-sans text-sm font-semibold">
                  {title}, round {turn.round}{turn.round > 1 ? " (rebuttal)" : ""}
                </h4>
                <p className="leading-7">{turn[side]}</p>
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function Progress({ stage }) {
  return (
    <ol className="space-y-2 font-sans text-sm">
      {STAGES.map((text, index) => (
        <li key={text} className={index < stage ? "text-ink-3" : index === stage ? "font-semibold" : "text-ink-3"}>
          <span aria-hidden="true" className="mr-2 inline-block w-4">{index < stage ? "✓" : index === stage ? "…" : ""}</span>
          {text}
        </li>
      ))}
    </ol>
  );
}

function Gate({ removed }) {
  if (removed.length === 0) {
    return (
      <p className="font-sans text-sm text-ink-2">
        <span aria-hidden="true" className="mr-1.5 text-good">✓</span>
        The final number check found no additional figures to remove. Interpretation may still be incorrect.
      </p>
    );
  }
  return (
    <p className="font-sans text-sm text-ink-2">
      <span aria-hidden="true" className="mr-1.5 text-critical">✕</span>
      The numeric checks removed {removed.length} {removed.length === 1 ? "figure" : "figures"}.
      {" "}<span className="tabular-nums text-ink">{removed.join(", ")}</span>
    </p>
  );
}

function PaperPlan({ plan }) {
  const status = { active: "Simulated long", cash: "Stay in cash", unavailable: "Plan unavailable" }[plan.status];
  return (
    <section className="rounded-md border border-rule bg-surface p-4 font-sans">
      <h3 className="text-base font-bold">Daily paper plan</h3>
      <p className="mt-1 text-sm font-semibold">{status}</p>
      <p className="mt-2 text-sm text-ink-2">{plan.reason}</p>
      {plan.status === "active" && (
        <>
          <dl className="mt-4 grid grid-cols-2 gap-x-3 gap-y-4">
            <Stat label="Reference entry">{usd(plan.reference_entry)}</Stat>
            <Stat label="Paper allocation">{pct(plan.allocation_pct)}</Stat>
            <Stat label="Stop-loss">{usd(plan.stop_loss)}</Stat>
            <Stat label="Take-profit">{usd(plan.take_profit)}</Stat>
            <Stat label="Risk at reference levels">{pct(plan.stop_risk_pct)}</Stat>
            <Stat label="Holding horizon">{plan.horizon_days} days</Stat>
          </dl>
          <p className="mt-3 text-sm text-ink-2">Paper entry uses the next UTC daily open on Hyperliquid if it falls between the stop and target. Gaps and trading costs can change the loss.</p>
        </>
      )}
    </section>
  );
}

export default function ResearchNote({ analysis }) {
  const { status, stage, question, specialists, debate, report, error, headlines } = analysis;

  if (status === "idle") return null;

  const scored = specialists
    ? [...specialists.headlines].sort((a, b) => b.score - a.score).slice(0, 6).filter((h) => headlines?.[h.index])
    : [];

  return (
    <div className="space-y-6">
      <p className="font-sans text-sm text-ink-2">“{question}”</p>

      {status === "error" && (
        <p role="alert" className="border-l-2 border-critical pl-3 font-sans text-sm">
          {error}
        </p>
      )}
      {status === "running" && (analysis.reviewProgress
        ? <p role="status" className="my-3 text-sm">{analysis.reviewProgress}</p>
        : <Progress stage={stage} />)}

      {report && (
        <>
          <div>
            <div className="mb-2 flex items-center gap-4 font-sans">
              <Stance value={report.verdict} />
              <span className="text-sm text-ink-2">Confidence: {report.confidence}</span>
            </div>
            <p className="text-xl leading-8">{report.answer}</p>
          </div>
          {report.ungrounded.length > 0 && <Gate removed={report.ungrounded} />}

          {report.market_grade && <section className="rounded-lg border border-rule bg-surface p-4 font-sans text-sm">
            <h3 className="mb-2 font-bold">Stage A · {report.market_grade.points == null ? "Score withheld" : report.market_grade.points + " / 50"}</h3>
            <MarketGrade grade={report.market_grade} />
            <p className="mt-2 text-ink-2">For the full decision, run Paper trade. It checks wallets and historical cases separately.</p>
          </section>}
          {report.trade_decision && (
            <div>
              <h3 className="mb-1 font-sans text-sm font-bold">Paper trade</h3>
              <p className="mb-1 inline-flex items-center gap-1.5 font-sans font-semibold">
                <span aria-hidden="true" className={`text-xs ${DECISION[report.trade_decision].color}`}>{DECISION[report.trade_decision].glyph}</span>
                {DECISION[report.trade_decision].label}
              </p>
              <p className="leading-7">{report.risk_notes}</p>
              <RiskReview review={report.risk_review} />
            </div>
          )}
          {report.paper_plan && <PaperPlan plan={report.paper_plan} />}
        </>
      )}

      {report && <details className="space-y-5">
        <summary className="cursor-pointer font-sans text-sm font-semibold">Analysis details</summary>
        {report.ungrounded.length === 0 && <Gate removed={report.ungrounded} />}
        <TokenUsage usage={report.token_usage} />
        <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
          <div>
            <h3 className="mb-1 font-sans text-sm font-bold">Bull case</h3>
            <p className="leading-7">{report.bull_case}</p>
          </div>
          <div>
            <h3 className="mb-1 font-sans text-sm font-bold">Bear case</h3>
            <p className="leading-7">{report.bear_case}</p>
          </div>
        </div>
        {debate?.length > 0 && <Debate rounds={debate} />}

        {specialists && (
          <div className="space-y-4 border-t border-rule pt-5">
            {SPECIALISTS.map(([key, title]) => (
              <div key={key}>
                <div className="mb-1 flex items-baseline justify-between gap-3">
                  <h3 className="font-sans text-sm font-bold">{title}</h3>
                  <Stance value={specialists[key].stance} />
                </div>
                <p className="leading-7">{specialists[key].analysis}</p>
              </div>
            ))}
          </div>
        )}

        {scored.length > 0 && (
          <div className="border-t border-rule pt-5">
            <h3 className="mb-1 font-sans text-sm font-bold">Headlines by impact</h3>
            <p className="mb-3 font-sans text-sm text-ink-2">Scored by the model from 0 (irrelevant) to 10 (market-moving).</p>
            <ul className="space-y-3 font-sans text-sm">
              {scored.map((h) => (
                <li key={h.index} className="grid grid-cols-[2rem_1fr] gap-x-3">
                  <span className="text-lg font-semibold tabular-nums leading-6">{h.score}</span>
                  <span>
                    <a href={headlines[h.index].link} target="_blank" rel="noreferrer" className="underline decoration-rule underline-offset-2 hover:decoration-ink">
                      {headlines[h.index].title}
                    </a>
                    <span className="mt-0.5 block"><Stance value={h.label} /></span>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </details>}
    </div>
  );
}
