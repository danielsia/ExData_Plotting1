"""Cleaning helpers: HTML -> text, salary -> monthly SGD, skills, dedupe keys."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

# ---------------------------------------------------------------- text

_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_RE = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr)\b[^>]*>", re.I)
_WS_RE = re.compile(r"[ \t\r\f\v]+")


def html_to_text(s: str | None) -> str:
    """Strip HTML to readable plain text. Handles entity-escaped HTML (Greenhouse)."""
    if not s:
        return ""
    text = s
    # Greenhouse returns HTML whose tags are themselves entity-escaped (&lt;p&gt;).
    if "&lt;" in text and "<" not in text:
        text = html.unescape(text)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = _WS_RE.sub(" ", text)
    lines = [ln.strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


# ---------------------------------------------------------------- dates

def epoch_ms_to_iso(ms: int | float | None) -> str | None:
    if ms in (None, ""):
        return None
    return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat()


# ---------------------------------------------------------------- salary

# Average working hours/days used to turn hourly/daily pay into monthly pay.
_TO_MONTHLY = {
    "month": 1.0,
    "year": 1 / 12,
    "week": 52 / 12,
    "day": 21.67,      # ~5 working days * 52 weeks / 12
    "hour": 173.33,    # ~40h * 52 weeks / 12
}

_INTERVAL_ALIASES = {
    "monthly": "month", "month": "month", "per month": "month", "1 month": "month",
    "annual": "year", "annually": "year", "yearly": "year", "year": "year",
    "per year": "year", "per annum": "year", "1 year": "year", "per-year-salary": "year",
    "weekly": "week", "week": "week", "1 week": "week", "per-week-salary": "week",
    "daily": "day", "day": "day", "1 day": "day", "per-day-wage": "day",
    "hourly": "hour", "hour": "hour", "1 hour": "hour", "per-hour-wage": "hour",
    "per-month-salary": "month",
}


def normalize_interval(raw: str | None) -> str | None:
    if not raw:
        return None
    return _INTERVAL_ALIASES.get(str(raw).strip().lower())


def to_monthly(amount: float | None, interval: str | None) -> float | None:
    if amount is None or interval not in _TO_MONTHLY:
        return None
    return round(float(amount) * _TO_MONTHLY[interval], 2)


def fill_monthly_sgd(job) -> None:
    """Populate job.salary_*_monthly_sgd when the salary is in SGD.

    Non-SGD salaries are kept as given and left unconverted on purpose: an FX
    conversion would make them look comparable when they're usually for roles
    outside Singapore anyway.
    """
    if (job.salary_currency or "").upper() != "SGD":
        return
    job.salary_min_monthly_sgd = to_monthly(job.salary_min, job.salary_interval)
    job.salary_max_monthly_sgd = to_monthly(job.salary_max, job.salary_interval)


_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_SALARY_TEXT_RE = re.compile(
    rf"(?<![A-Za-z])(?:SGD|S\$)\s*(?P<lo>{_NUM})\s*(?P<lok>[kK])?"
    rf"(?:\s*(?:-|–|—|to)\s*(?:SGD|S\$)?\s*(?P<hi>{_NUM})\s*(?P<hik>[kK])?)?"
    r"(?P<tail>[^\n]{0,40})",
)
_TAIL_INTERVAL = [
    (re.compile(r"per\s+month|/\s*month|monthly|\bp\.?m\.?\b|a\s+month", re.I), "month"),
    (re.compile(r"per\s+(?:annum|year)|/\s*(?:year|yr)|annual|yearly|\bp\.?a\.?\b|a\s+year", re.I), "year"),
    (re.compile(r"per\s+hour|/\s*(?:hour|hr)|hourly", re.I), "hour"),
    (re.compile(r"per\s+day|/\s*day|daily", re.I), "day"),
]


def _num(s: str | None, k: str | None) -> float | None:
    if not s:
        return None
    v = float(s.replace(",", ""))
    return v * 1000 if k else v


def salary_from_text(text: str) -> tuple[float | None, float | None, str | None]:
    """Find an SGD salary range in free text: 'SGD 6,000 - 8,000 per month', 'S$120k-150k p.a.'.

    Returns (min, max, interval) or (None, None, None). When no interval words are
    nearby, it guesses from size: values under 30,000 are taken as monthly.
    """
    if not text:
        return None, None, None
    for m in _SALARY_TEXT_RE.finditer(text):
        lo = _num(m.group("lo"), m.group("lok"))
        hi = _num(m.group("hi"), m.group("hik") or (m.group("lok") if m.group("hi") else None))
        tail = m.group("tail") or ""
        if re.match(r"\s*(?:million|billion|trillion|mil\b|bn\b|[mMbB]\b)", tail):
            continue                        # company figures, not pay
        if lo is None or (lo < 1000 and not m.group("lok")):
            continue                        # "SGD 1" etc. is noise
        if hi is not None and hi < lo:
            lo, hi = hi, lo
        interval = None
        for pat, name in _TAIL_INTERVAL:
            if pat.search(tail):
                interval = name
                break
        if interval is None:
            interval = "month" if (hi or lo) < 30_000 else "year"
        return lo, hi, interval
    return None, None, None


# ---------------------------------------------------------------- location

def is_singapore(*texts: str | None) -> bool:
    for t in texts:
        if not t:
            continue
        low = t.lower()
        if "singapore" in low or re.search(r"\bsg\b", low):
            return True
    return False


# ---------------------------------------------------------------- skills

SKILLS_FILE = Path(__file__).with_name("skills.txt")


@lru_cache(maxsize=4)
def _skill_patterns(path: str) -> list[tuple[str, re.Pattern]]:
    """skills.txt: one skill per line; optional aliases after '|'.

    e.g. `Kubernetes | k8s` matches either and records "Kubernetes".
    """
    pats: list[tuple[str, re.Pattern]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        # Comments: whole lines starting with "#", or " # " inline ("C#" must survive).
        line = line.split(" # ", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        names = [n.strip() for n in line.split("|") if n.strip()]
        canonical = names[0]
        alts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        # Custom boundaries so "C++", "C#", ".NET", "Node.js" match correctly.
        pats.append((canonical, re.compile(rf"(?<![\w+#.])(?:{alts})(?![\w+#])", re.I)))
    return pats


def extract_skills(text: str, path: Path = SKILLS_FILE) -> list[str]:
    if not text:
        return []
    found = [name for name, pat in _skill_patterns(str(path)) if pat.search(text)]
    return sorted(set(found), key=str.lower)


def canonical_skill(name: str) -> str:
    """Tidy a source-tagged skill (MCF tags are free text, mixed case)."""
    return re.sub(r"\s+", " ", name).strip()


def strip_boilerplate(descriptions: list[str], share: float = 0.4,
                      min_docs: int = 5) -> list[str]:
    """Drop lines that recur across a company's listings ("About us", benefits, EEO text).

    Lines that appear in more than `share` of the descriptions are removed, so skills are
    extracted from the role-specific part only. Needs at least `min_docs` listings.
    """
    if len(descriptions) < min_docs:
        return descriptions
    from collections import Counter
    norm = lambda ln: _NON_ALNUM.sub(" ", ln.lower()).strip()
    counts = Counter()
    for d in descriptions:
        counts.update({norm(ln) for ln in d.splitlines() if len(ln) > 20})
    limit = share * len(descriptions)
    common = {ln for ln, n in counts.items() if n > limit}
    return ["\n".join(ln for ln in d.splitlines() if norm(ln) not in common)
            for d in descriptions]


# ---------------------------------------------------------------- dedupe

_COMPANY_SUFFIX_RE = re.compile(
    r"\b(pte\.?|ltd\.?|limited|private|inc\.?|llc|corp\.?|corporation|co\.?|"
    r"singapore|sg|holdings|group)\b",
    re.I,
)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _norm(s: str) -> str:
    return _NON_ALNUM.sub(" ", s.lower()).strip()


def normalize_company(name: str) -> str:
    return _norm(_COMPANY_SUFFIX_RE.sub(" ", name or ""))


def normalize_title(title: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", title or "")  # drop "(Contract)", "[Hybrid]"
    return _norm(t)


def dedupe_key(company: str, title: str) -> str:
    """Same company + same title ≈ same opening across portals."""
    return f"{normalize_company(company)}|{normalize_title(title)}"
