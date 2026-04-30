from __future__ import annotations

import argparse
import json
import sys
import traceback
from dataclasses import dataclass
from datetime import date as _date, datetime, timezone
from pathlib import Path

from .affiliations import lookup_affiliations
from .arxiv_client import Paper, download_pdf, fetch_announced, fetch_recent
from .config import Config, archive_dir_for
from .pdf_extract import (
    Figure, extract_figures, extract_main_figures, extract_text,
    render_first_figure_page,
)
from .render import inline_data_uris, render, render_with_template
from .select import Selection, pick
from .summarize import HeadlinerExplainer, curate_figures, write_briefs, write_headliner


def _parse_date(s: str | None) -> _date:
    if not s:
        return datetime.now(timezone.utc).date()
    return datetime.strptime(s, "%Y-%m-%d").date()


@dataclass
class PipelineState:
    papers: list[Paper]
    selection: Selection
    headliner_paper: Paper
    explainer: HeadlinerExplainer
    headliner_figs: list[Figure]
    brief_papers: list[Paper]
    brief_paragraphs: dict[str, str]
    brief_figs: dict[str, Figure | None]
    affiliations: dict[str, str]   # arxiv_id -> short affiliation abbreviation


def _save_papers_json(papers: list[Paper], path: Path) -> None:
    path.write_text(json.dumps([p.to_dict() for p in papers], indent=2, ensure_ascii=False))


def _save_figures_json(state: PipelineState, path: Path) -> None:
    """Persist figure metadata so we can rebuild the pipeline from cache."""
    payload = {
        "headliner": [
            {"path": str(f.path), "caption": f.caption, "page": f.page,
             "width": f.width, "height": f.height}
            for f in state.headliner_figs
        ],
        "briefs": {
            aid: ({
                "path": str(f.path), "caption": f.caption, "page": f.page,
                "width": f.width, "height": f.height,
            } if f else None)
            for aid, f in state.brief_figs.items()
        },
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))


def _send_empty_day_email(date_str: str, *, cfg: Config) -> None:
    from email.message import EmailMessage
    import smtplib
    msg = EmailMessage()
    msg["Subject"] = f"Exoplanet Daily — {date_str} — no new astro-ph.EP listings"
    msg["From"] = cfg.gmail_user
    msg["To"] = cfg.email_to
    msg.set_content(
        f"No new arXiv astro-ph.EP submissions were announced for {date_str}.\n"
        "(arXiv announces once per UTC day around 20:00 UTC; weekends are empty.)\n"
    )
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as s:
        s.ehlo()
        s.starttls()
        s.login(cfg.gmail_user, cfg.gmail_app_password)
        s.send_message(msg)


def _load_cache(out_dir: Path) -> PipelineState | None:
    """Reconstruct PipelineState from disk; return None if any required file is missing."""
    needed = ["papers.json", "selection.json", "headliner.json", "briefs.json", "figures.json"]
    if not all((out_dir / n).exists() for n in needed):
        return None
    try:
        papers_raw = json.loads((out_dir / "papers.json").read_text())
        papers = [Paper(**{k: v for k, v in p.items() if k in Paper.__dataclass_fields__}) for p in papers_raw]
        sel_raw = json.loads((out_dir / "selection.json").read_text())
        selection = Selection(
            headliner_id=sel_raw["headliner_id"],
            headliner_hook=sel_raw["headliner_hook"],
            headliner_why=sel_raw["headliner_why"],
            brief_ids=sel_raw["brief_ids"],
            scored=sel_raw.get("scored", []),
        )
        head_raw = json.loads((out_dir / "headliner.json").read_text())
        explainer = HeadlinerExplainer(
            one_concrete_thing=head_raw["explainer"]["one_concrete_thing"],
            background=head_raw["explainer"]["background"],
            what_they_did=head_raw["explainer"]["what_they_did"],
            what_they_found=head_raw["explainer"]["what_they_found"],
            why_it_matters=head_raw["explainer"]["why_it_matters"],
            glossary=head_raw["explainer"]["glossary"],
        )
        brief_paragraphs = json.loads((out_dir / "briefs.json").read_text())
        figs_raw = json.loads((out_dir / "figures.json").read_text())
        headliner_figs = [
            Figure(path=Path(f["path"]), caption=f["caption"], page=f["page"],
                   width=f["width"], height=f["height"])
            for f in figs_raw["headliner"]
        ]
        brief_figs: dict[str, Figure | None] = {}
        for aid, f in figs_raw["briefs"].items():
            if f is None:
                brief_figs[aid] = None
            else:
                brief_figs[aid] = Figure(
                    path=Path(f["path"]), caption=f["caption"], page=f["page"],
                    width=f["width"], height=f["height"],
                )

        by_id = {p.arxiv_id: p for p in papers}
        headliner_paper = by_id[selection.headliner_id]
        brief_papers = [by_id[i] for i in selection.brief_ids if i in by_id]

        affiliations = {}
        aff_path = out_dir / "affiliations.json"
        if aff_path.exists():
            try:
                affiliations = json.loads(aff_path.read_text())
            except (OSError, json.JSONDecodeError):
                affiliations = {}

        return PipelineState(
            papers=papers,
            selection=selection,
            headliner_paper=headliner_paper,
            explainer=explainer,
            headliner_figs=headliner_figs,
            brief_papers=brief_papers,
            brief_paragraphs=brief_paragraphs,
            brief_figs=brief_figs,
            affiliations=affiliations,
        )
    except (KeyError, TypeError, json.JSONDecodeError):
        return None


