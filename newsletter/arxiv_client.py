from __future__ import annotations

import re
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone

import feedparser
import requests

from .textclean import clean_latex

ARXIV_API = "http://export.arxiv.org/api/query"
ARXIV_RSS = "http://export.arxiv.org/rss/{category}"


@dataclass
class Paper:
    arxiv_id: str           # e.g. "2504.12345"
    title: str
    authors: list[str]
    abstract: str
    primary_category: str
    categories: list[str]
    pdf_url: str
    abs_url: str
    published: str          # ISO timestamp (may be empty for RSS-sourced)
    updated: str            # ISO timestamp (may be empty for RSS-sourced)
    announce_type: str = "new"   # "new" | "cross" | "replace"

    def to_dict(self) -> dict:
        return asdict(self)


def _bare_id(entry_id: str) -> str:
    # entry_id looks like "http://arxiv.org/abs/2504.12345v1"
    tail = entry_id.rsplit("/", 1)[-1]
    if "v" in tail:
        tail = tail.split("v", 1)[0]
    return tail


def _parse_authors(authors_field, fallback: str) -> list[str]:
    """arXiv RSS packs all authors as a single comma-separated string under
    a single dc:creator. Split it back into individual names."""
    raw = ""
    if isinstance(authors_field, list) and authors_field:
        a0 = authors_field[0]
        if isinstance(a0, dict):
            raw = a0.get("name", "")
        elif isinstance(a0, str):
            raw = a0
    if not raw:
        raw = fallback or ""
    raw = re.sub(r"<[^>]+>", "", raw)
    return [clean_latex(a.strip()) for a in raw.split(",") if a.strip()]


def fetch_announced(
    category: str = "astro-ph.EP",
    *,
    include_cross: bool = True,
    include_replace: bool = True,
) -> list[Paper]:
    """Fetch the current arXiv announcement batch via the RSS feed.

    This matches `https://arxiv.org/list/<category>/new` exactly: today's new
    submissions, cross-lists, and replacements. The RSS feed is the canonical
    source — the search API has no "announcement date" filter, and filtering by
    submission/update time misses papers submitted earlier but announced today.
    """
    url = ARXIV_RSS.format(category=category)
    resp = requests.get(url, timeout=30, headers={"User-Agent": "exoplanet-newsletter/0.1"})
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)

    papers: list[Paper] = []
    for e in feed.entries:
        link = e.get("link", "")
        arxiv_id = _bare_id(link) if link else ""
        if not arxiv_id:
            continue

        # arxiv_announce_type is one of: new, cross, replace, replace-cross.
        announce_type = e.get("arxiv_announce_type", "new")
        if announce_type.startswith("replace"):
            if not include_replace:
                continue
            simple_type = "replace"
        elif announce_type == "cross":
            if not include_cross:
                continue
            simple_type = "cross"
        else:
            simple_type = "new"

        # Summary looks like:
        #   "arXiv:2604.26332v1 Announce Type: cross \nAbstract: <abstract...>"
        raw_summary = e.get("summary", e.get("description", ""))
        raw_summary = re.sub(r"<[^>]+>", "", raw_summary)
        if "Abstract:" in raw_summary:
            abstract = raw_summary.split("Abstract:", 1)[1]
        else:
            abstract = raw_summary
        abstract = " ".join(abstract.split())

        primary = e.get("category") or category
        tags = [t["term"] for t in e.get("tags", []) if t.get("term")]

        title = clean_latex(" ".join(e.get("title", "").split()))
        abstract = clean_latex(abstract)
        authors = _parse_authors(e.get("authors"), e.get("author", ""))

        papers.append(Paper(
            arxiv_id=arxiv_id,
            title=title,
            authors=authors,
            abstract=abstract,
            primary_category=primary,
            categories=tags or [primary],
            pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
            abs_url=link or f"https://arxiv.org/abs/{arxiv_id}",
            published=e.get("published", ""),
            updated=e.get("updated", e.get("published", "")),
            announce_type=simple_type,
        ))
    return papers


def fetch_recent(
    category: str = "astro-ph.EP",
    *,
    target_date: date | None = None,
    window_hours: int = 96,
    max_results: int = 400,
) -> list[Paper]:
    """Fallback fetch via the search API for date-replay (`--date`).

    The RSS feed (`fetch_announced`) only returns the *current* announcement,
    so historical replay needs a date-range search. Window is wide (4 days)
    because announcement-vs-submission timing is loose.
    """
    target_date = target_date or datetime.now(timezone.utc).date()
    end = datetime.combine(target_date, datetime.max.time(), tzinfo=timezone.utc)
    start = end - timedelta(hours=window_hours)

    params = {
        "search_query": f"cat:{category}",
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": str(max_results),
    }
    resp = requests.get(ARXIV_API, params=params, timeout=30)
    resp.raise_for_status()
    feed = feedparser.parse(resp.text)

    papers: list[Paper] = []
    for e in feed.entries:
        updated_dt = datetime(*e.updated_parsed[:6], tzinfo=timezone.utc)
        if not (start <= updated_dt <= end):
            continue
        pdf_url = next(
            (l.href for l in e.links if getattr(l, "type", "") == "application/pdf"),
            e.id.replace("/abs/", "/pdf/"),
        )
        papers.append(Paper(
            arxiv_id=_bare_id(e.id),
            title=clean_latex(" ".join(e.title.split())),
            authors=[clean_latex(a.name) for a in e.authors],
            abstract=clean_latex(" ".join(e.summary.split())),
            primary_category=getattr(e, "arxiv_primary_category", {}).get("term", category),
            categories=[t["term"] for t in getattr(e, "tags", [])],
            pdf_url=pdf_url,
            abs_url=e.id,
            published=e.published,
            updated=e.updated,
        ))
    return papers


def download_pdf(pdf_url: str, dest: "Path", *, retries: int = 3) -> "Path":  # type: ignore[name-defined]
    from pathlib import Path
    dest = Path(dest)
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            r = requests.get(pdf_url, timeout=60, stream=True)
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=64 * 1024):
                    f.write(chunk)
            return dest
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(1.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc
