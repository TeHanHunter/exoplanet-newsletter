from __future__ import annotations

import base64
import html as _html
import mimetypes
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from .arxiv_client import Paper
from .config import TEMPLATES_DIR
from .pdf_extract import Figure
from .select import Selection
from .summarize import HeadlinerExplainer
from .textclean import clean_latex


@dataclass
class FigureForEmail:
    cid: str
    path: Path
    caption: str = ""
    label: str = ""   # e.g. "Fig. 1" — sequential, set by render layer


@dataclass
class HeadlinerView:
    paper: Paper
    explainer: HeadlinerExplainer
    figures: list[FigureForEmail]
    authors_short: str
    affiliation: str = ""


@dataclass
class BriefView:
    paper: Paper
    paragraph: str
    figure: FigureForEmail | None
    authors_short: str
    affiliation: str = ""


@dataclass
class RenderResult:
    html: str
    images: list[FigureForEmail]
    subject: str


def _short_authors(authors: list[str]) -> str:
    if not authors:
        return ""
    if len(authors) == 1:
        return authors[0]
    if len(authors) == 2:
        return " and ".join(authors)
    return f"{authors[0]} et al."


def _to_email_figure(fig: Figure, cid: str, label: str = "") -> FigureForEmail:
    return FigureForEmail(cid=cid, path=fig.path, caption=fig.caption, label=label)


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_EMPH_RE = re.compile(r"(?<!\*)\*(?!\*)([^\n*]+?)\*(?!\*)")


def emphasize(text: str) -> Markup:
    """Convert minimal markdown emphasis (`**bold**`, `*italic*`) into safe HTML.
    Escapes everything else so user-controlled text can't inject markup."""
    if not text:
        return Markup("")
    escaped = _html.escape(text)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _EMPH_RE.sub(r"<em>\1</em>", escaped)
    return Markup(escaped)


def _clean_fig(fig: Figure | None) -> Figure | None:
    if fig is None:
        return None
    return Figure(
        path=fig.path,
        caption=clean_latex(fig.caption or ""),
        page=fig.page,
        width=fig.width,
        height=fig.height,
    )


def render_with_template(
    template_path: Path,
    *,
    date_str: str,
    selection: Selection,
    headliner_paper: Paper,
    headliner_explainer: HeadlinerExplainer,
    headliner_figures: list[Figure],
    briefs: list[tuple[Paper, str, Figure | None]],
    paper_count: int,
    affiliations: dict[str, str] | None = None,
) -> RenderResult:
    affiliations = affiliations or {}
    env = Environment(
        loader=FileSystemLoader(str(template_path.parent)),
        autoescape=select_autoescape(["html"]),
    )
    env.filters["emphasize"] = emphasize
    template = env.get_template(template_path.name)

    # Clean any residual LaTeX that arrived through Claude's output (abstracts
    # used to contain raw LaTeX before we started cleaning at fetch time).
    cleaned_explainer = HeadlinerExplainer(
        one_concrete_thing=clean_latex(headliner_explainer.one_concrete_thing),
        background=clean_latex(headliner_explainer.background),
        what_they_did=clean_latex(headliner_explainer.what_they_did),
        what_they_found=clean_latex(headliner_explainer.what_they_found),
        why_it_matters=clean_latex(headliner_explainer.why_it_matters),
        glossary=[
            {"term": clean_latex(g.get("term", "")),
             "definition": clean_latex(g.get("definition", ""))}
            for g in headliner_explainer.glossary
        ],
    )

    headliner_email_figs = [
        _to_email_figure(_clean_fig(f), cid=f"hfig-{i}", label=f"Fig. {i}")
        for i, f in enumerate(headliner_figures, start=1)
    ]

    brief_views: list[BriefView] = []
    brief_email_figs: list[FigureForEmail] = []
    for i, (paper, paragraph, fig) in enumerate(briefs, start=1):
        ef = _to_email_figure(_clean_fig(fig), cid=f"bfig-{i}") if fig else None
        if ef:
            brief_email_figs.append(ef)
        brief_views.append(BriefView(
            paper=paper,
            paragraph=clean_latex(paragraph),
            figure=ef,
            authors_short=_short_authors(paper.authors),
            affiliation=affiliations.get(paper.arxiv_id, ""),
        ))

    headliner_view = HeadlinerView(
        paper=headliner_paper,
        explainer=cleaned_explainer,
        figures=headliner_email_figs,
        authors_short=_short_authors(headliner_paper.authors),
        affiliation=affiliations.get(headliner_paper.arxiv_id, ""),
    )

    # Estimate read time at 225 wpm across everything actually displayed.
    text_pool = " ".join([
        cleaned_explainer.one_concrete_thing,
        cleaned_explainer.background,
        cleaned_explainer.what_they_did,
        cleaned_explainer.what_they_found,
        cleaned_explainer.why_it_matters,
        " ".join(g.get("definition", "") for g in cleaned_explainer.glossary),
        " ".join(b.paragraph for b in brief_views),
    ])
    word_count = len(text_pool.split())
    read_minutes = max(2, round(word_count / 225))

    html = template.render(
        date=date_str,
        selection=selection,
        headliner=headliner_view,
        briefs=brief_views,
        paper_count=paper_count,
        read_minutes=read_minutes,
        word_count=word_count,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    )

    # Short subject — long hooks fight the newspaper layout in client previews.
    try:
        from datetime import date as _d
        d = _d.fromisoformat(date_str)
        subject = f"Exoplanet Daily · {d.strftime('%b %-d')}"
    except ValueError:
        subject = f"Exoplanet Daily · {date_str}"

    # Only attach figures whose cid is actually referenced in the HTML.
    # Otherwise some clients (iOS Mail) display unreferenced inline parts as
    # trailing attachments at the bottom of the message.
    all_figs = headliner_email_figs + brief_email_figs
    used = [f for f in all_figs if f"cid:{f.cid}" in html]

    return RenderResult(html=html, images=used, subject=subject)


def render(
    *,
    date_str: str,
    selection: Selection,
    headliner_paper: Paper,
    headliner_explainer: HeadlinerExplainer,
    headliner_figures: list[Figure],
    briefs: list[tuple[Paper, str, Figure | None]],
    paper_count: int,
    affiliations: dict[str, str] | None = None,
) -> RenderResult:
    """Default render — uses the canonical template at TEMPLATES_DIR/email.html.j2."""
    return render_with_template(
        TEMPLATES_DIR / "email.html.j2",
        date_str=date_str,
        selection=selection,
        headliner_paper=headliner_paper,
        headliner_explainer=headliner_explainer,
        headliner_figures=headliner_figures,
        briefs=briefs,
        paper_count=paper_count,
        affiliations=affiliations,
    )


def inline_data_uris(html: str, images: list[FigureForEmail]) -> str:
    """Replace cid: refs with base64 data URIs so the HTML works standalone in a browser."""
    for img in images:
        ctype, _ = mimetypes.guess_type(str(img.path))
        if not ctype or not ctype.startswith("image/"):
            ctype = "image/png"
        b64 = base64.b64encode(img.path.read_bytes()).decode("ascii")
        html = html.replace(f"cid:{img.cid}", f"data:{ctype};base64,{b64}")
    return html
