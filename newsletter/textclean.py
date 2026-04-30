"""Strip the more aggressive LaTeX from arXiv titles and abstracts so they
render as plain text. Conservative: convert what we know, leave the rest alone."""
from __future__ import annotations

import re
import unicodedata

# Greek letters and common symbols that arXiv abstracts pepper in.
_LATEX_SYMBOLS: dict[str, str] = {
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ",
    r"\epsilon": "ε", r"\zeta": "ζ", r"\eta": "η", r"\theta": "θ",
    r"\iota": "ι", r"\kappa": "κ", r"\lambda": "λ", r"\mu": "μ",
    r"\nu": "ν", r"\xi": "ξ", r"\pi": "π", r"\rho": "ρ",
    r"\sigma": "σ", r"\tau": "τ", r"\upsilon": "υ", r"\phi": "φ",
    r"\chi": "χ", r"\psi": "ψ", r"\omega": "ω",
    r"\Alpha": "Α", r"\Beta": "Β", r"\Gamma": "Γ", r"\Delta": "Δ",
    r"\Epsilon": "Ε", r"\Theta": "Θ", r"\Lambda": "Λ", r"\Mu": "Μ",
    r"\Pi": "Π", r"\Sigma": "Σ", r"\Phi": "Φ", r"\Omega": "Ω",
    r"\sim": "~", r"\approx": "≈", r"\equiv": "≡", r"\propto": "∝",
    r"\leq": "≤", r"\geq": "≥", r"\neq": "≠",
    r"\pm": "±", r"\mp": "∓", r"\times": "×", r"\cdot": "·", r"\div": "÷",
    r"\to": "→", r"\rightarrow": "→", r"\leftarrow": "←",
    r"\infty": "∞", r"\partial": "∂", r"\nabla": "∇",
    r"\oplus": "⊕", r"\odot": "⊙", r"\star": "★",
    r"\degree": "°", r"\circ": "°",
    r"\AA": "Å",
    r"\%": "%", r"\&": "&", r"\$": "$", r"\#": "#",
    r"\,": " ", r"\;": " ", r"\!": "", r"\:": " ", r"\ ": " ",
    r"\\": " ",
}

# Drop these wrapper commands but keep their argument: \mathrm{X} -> X
_DROP_WRAPPERS = ("mathrm", "rm", "textrm", "textit", "textbf", "mathbf",
                  "mathit", "mathsf", "operatorname", "text", "emph",
                  "boldsymbol", "mathcal", "mathbb")

_SYMBOL_RE = re.compile(
    "|".join(re.escape(k) for k in sorted(_LATEX_SYMBOLS, key=len, reverse=True))
)


def _strip_wrappers(s: str) -> str:
    # \mathrm{T_{eff}} -> T_{eff}
    pattern = r"\\(?:" + "|".join(_DROP_WRAPPERS) + r")\s*\{([^{}]*)\}"
    prev = None
    while prev != s:
        prev = s
        s = re.sub(pattern, r"\1", s)
    return s


def _strip_braces_after_under_caret(s: str) -> str:
    # T_{eff} -> T_eff  ;  10^{-3} -> 10^-3
    s = re.sub(r"_\{([^{}]*)\}", r"_\1", s)
    s = re.sub(r"\^\{([^{}]*)\}", r"^\1", s)
    return s


def _strip_math_delimiters(s: str) -> str:
    # $...$ -> ... (single-dollar inline math). Run AFTER symbol/wrapper passes.
    # Keep escaped \$ alone.
    s = re.sub(r"(?<!\\)\$([^$]*)\$", r"\1", s)
    s = s.replace(r"\$", "$")
    return s


_BARE_FONT_CMD_RE = re.compile(
    r"\\(?:rm|bf|it|sf|sl|sc|tt|em|cal|frak|bb)\b\s*"
)


# LaTeX accent commands. Punctuation-marked accents (\"o, \'e, \`a, \^o, \~n)
# can appear with or without braces. Letter-named accents (\v{s}, \c{c}, etc.)
# require braces to disambiguate from a regular command.
_PUNCT_ACCENTS = {
    '"': "̈",   # diaeresis (umlaut)
    "'": "́",   # acute
    "`": "̀",   # grave
    "^": "̂",   # circumflex
    "~": "̃",   # tilde
    "=": "̄",   # macron
    ".": "̇",   # dot above
}
_LETTER_ACCENTS = {
    "v": "̌",   # caron (háček)   — \v{s} -> š
    "u": "̆",   # breve            — \u{a} -> ă
    "c": "̧",   # cedilla          — \c{c} -> ç
    "k": "̨",   # ogonek           — \k{a} -> ą
    "H": "̋",   # double acute     — \H{o} -> ő
    "r": "̊",   # ring above       — \r{u} -> ů
}
# \"o  /  \"{o}  /  \" o
_PUNCT_ACCENT_RE = re.compile(
    r'\\(["\'`\^~=.])\s*\{?\s*([A-Za-z])\s*\}?'
)
# \v{s}, \c{c}, etc. (must have braces or be followed by space)
_LETTER_ACCENT_RE = re.compile(
    r"\\([vuckHr])\s*\{\s*([A-Za-z])\s*\}"
)
# Standalone "letter" commands.
_STANDALONE: dict[str, str] = {
    r"\l ": "ł", r"\l{}": "ł", r"\L ": "Ł", r"\L{}": "Ł",
    r"\o ": "ø", r"\o{}": "ø", r"\O ": "Ø", r"\O{}": "Ø",
    r"\ss ": "ß", r"\ss{}": "ß",
    r"\ae ": "æ", r"\ae{}": "æ", r"\AE ": "Æ", r"\AE{}": "Æ",
    r"\oe ": "œ", r"\oe{}": "œ", r"\OE ": "Œ", r"\OE{}": "Œ",
    r"\aa ": "å", r"\aa{}": "å", r"\AA ": "Å", r"\AA{}": "Å",
    r"\i ": "ı", r"\i{}": "ı", r"\j ": "ȷ", r"\j{}": "ȷ",
}


def _apply_accents(s: str) -> str:
    def _punct(m: re.Match) -> str:
        mark = _PUNCT_ACCENTS.get(m.group(1))
        letter = m.group(2)
        if not mark:
            return m.group(0)
        return unicodedata.normalize("NFC", letter + mark)

    def _letter(m: re.Match) -> str:
        mark = _LETTER_ACCENTS.get(m.group(1))
        letter = m.group(2)
        if not mark:
            return m.group(0)
        return unicodedata.normalize("NFC", letter + mark)

    s = _LETTER_ACCENT_RE.sub(_letter, s)   # do braced form first
    s = _PUNCT_ACCENT_RE.sub(_punct, s)
    for k, v in _STANDALONE.items():
        s = s.replace(k, v)
    return s


def clean_latex(s: str) -> str:
    """Best-effort LaTeX → plain-text/Unicode normalization for arXiv text."""
    if not s:
        return s
    s = _apply_accents(s)                   # \"o → ö, \v{s} → š, \ae → æ
    s = _strip_wrappers(s)
    s = _BARE_FONT_CMD_RE.sub("", s)        # \rm, \bf, \it as bare commands
    s = _SYMBOL_RE.sub(lambda m: _LATEX_SYMBOLS[m.group(0)], s)
    s = _strip_braces_after_under_caret(s)
    s = _strip_math_delimiters(s)
    # Collapse any remaining double-backslashes / curly braces left over.
    s = re.sub(r"\{|\}", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s
