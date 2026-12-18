"""Blinded human claim audit and independent, optional MiniCheck scores."""
import argparse
import json
import re
from experiments.annotation import agreement
from pathlib import Path
from app.stage_a_artifacts import digest, leaves, stamp, write

LABELS={"supported","contradicted","insufficiently_evidenced","nonfactual"}
BLINDED_VERSION = "final_explanation_v1"
TREND=re.compile(r"\b(rose|fell|increased|decreased|rising|falling|improved|worsened)\b",re.I)


def atomic(text):
    # Split on clause boundaries; preserve enumerations such as "ETH and SOL".
    return [s.strip(" ,") for s in re.split(r"(?<=[.!?])\s+|;\s*|\s+(?:and|but|while|whereas)\s+(?=[^.,;!?]{0,55}\b(?:rose|fell|is|are|was|were|increased|decreased|remains?)\b)",text,flags=re.I) if s.strip()]


def packet(raw,view,snapshot_id,manifest,when, *, final_only=False):
    claims=[]
    structured=raw.get("claims",[])
    note={k:raw[k] for k in ("bull_case","bear_case","answer","risk_notes") if k in raw}
    if final_only:
        review = raw.get("risk_review", {})
        note.update({k: review[k] for k in ("disagreement", "reconsider_if") if k in review})
    visible_fields=dict(leaves(view))
    # Each mask can stand for a different rejected statement. Only merge visible text.
    passages = {}
    sources = [(text, None) for text in note.values()]
    sources.extend((claim["claim_text"], claim) for claim in structured)
    for source, claim in sources:
        for passage in atomic(source):
            # Consecutive redacted sentences can lose their original punctuation.
            pieces = re.split(r"(?<=\[unverified\])\s+(?=\[unverified\])", passage)
            for text in pieces:
                key = len(passages) if "[unverified]" in text else text.rstrip(".,;:!?").strip()
                if final_only and claim is not None and key not in passages:
                    # Structured citations can link a final passage, but are
                    # not additional user-visible assertions in their own right.
                    continue
                _, links = passages.setdefault(key, (text, []))
                if claim is not None:
                    links.append(claim)
    for i, (text, links) in enumerate(passages.values()):
        paths=list(dict.fromkeys(p for c in links for p in c["snapshot_field_paths"] if p in visible_fields))
        sources=[manifest.get(p,manifest.get(p+".title",{})).get("source","missing_link") for p in paths]
        evidence_fields = []
        for path in paths:
            meta = manifest.get(path, manifest.get(path+".title", {}))
            evidence_fields.append({"path":path, "value":visible_fields[path], **{
                k:meta.get(k,"unknown") for k in ("instrument","source","unit","observation_interval","source_timestamp")
            }})
        claims.append({"claim_id":digest([snapshot_id,i,text]),"text":text,"snapshot_id":snapshot_id,
                       "field_path":paths or ["missing_link"],"source":sources or ["missing_link"],
                       "evidence_fields":evidence_fields,
                       "unit_or_window":[c["unit_or_window"] for c in links] or ["missing_link"],
                       "requires_multi_timestamp":bool(TREND.search(text)),"label":""})
    if final_only:
        # The alias is unique per explanation. No generation clock, method
        # names, private checkpoint metadata or role-specific field names.
        # Avoid leaking the single/debate schema through a fixed line count.
        return {"schema_version": BLINDED_VERSION, "snapshot_id": snapshot_id,
                "note": " ".join(note.values()), "evidence": view, "claims": claims}
    return {**stamp(when),"snapshot_id":snapshot_id,"note":note,"evidence":view,"claims":claims,
            "blinding_note":"Explicit venue citations may identify supplementary evidence."}


def audit(packet,labels):
    expected={c["claim_id"] for c in packet["claims"]}
    if not isinstance(labels,dict) or not labels.keys()<=expected or any(v not in LABELS for v in labels.values()):
        raise ValueError("Invalid claim ID or review label")
    factual=[v for v in labels.values() if v!="nonfactual"]
    denom=len(expected)-sum(v=="nonfactual" for v in labels.values())
    return {"factual_labeled":len(factual),"pending":len(expected)-len(labels),
            "annotation_coverage":len(factual)/denom if denom else None,
            "contradicted_rate":factual.count("contradicted")/len(factual) if factual else None,
            "supported_rate":factual.count("supported")/len(factual) if factual else None,
            "decidable_fraction":sum(v!="insufficiently_evidenced" for v in factual)/len(factual) if factual else None}


def _review_metadata(packet):
    if packet.get("schema_version") == BLINDED_VERSION:
        return {"schema_version": BLINDED_VERSION}
    return stamp(packet["utc_timestamp"])


def submission_template(packet):
    return {**_review_metadata(packet), "packet_hash":digest(packet),
            "allowed_labels":sorted(LABELS), "labels":{c["claim_id"]:"" for c in packet["claims"]}}


def minicheck(packet,checker,labels):
    audit(packet,labels)
    rows=packet["claims"]
    doc=json.dumps(packet["evidence"],sort_keys=True,ensure_ascii=False)
    predicted,probs,*_=checker.score(docs=[doc]*len(rows),claims=[r["text"] for r in rows]) if rows else ([],[])
    scores=[{"claim_id":r["claim_id"],"support_score":float(p),"prediction":bool(v)}
            for r,v,p in zip(rows,predicted,probs,strict=True)]
    paired = [(labels[row["claim_id"]], "supported" if row["prediction"] else "contradicted")
              for row in scores if labels.get(row["claim_id"]) in ("supported", "contradicted")]
    stats = agreement(paired, ("supported", "contradicted"))
    matrix = stats["confusion_matrix"]
    tp = matrix["supported"]["supported"]
    fp = matrix["contradicted"]["supported"]
    fn = matrix["supported"]["contradicted"]
    return {"checker": "lytang/MiniCheck-Flan-T5-Large", "scores": scores, "paired_decidable": len(paired),
            "agreement": stats["matched"] / len(paired) if paired else None,
            "cohens_kappa": stats["cohens_kappa"], "confusion_matrix": matrix,
            "support_precision": tp / (tp + fp) if tp + fp else None,
            "support_recall": tp / (tp + fn) if tp + fn else None,
            "support_f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("import","minicheck"))
    for name in ("packet","labels","output"):
        parser.add_argument(name,type=Path)
    a=parser.parse_args()
    p=json.loads(a.packet.read_bytes())
    doc=json.loads(a.labels.read_bytes())
    if doc["packet_hash"]!=digest(p):
        raise ValueError("The annotations refer to a different packet")
    if not isinstance(doc["labels"],dict):
        parser.error("labels must map claim IDs to review labels")
    labels={k:v for k,v in doc["labels"].items() if v!=""}
    result=audit(p,labels)
    if a.mode=="minicheck":
        try:
            from minicheck.minicheck import MiniCheck
        except ImportError:
            parser.error("MiniCheck scoring requires the optional MiniCheck package and model weights.")
        result=minicheck(p,MiniCheck(model_name="flan-t5-large"),labels)
    if a.output.exists() or a.output.resolve() in (a.packet.resolve(),a.labels.resolve()):
        parser.error("Choose a new output file")
    write(a.output,{**_review_metadata(p),"kind":a.mode,"packet_hash":digest(p),**result})
