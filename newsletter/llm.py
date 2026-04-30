from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from .config import Config


class ClaudeCLIError(RuntimeError):
    pass


def _run_claude(prompt: str, *, claude_bin: str, timeout: int = 600) -> str:
    """Invoke `claude -p PROMPT --output-format json` and return the `result` text."""
    try:
        proc = subprocess.run(
            [claude_bin, "-p", prompt, "--output-format", "json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ClaudeCLIError(
            f"Could not run `{claude_bin}`. Set CLAUDE_BIN in .env if it lives elsewhere."
        ) from exc
    if proc.returncode != 0:
        raise ClaudeCLIError(
            f"claude exited {proc.returncode}: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    raw = proc.stdout.strip()
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        # Some claude versions emit the result directly without a JSON envelope.
        return raw
    if isinstance(envelope, dict):
        for key in ("result", "response", "text", "output"):
            if key in envelope and isinstance(envelope[key], str):
                return envelope[key]
    return raw


def ask(prompt: str, *, cfg: Config | None = None, timeout: int = 600) -> str:
    cfg = cfg or Config.from_env()
    return _run_claude(prompt, claude_bin=cfg.claude_bin, timeout=timeout)


_FENCE_RE = re.compile(r"```(?:json)?\s*(.+?)\s*```", re.DOTALL)


def _strip_to_json(text: str) -> str:
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1)
    # Find first { or [ and last matching } or ]
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        return text
    s = min(starts)
    e = max(text.rfind("}"), text.rfind("]"))
    if e > s:
        return text[s : e + 1]
    return text


def ask_json(
    prompt: str,
    *,
    cfg: Config | None = None,
    timeout: int = 600,
    retries: int = 1,
) -> Any:
    """Ask Claude and parse the response as JSON. Retries once on parse failure."""
    cfg = cfg or Config.from_env()
    full_prompt = (
        prompt
        + "\n\nIMPORTANT: respond with ONLY valid JSON. Do not include prose, "
          "preamble, code fences, or trailing commentary."
    )
    last_text = ""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        text = _run_claude(full_prompt, claude_bin=cfg.claude_bin, timeout=timeout)
        last_text = text
        candidate = _strip_to_json(text)
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_exc = exc
            full_prompt = (
                "Your previous response was not valid JSON. Here it is:\n"
                f"---\n{text}\n---\n"
                "Reformat as valid JSON only. No prose, no fences."
            )
    raise ClaudeCLIError(
        f"Could not parse JSON from claude after {retries + 1} attempts. "
        f"Last response: {last_text[:500]}"
    ) from last_exc
