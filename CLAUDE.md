# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A personal daily newsletter generator for exoplanet science. Pulls new arXiv `astro-ph.EP` listings each morning via the RSS feed, has Claude score every paper, picks one teaching-rich headliner + ~6 briefs, extracts the most impactful figures from PDFs, renders an HTML email, and sends via Gmail SMTP. Scheduled by launchd (macOS) or cron (Linux) to run daily at 06:00 local.

## Run commands

- `python -m newsletter` — full pipeline + send.
- `python -m newsletter --dry-run` — render only; writes `archive/<date>/email.html`. Use this for visual checks.
- `python -m newsletter --no-send` — render and write archive, do not send.
- `python -m newsletter --date YYYY-MM-DD` — replay a past day (UTC announcement day).
- `python -m newsletter --refresh` — ignore cached state and rebuild.
- `python -m newsletter --keep-pdfs` — don't delete `archive/<date>/pdfs/` after a run (debugging).
- `python -m newsletter --variants DIR` — render every `DIR/*.j2` against today's cached state into `archive/<today>/preview-*.html` with figures inlined as `data:` URIs (browser-openable).
- `bash scripts/install-launchd.sh` — install/reload the macOS launchd agent (label: `local.exoplanet-newsletter`).
- `bash scripts/install-cron.sh` — install a Linux cron job (06:00 default; `HOUR=9 MINUTE=30 bash ...` for custom).
- `launchctl start local.exoplanet-newsletter` — trigger the scheduled macOS job immediately.
- Logs: `archive/launchd.log` or `archive/cron.log`. Per-run errors: `archive/<date>/error.log`.

There is no test suite. The smoke test is `python -m newsletter --dry-run` followed by opening `archive/<date>/email.html` in a browser.

## Architecture

The pipeline in `newsletter/__main__.py:build_pipeline_state` runs sequentially:

1. **`arxiv_client.fetch_announced`** — hits the arXiv RSS feed at `export.arxiv.org/rss/astro-ph.EP`. The RSS feed is the canonical source for "today's announcement batch" (matches `arxiv.org/list/astro-ph.EP/new` exactly). The query API doesn't have an "announcement date" filter and silently misses cross-lists + replacements + papers submitted earlier but announced today. `fetch_recent` (the search API path) is kept only for `--date` historical replays.
2. **`select.pick`** — Claude scores every paper on `teaching` (0–10), `effort` (0–10), `wd_bonus` (0–3 for white-dwarf relevance) plus a one-line reason. Python computes `total = teaching + 0.4*effort + wd_bonus`. Headliner is highest by `(total, effort, author_count, teaching)` with a `teaching ≥ 6` floor — a paper can't be the headliner on effort + WD bonus alone. Briefs are next 6 by the same key. Full scored list lands in `selection.json` for audit.
3. **PDF download** — `arxiv_client.download_pdf` with retries. Stored under `archive/<date>/pdfs/` (deleted at end of run unless `--keep-pdfs`).
4. **`pdf_extract.extract_main_figures`** — caption-anchored extraction. Walks the PDF for blocks whose first line matches `Figure N:` / `Fig. N:`, locates the figure body by computing the union bbox of vector drawings (`page.get_drawings()`) and raster images (`page.get_image_bbox()`) above each caption within the caption's column. **Prefers direct image extraction**: when a single embedded raster image covers >50% of the figure rect, pulls original bytes via `doc.extract_image(xref)` to preserve the author's native resolution. Otherwise rasterizes the rect at 200 DPI. Falls back to bitmap-area extraction (`extract_figures`) and finally to page rasterization (`render_first_figure_page`) only if no captions are found.
5. **`affiliations.lookup_affiliations`** — single Claude call returning `{arxiv_id: short_aff}` for each lead author, given the first 1500 chars of each PDF.
6. **`summarize.write_headliner`** — structured pedagogical explainer: `one_concrete_thing`, `background`, `what_they_did`, `what_they_found`, `why_it_matters`, `glossary`. The prompt requires markdown `**bold**` emphasis in *every* prose section.
7. **`summarize.write_briefs`** — per-paper paragraphs.
8. **`summarize.curate_figures`** — Claude ranks the extracted figures by impact (most-important = "money plot" = Fig. 1 in the email regardless of paper's own numbering) and rewrites each caption as a take-home + how-to-read summary (≤220 chars).
9. **`render`** — Jinja2 template at `templates/email.html.j2`. Each rendered prose field passes through the `emphasize` Jinja filter, which HTML-escapes then converts `**bold**` → `<strong>` and `*italic*` → `<em>`. Image references are emitted as `cid:hfig-N` / `cid:bfig-N`.
10. **`mail.send`** — builds a `multipart/related` message: `mail.build_message` rewrites each `cid:` placeholder to a unique `Message-ID`-style cid and attaches each figure as a related part. This is the wiring that makes Gmail render images inline reliably; **do not break it**. Sends via `smtp.gmail.com:587` with STARTTLS.

After a successful run, `_prune_assets` deletes `pdfs/` and removes any figure files not listed in `figures.json`.

## Things that are non-obvious

- **No Anthropic SDK is used, on purpose.** All LLM calls go through `newsletter/llm.py`, which subprocesses `claude -p PROMPT --output-format json` to use the user's Claude Code subscription. Do not "improve" this by switching to the Python SDK without explicit user permission — it would require an API key the user is not necessarily paying for.
- **`llm.ask_json`** strips code fences and trailing prose, then retries once with a "fix the JSON" follow-up if parsing fails. Keep this resilience — Claude sometimes adds preambles even when told not to.
- **Figure → email wiring** lives in two places that must agree: `render.py` emits placeholder cids (`hfig-N`, `bfig-N`); `mail.build_message` rewrites them. Changing either side without the other will produce broken images.
- **iOS Mail vs `<figure>`.** iOS Mail applies a 40px horizontal margin to `<figure>` elements via UA stylesheet that overrides shorthand `margin:`. The current template uses `<div role="figure">` to dodge this. Don't switch back to `<figure>`.
- **Caption rect heuristic.** `extract_main_figures` finds the figure body via vector + raster bbox union *above* the caption, NOT via text-block-gap detection — the gap heuristic is fooled by in-figure text (axis labels, legends) and collapses the rect to a sliver.
- **LaTeX cleanup runs twice**: once in `arxiv_client` on titles/abstracts/authors at fetch time, again in `render.py` on Claude's output (because Claude sometimes echoes LaTeX from the input). `textclean.clean_latex` handles accent commands (`\"o`, `\v{s}`, `\AE`), Greek (`\beta`), wrappers (`\mathrm{X}`), bare font commands (`\rm`, `\bf`), and `$...$` math delimiters.
- **Empty arXiv days** (Friday/Saturday UTC) are handled explicitly: a one-line "no listings" email is sent rather than failing. See `__main__._send_empty_day_email`.
- **arXiv announcement timing.** Listings appear ~20:00 UTC. The 06:00 local launchd run is comfortably after for any US/EU timezone.

## Config

- `.env` (loaded by `config.Config.from_env`): `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `EMAIL_TO`, optional `CLAUDE_BIN`.
- The Gmail app password requires 2-step verification + an app password from <https://myaccount.google.com/apppasswords>; a normal Gmail password will not work.
- `.env` is gitignored. Never commit it.
