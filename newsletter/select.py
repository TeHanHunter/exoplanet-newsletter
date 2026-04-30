from __future__ import annotations

import json
from dataclasses import dataclass

from .arxiv_client import Paper
from .llm import ask_json


@dataclass
class Selection:
    headliner_id: str
    headliner_hook: str
    headliner_why: str
    brief_ids: list[str]
    scored: list[dict]   # per-paper [{arxiv_id, teaching, effort, wd_bonus, total, reason}]


SCORING_PROMPT = """\
You are curating a daily personal exoplanet-science newsletter for a reader
with a physics background who is actively learning astrophysics. They want to
take away ONE durable concept per day, plus see the rest of what landed.

Below is the full list of today's new papers (titles + abstracts). For EVERY
paper, return three integer scores and a one-line reason. The Python caller
combines them into a single rank.

Scores:

  teaching: 0-10
    How much a *generalizable* concept the reader could remember from this
    paper. High = a clean mechanism / scaling law / observational principle /
    methodology that transfers to other systems. Low = an incremental update
    to one specific system's parameters with no broader lesson.
    A real review or tutorial paper: 9-10.
    Methodology paper introducing a new technique: 7-9.
    Surprising result that illuminates a principle: 6-8.
    Routine refinement of one system (e.g. RV mass update): 2-4.

  effort: 0-10
    Scale and ambition of the work. Reward sample size, instrument count,
    survey duration, computational cost, multi-collaboration breadth.
    Multi-year survey of hundreds of objects, JWST + ground campaign: 8-10.
    Single-target deep observation with one instrument: 5-7.
    Pure analytical / small-scale numerical: 4-6.
    Quick analysis of an existing dataset: 2-4.

  wd_bonus: 0-3
    White-dwarf relevance — the reader has a standing interest in WDs.
    Includes: polluted WDs (planetary debris), planets/planetesimals around
    WDs, transiting WD debris, WDs as exoplanet hosts, tidal disruption of
    planetesimals by WDs, post-MS planet survival.
    Strong WD focus: 3. Substantial WD content: 2. Tangential mention: 1.
    Not WD-related: 0. Don't inflate; this is a small nudge, not a takeover.

  reason: one short sentence (≤120 chars) explaining the scores.

Return JSON of EXACTLY this shape (no prose, no fences, no preamble):

{
  "papers": [
    {"arxiv_id": "<id>", "teaching": <int>, "effort": <int>, "wd_bonus": <int>, "reason": "<one line>"},
    ...   // ONE entry per paper in the input, in any order
  ],
  "headliner_hook": "<one sentence, ≤90 chars, the day's takeaway concept in plain English — write this AFTER you've decided which paper is the leader (highest teaching + 0.4*effort + wd_bonus)>",
  "headliner_why": "<one or two sentences explaining what makes that paper the teaching pick today>"
}

Papers:
"""


def _compute_total(s: dict) -> float:
    return s.get("teaching", 0) + 0.4 * s.get("effort", 0) + s.get("wd_bonus", 0)


def pick(papers: list[Paper]) -> Selection:
    if not papers:
        raise ValueError("No papers to select from.")

    payload = [
        {
            "arxiv_id": p.arxiv_id,
            "title": p.title,
            "abstract": p.abstract,
            "primary_category": p.primary_category,
        }
        for p in papers
    ]
    prompt = SCORING_PROMPT + json.dumps(payload, ensure_ascii=False)
    data = ask_json(prompt)

    ids_present = {p.arxiv_id for p in papers}
    raw_scores = data.get("papers") or []
    scored: list[dict] = []
    seen_ids: set[str] = set()
    for entry in raw_scores:
        if not isinstance(entry, dict):
            continue
        aid = str(entry.get("arxiv_id", "")).strip()
        if aid not in ids_present or aid in seen_ids:
            continue
        seen_ids.add(aid)
        teaching = max(0, min(10, int(entry.get("teaching", 0))))
        effort = max(0, min(10, int(entry.get("effort", 0))))
        wd = max(0, min(3, int(entry.get("wd_bonus", 0))))
        record = {
            "arxiv_id": aid,
            "teaching": teaching,
            "effort": effort,
            "wd_bonus": wd,
            "reason": str(entry.get("reason", "")).strip(),
        }
        record["total"] = round(_compute_total(record), 2)
        scored.append(record)

    # Anything Claude forgot to score: assign a default of zeros so the paper
    # still appears in the audit log but won't outrank real picks.
    for p in papers:
        if p.arxiv_id not in seen_ids:
            scored.append({
                "arxiv_id": p.arxiv_id, "teaching": 0, "effort": 0,
                "wd_bonus": 0, "total": 0.0,
                "reason": "[no score returned]",
            })

    # Author count by id — used as a tie-break proxy for collaboration size.
    n_authors = {p.arxiv_id: len(p.authors) for p in papers}

    def sort_key(s: dict) -> tuple:
        # Sort descending: highest total wins; on ties, more effort wins;
        # on ties there too, larger collaboration wins (more processed data,
        # bigger team, longer survey effort tend to track author count);
        # final fallback to teaching.
        return (
            s["total"],
            s["effort"],
            n_authors.get(s["arxiv_id"], 0),
            s["teaching"],
        )

    # Headliner: highest by sort_key, with a teaching floor of 6 — a paper
    # can't be the headliner on effort + WD bonus alone.
    eligible = [s for s in scored if s["teaching"] >= 6]
    pool = eligible or scored
    pool_sorted = sorted(pool, key=sort_key, reverse=True)
    headliner_id = pool_sorted[0]["arxiv_id"]

    # Briefs: next 6 across all papers, excluding the headliner.
    rest = sorted(
        (s for s in scored if s["arxiv_id"] != headliner_id),
        key=sort_key,
        reverse=True,
    )
    brief_ids = [s["arxiv_id"] for s in rest[:6]]

    return Selection(
        headliner_id=headliner_id,
        headliner_hook=str(data.get("headliner_hook", "")).strip(),
        headliner_why=str(data.get("headliner_why", "")).strip(),
        brief_ids=brief_ids,
        scored=sorted(scored, key=lambda s: s["total"], reverse=True),
    )
