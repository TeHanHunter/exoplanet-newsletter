"""Extract a short affiliation abbreviation for the FIRST author of each paper.

arXiv's API doesn't expose affiliations, so we read the first page of each PDF
and ask Claude to map paper -> {first_author, short_aff}. One LLM call total
for all papers in the run. Examples of the abbreviation style we want:

  Massachusetts Institute of Technology         -> MIT
  California Institute of Technology            -> Caltech
  Harvard-Smithsonian Center for Astrophysics   -> CfA
  Max-Planck-Institut für Astronomie            -> MPIA
  European Southern Observatory                 -> ESO
  Carnegie Observatories                        -> Carnegie
  University of Tokyo                           -> U Tokyo
  Institute of Astronomy, Cambridge             -> IoA Cambridge

Empty string returned for any paper we can't confidently classify.
"""
from __future__ import annotations

import json
from pathlib import Path

import fitz  # pymupdf

from .arxiv_client import Paper
from .llm import ask_json


_PROMPT = """\
Below is a JSON list of papers, each with the first author's name and the first
~1500 characters of the PDF. The author block plus affiliations is almost always
in those first characters.

For each paper, return a SHORT affiliation abbreviation for the FIRST author —
not the full institutional name. Examples of the style we want:

  Massachusetts Institute of Technology -> "MIT"
  California Institute of Technology    -> "Caltech"
  Harvard-Smithsonian / CfA             -> "CfA"
  Max-Planck-Institut für Astronomie    -> "MPIA"
  Max-Planck-Institut für Sonnensystemforschung -> "MPS"
  European Southern Observatory         -> "ESO"
  Space Telescope Science Institute     -> "STScI"
  University of Tokyo                   -> "U Tokyo"
  University of Cambridge / Inst of Astronomy -> "IoA Cambridge"
  Princeton University                  -> "Princeton"
  Carnegie Observatories                -> "Carnegie"
  Universidad de Chile                  -> "U Chile"
  Chinese Academy of Sciences           -> "CAS"
  National Astronomical Observatory of Japan -> "NAOJ"

Rules:
  - Be aggressive about abbreviating. <= 12 characters where possible.
  - Pick the first listed affiliation only.
  - If genuinely ambiguous or you can't find it, return "" (empty string).
  - Do NOT invent affiliations. If the text doesn't contain an institution name,
    return "".

Respond with JSON of this exact shape (no prose, no fences):

{
  "affiliations": {
    "<arxiv_id>": "<short abbreviation, may be empty>",
    ...
  }
}

Papers:
"""


def _first_page_text(pdf_path: Path, *, max_chars: int = 1500) -> str:
    try:
        with fitz.open(pdf_path) as doc:
            if len(doc) == 0:
                return ""
            return doc[0].get_text("text")[:max_chars]
    except Exception:
        return ""


def lookup_affiliations(
    papers: list[Paper],
    pdf_paths: dict[str, Path],
) -> dict[str, str]:
    """Return {arxiv_id: short_affiliation} for the first author of each paper."""
    payload = []
    for p in papers:
        pdf = pdf_paths.get(p.arxiv_id)
        if not pdf:
            continue
        text = _first_page_text(pdf)
        if not text:
            continue
        payload.append({
            "arxiv_id": p.arxiv_id,
            "first_author": p.authors[0] if p.authors else "",
            "first_page_text": text,
        })
    if not payload:
        return {}
    prompt = _PROMPT + json.dumps(payload, ensure_ascii=False)
    try:
        data = ask_json(prompt, timeout=600)
    except Exception:
        return {}
    out = data.get("affiliations") or {}
    return {str(k).strip(): str(v).strip() for k, v in out.items() if v}