def build_pipeline_state(target_date: _date, *, out_dir: Path) -> PipelineState | None:
    """Run the full pipeline up through summarization. Returns None if no papers today."""
    today = datetime.now(timezone.utc).date()
    print("[1/5] fetching arXiv listings…", flush=True)
    if target_date == today:
        papers = fetch_announced("astro-ph.EP")
    else:
        papers = fetch_recent("astro-ph.EP", target_date=target_date)
    by_type = {"new": 0, "cross": 0, "replace": 0}
    for p in papers:
        by_type[p.announce_type] = by_type.get(p.announce_type, 0) + 1
    print(
        f"      {len(papers)} papers "
        f"(new: {by_type['new']}, cross: {by_type['cross']}, replace: {by_type['replace']})",
        flush=True,
    )
    _save_papers_json(papers, out_dir / "papers.json")
    if not papers:
        return None

    print("[2/5] scoring + selecting via Claude…", flush=True)
    selection = pick(papers)
    (out_dir / "selection.json").write_text(json.dumps({
        "headliner_id": selection.headliner_id,
        "headliner_hook": selection.headliner_hook,
        "headliner_why": selection.headliner_why,
        "brief_ids": selection.brief_ids,
        "scored": selection.scored,
    }, indent=2, ensure_ascii=False))
    print(f"      headliner: {selection.headliner_id} — {selection.headliner_hook}", flush=True)
    print(f"      briefs: {selection.brief_ids}", flush=True)
    print("      top 3 by total score:", flush=True)
    for s in selection.scored[:3]:
        print(f"        {s['arxiv_id']}  T{s['teaching']} E{s['effort']} W{s['wd_bonus']}  ={s['total']}  {s['reason'][:80]}", flush=True)

    by_id = {p.arxiv_id: p for p in papers}
    headliner_paper = by_id[selection.headliner_id]
    brief_papers = [by_id[i] for i in selection.brief_ids if i in by_id]

    print("[3/5] downloading PDFs…", flush=True)
    pdf_dir = out_dir / "pdfs"
    pdf_dir.mkdir(exist_ok=True)
    headliner_pdf = pdf_dir / f"{headliner_paper.arxiv_id}.pdf"
    download_pdf(headliner_paper.pdf_url, headliner_pdf)
    brief_pdfs: dict[str, Path] = {}
    for p in brief_papers:
        try:
            dst = pdf_dir / f"{p.arxiv_id}.pdf"
            download_pdf(p.pdf_url, dst)
            brief_pdfs[p.arxiv_id] = dst
        except Exception as exc:  # noqa: BLE001
            print(f"      [warn] could not download {p.arxiv_id}: {exc}", flush=True)

    print("[4/5] extracting text and figures…", flush=True)
    fig_dir = out_dir / "figures"
    headliner_text = extract_text(headliner_pdf)
    # Caption-anchored extraction is the primary path: it handles vector
    # figures, follows the paper's own ordering, and de-dupes naturally.
    # Falls back to bitmap-area extraction only if no captions are detected.
    headliner_figs = extract_main_figures(
        headliner_pdf, fig_dir, prefix="headliner", max_figures=4
    )
    if not headliner_figs:
        headliner_figs = extract_figures(
            headliner_pdf, fig_dir, prefix="headliner", max_figures=4
        )
    print(f"      headliner: {len(headliner_text)} chars, {len(headliner_figs)} figures", flush=True)
    brief_figs: dict[str, Figure | None] = {}
    for p in brief_papers:
        pdf = brief_pdfs.get(p.arxiv_id)
        if not pdf:
            brief_figs[p.arxiv_id] = None
            continue
        figs = extract_main_figures(
            pdf, fig_dir, prefix=f"brief-{p.arxiv_id}", max_figures=1
        )
        if not figs:
            figs = extract_figures(
                pdf, fig_dir, prefix=f"brief-{p.arxiv_id}", max_figures=1
            )
        if figs:
            brief_figs[p.arxiv_id] = figs[0]
        else:
            brief_figs[p.arxiv_id] = render_first_figure_page(
                pdf, fig_dir, prefix=f"brief-{p.arxiv_id}"
            )

    print("[5/5] writing headliner explainer + briefs via Claude…", flush=True)
    explainer = write_headliner(headliner_paper, pdf_text=headliner_text, figures=headliner_figs)
    brief_paragraphs = write_briefs(brief_papers)

    # Reorder headliner figures by impact + rewrite captions as take-homes.
    if len(headliner_figs) > 1:
        print("        curating figures (rank + caption rewrite)…", flush=True)
        headliner_figs = curate_figures(headliner_paper, headliner_figs)

    # Affiliations: one extra Claude call to map first author -> short abbrev.
    print("        looking up affiliations…", flush=True)
    pdf_paths = {headliner_paper.arxiv_id: headliner_pdf, **brief_pdfs}
    affiliations = lookup_affiliations(
        [headliner_paper] + brief_papers, pdf_paths
    )
    (out_dir / "affiliations.json").write_text(
        json.dumps(affiliations, indent=2, ensure_ascii=False)
    )
    (out_dir / "headliner.json").write_text(json.dumps({
        "arxiv_id": headliner_paper.arxiv_id,
        "explainer": {
            "one_concrete_thing": explainer.one_concrete_thing,
            "background": explainer.background,
            "what_they_did": explainer.what_they_did,
            "what_they_found": explainer.what_they_found,
            "why_it_matters": explainer.why_it_matters,
            "glossary": explainer.glossary,
        },
    }, indent=2, ensure_ascii=False))
    (out_dir / "briefs.json").write_text(json.dumps(brief_paragraphs, indent=2, ensure_ascii=False))

    state = PipelineState(
        papers=papers,
        selection=selection,
        headliner_paper=headliner_paper,
        explainer=explainer,
        headliner_figs=headliner_figs,
        brief_papers=brief_papers,
        brief_paragraphs=brief_paragraphs,
        brief_figs=brief_figs,
        affiliations=affiliations,
    )
    _save_figures_json(state, out_dir / "figures.json")
    return state


