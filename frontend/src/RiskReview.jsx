export function DebateMode({ value, onChange, disabled }) {
  return <label className="flex flex-wrap items-center gap-2 text-sm text-ink-2">
    Debate
    <select className="rounded-lg border border-rule bg-surface px-2 py-1 text-ink"
      disabled={disabled} value={value} onChange={e => onChange(e.target.value)}>
      <option value="trading_agents">Full risk review · 10 calls</option>
      <option value="economy">Economy · 6 calls</option>
    </select>
  </label>;
}

const roleNames = {
  macro: "Macro", technical: "Technical", onchain: "On-chain", sentiment: "Sentiment",
  r1_bull: "Bull opening", r1_bear: "Bear opening", r2_bull: "Bull rebuttal", r2_bear: "Bear rebuttal",
  research_lead: "Research lead", review_aggressive: "Aggressive review",
  review_conservative: "Conservative review", review_neutral: "Neutral review", risk_manager: "Risk manager",
};

function Evidence({ data }) {
  if (!data) return null;
  const { roles, fields, reference_vs_sma20: trend } = data;
  const uses = Object.fromEntries(Object.keys(fields).map(path => [path,
    Object.values(roles).filter(rows => rows.some(row => row.fields.includes(path))).length]));
  return <details className="border-t border-rule pt-2">
    <summary className="cursor-pointer font-semibold">Check agent sources · {Object.keys(fields).length} distinct fields</summary>
    <p className="mt-2 text-ink-2">Cited values match the saved snapshot. An agent can still interpret a value incorrectly. Repeated citations share the same observation.</p>
    {Object.entries(trend).map(([frame, side]) =>
      <p key={frame}>Computed check · {frame} reference entry is {side} its 20-period average.</p>)}
    {Object.entries(roleNames).map(([role, name]) => roles[role] && (
      <details key={role} className="mt-2 rounded-lg border border-rule p-2 [overflow-wrap:anywhere]" open={role === "risk_manager"}>
        <summary className="cursor-pointer font-semibold">{name} · {roles[role].length} cited claims</summary>
        {!roles[role].length && <p>No matching citation available.</p>}
        {roles[role].map((row, i) => <div key={i} className="mt-2">
          <p>{row.claim}</p>
          {row.fields.map(path => {
            const f = fields[path];
            return <div key={path} className="my-1 border-l-2 border-rule pl-2 text-xs leading-5">
              <code>{path}</code> · <strong>{String(f.value)}</strong> {f.unit !== "unknown" && f.unit}
              <div>{f.source} · {f.observation_interval} · Source time {f.source_timestamp}</div>
              {uses[path] > 1 && <div>Shared by {uses[path]} role outputs</div>}
            </div>;
          })}
        </div>)}
      </details>
    ))}
  </details>;
}

export default function RiskReview({ review }) {
  if (!review) return null;
  const { research, reviewers, disagreement, reconsider_if } = review;
  const masked = Object.values(review.evidence?.masked_passages ?? {}).reduce((a, b) => a + b, 0);
  return <section className="my-3 space-y-2 border-t border-rule pt-3 text-sm leading-6">
    <h4 className="font-bold">Risk review</h4>
    {review.evidence && <div className="rounded-lg border border-rule p-3">
      <p className="font-semibold">Evidence checks · {masked} {masked === 1 ? "passage" : "passages"} masked</p>
      <p>Flags indicate unsupported or conflicting statements. A clean check cannot establish that every claim is true.</p>
      {masked > 0 && review.evidence.flags && <details>
        <summary className="cursor-pointer font-semibold">Why content was masked</summary>
        {Object.entries(review.evidence.flags).map(([stage, flags]) =>
          <div key={stage} className="mt-2 [overflow-wrap:anywhere]">
            <strong>{roleNames[stage] ?? (stage === "panel" ? "Specialists" : stage)}</strong>
            {flags.map((flag, i) => <p key={i}>{flag.field} · {flag.reason}</p>)}
          </div>)}
      </details>}
    </div>}
    {new Set(Object.values(reviewers).map(r => r.recommendation)).size > 1 &&
      <p className="font-semibold text-warning">Reviewers disagree</p>}
    {review.manager_proposal && <p>The daily levels failed validation. The system blocked the manager’s proposal ({review.manager_proposal}).</p>}
    <p><strong>How the manager weighed the evidence</strong> {disagreement}</p>
    <p><strong>When to reassess</strong> {reconsider_if}</p>
    <details>
      <summary className="cursor-pointer font-semibold">Research lead and three risk opinions</summary>
      <p className="mt-2 text-ink-2">These roles use the same model and snapshot. Their opinions carry no extra points.</p>
      <p className="mt-2"><strong>Research lead</strong> {research.thesis}</p>
      <p><strong>Unresolved concern</strong> {research.unresolved}</p>
      <p><strong>What would invalidate the case</strong> {research.invalidation}</p>
      {Object.entries(reviewers).map(([role, opinion]) =>
        <div key={role} className="mt-3 border-t border-rule pt-2">
          <h5 className="font-semibold capitalize">{role} · {opinion.recommendation}</h5>
          <p>{opinion.rationale}</p>
          <p><strong>Early warning</strong> {opinion.warning}</p>
        </div>)}
    </details>
    <Evidence data={review.evidence} />
  </section>;
}
