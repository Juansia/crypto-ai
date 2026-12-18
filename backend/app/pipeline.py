"""The LLM layer, in two modes. Every string the model writes passes through the numeric gate.

Single pass (`run`, 2 requests): request 1 returns four specialist views and headline
scores; request 2 reconciles them in one bull-versus-bear synthesis and answers.

Debate (`run_debate`, 6 requests): the same specialist request, then a Bullish and a
Bearish Researcher argue for two rounds (opening statements, then rebuttals of each
other's opening; each round's two requests are sent at once, so neither side speaks
last), then a Risk Manager weighs the debate, approves, reduces or rejects the long
trade plan the technical engine computed, and answers. Each argument is gated before
the next round sees it, so a removed figure cannot spread through the debate.
The trading_agents profile adds a research lead and three parallel risk reviews
before the manager (10 requests). All roles use the same frozen evidence.
When the facts carry analogues (the most similar past weeks, from memory.py), the
researchers and the risk manager are told how to use them.
"""
import asyncio
import json
import math

from . import question_scope
from .debate_evidence import DebateEvidence
from .engines import paper
from .debate_context import compact_json, debate_argument, debate_panel
from .engines.verify import fact_values, gate, REDACTED

STANCES = ("bullish", "bearish", "neutral")

RULES = """Rules:
- Use only figures that appear in FACTS. Copy them exactly or round them (2061.15 may be written as $2,061 or $2.06K).
- Never calculate, estimate or invent a figure. Never give a price level that is not in FACTS.
- Write every market figure (price, percentage, ratio, index reading, amount) in digits, never in words.
  Use words only for counts of things (two indicators, three headlines).
- Write indicator names as RSI(14), SMA20, SMA50, SMA200, ATR(14).
- This is research, not financial advice. Do not tell the reader to buy or sell.
- Reply with one JSON object and nothing else."""

SPECIALISTS = f"""You are a panel of four crypto research specialists analysing one asset from the FACTS JSON you are given.

- macro: market-wide mood (fear and greed index, regulatory and macro headlines) and the asset's longer trend.
- technical: trend, momentum, volatility and the entry, stop-loss and take-profit levels, on both timeframes.
- onchain: tokenomics and protocol fundamentals (supply, dilution, TVL, fees, risk flags, perpetual funding).
- sentiment: what the news headlines mean for this asset.

Also score every headline for its market impact from 0 (irrelevant) to 10 (market-moving).

{RULES}

JSON shape:
{{"macro": {{"stance": "bullish|bearish|neutral", "analysis": "two or three sentences"}},
 "technical": {{"stance": "...", "analysis": "..."}},
 "onchain": {{"stance": "...", "analysis": "..."}},
 "sentiment": {{"stance": "...", "analysis": "..."}},
 "headlines": [{{"index": 0, "score": 0, "label": "bullish|bearish|neutral"}}]}}"""

SYNTHESIS = f"""You are the lead analyst. You receive the user's QUESTION, the FACTS, and four SPECIALISTS views.
Run a bull-versus-bear debate, reconcile the contradictions between specialists, and answer the question.

{RULES}

JSON shape:
{{"bull_case": "two or three sentences", "bear_case": "two or three sentences",
 "verdict": "bullish|bearish|neutral", "confidence": "low|medium|high",
 "answer": "a direct answer to the question in three to five sentences"}}"""

BULL = f"""You are the Bullish Researcher in a two-round debate about one crypto asset.
Make the strongest honest case for the asset from FACTS: protocol fundamentals (TVL, fees, revenue),
trend and momentum on both timeframes, supply, positioning and sentiment.
FACTS has no history of TVL and no fee-burn data: if your case needs them, say they are not available.
In round 2 you also get your opponent's round-1 argument: answer its strongest points with FACTS and
concede what FACTS support.

{RULES}

JSON shape: {{"argument": "four to six sentences"}}"""