def get_or_build_state(target_date: _date, *, force_refresh: bool = False) -> PipelineState | None:
    out_dir = archive_dir_for(target_date)
    if not force_refresh:
        cached = _load_cache(out_dir)
        if cached is not None:
            print(f"[cache] reusing {out_dir}", flush=True)
            return cached
    return build_pipeline_state(target_date, out_dir=out_dir)


def _briefs_data(state: PipelineState) -> list[tuple[Paper, str, Figure | None]]:
    return [
        (p, state.brief_paragraphs.get(p.arxiv_id, ""), state.brief_figs.get(p.arxiv_id))
        for p in state.brief_papers
    ]


def _prune_assets(out_dir: Path, *, keep_pdfs: bool) -> None:
    """Trim large per-day assets after a successful run.

    The email references figures via cid: (rewired by mail.py), so we can't tell
    which files were used by scanning email.html. Authoritative source: paths
    listed in figures.json. Anything in figures/ not named there is unused.
    """
    import shutil
    if not keep_pdfs:
        pdf_dir = out_dir / "pdfs"
        if pdf_dir.exists():
            shutil.rmtree(pdf_dir, ignore_errors=True)

    fig_dir = out_dir / "figures"
    figs_json = out_dir / "figures.json"
    if not (fig_dir.exists() and figs_json.exists()):
        return
    try:
        figs = json.loads(figs_json.read_text())
    except (OSError, json.JSONDecodeError):
        return

    keep_names: set[str] = set()
    for f in figs.get("headliner", []) or []:
        if f and f.get("path"):
            keep_names.add(Path(f["path"]).name)
    for f in (figs.get("briefs") or {}).values():
        if f and f.get("path"):
            keep_names.add(Path(f["path"]).name)

    kept = 0
    removed = 0
    for f in fig_dir.iterdir():
        if not f.is_file():
            continue
        if f.name in keep_names:
            kept += 1
            continue
        try:
            f.unlink()
            removed += 1
        except OSError:
            pass
    if removed:
        print(f"[prune] kept {kept} figures, removed {removed} unused", flush=True)


