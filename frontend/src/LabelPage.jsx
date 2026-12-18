import { useEffect, useState } from "react";
import AnnotationEvidence, { labelName } from "./AnnotationEvidence.jsx";
import { fetchLabelCases, reviewHome, reviewScope, saveLabel, submitLabels } from "./api.js";

export default function LabelPage({ reviewer }) {
  const [round, setRound] = useState(null);
  const [index, setIndex] = useState(0);
  const [citation, setCitation] = useState("");
  const [note, setNote] = useState("");
  const [reviewerId, setReviewerId] = useState("");
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    fetchLabelCases(reviewer)
      .then((loaded) => {
        const first = loaded.cases.findIndex((item) => !item.label);
        setRound(loaded);
        setIndex(Math.max(0, first));
      })
      .catch((failure) => setError(failure.message));
  }, [reviewer]);

  const cases = round?.cases;
  const current = cases?.[index];
  const editable = round && !round.legacy && !round.submitted_at;
  const done = cases?.filter((item) => item.label).length ?? 0;
  useEffect(() => {
    setNote(current?.evidence ?? "");
    setCitation(current?.evidence_citation ?? "");
  }, [current?.id, current?.evidence, current?.evidence_citation]);

  async function choose(label) {
    if (saving || !editable) return;
    setSaving(true);
    setError(null);
    const evidence = label ? note.trim() : "";
    try {
      const evidence_citation = label === "DISTRESS_LIQUIDATION" ? citation : null;
      await saveLabel(reviewer, round.round_id, current.id, label, evidence, evidence_citation);
      const updated = cases.map((item, i) => (i === index ? { ...item, label, evidence, evidence_citation } : item));
      setRound({ ...round, cases: updated });
      if (label) {
        const next = updated.findIndex((item, i) => i > index && !item.label);
        setIndex(next >= 0 ? next : Math.min(index + 1, updated.length - 1));
      }
    } catch (failure) {
      setError(failure.message);
    } finally {
      setSaving(false);
    }
  }

  async function submit() {
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      const { submitted_at } = await submitLabels(reviewer, round.round_id, reviewerId.trim());
      setRound({ ...round, submitted_at });
      setConfirming(false);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl px-4 pb-16 pt-8 sm:px-8">
      <header>
        <p className="text-sm text-ink-2"><a href={reviewHome()} className="underline underline-offset-2">Back to Crypto AI</a></p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight">Intent labels for reviewer {reviewer}</h1>
        {round?.legacy && (
          <p className="mt-2 text-ink-2">These legacy draft labels are read-only. Run <code>python -m experiments.intent_study annotation-start</code> from the backend folder to start an independent review round.</p>
        )}
        {editable && (
          <p className="mt-2 text-ink-2">Round {round.round_id}. Classify each case independently using the evidence shown. Choices save as drafts until you submit the full review.</p>
        )}
        {round?.submitted_at && (
          <p className="mt-2 text-ink-2" role="status">Your round {round.round_id} submission is locked. <a href={"#adjudicate" + reviewScope()} className="underline underline-offset-2">Adjudication</a> opens after both reviewers submit.</p>
        )}
      </header>

      {error && <p role="alert" className="mt-4 border-l-2 border-critical pl-3 text-sm">{error}</p>}
      {!round && !error && <p className="mt-6 text-ink-2">Loading cases</p>}
      {round?.legacy && !current && <p className="mt-6">No legacy cases are available.</p>}

      {current && (
        <>
          <div className="mt-6 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm tabular-nums">
            <span className="font-semibold">{done} of {cases.length} labelled</span>
            <progress value={done} max={cases.length} className="h-2 w-48" aria-label="Cases labelled" />
            <span className="text-ink-2">Case {index + 1}</span>
            <button type="button" onClick={() => setIndex(index - 1)} disabled={saving || index === 0} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">Previous</button>
            <button type="button" onClick={() => setIndex(index + 1)} disabled={saving || index === cases.length - 1} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">Next</button>
            {editable && (
              <button type="button" onClick={() => setIndex(cases.findIndex((item) => !item.label))} disabled={saving || done === cases.length} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">First unlabelled</button>
            )}
          </div>

          {editable && done === cases.length && (
            <div className="mt-4 flex flex-wrap items-center gap-3">
              {confirming ? (
                <>
                  <p className="text-sm">Submitting freezes your labels and reasons.</p>
                  <label className="text-sm font-semibold">Your assigned reviewer ID
                    <input required disabled={saving} value={reviewerId} onChange={(event) => setReviewerId(event.target.value)}
                      className="ml-2 rounded-md border border-rule bg-paper px-3 py-2 font-normal" />
                  </label>
                  <button type="button" onClick={submit} disabled={saving || !reviewerId.trim()} className="rounded-md bg-ink px-4 py-2 text-sm font-semibold text-surface disabled:opacity-50">Confirm submission</button>
                  <button type="button" onClick={() => setConfirming(false)} disabled={saving} className="text-sm underline underline-offset-2">Cancel</button>
                </>
              ) : (
                <button type="button" onClick={() => setConfirming(true)} disabled={saving} className="rounded-md bg-ink px-4 py-2 text-sm font-semibold text-surface disabled:opacity-50">Submit review</button>
              )}
            </div>
          )}

          <AnnotationEvidence item={current} legacy={round.legacy} />

          {editable ? (
            <>
              <label htmlFor="evidence" className="mt-5 block text-sm font-bold">Explain the evidence before selecting a label</label>
              <input id="evidence" value={note} onChange={(event) => setNote(event.target.value)} disabled={saving} className="mt-1 w-full rounded-md border border-rule bg-surface px-4 py-2 text-sm" />
              {round.classes.includes("DISTRESS_LIQUIDATION") && (
                <label className="mt-3 block text-sm font-bold">
                  Distress evidence citation
                  <select className="mt-1 block w-full rounded-md border border-rule bg-surface p-2"
                    value={citation} onChange={(event) => setCitation(event.target.value)} disabled={saving}>
                    <option value="">{current.entry_case?.distress_citations?.length ? "Select for a distress label" : "No verified distress evidence"}</option>
                    {current.entry_case?.distress_citations?.map((id) => <option key={id}>{id}</option>)}
                  </select>
                </label>
              )}
              <div className="mt-4 grid gap-3 sm:grid-cols-2">
                {round.classes.map((key) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={current.label === key}
                    disabled={saving || !note.trim() || (key === "DISTRESS_LIQUIDATION" && !citation)}
                    onClick={() => choose(key)}
                    className={`rounded-md border px-4 py-3 text-left disabled:opacity-50 ${current.label === key ? "border-ink bg-ink text-surface" : "border-rule bg-surface hover:border-ink"}`}
                  >
                    <span className="block font-semibold">{labelName(key)}</span>
                    <span className={`block text-sm ${current.label === key ? "" : "text-ink-2"}`}>{round.codebook[key]}</span>
                  </button>
                ))}
              </div>
              {current.label && <button type="button" onClick={() => choose("")} disabled={saving} className="mt-3 text-sm underline underline-offset-2">Clear this label</button>}
            </>
          ) : (
            <div className="mt-5">
              <h2 className="text-sm font-bold">{round.legacy ? "Legacy draft label" : "Submitted label"}</h2>
              <p>{current.label ? labelName(current.label) : "No label recorded"}</p>
              {current.evidence_citation && current.evidence_citation !== current.evidence && <p>Citation · {current.evidence_citation}</p>}
              {current.evidence && <p className="text-sm text-ink-2">{current.evidence}</p>}
            </div>
          )}
        </>
      )}
    </div>
  );
}