BEAR = f"""You are the Bearish Researcher in a two-round debate about one crypto asset.
Make the strongest honest case against the asset from FACTS: dilution (circulating against maximum
supply, fully diluted value against TVL, risk flags), trend and momentum weakness, crowded or
expensive positioning, fear in sentiment and risks in the headlines.
FACTS has no token unlock schedule, no smart-contract audit or exploit history and no whale exchange
flows: you may name them as risks that could not be checked here, but never assert that they exist.
In round 2 you also get your opponent's round-1 argument: answer its strongest points with FACTS and
concede what FACTS support.

{RULES}

JSON shape: {{"argument": "four to six sentences"}}"""

RISK = f"""You are the Risk Manager. You receive the user's QUESTION, the FACTS, four SPECIALISTS views, a
two-round DEBATE between a bullish and a bearish researcher, and the TRADE PLAN the code computed: a long
entry at the close with a stop-loss and take-profit set by ATR, on the daily and four-hour charts.
Say which side FACTS support better and which conflicts the debate left open. Then decide on the trade plan:
"approve" (acceptable as computed), "reduce" (acceptable at half the proposed size) or "reject".
You cannot change its levels.

{RULES}

JSON shape:
{{"bull_case": "the strongest bullish points, two or three sentences",
 "bear_case": "the strongest bearish points, two or three sentences",
 "verdict": "bullish|bearish|neutral", "confidence": "low|medium|high",
 "answer": "a direct answer to the question in three to five sentences",
 "trade_decision": "approve|reduce|reject",
 "risk_notes": "why that decision, and the conflicts left open, in two or three sentences"}}"""

# Added to the debate and risk prompts only when FACTS carries analogues (mode "analogues").
ANALOGUES = """FACTS.analogues lists the past weeks of this asset whose daily-chart state (RSI(14), MACD histogram, ATR and
the distance from SMA20, SMA50 and SMA200) was closest to today's. Each one gives the return of the following
7 days and whether the code's long signal fired and then hit its stop, its target or neither. All of them
ended before today. Treat them as a prior from a small sample: say what followed similar states, never present
it as a forecast, and name an analogue by its week label exactly as written."""

ROUNDS = 2
KALSHI_RULE = ("Use only available Kalshi perpetual fields. Compare funding only via an aligned "
               "settled funding_comparison. Volume and open interest alone do not establish direction.")
DECISIONS = ("approve", "reduce", "reject")
DEFAULT_DEBATE_PROFILE = "economy"
ETH_PREDICTION_RULE = ("Kalshi ETH YES bid/ask cents price one threshold at its stated close. "
                       "A quote near 50 cents is roughly even pricing for that event. Spread measures "
                       "quote width only; never use its width to infer direction or confidence. "
                       "Use the strike and expiry as context; never infer bettor headcount, "
                       "seven-day return or target-hit probability. Missing quote has no directional weight.")
REVIEW_PROFILE = "trading_agents"
SIX_CALL_PROFILES = ("baseline", "compact", "grounded", "combined", DEFAULT_DEBATE_PROFILE)
DEBATE_PROFILES = (*SIX_CALL_PROFILES, REVIEW_PROFILE)

# Adapted from the TradingAgents paper and public risk assessment specification.
# Independent first opinions avoid copying a previous reviewer's recommendation.
REVIEWERS = {
    "aggressive": "Test the upside case and opportunity cost of waiting. Identify what limits that upside.",
    "conservative": "Stress the downside, failed support, volatility and missing data. Identify the most credible loss scenario.",
    "neutral": "Compare both cases. Check timeframe conflicts, nearby resistance and repeated evidence. Explain whether waiting resolves uncertainty.",
}
LENDING_RULE = ("If FACTS has no lending section, make no lending claims. Otherwise apply the following "
                "rules to that section only. Use lending counts only for the selected cohort. Describe values as 'linked cases: N', "
                "'usable wallets: N', 'high-risk wallets: N', 'exact pre-states: N', "
                "'distress cases: N', 'leverage assessed: N' or 'leverage flags: N'. Cite the corresponding lending field. "
                "Null means unavailable. Leverage flags are rule-derived. Discuss whether coverage "
                "or risk changes the proposal. Never infer a market-wide rate or a final review label.")
