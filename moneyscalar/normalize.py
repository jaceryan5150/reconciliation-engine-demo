"""Canonicalizers. Pure functions, no I/O, individually unit-tested.

`norm_site` deliberately does NOT solve everything. It collapses the
*structural* drift (abbreviations, hash-numbers, padding, suffixes) and leaves
the *lexical* drift (transposition typos, run-together words) unresolved. That
residue is exactly what the alias registry exists to absorb -- if normalization
solved 100% of drift there would be nothing to learn and nothing to demonstrate.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

from moneyscalar.config import DATE_FORMATS, OCR_CLASSES, PLACEHOLDERS

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]+")
_TRAILING_INT = re.compile(r"(\d+)$")

_DIRECTIONS = {
    "n": "north",
    "s": "south",
    "e": "east",
    "w": "west",
    "ne": "northeast",
    "nw": "northwest",
    "se": "southeast",
    "sw": "southwest",
}
_SITE_STOPWORDS = {"pad", "site", "loc", "location"}

# char -> class representative, for OCR-invariant ticket keys
_OCR_MAP: dict[str, str] = {}
for _cls in OCR_CLASSES:
    for _ch in _cls:
        _OCR_MAP[_ch] = _cls[0]


def norm_text(s: str | None) -> str:
    if s is None:
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = s.casefold()
    s = _PUNCT.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    return s


def is_placeholder(s: object) -> bool:
    if s is None:
        return True
    t = str(s).strip().upper()
    return t in PLACEHOLDERS


def norm_site(s: str | None) -> str:
    """Structural canonicalization of a site surface form."""
    t = norm_text(s)
    if not t:
        return ""
    toks = [_DIRECTIONS.get(tok, tok) for tok in t.split()]
    toks = [tok for tok in toks if tok not in _SITE_STOPWORDS]
    if not toks:
        return ""
    # zero-pad a trailing integer to width 2 so "4" and "04" agree
    m = _TRAILING_INT.fullmatch(toks[-1])
    if m:
        toks[-1] = f"{int(m.group(1)):02d}"
    return " ".join(toks)


def norm_driver(s: str | None) -> tuple[str, str]:
    """-> (first_token_or_initial, surname). Both normalized, possibly ''."""
    t = norm_text(s)
    if not t or is_placeholder(s):
        return ("", "")
    toks = t.split()
    if len(toks) == 1:
        return ("", toks[0])
    return (toks[0], toks[-1])


def driver_key(s: str | None) -> str:
    """The collision-prone key: first *initial* + surname. 'J smith'."""
    first, last = norm_driver(s)
    if not last:
        return ""
    return f"{first[:1]} {last}".strip()


def norm_ticket(s: str | None) -> str:
    if s is None or is_placeholder(s):
        return ""
    return re.sub(r"[^A-Za-z0-9]+", "", str(s)).upper()


def ocr_class_key(s: str | None) -> str:
    """OCR-invariant ticket key: every char mapped to its confusion-class rep.

    'T88421O' and 'T884210' both -> 'T8842\\u200b10'-ish same key. Two *different*
    real tickets that collapse to the same key are a genuine ambiguity and the
    ladder must refuse to pick.
    """
    t = norm_ticket(s)
    return "".join(_OCR_MAP.get(c, c) for c in t)


def ticket_ocr_candidates(s: str | None, limit: int = 64) -> set[str]:
    """Bounded expansion of a ticket over the OCR confusion classes."""
    t = norm_ticket(s)
    if not t:
        return set()
    out = {t}
    for i, ch in enumerate(t):
        cls = next((c for c in OCR_CLASSES if ch in c), None)
        if not cls:
            continue
        for alt in cls:
            if alt == ch:
                continue
            grown = {p[:i] + alt + p[i + 1 :] for p in list(out)}
            out |= grown
            if len(out) > limit:
                return set(list(out)[:limit])
    return out


def parse_dt(s: str | None, source: str) -> datetime | None:
    if s is None or is_placeholder(s):
        return None
    fmt = DATE_FORMATS[source]
    try:
        return datetime.strptime(str(s), fmt).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_weight(v: object, source: str) -> float | None:
    if v is None or is_placeholder(v):
        return None
    try:
        x = float(str(v).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None
    if source == "OpsSheet":
        return x * 2000.0  # short tons -> lbs
    return x


def parse_money(s: object) -> float | None:
    if s is None or is_placeholder(s):
        return None
    t = re.sub(r"[^\d.\-]", "", str(s))
    if not t or t in {"-", "."}:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def norm_zip(s: str | None, source: str) -> str:
    if s is None or is_placeholder(s):
        return ""
    d = re.sub(r"\D", "", str(s))
    return d[:5].zfill(5) if d else ""


def date_only(dt: datetime | None) -> str:
    return "" if dt is None else dt.date().isoformat()
