# Exoplanet Daily

A small, opinionated daily newsletter on exoplanet science. Each morning it:

1. Pulls the latest arXiv `astro-ph.EP` announcement (new submissions + cross-lists + replacements).
2. Scores every paper on `teaching` (0–10) + `effort` (0–10) + `wd_bonus` (0–3, white-dwarf nudge), picks one headliner and ~6 briefs.
3. Downloads the headliner PDF, extracts the most impactful figures (caption-anchored, prefers direct embedded images, falls back to vector rasterization).
4. Writes a pedagogical deep-dive of the headliner — *one concrete thing* + background + method + result + why it matters + glossary — and 1-paragraph briefs on the rest.
5. Looks up a short affiliation abbreviation (e.g. *MIT*, *Caltech*, *MPIA*) for each lead author.
6. Renders an HTML email with inline figures and emails it to you.

The whole pipeline shells out to the [Claude Code](https://claude.com/claude-code) CLI in headless mode (`claude -p ...`), so it uses your existing Claude subscription. No Anthropic API key is required by default.

The headliner is written for a reader with a physics background who's actively learning astrophysics — define jargon inline, give one durable concept per day, bold the load-bearing phrases.

## Quick start (local Mac)

```bash
git clone <this-repo>
cd <repo>

# 1. Python deps
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 2. Claude Code CLI
#    Install per https://docs.claude.com/en/docs/claude-code, then:
claude login

# 3. Gmail credentials
cp .env.example .env
$EDITOR .env   # fill in GMAIL_USER, GMAIL_APP_PASSWORD, EMAIL_TO
```

To get a Gmail app password: enable 2-step verification on the Google account you want to *send from*, then visit <https://myaccount.google.com/apppasswords> and generate one named "exoplanet daily". Store it in `.env`. Do not commit `.env` — it's gitignored.

## Run

```bash
# Generate today's edition without sending — opens archive/<today>/email.html
python -m newsletter --dry-run

# Live: render + send
python -m newsletter

# Re-run for a past date (UTC announcement day)
python -m newsletter --date 2026-04-29 --dry-run

# Force regeneration, ignoring cached state
python -m newsletter --refresh

# Render every templates_cd/*.j2 against today's data (preview side by side)
python -m newsletter --variants templates_cd
```

Per-day artifacts land in `archive/YYYY-MM-DD/`:

```
papers.json          all candidate papers from arXiv that day
selection.json       per-paper teaching/effort/WD scores + headliner pick
headliner.json       the deep-dive explainer
briefs.json          per-paper paragraphs
figures.json         metadata for the extracted figures
figures/             extracted figure images (only used ones kept)
affiliations.json    {arxiv_id: short affiliation} for each lead author
email.html           the rendered email body
```

`pdfs/` is removed after a successful run to keep the archive small. Pass `--keep-pdfs` for debugging.

## Schedule

### macOS (launchd)

```bash
bash scripts/install-launchd.sh
```

This installs `~/Library/LaunchAgents/local.exoplanet-newsletter.plist` and triggers the pipeline daily at 06:00 local. Edit `scripts/exoplanet-newsletter.plist` to change the time, then re-run the installer.

```bash
launchctl start local.exoplanet-newsletter   # trigger now
launchctl unload ~/Library/LaunchAgents/local.exoplanet-newsletter.plist   # uninstall
```

Logs go to `archive/launchd.log`.

**Closed-lid + asleep** does *not* fire scheduled launchd jobs at the scheduled time — they queue until the Mac wakes. To actually wake the Mac at the scheduled time, also run:

```bash
sudo pmset repeat wakeorpoweron MTWRF 05:55:00
```

(Mac must be plugged in for `wakeorpoweron` to fire reliably.)

### Linux server (cron)

`scripts/install-cron.sh` interprets `HOUR`/`MINUTE` in the **server's local time**. Many shared/academic servers run in UTC — if you want a fixed *Pacific* (or any other) wall-clock arrival regardless of the server clock, use `CRON_TZ` instead:

```bash
crontab -e
# Add at the top:
#   CRON_TZ=America/Los_Angeles
#   0 6 * * * cd /path/to/repo && /path/to/repo/scripts/run.sh >> /path/to/repo/archive/cron.log 2>&1
```

`CRON_TZ` (supported by Vixie cron / `cronie` on Ubuntu, RHEL, etc.) makes the schedule DST-aware: 06:00 Pacific stays 06:00 Pacific year-round.

Quick install for a server-local time entry:

```bash
bash scripts/install-cron.sh                    # 06:00 server-local
HOUR=14 MINUTE=0 bash scripts/install-cron.sh   # 14:00 server-local (= 06:00 PT if server is UTC, summer)
```

Logs go to `archive/cron.log`. Inspect with `crontab -l`.

#### Server prerequisites

- **Cron daemon must be running.** On Ubuntu: `systemctl is-active cron` should return `active`. On RHEL: `systemctl is-active crond`. Some research clusters disable user crontabs on login nodes — check with your sysadmin.
- **Python 3.11+ via `uv`** (recommended on servers without sudo for build deps):
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  uv python install 3.11
  uv venv --python 3.11 && uv pip install -e .
  ```
- **Claude Code on the server.** `~/.claude/` from your laptop holds session metadata but **not** the OAuth token (that lives in your OS keychain). Cross-OS copying does not transfer auth — you have to run `claude login` directly on the server (browser flow over SSH).

#### Updating the server when you push changes

```bash
ssh you@server
cd /path/to/repo && git pull && .venv/bin/pip install -e . --quiet
```

If you push template-only or prompt-only changes, no reinstall needed — just `git pull`.

## Customization

The two main steering surfaces are the prompts in `newsletter/`:

- `select.py` — `SCORING_PROMPT` controls how Claude scores each paper. Add or remove rubric criteria here. The Python tie-break uses `(total, effort, author_count, teaching)` for the headliner.
- `summarize.py` — `HEADLINER_PROMPT` controls the deep-dive's tone, length, and emphasis rules; `BRIEFS_PROMPT` controls the per-paper paragraphs; `CURATE_PROMPT` ranks figures by impact and rewrites captions as take-home + how-to-read.

The visual style lives in `templates/email.html.j2`. To experiment with layouts, drop variants into `templates_cd/` and run `python -m newsletter --variants templates_cd` — each variant renders against the same cached pipeline state, so iteration is cheap.

## Notes

- arXiv announces once per UTC day around 20:00 UTC, Sunday–Thursday. Friday/Saturday UTC announcements are empty; the pipeline detects this and sends a one-line "no listings today" note.
- LaTeX in arXiv abstracts (`$\rm P_b$`, `\beta`, `\v{s}`) is normalized to plain Unicode (β, š, etc.) before Claude sees it and again before render.
- All figure references in the email use `cid:` so images render inline in Gmail and Apple Mail without external hotlinks.
- The pipeline's output is non-deterministic between runs of the same input — Claude is sampled at the model's default temperature, so the headliner pick, prose, captions, and figure ordering all drift between runs. The cache (no `--refresh`) freezes a result once generated, so the daily scheduled run produces a single fixed reading. Re-running with `--refresh` will produce a new edition for the same day.
- `pdfs/` is deleted after each successful run (`--keep-pdfs` to keep). Figures not referenced by the rendered email are pruned. A typical day's archive is ~10 MB after pruning.

## Sender vs. recipient

Use a **dedicated** Gmail account as the SMTP sender (`GMAIL_USER`), not your primary address. Compromise of an app password is a much smaller blast radius if the account it unlocks does only one thing. The recipient (`EMAIL_TO`) can be any address — your real inbox, an alias, or a forwarding rule.

## License

MIT — see `LICENSE`.