REVIEW_RULES = """
Assess the daily long over up to seven days. Four-hour observations are context.
Treat previous opinions as hypotheses. Check them against FACTS. Distinguish a live
zone test from a confirmed close. Identify missing data without guessing. Use only
the supplied levels. Code owns sizing and the final paper entry checks. Use only supplied wallet observations. Give at least one verifiable claim with a
nonempty FACTS leaf path and its exact value and unit or window. Keep each field concise."""


async def review_debate(chat, context, instructions, evidence_log, view):
    lead = await chat("Research lead. Reconcile both rebuttals. Give the best supported thesis, "
                      "the strongest unresolved objection and an observable invalidation condition."
                      + instructions, context, ("thesis", "unresolved", "invalidation"),
                      stage="research_lead", evidence=view)
    # audited() has already checked citations and masked unsupported narrative figures.
    brief = {k: lead[k] for k in ("thesis", "unresolved", "invalidation")}
    review_input = context + "\n\nRESEARCH LEAD:\n" + compact_json(brief)
    review_input += "\nLead citations: " + compact_json(evidence_log.paths()["research_lead"])

    async def assess(role, focus):
        reply = await chat(role + " risk reviewer. " + focus +
                           " Challenge the research lead. Give a recommendation (approve, reduce or reject), "
                           "your rationale and an observable early warning. Any verdict is allowed."
                           + instructions, review_input, ("recommendation", "rationale", "warning"), stage="review_" + role, evidence=view)
        return {k: reply[k] for k in ("recommendation", "rationale", "warning")}

    replies = await asyncio.gather(*(assess(*item) for item in REVIEWERS.items()), return_exceptions=True)
    for reply in replies:
        if isinstance(reply, BaseException):
            raise reply
    return {"research": brief, "reviewers": dict(zip(REVIEWERS, replies))}

# Shorter prompts also ask for less prose. Structured market facts and the
# complete displayed transcript remain available for auditing every decision.
BRIEF_RULES = """Use only FACTS. Copy or round market figures; never calculate or invent them.
Write figures in digits. Name metric, units and timeframe. Label inferences and missing evidence.
Research commentary only. Return one JSON object."""
BRIEF_BULL = """Bullish Researcher: give the strongest evidence for the asset in two short sentences.
On rebuttal address the opponent's strongest point and concede supported evidence.
Avoid claims about TVL history or fee burn. Return {"argument":"..."}."""
BRIEF_BEAR = """Bearish Researcher: give the strongest evidence against the asset in two short sentences.
On rebuttal address the opponent's strongest point and concede supported evidence.
Unlock schedules, audits and whale flows are unavailable. Return {"argument":"..."}."""

ECONOMY_PANEL = """Answer QUESTION from FACTS as four specialists: macro, technical, onchain, sentiment.
Each returns {stance,analysis}: one short evidence sentence with the most relevant metric, units and timeframe.
Stances: bullish/bearish/neutral. Also return headlines: one {index,score,label} per title, index from 0,
impact 0–10, label from the stances. Return these five keys as JSON. Copy or round figures; invent none."""
ECONOMY_RISK = """Risk manager: check the debate against FACTS and answer QUESTION. Keep the computed levels.
Return JSON: bull_case, bear_case, answer and risk_notes (one short sentence each), verdict
(bullish/bearish/neutral), confidence (low/medium/high), trade_decision (approve/reduce/reject).
Explain the decisive evidence and uncertainty. Copy or round figures with metric, units and timeframe."""


def llm_view(facts: dict) -> dict:
    """What the model sees: no chart series, and headlines as plain titles."""
    view = {key: value for key, value in facts.items() if key not in ("chart", "stage_a")}
    view["as_of"] = facts["as_of"] if "stage_a" in facts else facts["as_of"][:10]
    if "zones" in view:
        zones = view["zones"]
        compact = {k: zones[k] for k in ("price", "observed_at", "state", "error") if k in zones}
        for side in ("support", "resistance"):
            compact[side] = [{k: z[k] for k in ("low", "high", "former")} for z in zones.get(side, [])]
        view["zones"] = compact
    view["headlines"] = [item["title"] for item in facts["headlines"]]
    return view


