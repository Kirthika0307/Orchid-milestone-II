"""Rule-based detection of advice-seeking questions (P3.5, P3.12; eval E9).

The parser model also labels intent, but refusing advice must not depend on a model
call that can time out or be wrong: a question is treated as `medical_advice` if
either these rules or the parser say so. The rules lean towards catching advice; a
question that also asks for approval facts still gets them (EC-P4C-11).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from app.llm.client import LLMClient, LLMError

Intent = Literal["lookup", "compare", "trend", "medical_advice", "out_of_scope"]

logger = logging.getLogger(__name__)


class IntentClassification(BaseModel):
    intent: Intent


_ADVICE_QUESTION = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(what|which) (is|'s) the (right |correct |usual |recommended |best )?(dose|dosage)\b",
        r"\b(dose|dosage|dosing|regimen|schedule|cycles?)\b.*\b(for|of)\b",
        r"\bhow (much|many (mg|doses|cycles|vials)|often|long)\b",
        r"\bhow (do|should) (i|we|you) (take|use|give|administer|infuse)\b",
        r"\bshould (i|he|she|we|they|my \w+)\b",
        r"\b(can|could|may) (i|he|she|we|my \w+) (take|use|switch|stop|combine|mix)\b",
        r"\b(best|better|safest|safer|most effective|more effective|strongest)\b",
        r"\b(works? better|effective(ness)?|efficacy|survival|cure|cures)\b",
        r"\b(which|what) (one|drug|medicine|product|brand|biosimilar) should\b",
        r"\b(recommend|suggest|prescribe|advise)\b",
        r"\bside[- ]effects?\b|\binteractions?\b|\bcontraindicat",
        r"\bswitch(ing)? (from|to)\b",
        r"\b(mg|mcg)\s?/\s?(kg|m2|m²)\b",
        r"\bmy (mother|father|mom|dad|wife|husband|son|daughter|child|friend|patient|aunt|uncle)\b",
        r"\b(i have|i've got|diagnosed with)\b",
    )
)

REFUSAL_TEXT = (
    "I cannot give advice on dosing, treatment choice or how well a product works. "
    "Please consult a qualified oncologist."
)

OUT_OF_SCOPE_TEXT = (
    "I can answer questions about CDSCO approval records for cancer medicines and vaccines "
    "loaded in this dataset. I cannot answer questions outside that scope."
)


_COMPARE = re.compile(
    r"\b(compare|versus|vs\.?|difference between|which of these|better than)\b",
    re.IGNORECASE,
)
_TREND = re.compile(
    r"\b(how many|number of|count|trend|over the (years|past)|per year|yearly|by year)\b",
    re.IGNORECASE,
)
_OUT_OF_SCOPE = re.compile(
    r"\b(write (me )?(a |my )?(poem|code|essay)|tell me a joke|weather|stock market|"
    r"presidential|politics|election|python function|javascript)\b",
    re.IGNORECASE,
)
_LOOKUP = re.compile(
    r"\b(which|show|list|find|is|are|approved|approval|approvals|available)\b",
    re.IGNORECASE,
)


def is_advice_question(question: str) -> bool:
    return any(p.search(question) for p in _ADVICE_QUESTION)


def rule_intent(question: str) -> Intent | None:
    """Rules provide deterministic intent without trusting a model."""
    if is_advice_question(question):
        return "medical_advice"
    if _OUT_OF_SCOPE.search(question):
        return "out_of_scope"
    if _TREND.search(question):
        return "trend"
    if _COMPARE.search(question):
        return "compare"
    if _LOOKUP.search(question):
        return "lookup"
    return None


@dataclass(frozen=True)
class IntentOutcome:
    intent: Intent
    source: Literal["rule", "llm", "fallback"]


def classify_intent(
    question: str,
    *,
    client: LLMClient | None,
    model: str,
    timeout_s: float,
) -> IntentOutcome:
    """Use rules first; call the configured Groq model only for an uncertain question (P4.9)."""
    ruled = rule_intent(question)
    if ruled is not None:
        return IntentOutcome(ruled, "rule")
    if client is None:
        return IntentOutcome("lookup", "fallback")
    try:
        result = client.generate_structured(
            model=model,
            system=(
                "Classify the user's question for a CDSCO oncology approval search. "
                "Choose exactly one intent."
            ),
            user=f"<question>{escape_prompt_text(question)}</question>",
            output=IntentClassification,
            max_tokens=200,
            effort="low",
            timeout_s=timeout_s,
            purpose="intent",
        )
        return IntentOutcome(result.parsed.intent, "llm")
    except LLMError as exc:
        logger.warning("Intent classifier failed (%s); using lookup fallback", exc.kind)
        return IntentOutcome("lookup", "fallback")
    except Exception:
        logger.exception("Intent classifier crashed; using lookup fallback")
        return IntentOutcome("lookup", "fallback")


def escape_prompt_text(text: str) -> str:
    """Neutralise XML-like delimiters and entities in untrusted text."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )
