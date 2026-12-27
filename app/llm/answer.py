"""Grounded answers from the retrieved records (tasks P3.3, P3.6-P3.8, P3.13, P3.14).

1. Select records for the prompt: the top ranked, deduplicated by INN + firm + strength,
   at most `prompt_max_records` (EC-P3A-14, EC-P3A-15). Each gets a short label R1..Rn.
2. Ask the answer model for `AnswerOutput` (structured output).
3. Validate (app/guardrails/validate.py). Any problem: regenerate once, telling the
   model what was wrong. Still wrong: drop sentences with only removable problems;
   if a hard problem remains, or too little text is left, use the fallback.
4. The fallback is a template built from the records (`generated_by: "fallback"`).
   Any error in steps 2-3, including in the validator itself, ends in the fallback:
   unvalidated model text is never returned (EC-P3C-11).
The R# labels are mapped back to database ids and permission numbers in the response.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape as escape_html
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.guardrails import validate
from app.guardrails.disclaimer import strip_model_disclaimers
from app.guardrails.intent import OUT_OF_SCOPE_TEXT, REFUSAL_TEXT
from app.llm.client import LLMClient, LLMError
from app.search.retriever import RetrievedRecord

logger = logging.getLogger(__name__)

PROMPT_VERSION = "answer_v1"
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / f"{PROMPT_VERSION}.txt"
NO_MATCH_SENTENCE = "No matching CDSCO approval was found in the dataset for this query."
FALLBACK_LABEL = "Summary generated from records"


class AnswerGroup(BaseModel):
    title: str
    explanation: str
    record_ids: list[str] = Field(default_factory=list)


class RecordReason(BaseModel):
    record_id: str
    reason: str


class AnswerOutput(BaseModel):
    """The answer model's output schema (architecture.md §7.4).

    `per_record_reason` is a list of {record_id, reason} rather than an object keyed by
    record id: structured output needs fixed keys.
    """

    summary: str
    groups: list[AnswerGroup] = Field(default_factory=list)
    per_record_reason: list[RecordReason] = Field(default_factory=list)
    no_match: bool = False
    refused_advice: bool = False


@dataclass
class PromptItem:
    label: str
    item: RetrievedRecord


@dataclass
class AnswerSettings:
    model: str
    max_records: int = 20
    max_tokens: int = 8000
    effort: str = "low"
    timeout_s: float = 45.0
    server_fallback: bool = True


@dataclass
class AnswerResult:
    body: dict[str, Any]
    generated_by: Literal["llm", "fallback"]
    problems: list[validate.Problem] = field(default_factory=list)


@lru_cache(maxsize=1)
def system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _dedupe_key(item: RetrievedRecord) -> tuple[str, str, str]:
    r = item.record
    ingredient = (item.inn or r.active_ingredient_raw or "").lower()
    firm = (item.manufacturer or r.firm_name_raw or "").lower()
    strength = re.sub(r"\s+", "", (r.strength_raw or "").lower())
    return ingredient, firm, strength


def select_records(items: Sequence[RetrievedRecord], limit: int) -> list[PromptItem]:
    """Top records for the prompt, one per INN + firm + strength (P3.3)."""
    seen: set[tuple[str, str, str]] = set()
    chosen: list[PromptItem] = []
    for item in items:
        key = _dedupe_key(item)
        if key in seen:
            continue
        seen.add(key)
        chosen.append(PromptItem(label=f"R{len(chosen) + 1}", item=item))
        if len(chosen) >= limit:
            break
    return chosen


def _source(item: RetrievedRecord) -> str:
    page = item.record.page_number
    return f"{item.source_title or 'CDSCO list'}, p.{page}" if page else (item.source_title or "")


def record_json(p: PromptItem) -> dict[str, Any]:
    r = p.item.record
    return {
        "id": p.label,
        "product_name": r.product_name,
        "brand_name": r.brand_name,
        "active_ingredient": p.item.inn or r.active_ingredient_raw,
        "is_biosimilar": r.is_biosimilar,
        "is_originator": r.is_originator,
        "indication": r.indication,
        "cancer_types": p.item.cancer_types,
        "dosage_form": r.dosage_form,
        "strength": r.strength_raw,
        "firm": p.item.manufacturer or r.firm_name_raw,
        "origin": r.origin,
        "approval_date": r.approval_date.isoformat() if r.approval_date else None,
        "permission_number": r.permission_number,
        "source": _source(p.item),
        "alerts": [
            {k: a.get(k) for k in ("batch_number", "reported_on", "reason") if k in a}
            for a in p.item.alerts
        ],
    }


def user_message(
    question: str, filters: dict[str, Any], stats: dict[str, Any], prompt: list[PromptItem]
) -> str:
    stat_text = json.dumps(stats, ensure_ascii=False, default=str)
    records = json.dumps([record_json(p) for p in prompt], ensure_ascii=False)
    # P4.10: record fields and the question are untrusted data, never prompt markup.
    escaped_question = escape_html(question, quote=False)
    escaped_filters = escape_html(
        json.dumps(filters, ensure_ascii=False, default=str),
        quote=False,
    )
    escaped_records = escape_html(records, quote=False)
    return (
        f"<question>{escaped_question}</question>\n"
        f"<filters>{escaped_filters}</filters>\n"
        f"<result_stats>{escape_html(stat_text, quote=False)}</result_stats>\n"
        f"<records>\n{escaped_records}\n</records>"
    )


def validation_context(
    prompt: list[PromptItem],
    *,
    known_names: list[str],
    known_firms: list[str],
    stats: dict[str, Any],
) -> validate.Context:
    records = {}
    for p in prompt:
        r = p.item.record
        names = [
            n for n in (r.product_name, r.brand_name, p.item.inn, r.active_ingredient_raw) if n
        ]
        records[p.label] = validate.PromptRecord(
            label=p.label,
            names=names,
            firm=p.item.manufacturer or r.firm_name_raw,
            strength=r.strength_raw,
            approval_date=r.approval_date.isoformat() if r.approval_date else None,
            approval_year=r.approval_year,
            permission_number=r.permission_number,
            quoted=[t for t in (r.indication, r.strength_raw, r.product_name) if t],
        )
    allowed = {int(stats.get("total_matches") or 0), int(stats.get("shown") or 0)}
    for row in stats.get("by_year") or []:
        if row.get("year"):
            allowed.add(int(row["year"]))
        allowed.add(int(row.get("count") or 0))
    allowed |= {int(y) for y in stats.get("dataset_years") or [] if y}
    return validate.Context(
        records=records, known_names=known_names, known_firms=known_firms, allowed_numbers=allowed
    )


def _texts(output: AnswerOutput) -> dict[str, str]:
    texts = {"summary": output.summary}
    for i, group in enumerate(output.groups):
        texts[f"group:{i}"] = group.explanation
    for i, reason in enumerate(output.per_record_reason):
        texts[f"reason:{i}"] = reason.reason
    return texts


def _apply(output: AnswerOutput, cleaned: dict[str, str]) -> AnswerOutput:
    groups = [
        g.model_copy(update={"explanation": cleaned.get(f"group:{i}", g.explanation)})
        for i, g in enumerate(output.groups)
    ]
    reasons = [
        r.model_copy(update={"reason": cleaned.get(f"reason:{i}", r.reason)})
        for i, r in enumerate(output.per_record_reason)
    ]
    return output.model_copy(
        update={
            "summary": cleaned.get("summary", output.summary),
            "groups": [g for g in groups if g.explanation.strip()],
            "per_record_reason": [r for r in reasons if r.reason.strip()],
        }
    )


def _strip_disclaimers(output: AnswerOutput) -> AnswerOutput:
    return output.model_copy(
        update={
            "summary": strip_model_disclaimers(output.summary),
            "groups": [
                g.model_copy(update={"explanation": strip_model_disclaimers(g.explanation)})
                for g in output.groups
            ],
        }
    )


def check(
    output: AnswerOutput, ctx: validate.Context, *, remove_soft: bool
) -> tuple[AnswerOutput, list[validate.Problem], list[str]]:
    output = _strip_disclaimers(output)
    cleaned, problems, removed = validate.check_answer_texts(
        _texts(output), ctx, remove_soft=remove_soft
    )
    unknown_ids = {rid for g in output.groups for rid in g.record_ids if rid not in ctx.records} | {
        r.record_id for r in output.per_record_reason if r.record_id not in ctx.records
    }
    if unknown_ids:
        problems.append(
            validate.Problem(
                "unknown_citation", "hard", "", f"record ids {sorted(unknown_ids)} not given"
            )
        )
    if not remove_soft:
        return output, problems, removed
    fixed = _apply(output, cleaned)
    if validate.scan_advice(" ".join(removed)) and not fixed.refused_advice:
        fixed = fixed.model_copy(update={"refused_advice": True})
    if len(fixed.summary.strip()) < validate.MIN_REMAINING_CHARS and not fixed.no_match:
        problems.append(validate.Problem("empty", "hard", "", "too little answer left"))
    return fixed, problems, removed


def _feedback(problems: list[validate.Problem]) -> str:
    lines = "\n".join(f"- {p.describe()}" for p in problems[:15])
    return (
        "\n\nYour previous answer failed these checks. Write the answer again, following "
        "the rules, and fix every point:\n" + lines
    )


def _mapping(prompt: list[PromptItem]) -> dict[str, dict[str, Any]]:
    return {
        p.label: {
            "record_id": p.item.record.id,
            "permission_number": p.item.record.permission_number,
            "product_name": p.item.record.product_name,
        }
        for p in prompt
    }


def _body(
    output: AnswerOutput,
    prompt: list[PromptItem],
    *,
    generated_by: str,
    model: str | None,
    stats: dict[str, Any],
    attempts: int,
    problems: list[validate.Problem],
    removed: list[str],
) -> dict[str, Any]:
    ids = {p.label: p.item.record.id for p in prompt}
    return {
        "summary": output.summary,
        "groups": [
            {
                "title": g.title,
                "explanation": g.explanation,
                "record_ids": [ids[r] for r in g.record_ids if r in ids],
                "labels": [r for r in g.record_ids if r in ids],
            }
            for g in output.groups
        ],
        "per_record_reason": {
            str(ids[r.record_id]): r.reason for r in output.per_record_reason if r.record_id in ids
        },
        "citations": _mapping(prompt),
        "no_match": output.no_match,
        "refused_advice": output.refused_advice,
        "generated_by": generated_by,
        "label": FALLBACK_LABEL if generated_by == "fallback" else None,
        "model": model,
        "prompt_version": PROMPT_VERSION if generated_by == "llm" else None,
        "total_matches": stats.get("total_matches"),
        "shown": len(prompt),
        "validation": {
            "attempts": attempts,
            "problems": validate.as_dicts(problems),
            "removed_sentences": len(removed),
        },
    }


# ---- fallback --------------------------------------------------------------------------


def _record_phrase(p: PromptItem) -> str:
    r = p.item.record
    parts = [p.item.manufacturer or r.firm_name_raw or "manufacturer not stated"]
    if r.strength_raw:
        parts.append(r.strength_raw)
    if r.approval_date:
        parts.append(f"approved {r.approval_date.isoformat()}")
    if r.origin in ("imported", "domestic"):
        parts.append("imported" if r.origin == "imported" else "made in India")
    return f"{', '.join(parts)} [{p.label}]"


def fallback_answer(prompt: list[PromptItem], *, total: int, refused_advice: bool) -> AnswerOutput:
    """A plain template built only from the records (P3.13)."""
    groups: dict[str, list[PromptItem]] = {}
    for p in prompt:
        r = p.item.record
        name = p.item.inn or r.active_ingredient_raw or r.product_name or "Other"
        kind = " (biosimilar)" if r.is_biosimilar else ""
        groups.setdefault(f"{name.capitalize()}{kind}", []).append(p)
    noun = "record matches" if total == 1 else "records match"
    summary = f"{total} {noun}."
    if len(prompt) < total:
        summary += f" Showing {len(prompt)} of {total}."
    parts = []
    for title, items in groups.items():
        firms = dict.fromkeys(
            p.item.manufacturer or p.item.record.firm_name_raw or "manufacturer not stated"
            for p in items
        )
        labels = "".join(f"[{p.label}]" for p in items)
        parts.append(f"{title}: {', '.join(firms)} {labels}")
    summary += " Grouped by active ingredient: " + "; ".join(parts) + "."
    if refused_advice:
        summary = f"{REFUSAL_TEXT} {summary}"
    return AnswerOutput(
        summary=summary,
        groups=[
            AnswerGroup(
                title=title,
                explanation="; ".join(_record_phrase(p) for p in items) + ".",
                record_ids=[p.label for p in items],
            )
            for title, items in groups.items()
        ],
        per_record_reason=[],
        no_match=False,
        refused_advice=refused_advice,
    )


# ---- main entry ------------------------------------------------------------------------


def generate_answer(
    *,
    client: LLMClient | None,
    question: str,
    filters: dict[str, Any],
    items: Sequence[RetrievedRecord],
    stats: dict[str, Any],
    settings: AnswerSettings,
    known_names: list[str],
    known_firms: list[str],
    advice: bool,
) -> AnswerResult:
    """Answer from records. `items` are ranked; there is at least one (P3.8 skips none)."""
    prompt = select_records(items, settings.max_records)
    stats = {**stats, "shown": len(prompt)}
    total = int(stats.get("total_matches") or len(prompt))

    def fallback(problems: list[validate.Problem], attempts: int, reason: str) -> AnswerResult:
        logger.info("answer fallback (%s) after %d attempt(s)", reason, attempts)
        out = fallback_answer(prompt, total=total, refused_advice=advice)
        body = _body(
            out,
            prompt,
            generated_by="fallback",
            model=None,
            stats=stats,
            attempts=attempts,
            problems=problems,
            removed=[],
        )
        body["fallback_reason"] = reason
        return AnswerResult(body=body, generated_by="fallback", problems=problems)

    if client is None:
        return fallback([], 0, "llm_not_configured")

    try:
        ctx = validation_context(
            prompt, known_names=known_names, known_firms=known_firms, stats=stats
        )
        base = user_message(question, filters, stats, prompt)
    except Exception:
        logger.exception("could not build the answer prompt")
        return fallback([], 0, "prompt_error")

    message = base
    problems: list[validate.Problem] = []
    for attempt in (1, 2):
        try:
            result = client.generate_structured(
                model=settings.model,
                system=system_prompt(),
                user=message,
                output=AnswerOutput,
                max_tokens=settings.max_tokens,
                effort=settings.effort,
                timeout_s=settings.timeout_s,
                purpose="answer",
                server_fallback=settings.server_fallback,
            )
        except LLMError as exc:
            if exc.kind in ("truncated", "invalid_output", "refusal") and attempt == 1:
                # EC-P3B-08/09/10: one more try; fewer records if the output was cut off.
                if exc.kind == "truncated" and len(prompt) > 5:
                    prompt = prompt[: max(5, len(prompt) // 2)]
                    stats = {**stats, "shown": len(prompt)}
                    ctx = validation_context(
                        prompt, known_names=known_names, known_firms=known_firms, stats=stats
                    )
                    base = user_message(question, filters, stats, prompt)
                message = base
                continue
            return fallback(problems, attempt, f"llm_{exc.kind}")
        except Exception:
            logger.exception("answer call crashed")
            return fallback(problems, attempt, "llm_error")

        try:
            last = attempt == 2
            output, problems, removed = check(result.parsed, ctx, remove_soft=last)
            if (advice or output.refused_advice) and REFUSAL_TEXT not in output.summary:
                # The model's own refusal sentence is removed with model disclaimers
                # (it says "consult ..."), so the standard one is always added.
                output = output.model_copy(
                    update={"refused_advice": True, "summary": f"{REFUSAL_TEXT} {output.summary}"}
                )
            if not problems or (last and not validate.hard(problems)):
                logger.info(
                    "answer ok model=%s prompt=%s attempt=%d removed=%d",
                    result.model,
                    PROMPT_VERSION,
                    attempt,
                    len(removed),
                )
                body = _body(
                    output,
                    prompt,
                    generated_by="llm",
                    model=result.model,
                    stats=stats,
                    attempts=attempt,
                    problems=problems,
                    removed=removed,
                )
                return AnswerResult(body=body, generated_by="llm", problems=problems)
            logger.info(
                "answer failed validation (attempt %d): %s",
                attempt,
                "; ".join(p.kind for p in problems),
            )
            message = base + _feedback(problems)
        except Exception:
            logger.exception("answer validator crashed; failing closed")  # EC-P3C-11
            return fallback(problems, attempt, "validator_error")
    return fallback(problems, 2, "validation_failed")


def no_match_answer(*, advice: bool) -> dict[str, Any]:
    """P3.8: no records, no model call."""
    summary = NO_MATCH_SENTENCE
    if advice:
        summary = f"{REFUSAL_TEXT} {summary}"
    return {
        "summary": summary,
        "groups": [],
        "per_record_reason": {},
        "citations": {},
        "no_match": True,
        "refused_advice": advice,
        "generated_by": "no_match",
        "label": None,
        "model": None,
        "prompt_version": None,
        "total_matches": 0,
        "shown": 0,
        "validation": {"attempts": 0, "problems": [], "removed_sentences": 0},
    }


def out_of_scope_answer() -> dict[str, Any]:
    """P4.9: fixed response; no retrieval or LLM call is needed."""
    return {
        "summary": OUT_OF_SCOPE_TEXT,
        "groups": [],
        "per_record_reason": {},
        "citations": {},
        "no_match": False,
        "refused_advice": False,
        "generated_by": "guardrail",
        "label": None,
        "model": None,
        "prompt_version": None,
        "total_matches": 0,
        "shown": 0,
        "validation": {"attempts": 0, "problems": [], "removed_sentences": 0},
    }