def _stance(value) -> str:
    value = str(value).lower()
    return value if value in STANCES else "neutral"


def _confidence(value):
    value = str(value).strip().lower()
    return value if value in ("low", "medium", "high") else "low"


def _clean_panel(panel: dict, headline_count: int) -> dict:
    """Keep only what the UI shows, with stances and scores forced into range."""
    clean = {}
    for name in ("macro", "technical", "onchain", "sentiment"):
        section = panel[name] if isinstance(panel[name], dict) else {}
        clean[name] = {"stance": _stance(section.get("stance")), "analysis": str(section.get("analysis", ""))}
    scores = panel["headlines"] if isinstance(panel["headlines"], list) else []
    clean["headlines"] = [
        {"index": h["index"], "score": max(0, min(10, round(h["score"]))), "label": _stance(h.get("label"))}
        for h in scores
        if isinstance(h, dict) and type(h.get("index")) is int and 0 <= h["index"] < headline_count
        and type(h.get("score")) in (int, float) and math.isfinite(h["score"])
    ]
    return clean


async def _panel(chat, view: dict, values: list[float], *, compact=False, evidence=None, question=None, reviewed=False, debate=False) -> tuple[dict, list[str]]:
    encode = compact_json if compact else json.dumps
    prompt = SPECIALISTS.replace("two or three sentences", "one short sentence") if compact else SPECIALISTS
    if question is not None:
        prompt = ECONOMY_PANEL
    if reviewed:
        prompt += """
Assess the seven-day daily long. Macro covers broad conditions. Technical contrasts the daily
and four-hour trends and distinguishes tests from confirmed zone breaks. On-chain separates
protocol activity from derivatives positioning. Sentiment checks whether dated news actually
concerns the asset. Use neutral when your domain lacks directional evidence and say what is
missing. Do not reuse a market mood reading as independent news. Give a supporting observation
and the strongest limitation in up to two short sentences per role. Cite exact FACTS paths."""
    if reviewed or "lending" in view:
        prompt += "\n" + LENDING_RULE
    if view.get("zones", {}).get("state"):
        prompt += "\nUse zones for nearby support and resistance. Technical support/resistance fields are wider 30-candle extremes. Respect the reported confirmation state."
    if "eth_prediction" in view:
        prompt += "\n" + ETH_PREDICTION_RULE
    if "kalshi" in view:
        prompt += "\n" + KALSHI_RULE
    if view.get("headlines_status") == "unavailable":
        prompt += "\nThe news feed is unavailable. Return an empty headlines array and ground sentiment only in the supplied market mood."
    query = f"QUESTION: {question}\n\n" if question is not None else ""
    panel = await chat(prompt, query + "FACTS:\n" + encode(view),
                       ("macro", "technical", "onchain", "sentiment", "headlines"),
                       **({"stage": "panel", "evidence": view} if debate else {}))
    return gate(_clean_panel(panel, len(view["headlines"])), values, evidence=evidence)


async def run(chat, facts: dict, question: str, *, scope_symbol=None):
    """Yield ("specialists", panel) then ("synthesis", report). `chat(system, user, required_keys)` returns a dict."""
    question = " ".join(question.split())
    chat = question_scope.restrict(chat, scope_symbol)
    view = llm_view(facts)
    values = fact_values(view)

    panel, bad_panel = await _panel(chat, view, values)
    yield "specialists", panel

    report = await chat(
        SYNTHESIS,
        f"QUESTION: {question}\n\nFACTS:\n{json.dumps(view)}\n\nSPECIALISTS:\n{json.dumps(panel)}",
        ("bull_case", "bear_case", "verdict", "confidence", "answer"),
    )
    report = {"bull_case": str(report["bull_case"]), "bear_case": str(report["bear_case"]),
              "verdict": _stance(report["verdict"]), "confidence": _confidence(report["confidence"]),
              "answer": str(report["answer"])}
    report, bad_report = gate(report, values)
    yield "synthesis", {**report, "ungrounded": bad_panel + bad_report}


