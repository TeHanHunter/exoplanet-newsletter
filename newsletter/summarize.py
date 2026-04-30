from __future__ import annotations

from dataclasses import dataclass

import json
import re

from .arxiv_client import Paper
from .llm import ask_json
from .pdf_extract import Figure


@dataclass
class HeadlinerExplainer:
    one_concrete_thing: str          # the sticky concept of the day
    background: str                  # what you need to know first
    what_they_did: str               # the experiment / observation / model
    what_they_found: str             # the result
    why_it_matters: str              # broader implications
    glossary: list[dict]             # [{"term": ..., "definition": ...}]


HEADLINER_PROMPT = """\
You are writing the deep-dive section of a daily personal newsletter for a reader
with a physics background who is actively learning astrophysics. Your job is to
make today's most teaching-rich exoplanet paper genuinely understandable, and to
leave the reader with ONE concrete, durable concept they can repeat to a friend.

Tone: warm, precise, and curious. Define jargon inline the first time it appears.
Use analogies sparingly but well. Aim for ~600-900 words across the whole output.
Math is fine when it clarifies; show units. Do NOT hedge with "this study suggests"
filler — be direct about what the paper claims and what the evidence is.

EMPHASIS: Use markdown **bold** for the most load-bearing phrases — named
effects, key numbers with units, instruments, counterintuitive results. Each
**bold** phrase should be something the reader could highlight and remember on
its own.

Apply emphasis to ALL of these sections, every time, no exceptions:
  - one_concrete_thing: at least 1 bold (the central concept).
  - background: 2-4 bolds across the section.
  - what_they_did: 2-3 bolds (instrument, sample size, technique).
  - what_they_found: 2-3 bolds (the headline numbers + their units).
  - why_it_matters: at least 1-2 bolds (the broader implication or the
    open question that this advances). DO NOT skip emphasis here just
    because the section is short.

Rules:
  - Do NOT bold whole sentences. Do NOT bold for stylistic flourish.
  - Plain ASCII asterisks. Wrap tightly with no spaces inside.
  - Example: "the **0.76 μm O₂ A-band**" or "requires **more than 10×**".
  - Use *italic* sparingly, only for technical terms on first introduction.
  - Do NOT use bold inside the `glossary` entries — keep those plain.

Required output JSON shape (no prose, no fences):

{
  "one_concrete_thing": "<2-4 sentences. The single takeaway concept the reader should remember tomorrow. Phrased as a general principle, not a paper-specific result. State it crisply.>",
  "background": "<2-4 short paragraphs explaining the prerequisite ideas — definitions, the relevant physics, why this measurement is hard, what was previously known. This is the teaching part.>",
  "what_they_did": "<1-2 paragraphs: the actual method/observation/model in concrete terms (instrument, sample size, technique). Avoid vagueness.>",
  "what_they_found": "<1-2 paragraphs: the headline numerical or qualitative result, with units and uncertainties when given.>",
  "why_it_matters": "<1 paragraph: how this updates the field or your mental model. What question does it advance, and what's still open?>",
  "glossary": [
    {"term": "<term>", "definition": "<one-sentence plain-English definition>"}
    // 3 to 6 entries, only for terms a generally-educated physicist might not know off the top of their head
  ]
}

Inputs follow.
"""


def write_headliner(
    paper: Paper,
    *,
    pdf_text: str,
    figures: list[Figure],
) -> HeadlinerExplainer:
    fig_caps = "\n".join(f"- {f.caption}" for f in figures if f.caption)
    prompt = (
        HEADLINER_PROMPT
        + f"\nTITLE: {paper.title}\n"
        + f"AUTHORS: {', '.join(paper.authors[:8])}{' et al.' if len(paper.authors) > 8 else ''}\n"
        + f"ARXIV_ID: {paper.arxiv_id}\n\n"
        + f"ABSTRACT:\n{paper.abstract}\n\n"
        + (f"FIGURE CAPTIONS:\n{fig_caps}\n\n" if fig_caps else "")
        + "PAPER TEXT (truncated):\n"
        + pdf_text[:30_000]
    )
    data = ask_json(prompt, timeout=900)
    glossary = data.get("glossary") or []
    if not isinstance(glossary, list):
        glossary = []
    return HeadlinerExplainer(
        one_concrete_thing=str(data.get("one_concrete_thing", "")).strip(),
        background=str(data.get("background", "")).strip(),
        what_they_did=str(data.get("what_they_did", "")).strip(),
        what_they_found=str(data.get("what_they_found", "")).strip(),
        why_it_matters=str(data.get("why_it_matters", "")).strip(),
        glossary=[
            {"term": str(g.get("term", "")).strip(), "definition": str(g.get("definition", "")).strip()}
            for g in glossary if isinstance(g, dict) and g.get("term")
        ],
    )