def run(target_date: _date, *, send_email: bool, dry_run: bool, force_refresh: bool = False,
        keep_pdfs: bool = False) -> int:
    cfg = Config.from_env()
    out_dir = archive_dir_for(target_date)
    date_str = target_date.isoformat()
    print(f"[exoplanet-newsletter] target date: {date_str}", flush=True)

    state = get_or_build_state(target_date, force_refresh=force_refresh)
    if state is None:
        print("[!] no new papers; sending empty-day note", flush=True)
        if send_email and not dry_run:
            cfg.require_email()
            _send_empty_day_email(date_str, cfg=cfg)
        return 0

    print("[render] rendering email…", flush=True)
    result = render(
        date_str=date_str,
        selection=state.selection,
        headliner_paper=state.headliner_paper,
        headliner_explainer=state.explainer,
        headliner_figures=state.headliner_figs,
        briefs=_briefs_data(state),
        paper_count=len(state.papers),
        affiliations=state.affiliations,
    )
    (out_dir / "email.html").write_text(result.html)
    print(f"        wrote {out_dir / 'email.html'}", flush=True)

    if dry_run or not send_email:
        print("[done] not sending.", flush=True)
        _prune_assets(out_dir, keep_pdfs=keep_pdfs)
        return 0

    print("        sending via Gmail SMTP…", flush=True)
    from .mail import send
    cfg.require_email()
    send(result, cfg=cfg)
    print("[done] sent.", flush=True)
    _prune_assets(out_dir, keep_pdfs=keep_pdfs)
    return 0


def run_variants(target_date: _date, variants_dir: Path, *, force_refresh: bool = False) -> int:
    out_dir = archive_dir_for(target_date)
    date_str = target_date.isoformat()
    print(f"[variants] target date: {date_str}, templates: {variants_dir}", flush=True)
    state = get_or_build_state(target_date, force_refresh=force_refresh)
    if state is None:
        print("[!] no papers — nothing to render.", flush=True)
        return 1

    templates = sorted(variants_dir.glob("*.j2"))
    if not templates:
        print(f"[!] no .j2 templates found in {variants_dir}", flush=True)
        return 1

    briefs = _briefs_data(state)
    written: list[Path] = []
    for tpl in templates:
        result = render_with_template(
            tpl,
            date_str=date_str,
            selection=state.selection,
            headliner_paper=state.headliner_paper,
            headliner_explainer=state.explainer,
            headliner_figures=state.headliner_figs,
            briefs=briefs,
            paper_count=len(state.papers),
            affiliations=state.affiliations,
        )
        # Strip leading "email." and trailing ".html" so the filename is clean.
        stem = tpl.stem
        if stem.startswith("email."):
            stem = stem[len("email."):]
        if stem.endswith(".html"):
            stem = stem[: -len(".html")]
        html_standalone = inline_data_uris(result.html, result.images)
        dst = out_dir / f"preview-{stem}.html"
        dst.write_text(html_standalone)
        written.append(dst)
        print(f"        wrote {dst}", flush=True)

    print("\nOpen these in a browser to compare:", flush=True)
    for p in written:
        print(f"  open {p}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="newsletter")
    parser.add_argument("--date", help="Target date YYYY-MM-DD (UTC). Defaults to today.")
    parser.add_argument("--dry-run", action="store_true", help="Render but do not send.")
    parser.add_argument("--no-send", action="store_true", help="Render and write archive, do not send.")
    parser.add_argument("--variants", metavar="DIR",
                        help="Render every templates_dir/*.j2 against today's data into preview-*.html "
                             "(images inlined as data URIs so files open standalone in a browser).")
    parser.add_argument("--refresh", action="store_true",
                        help="Ignore cached pipeline state and rebuild from scratch.")
    parser.add_argument("--keep-pdfs", action="store_true",
                        help="Don't delete archive/<date>/pdfs/ after a successful run.")
    args = parser.parse_args(argv)

    target = _parse_date(args.date)
    out_dir = archive_dir_for(target)
    try:
        if args.variants:
            return run_variants(target, Path(args.variants), force_refresh=args.refresh)
        return run(
            target,
            send_email=not args.no_send,
            dry_run=args.dry_run,
            force_refresh=args.refresh,
            keep_pdfs=args.keep_pdfs,
        )
    except Exception:
        err = traceback.format_exc()
        (out_dir / "error.log").write_text(err)
        print(err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