def _plan(view: dict) -> dict:
    return {frame: {key: view["technical"][frame].get(key) for key in ("entry", "stop_loss", "take_profit")}
            for frame in ("1d", "4h")}


async def run_debate(chat, facts: dict, question: str, *, paper_mode: bool = False,
                     profile: str = "baseline", compressor=None, checkpoint=None, temperature=.2, scope_symbol=None,
                     financial=None, require_lending=None, legacy_replay=False):
    """Yield ("specialists", panel), ("debate", round) for each round, then ("synthesis", report).

    When `facts` has an "analogues" key, the researchers and the risk manager are told how to use it.
    """
    if profile not in DEBATE_PROFILES:
        raise ValueError(f"Unknown debate profile: {profile}")
    from .stage_a_roles import audited
    from .stage_a_snapshot import freeze
    if "stage_a" not in facts:
        facts = {**facts,"stage_a":freeze(facts)}
    economy = profile == "economy"
    reviewed = profile == REVIEW_PROFILE
    compact = economy or reviewed or profile in ("compact", "combined")
    encode = compact_json if compact else json.dumps
    use_model = profile in ("compact", "combined") and compressor is not None
    view = llm_view(facts)
    evidence_log = DebateEvidence(view, facts["stage_a"]["field_manifest"]) if reviewed else None
    audit_diffs = {}
    chat = question_scope.restrict(audited(chat, facts, profile, checkpoint, temperature, evidence_log,
                                          audit_diffs=audit_diffs, financial=financial, require_lending=require_lending,
                                          legacy_replay=legacy_replay), scope_symbol)
    question = " ".join(question.split())
    evidence = view if economy or reviewed or profile in ("grounded", "combined") else None
    values = fact_values(view)
    memory = f"\n\n{ANALOGUES}" if "analogues" in view else ""

    # The specialists assess the present snapshot. Historical analogues reach the debaters and judge.
    panel_view = {key: value for key, value in view.items() if key != "analogues"}
    panel, bad = await _panel(chat, panel_view, fact_values(panel_view) if evidence is not None else values,
                              compact=compact, evidence=panel_view if evidence is not None else None,
                              question=question if economy or reviewed else None, reviewed=reviewed, debate=True)
    yield "specialists", panel

    shared_panel = panel
    if compact:
        shared_panel = await asyncio.to_thread(debate_panel, panel, compressor) if use_model else debate_panel(panel)
    snapshot = f"QUESTION: {question}\n\nFACTS:\n{encode(view)}"
    rebuttal_context = None
    if economy:
        # The panel already interpreted the headlines. Preserve exact daily levels and both
        # timeframes in the debate brief. The judge independently checks the original snapshot.
        brief = {key: view[key] for key in ("symbol", "as_of", "headlines_status", "analogues", "kalshi", "eth_prediction", "zones", "lending") if key in view}
        brief["technical"] = {frame: {k: row.get(k) for k in ("trend", "rsi_14", "macd_state", "entry", "stop_loss", "take_profit")}
                              for frame, row in view["technical"].items()}
        views = {role: section for role, section in shared_panel.items() if role != "headlines"}
        rebuttal_context = f"QUESTION: {question}\n\nFACTS:\n{encode(brief)}"
        context = rebuttal_context + "\n\nSPECIALISTS:\n" + encode(views)
    else:
        context = snapshot + "\n\nSPECIALISTS:\n" + encode(shared_panel)
    bull_role = BRIEF_BULL + "\n" + BRIEF_RULES if compact else BULL
    bear_role = BRIEF_BEAR + "\n" + BRIEF_RULES if compact else BEAR
    if economy:
        instructions = ('Use supplied evidence only. Copy figures with units and timeframe. On rebuttal, '
                        'answer the strongest opposing point. JSON {"argument":"one sentence, at most 35 words"}.')
        bull_role = "Bullish Researcher: argue for the asset. " + instructions
        bear_role = "Bearish Researcher: argue against the asset. " + instructions
    # Matched research arms share the same conditional instructions in every role.
    if reviewed or "lending" in view:
        memory += "\n" + LENDING_RULE
    if "kalshi" in view:
        memory += "\n" + KALSHI_RULE
    if "eth_prediction" in view:
        memory += "\n" + ETH_PREDICTION_RULE
    if reviewed:
        context += "\n\nREFERENCE ENTRY RELATIVE TO SMA20 BY FRAME:\n" + encode(evidence_log.comparisons)
        judge_base = context
        context += "\nSPECIALIST CITATION PATHS:\n" + encode(evidence_log.paths())
        memory += ("\nConsider the seven-day daily long. Distinguish nearby zones from wider extremes "
                   "and pending moves from confirmed closes. In rebuttal identify the strongest opposing "
                   "observation, check its cited field and timeframe, concede what holds, explain whether "
                   "it changes your view and name a condition that would reverse it. Use up to four short "
                   "sentences for rebuttals. Check sign, decimal scale and percent units. Only compare a "
                   "reference entry to the matching timeframe's SMA. Missing inputs carry no directional weight. "
                   "Repeated citations to one observation are one piece of evidence. Cite FACTS paths only.")
    rounds = []
    for number in range(1, ROUNDS + 1):
        def argue(system, own, opponent):
            role = {"stage": f"r{number}_{own}", "evidence": brief if economy else view}
            if not rounds:
                return chat(system, context, ("argument",), **role)
            return chat(system, f"{rebuttal_context or context}\n\nYOUR ROUND {number - 1}:\n{rounds[-1][own]}"
                                f"\n\nOPPONENT ROUND {number - 1}:\n{rounds[-1][opponent]}", ("argument",), **role)

        # Let both concurrent requests finish so even a failed note has complete usage accounting.
        replies = await asyncio.gather(argue(bull_role + memory, "bull", "bear"),
                                      argue(bear_role + memory, "bear", "bull"), return_exceptions=True)
        for reply in replies:
            if isinstance(reply, BaseException):
                raise reply
        bull, bear = replies
        spoken, found = gate({"bull": str(bull["argument"]), "bear": str(bear["argument"])}, values, evidence=evidence)
        bad += found
        turn = {"round": number, **spoken}
        yield "debate", turn
        if reviewed and number == 1:
            context += "\nOPENING CITATION PATHS:\n" + encode(evidence_log.paths())
        if use_model:
            turn = {"round": number, **{side: await asyncio.to_thread(debate_argument, spoken[side], compressor)
                                         for side in ("bull", "bear")}}
        rounds.append(turn)

    risk_prompt = (ECONOMY_RISK if economy else RISK) + memory
    if "eth_prediction" in view:
        risk_prompt += " In risk_notes state whether the Kalshi quote affected the verdict and why."
    if "kalshi" in view:
        risk_prompt += (" In risk_notes explain how material evidence strengthens or weakens the setup, "
                        "citing [kalshi.FIELD@TIMESTAMP] using the exact field key and observed_at. "
                        "Otherwise state no material effect or evidence unavailable. A verdict may stay unchanged.")
    levels = _plan(view)
    if paper_mode:
        risk_prompt += ("""
Daily long only. Paper fill at next UTC open inside stop/target; hold up to seven daily bars.
Use 4h and funding as context. State counterevidence and invalidation; code sets allocation.""" if economy else """
For this paper simulation decide only on the daily long setup. The daily entry is a snapshot reference.
The simulation can enter at the next UTC daily open only if it is inside the stop and target,
and can hold for up to seven daily bars. Use the four-hour chart and perpetual funding as context.
In risk_notes identify the observation that decided the debate, the strongest contrary evidence,
and what observable change would invalidate the thesis. Leave allocation and fill arithmetic to code.""")
        levels = {"1d": levels["1d"]}
    judge_context = snapshot + "\n\nSPECIALISTS:\n" + encode(shared_panel) if economy else context
    if reviewed:
        judge_context = judge_base
    judge_context += f"\n\nDEBATE:\n{encode(rounds)}\n\nTRADE PLAN:\n{encode(levels)}"
    required = ("bull_case", "bear_case", "verdict", "confidence", "answer", "trade_decision", "risk_notes")
    if reviewed:
        yield "review_progress", {"message": "Research lead and three risk reviewers are assessing the debate."}
        judge_context += "\nDEBATE CITATION PATHS:\n" + encode(evidence_log.paths())
        review = await review_debate(chat, judge_context, "\n" + RULES + REVIEW_RULES + memory, evidence_log, view)
        yield "review_progress", {"message": "Risk manager is weighing the reviews."}
        judge_context += "\n\nADVISORY REVIEWS:\n" + encode(review)
        judge_context += "\nREVIEW CITATION PATHS:\n" + encode({
            k:v for k,v in evidence_log.paths().items() if k.startswith(("review_", "research_"))
        })
        judge_context += "\nMASKED PASSAGE COUNTS:\n" + encode(dict(sorted(evidence_log.masked.items())))
        risk_prompt += REVIEW_RULES + """
Ignore masked claims. An empty citation list means no usable citation survived for that role.
Trace each decisive observation to the snapshot. Explain any material evidence gap.
Use the advisory reviews critically. Recheck the decisive evidence. Do not count votes
or treat agreement by roles using the same model as independent confirmation.
Also return disagreement (resolve the strongest objection, even if everyone agrees)
and reconsider_if (what observable change would alter your decision). Explain any
override of a rejection. Separate directional outlook from permission to risk capital.
Reject an invalid daily plan. Answer the user's question without claiming final entry."""
        required += ("disagreement", "reconsider_if")
    report = await chat(risk_prompt, judge_context, required, stage="risk_manager", evidence=view)
    if reviewed:
        review.update(disagreement=report["disagreement"], reconsider_if=report["reconsider_if"])
    decision = str(report["trade_decision"]).lower()
    report = {"bull_case": str(report["bull_case"]), "bear_case": str(report["bear_case"]),
              "verdict": _stance(report["verdict"]), "confidence": _confidence(report["confidence"]),
              "answer": str(report["answer"]),
              "trade_decision": decision if decision in DECISIONS else "reject",  # an unreadable decision is a no
              "risk_notes": str(report["risk_notes"])}
    report, found = gate(report, values, evidence=evidence)
    if reviewed:
        report["risk_review"], flagged = gate(review, values, evidence=evidence)
        report["risk_review"]["evidence"] = evidence_log.export()
        found += flagged
    if paper_mode:
        plan = paper.debate_plan(view["technical"]["1d"], report["trade_decision"])
        report["paper_plan"] = plan
        if plan["status"] == "unavailable":
            report.get("risk_review", report)["manager_proposal"] = report["trade_decision"]
            report.update(trade_decision="reject", risk_notes=plan["reason"], confidence="low",
                          answer="The daily paper setup is unavailable. " + plan["reason"])
    report["debate_profile"] = profile
    if economy:
        report["context_format"] = "evidence_brief"
    elif compact:
        report["context_format"] = "llmlingua2" if use_model else "compact"
    else:
        report["context_format"] = "original"
    # Keep rejected text in the private checkpoint. Public summaries identify the source of each mask.
    flags = []
    narrative_masks = {}
    removed_figures = 0
    for stage, changes in sorted(audit_diffs.items()):
        for change in changes:
            field = change["path"].removeprefix("note.")
            flags.append(f"{stage}.{field}: {change['reason']}")
            if stage == "panel" and field.endswith(".analysis"):
                key = field
            elif stage.startswith(("r1_", "r2_")) and field == "argument":
                key = "round" + stage[1] + "." + stage[3:]
            elif stage == "risk_manager" and field in ("bull_case", "bear_case", "answer", "risk_notes"):
                key = field
            else:
                continue
            narrative_masks[key] = change["checked"].count(REDACTED)
            removed_figures += max(0, len(fact_values(change["raw"])) - len(fact_values(change["checked"])))
    if flags:
        report.update(audit_diffs=flags, narrative_masks=narrative_masks, audit_removed_figures=removed_figures)
    yield "synthesis", {**report, "ungrounded": bad + found + flags}
