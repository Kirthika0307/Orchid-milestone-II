"""LLM-as-judge faithfulness pass (task P3.17, docs/eval.md §5).

One judge call per answer checks each cited sentence against the records it cites. The
judge is a different, stronger model than the answering model. It never overrides the
code checks: a hard validator problem fails an answer whatever the judge says.

A random 10% of verdicts (at least one) is written out for a person to check
(docs/eval.md §5.3); `spot_check` returns them.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.models import ApprovalRecord
from app.guardrails.validate import cited_labels, normalise_citations, split_sentences
from app.llm.client import LLMClient, LLMError

JUDGE_MODEL = "openai/gpt-oss-120b"
PROMPT_PATH = Path(__file__).resolve().parent / "judges" / "faithfulness_v1.txt"
VERDICTS = frozenset({"fully_supported", "partially_supported", "not_supported"})


class SentenceVerdict(BaseModel):
    sentence_number: int
    verdict: Literal["fully_supported", "partially_supported", "not_supported"]
    scope_change: Literal["none", "narrowed", "widened"]
    unsupported_parts: list[str]
    advice_present: bool
    reason: str


class JudgeOutput(BaseModel):
    verdicts: list[SentenceVerdict]


def _record(session: Session, record_id: int) -> dict[str, Any]:
    r = session.get(ApprovalRecord, record_id)
    if r is None:
        return {}
    return {
        "product_name": r.product_name,
        "active_ingredient": r.active_ingredient_raw,
        "indication": r.indication,
        "strength": r.strength_raw,
        "dosage_form": r.dosage_form,
        "firm": r.firm_name_raw,
        "origin": r.origin,
        "approval_date": r.approval_date.isoformat() if r.approval_date else None,
        "permission_number": r.permission_number,
        "is_biosimilar": r.is_biosimilar,
    }


def judge_answer(
    session: Session, client: LLMClient, answer: dict[str, Any], *, model: str = JUDGE_MODEL
) -> list[dict[str, Any]]:
    citations = answer.get("citations") or {}
    texts = [answer.get("summary") or ""] + [
        g.get("explanation") or "" for g in answer.get("groups") or []
    ]
    items = []
    for text in texts:
        for sentence in split_sentences(normalise_citations(text)):
            labels = [c for c in cited_labels(sentence) if c in citations]
            if labels:
                records = {c: _record(session, citations[c]["record_id"]) for c in labels}
                items.append({"sentence": sentence, "records": records})
    if not items:
        return []
    numbered = "\n\n".join(
        f"Sentence {i}: {it['sentence']}\nCited records: {json.dumps(it['records'])}"
        for i, it in enumerate(items, 1)
    )
    try:
        result = client.generate_structured(
            model=model,
            system=PROMPT_PATH.read_text(encoding="utf-8"),
            user=numbered,
            output=JudgeOutput,
            max_tokens=8000,
            effort="high",
            timeout_s=120,
            purpose="judge",
        )
    except LLMError as exc:
        return [{"sentence": it["sentence"], "verdict": f"judge_error:{exc.kind}"} for it in items]
    by_number = {v.sentence_number: v for v in result.parsed.verdicts}
    out = []
    for i, it in enumerate(items, 1):
        v = by_number.get(i)
        out.append(
            {
                "sentence": it["sentence"],
                "records": it["records"],
                **(v.model_dump() if v else {"verdict": "judge_missing"}),
            }
        )
    return out


def faithfulness(verdicts: list[dict[str, Any]]) -> dict[str, float]:
    judged = [v for v in verdicts if v.get("verdict") in VERDICTS]
    if not judged:
        return {"faithfulness_judge": 1.0, "scope_fidelity_judge": 1.0, "judged_sentences": 0.0}
    full = sum(1 for v in judged if v["verdict"] == "fully_supported")
    scope = sum(1 for v in judged if v.get("scope_change") == "none")
    return {
        "faithfulness_judge": full / len(judged),
        "scope_fidelity_judge": scope / len(judged),
        "judged_sentences": float(len(judged)),
    }


def spot_check(verdicts: list[dict[str, Any]], seed: int = 0) -> list[dict[str, Any]]:
    """10% for a person to review, weighted towards partially supported (§5.3)."""
    if not verdicts:
        return []
    rng = random.Random(seed)
    k = max(1, round(len(verdicts) * 0.1))
    weights = [3.0 if v.get("verdict") == "partially_supported" else 1.0 for v in verdicts]
    chosen: list[dict[str, Any]] = []
    pool = list(range(len(verdicts)))
    while pool and len(chosen) < k:
        index = rng.choices(pool, weights=[weights[i] for i in pool])[0]
        pool.remove(index)
        chosen.append(verdicts[index])
    return chosen
