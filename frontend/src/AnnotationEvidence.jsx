import { CaseEvidence } from "./EntryWorkflow.jsx";

const CLASS_NAMES = {
  LEVERAGING: "Leveraging",
  DELEVERAGING: "Deleveraging",
  REFINANCING: "Refinancing",
  COLLATERAL_ADDED: "Collateral added",
  COLLATERAL_WITHDRAWN: "Collateral withdrawn",
  SAVINGS: "Savings deposit or withdrawal",
  SHORT_TERM_CYCLING: "Short-term cycling",
  INSUFFICIENT: "Insufficient evidence",
};

export function labelName(label) {
  return CLASS_NAMES[label] ?? label;
}

export default function AnnotationEvidence({ item, legacy = false }) {
  if (item.entry_case) return <CaseEvidence item={item.entry_case} />;
  return (
    <div className="mt-4 rounded-lg bg-surface px-5 py-5 sm:px-7">
      <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
        <div>
          <dt className="text-sm text-ink-2">Target transaction, {item.time_utc} UTC</dt>
          <dd className="text-lg font-semibold">{item.target}</dd>
          {legacy && (
            <dd className="text-sm">
              <a href={item.transaction} target="_blank" rel="noreferrer" className="underline underline-offset-2">Open on Etherscan</a>
            </dd>
          )}
        </div>
        <div>
          <dt className="text-sm text-ink-2">{legacy ? "Previous-block position" : "Position evidence"}</dt>
          <dd>{item.state_before}</dd>
          {item.state_is_stale === "yes" && item.state_status !== "exact" && (
            <dd className="mt-1 text-sm">The account acted earlier in the target block. The previous-block snapshot may be stale.</dd>
          )}
        </div>
        <div className="sm:col-span-2">
          <dt className="text-sm text-ink-2">Account</dt>
          <dd className="break-all font-mono text-sm">{item.account}</dd>
        </div>
      </dl>

      <h2 className="mb-2 mt-6 text-sm font-bold">Aave and Spark activity from the prior seven days, oldest first</h2>
      {item.history.startsWith("none") ? (
        <p className="text-sm text-ink-2">No prior pool activity found in the seven-day window.</p>
      ) : (
        <ol className="divide-y divide-rule text-sm tabular-nums">
          {item.history.split(" | ").map((line, index) => (
            <li key={index} className="flex gap-4 py-1.5">
              <span className="w-24 shrink-0 text-ink-2">{line.slice(0, 11)}</span>
              <span>{line.slice(12)}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
