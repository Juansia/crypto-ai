"""Build the public debate record from checked claims and the frozen snapshot."""
import math

from .stage_a_artifacts import leaves


def comparisons(view):
    """Compute comparisons with the matching candle reference, never the live quote."""
    result = {}
    for frame in ("1d", "4h"):
        row = view["technical"].get(frame, {})
        price, mean = row.get("entry"), row.get("sma_20")
        if all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in (price, mean)):
            result[frame] = "above" if price > mean else "below" if price < mean else "equal to"
    return result


class DebateEvidence:
    def __init__(self, view, manifest):
        self.values = dict(leaves(view))
        self.manifest = manifest
        self.roles = {}
        self.masked = {}
        self.flags = {}
        self.comparisons = comparisons(view)

    def capture(self, stage, note, diff):
        self.masked[stage] = len(diff)
        if diff:
            self.flags[stage] = [{"field": d["path"].removeprefix("note."), "reason": d["reason"]} for d in diff]
        sections = ({k: note[k] for k in ("macro", "technical", "onchain", "sentiment")}
                    if stage == "panel" else {stage: note})
        for role, section in sections.items():
            rows = []
            for claim in section.get("claims", []):
                paths = claim["snapshot_field_paths"]
                if not paths or "[unverified]" in claim["claim_text"]:
                    continue
                rows.append({"claim": claim["claim_text"], "fields": list(dict.fromkeys(paths))})
            self.roles[role] = rows

    def paths(self):
        return {role: sorted({p for row in rows for p in row["fields"]})
                for role, rows in sorted(self.roles.items())}

    def export(self):
        paths = self.paths()
        fields = {}
        for path in sorted({p for group in paths.values() for p in group}):
            # The model sees plain headline strings. The original manifest stores objects.
            original = path + ".title" if path.startswith("headlines.") else path
            meta = self.manifest.get(original, {})
            fields[path] = {"value": self.values[path], **{
                k: meta.get(k, "unknown") for k in
                ("source", "source_timestamp", "unit", "observation_interval")
            }}
        return {"version": 2, "roles": dict(sorted(self.roles.items())), "fields": fields,
                "flags": dict(sorted(self.flags.items())),
                "masked_passages": dict(sorted(self.masked.items())),
                "reference_vs_sma20": self.comparisons}