BRIEFS_PROMPT = """\
Write a one-paragraph (3-5 sentence) brief for each of the following arXiv papers.
Audience: a physics-trained reader keeping up with exoplanet science. Be concrete:
mention the actual instrument, sample, system, technique, or number. Avoid empty
phrases like "this study sheds light on" — say what was done and what was found.
Define non-obvious jargon in a parenthetical the first time you use it.

EMPHASIS: Bold the ONE most load-bearing phrase per brief — usually the headline
number, the instrument, or the surprising result. Wrap it with markdown
**double asterisks**, no spaces inside. At most one or two **bold** phrases per
brief. Do not bold for flourish.

Return JSON of this exact shape (no prose, no fences):

{
  "briefs": [
    {"arxiv_id": "<id>", "paragraph": "<3-5 sentences>"},
    ...
  ]
}

Papers:
"""


def write_briefs(papers: list[Paper]) -> dict[str, str]:
    if not papers:
        return {}
    payload = [
        {"arxiv_id": p.arxiv_id, "title": p.title, "abstract": p.abstract}
        for p in papers
    ]
    import json
    prompt = BRIEFS_PROMPT + json.dumps(payload, ensure_ascii=False)
    data = ask_json(prompt, timeout=600)
    out: dict[str, str] = {}
    for entry in data.get("briefs", []):
        if not isinstance(entry, dict):
            continue
        aid = str(entry.get("arxiv_id", "")).strip()
        para = str(entry.get("paragraph", "")).strip()
        if aid and para:
            out[aid] = para
    # Fall back to abstract-trim for any paper Claude missed.
    for p in papers:
        if p.arxiv_id not in out:
            out[p.arxiv_id] = p.abstract[:600] + ("…" if len(p.abstract) > 600 else "")
    return out


CURATE_PROMPT = """\
You are choosing which figure from a paper should be the "money plot" — the
single figure that, on its own, best conveys the paper's main claim — for our
daily exoplanet newsletter. You'll also rewrite each figure's caption.

The reader has a physics background and is learning astrophysics. They will
spend ~10 seconds glancing at each figure.

Below: paper title, abstract, and the original captions for each extracted
figure. Each figure has a "paper_figure_number" (the N in the paper's own
"Figure N: ..." caption).

Tasks:

1. RANK the figures by how much they help the reader understand the paper's
   main point. The first item in your "ordered_paper_figure_numbers" list is
   the money plot — it will be shown most prominently as Fig. 1 in the email.
   Bias toward figures that show the KEY RESULT or main empirical claim, not
   setup schematics, parameter spaces, methodology illustrations, or appendix
   plots. If two are equally important, pick the one with the cleanest single
   takeaway.

2. REWRITE each figure's caption as 1-2 short sentences (≤220 chars total):
   - Sentence 1: the take-home — what does this figure SHOW (the punchline)?
     Concrete, declarative, plain English.
   - Sentence 2 (optional): how to read it — what's on the axes, what do the
     colors/lines/markers represent, what comparison is being made.
   - Do NOT echo the original caption verbatim. Compress and clarify.
   - Plain text. No LaTeX. Use Unicode (μ, ×, ±, ≈) where the original used $..$ or \\backslash commands.
   - No "this figure shows" filler. Just say what.

Return JSON of EXACTLY this shape (no prose, no fences, no preamble):

{
  "ordered_paper_figure_numbers": [<int>, <int>, ...],   // every paper_figure_number from input, in importance order
  "captions": {
    "<paper_figure_number as string>": "<rewritten caption>",
    ...                                                    // one per figure
  }
}

Input:
"""


def _paper_fig_num(fig: Figure) -> int:
    m = re.search(r"-fig(\d+)\.", fig.path.name)
    return int(m.group(1)) if m else 0


def curate_figures(paper: Paper, figures: list[Figure]) -> list[Figure]:
    """Reorder figures by impact and rewrite their captions for the reader.

    Returns figures in the new order, with `caption` replaced by Claude's
    take-home + how-to-read summary. If the call fails or returns nothing
    usable, returns the input list unchanged.
    """
    if len(figures) <= 1:
        return figures

    fig_payload = []
    for f in figures:
        fig_payload.append({
            "paper_figure_number": _paper_fig_num(f),
            "original_caption": f.caption[:600],
        })
    prompt = CURATE_PROMPT + json.dumps({
        "title": paper.title,
        "abstract": paper.abstract,
        "figures": fig_payload,
    }, ensure_ascii=False)

    try:
        data = ask_json(prompt, timeout=600)
    except Exception:
        return figures

    by_num = {_paper_fig_num(f): f for f in figures}
    ordered_nums = data.get("ordered_paper_figure_numbers") or []
    new_caps = data.get("captions") or {}

    result: list[Figure] = []
    seen: set[int] = set()
    for n in ordered_nums:
        try:
            n = int(n)
        except (TypeError, ValueError):
            continue
        if n in seen or n not in by_num:
            continue
        seen.add(n)
        f = by_num[n]
        cap = new_caps.get(str(n)) or new_caps.get(n) or f.caption
        cap = str(cap).strip()
        result.append(Figure(
            path=f.path, caption=cap, page=f.page,
            width=f.width, height=f.height,
        ))
    # Append any figures Claude omitted, in original order.
    for n, f in by_num.items():
        if n in seen:
            continue
        result.append(f)
    return result
