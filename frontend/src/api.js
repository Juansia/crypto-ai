async function getJson(path, options) {
  if (path.startsWith("/api/intent-labels/") || path.startsWith("/api/intent-adjudication")) {
    path += reviewScope();
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("Cannot reach the backend. Start it with: uvicorn app.main:app");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `Request failed (${response.status})`);
  }
  return response;
}

// Entry reviews use a frozen, per-asset cohort. The thesis review URLs have no scope.
export function reviewScope() {
  const [, query] = window.location.hash.split("?");
  const params = new URLSearchParams(query);
  return params.has("asset") && params.has("cohort")
    ? "?" + new URLSearchParams({ asset: params.get("asset"), cohort: params.get("cohort") }) : "";
}

export function reviewHome() {
  const params = new URLSearchParams(reviewScope());
  return params.has("cohort") ? "?" + new URLSearchParams({ entry: params.get("asset"), cohort: params.get("cohort") }) : "#";
}

function entryPath(symbol, suffix, cohort) {
  return `/api/entry/${encodeURIComponent(symbol)}${suffix}` + (cohort ? "?" + new URLSearchParams({ cohort }) : "");
}
export const entryCases = (symbol, cohort, signal) => getJson(entryPath(symbol, "/cases", cohort), { signal }).then(r => r.json());
export const freezeCases = (symbol, id, signal, policy = "pilot_v1", reconstruct = false) => getJson(entryPath(symbol, "/cohorts/" + encodeURIComponent(id)) + "?" + new URLSearchParams({ policy_version: policy, reconstruct, include_replay: reconstruct }), { method: "POST", signal }).then(r => r.json());
export const runEntry = async (symbol, cohort, signal, onEvent, policy = "pilot_v1", profile = "economy") =>
  readEvents(await getJson(entryPath(symbol, "", cohort) + (cohort ? "&" : "?") + new URLSearchParams({ policy_version: policy, profile }), { signal }), onEvent);

export const fetchAssets = () => getJson("/api/assets").then((r) => r.json());
export const fetchFacts = (symbol) => getJson(`/api/facts/${symbol}`).then((r) => r.json());
export const fetchHistory = () => getJson("/api/history").then((r) => r.json());
export const fetchIntentStudy = () => getJson("/api/intent-study").then((r) => r.json());
export const fetchLabelCases = (reviewer) => getJson(`/api/intent-labels/${reviewer}`).then((r) => r.json());
function writeJson(path, method, payload) {
  return getJson(path, {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  }).then((response) => response.json());
}
export const saveLabel = (reviewer, roundId, id, label, evidence, evidenceCitation) =>
  writeJson(`/api/intent-labels/${reviewer}/${encodeURIComponent(id)}`, "PUT", { round_id: roundId, label, evidence, evidence_citation: evidenceCitation });
export const submitLabels = (reviewer, roundId, reviewerId) =>
  writeJson(`/api/intent-labels/${reviewer}/submission`, "POST", { round_id: roundId, reviewer_id: reviewerId });
export const fetchAdjudication = () => getJson("/api/intent-adjudication").then((r) => r.json());
export const saveAdjudication = (roundId, id, label, reason, adjudicator, evidenceCitation) =>
  writeJson(`/api/intent-adjudication/${encodeURIComponent(id)}`, "PUT", { round_id: roundId, label, reason, adjudicator, evidence_citation: evidenceCitation });
export const fetchWallet = (address, signal) => getJson(`/api/wallet/${encodeURIComponent(address)}`, { signal }).then((r) => r.json());

// Reads the server-sent event stream: onEvent("facts" | "specialists" | "synthesis" | "error", data).
export async function analyze(question, onEvent, mode = "debate", profile) {
  const params = new URLSearchParams({ q: question, mode });
  if (profile) params.set("profile", profile);
  const response = await getJson(`/api/analyze?${params}`);
  return readEvents(response, onEvent);
}

async function readEvents(response, onEvent) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    let cut;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const [eventLine, dataLine] = buffer.slice(0, cut).split("\n");
      buffer = buffer.slice(cut + 2);
      onEvent(eventLine.slice("event: ".length), JSON.parse(dataLine.slice("data: ".length)));
    }
  }
}
