"""Typed Stage A responses and traceable checks against the role's own evidence."""
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .engines.verify import check, fact_values, timestamp_field
from .stage_a_artifacts import leaves
from .engines.financial_checks import screen

Stance = Literal["bullish","bearish","neutral"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Strict):
    claim_text: str = Field(min_length=1)
    cited_values: list[str]
    snapshot_field_paths: list[str]
    unit_or_window: str

    @model_validator(mode="after")
    def paired(self):
        if len(self.cited_values) != len(self.snapshot_field_paths):
            raise ValueError("Supply one value for each cited snapshot field path.")
        return self


class View(Strict):
    stance: Stance
    analysis: str
    claims: list[Claim] = Field(min_length=1)


class Headline(Strict):
    index: int = Field(strict=True, ge=0)
    score: int = Field(strict=True, ge=0,le=10)
    label: Stance


class Panel(Strict):
    macro: View
    technical: View
    onchain: View
    sentiment: View
    headlines: list[Headline]


class Argument(Strict):
    argument: str
    claims: list[Claim] = Field(min_length=1)


class Risk(Strict):
    bull_case: str
    bear_case: str
    answer: str
    risk_notes: str
    confidence: Literal["low","medium","high"]
    verdict: Stance
    trade_decision: Literal["approve","reduce","reject"]
    claims: list[Claim] = Field(min_length=1)


class ResearchBrief(Strict):
    thesis: str = Field(min_length=1)
    unresolved: str = Field(min_length=1)
    invalidation: str = Field(min_length=1)
    claims: list[Claim] = Field(min_length=1)


class RiskReview(Strict):
    recommendation: Literal["approve", "reduce", "reject"]
    rationale: str = Field(min_length=1)
    warning: str = Field(min_length=1)
    claims: list[Claim] = Field(min_length=1)


class ReviewedRisk(Risk):
    disagreement: str = Field(min_length=1)
    reconsider_if: str = Field(min_length=1)


def equal(value, cited):
    if isinstance(value,(float,int)) and not isinstance(value,bool):
        try:
            return Decimal(str(value)) == Decimal(cited)
        except InvalidOperation:
            return False
    return value is not None and str(value) == cited


def checked(raw, evidence, manifest, *, financial=False):
    """Check bound paths, values and scope before the legacy narrative gate."""
    fields = dict(leaves(evidence))
    diff = []

    def visit(obj, path, allowed=None, cited=None):
        if isinstance(obj,dict):
            bound = allowed
            sources = cited
            if "claims" in obj:
                bound = []
                sources = set()
                claims = []
                for i,c in enumerate(obj["claims"]):
                    paths = c["snapshot_field_paths"]
                    valid = all(p in fields and equal(fields[p],v) for p,v in zip(paths,c["cited_values"]))
                    scope = c["unit_or_window"].casefold()
                    for p in paths:
                        meta = manifest.get(p,{})
                        units = {str(meta.get(k,"")).casefold() for k in ("unit","observation_interval")} - {"","unknown","text","point"}
                        if units and not any(u in scope for u in units):
                            valid = False
                    values = [fields[p] for p in paths if p in fields and type(fields[p]) in (int,float)
                              and not timestamp_field(p.split(".")[-1])] if valid else []
                    text, reasons = screen(c["claim_text"], fields, paths) if financial else (c["claim_text"], [])
                    text, bad = check(text,values,evidence=evidence,require_cited_value=True,cited_paths=paths)
                    valid = valid and not bad
                    if financial:
                        valid = (valid and bool(paths) and bool(text.strip()) and not reasons
                                 and "[unverified]" not in text)
                    if not valid:
                        text = "[unverified]"
                    if bad or not valid:
                        diff.append({"path":f"{path}.claims.{i}", "raw":c["claim_text"],"checked":text,
                                     "reason":" / ".join(reasons) or "Missing citation or mismatched value, unit or figure"})
                    if valid:
                        bound.extend(values)
                        sources.update(paths)
                    claims.append({**c,"claim_text":text,"snapshot_field_paths":paths if valid else [],
                                   "cited_values":c["cited_values"] if valid else []})
                return {**{k:visit(v,path+"."+k,bound,sources) for k,v in obj.items() if k!="claims"},"claims":claims}
            return {k:visit(v,path+"."+k,bound,sources) for k,v in obj.items()}
        if isinstance(obj,list):
            return [visit(v,path+"."+str(i),allowed,cited) for i,v in enumerate(obj)]
        if isinstance(obj,str):
            screened, reasons = screen(obj, fields, cited) if financial and cited is not None else (obj, [])
            text,bad = check(screened,allowed if allowed is not None else fact_values(evidence),evidence=evidence,
                             require_cited_value=allowed is not None,cited_paths=cited)
            if bad or reasons:
                diff.append({"path":path,"raw":obj,"checked":text,"reason":" / ".join(reasons) or "Unsupported figure"})
            return text
        return obj
    return visit(raw,"note"),diff
