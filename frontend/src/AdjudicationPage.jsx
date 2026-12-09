import { useEffect, useState } from "react";
import AnnotationEvidence, { labelName } from "./AnnotationEvidence.jsx";
import { fetchAdjudication, reviewHome, saveAdjudication } from "./api.js";

export default function AdjudicationPage() {
  const [round, setRound] = useState(null);
  const [index, setIndex] = useState(0);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [adjudicator, setAdjudicator] = useState("");

  useEffect(() => {
    fetchAdjudication().then((loaded) => {
      setRound(loaded);
      setIndex(Math.max(0, loaded.cases.findIndex((item) => !item.decision)));
    }).catch((failure) => setError(failure.message));
  }, []);

  const cases = round?.cases;
  const current = cases?.[index];
  const remaining = cases?.filter((item) => !item.decision).length;

  async function record(event) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setError(null);
    const form = new FormData(event.currentTarget);
    try {
      const decision = await saveAdjudication(round.round_id, current.id, form.get("label"), form.get("reason"), adjudicator, form.get("citation"));
      const updated = cases.map((item, i) => (i === index ? { ...item, decision } : item));
      setRound({ ...round, cases: updated });
    } catch (failure) {
      setError(failure.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl px-4 pb-16 pt-8 sm:px-8">
      <p className="text-sm text-ink-2"><a href={reviewHome()} className="underline underline-offset-2">Back to Crypto AI</a></p>
      <h1 className="mt-2 text-3xl font-bold tracking-tight">Intent-label adjudication</h1>
      {!!round && (
        <p className="mt-2 text-ink-2">Round {round.round_id}. Both submissions are frozen. The reviewers agreed on {round.agreements} cases.</p>
      )}
      {error && <p role="alert" className="mt-4 border-l-2 border-critical pl-3 text-sm">{error}</p>}
      {!round && !error && <p className="mt-6 text-ink-2">Loading disagreements</p>}
      {remaining === 0 && (
        <p className="mt-4" role="status">The reference labels are complete. Evaluation also requires eligible cases with exact pre-transaction state.</p>
      )}

      {current && (
        <>
          <div className="mt-6 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm tabular-nums">
            <span className="font-semibold">{remaining} of {cases.length} disagreements to resolve</span>
            <span className="text-ink-2">Case {index + 1}</span>
            <button type="button" onClick={() => setIndex(index - 1)} disabled={saving || index === 0} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">Previous</button>
            <button type="button" onClick={() => setIndex(index + 1)} disabled={saving || index === cases.length - 1} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">Next</button>
            <button type="button" onClick={() => setIndex(cases.findIndex((item) => !item.decision))} disabled={saving || remaining === 0} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">First unresolved</button>
          </div>

          <AnnotationEvidence item={current} />

          <dl className="my-5 grid gap-4 sm:grid-cols-2">
            {Object.entries(current.initial).map(([reviewer, { label, evidence }]) => (
              <div key={reviewer} className="rounded-md border border-rule px-4 py-3">
                <dt className="text-sm text-ink-2">Reviewer {reviewer}</dt>
                <dd className="font-bold">{labelName(label)}</dd>
                {evidence && <dd className="text-sm text-ink-2">{evidence}</dd>}
              </div>
            ))}
          </dl>

          {current.decision ? (
            <section className="rounded-md border border-rule bg-surface px-4 py-3" aria-label="Recorded decision">
              <h2 className="font-bold">{labelName(current.decision.label)}</h2>
              <p>{current.decision.reason}</p>
              <p className="text-sm text-ink-2">Recorded by {current.decision.adjudicator}</p>
            </section>
          ) : (
            <form key={current.id} className="grid gap-3 rounded-md border border-rule bg-surface p-4" onSubmit={record}>
              <label className="grid gap-1 text-sm font-semibold">
                Reference label
                <select name="label" required defaultValue="" disabled={saving} className="rounded-md border border-rule bg-paper px-3 py-2 font-normal">
                  <option value="" disabled>Choose a label</option>
                  {round.classes.map((label) => <option key={label} value={label}>{labelName(label)}</option>)}
                </select>
              </label>
              <details className="text-sm">
                <summary className="cursor-pointer font-semibold">Label definitions</summary>
                <dl className="mt-2 grid gap-2">
                  {round.classes.map((label) => (
                    <div key={label}>
                      <dt className="font-semibold">{labelName(label)}</dt>
                      <dd className="text-ink-2">{round.codebook[label]}</dd>
                    </div>
                  ))}
                </dl>
              </details>
              <label className="grid gap-1 text-sm font-semibold">
                {current.entry_case?.distress_citations?.length > 0 && <span>Distress evidence citation <select name="citation"><option value="">Select if applicable</option>{current.entry_case.distress_citations.map(id => <option key={id}>{id}</option>)}</select></span>}
                Reason for the decision
                <textarea name="reason" rows={3} required disabled={saving} className="rounded-md border border-rule bg-paper px-3 py-2 font-normal" />
              </label>
              <label className="grid gap-1 text-sm font-semibold">
                Adjudicator name or ID
                <input value={adjudicator} onChange={(event) => setAdjudicator(event.target.value)} required disabled={saving} className="rounded-md border border-rule bg-paper px-3 py-2 font-normal" />
              </label>
              <button type="submit" disabled={saving} className="justify-self-start rounded-md bg-ink px-4 py-2 text-sm font-semibold text-surface disabled:opacity-50">Record final decision</button>
            </form>
          )}
        </>
      )}
    </div>
  );
}
