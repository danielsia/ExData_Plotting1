#!/usr/bin/env python3
"""Daily job alerts: find new listings similar to a target job description.

Pulls listings from public job-board APIs (MyCareersFuture, Greenhouse, Lever,
Ashby), scores each one against the target job with TF-IDF cosine similarity
plus a title match, and writes a Markdown digest of the listings that are new
since the last run.

Standard library only. Usage:

    python3 job_alerts.py                      # uses config.json next to this file
    python3 job_alerts.py --config my.json --no-state --top 20
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import html
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
USER_AGENT = "job-alerts/1.0 (+personal job digest script)"
TIMEOUT = 45


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass
class Job:
    source: str
    id: str
    title: str
    company: str
    location: str
    url: str
    description: str = ""
    posted: dt.date | None = None
    salary: str = ""
    score: float = 0.0
    matched_terms: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"


# --------------------------------------------------------------------------- #
# HTTP + text helpers
# --------------------------------------------------------------------------- #

def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.load(resp)


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(text)          # Greenhouse double-escapes its HTML
    text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", html.unescape(text)).strip()


def parse_date(value) -> dt.date | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):             # Lever: epoch millis
            return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc).date()
        return dt.date.fromisoformat(str(value)[:10])
    except (ValueError, OverflowError, OSError):
        return None


# --------------------------------------------------------------------------- #
# Sources
# --------------------------------------------------------------------------- #

def fetch_mycareersfuture(cfg: dict) -> list[Job]:
    """Singapore government job portal. One search per query, newest first."""
    jobs: dict[str, Job] = {}
    per_page = 100
    for query in cfg.get("queries", []):
        for page in range(int(cfg.get("pages_per_query", 1))):
            params = urllib.parse.urlencode({
                "search": query, "limit": per_page, "page": page, "sortBy": "new_posting_date",
            })
            data = get_json(f"https://api.mycareersfuture.gov.sg/v2/jobs?{params}")
            results = data.get("results", [])
            for r in results:
                meta = r.get("metadata") or {}
                company = (r.get("hiringCompany") or r.get("postedCompany") or {}).get("name", "")
                districts = (r.get("address") or {}).get("districts") or []
                location = ", ".join(d.get("location", "") for d in districts) or "Singapore"
                sal = r.get("salary") or {}
                salary = ""
                if sal.get("minimum") or sal.get("maximum"):
                    kind = (sal.get("type") or {}).get("salaryType", "")
                    salary = f"SGD {sal.get('minimum', '?'):,}–{sal.get('maximum', '?'):,} {kind}".strip()
                skills = " ".join(s.get("skill", "") for s in r.get("skills") or [])
                jobs[r["uuid"]] = Job(
                    source="mycareersfuture",
                    id=r["uuid"],
                    title=r.get("title", ""),
                    company=company,
                    location=f"Singapore ({location})" if location != "Singapore" else location,
                    url=meta.get("jobDetailsUrl") or f"https://www.mycareersfuture.gov.sg/job/{r['uuid']}",
                    description=strip_html(r.get("description")) + " " + skills,
                    posted=parse_date(meta.get("newPostingDate") or meta.get("createdAt")),
                    salary=salary,
                )
            if len(results) < per_page:
                break
    return list(jobs.values())


def fetch_greenhouse(board: str) -> list[Job]:
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    out = []
    for j in data.get("jobs", []):
        out.append(Job(
            source=f"greenhouse/{board}",
            id=str(j["id"]),
            title=j.get("title", ""),
            company=j.get("company_name") or board,
            location=(j.get("location") or {}).get("name", ""),
            url=j.get("absolute_url", ""),
            description=strip_html(j.get("content")),
            posted=parse_date(j.get("first_published") or j.get("updated_at")),
        ))
    return out


def fetch_lever(company: str) -> list[Job]:
    data = get_json(f"https://api.lever.co/v0/postings/{company}?mode=json")
    out = []
    for j in data:
        cats = j.get("categories") or {}
        lists = " ".join(f"{l.get('text', '')} {strip_html(l.get('content'))}" for l in j.get("lists") or [])
        out.append(Job(
            source=f"lever/{company}",
            id=j["id"],
            title=j.get("text", ""),
            company=company.title(),
            location=", ".join(cats.get("allLocations") or [cats.get("location", "")]),
            url=j.get("hostedUrl", ""),
            description=" ".join([j.get("descriptionPlain", ""), lists, j.get("additionalPlain", "")]),
            posted=parse_date(j.get("createdAt")),
            salary=_lever_salary(j.get("salaryRange")),
        ))
    return out


def _lever_salary(rng) -> str:
    if not rng or not rng.get("min"):
        return ""
    return f"{rng.get('currency', '')} {rng['min']:,}–{rng.get('max', 0):,} {rng.get('interval', '')}".strip()


def fetch_ashby(board: str) -> list[Job]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        if j.get("isRemote"):
            locs.append("Remote")
        out.append(Job(
            source=f"ashby/{board}",
            id=j["id"],
            title=j.get("title", ""),
            company=board.title(),
            location=", ".join(l for l in locs if l),
            url=j.get("jobUrl", ""),
            description=j.get("descriptionPlain", ""),
            posted=parse_date(j.get("publishedAt")),
            salary=((j.get("compensation") or {}).get("compensationTierSummary") or ""),
        ))
    return out


def fetch_all(sources: dict) -> tuple[list[Job], list[str]]:
    """Fetch every configured source in parallel. Returns (jobs, error messages)."""
    tasks = []
    mcf = sources.get("mycareersfuture") or {}
    if mcf.get("enabled", True) and mcf.get("queries"):
        tasks.append(("mycareersfuture", fetch_mycareersfuture, mcf))
    for b in sources.get("greenhouse", []):
        tasks.append((f"greenhouse/{b}", fetch_greenhouse, b))
    for c in sources.get("lever", []):
        tasks.append((f"lever/{c}", fetch_lever, c))
    for b in sources.get("ashby", []):
        tasks.append((f"ashby/{b}", fetch_ashby, b))

    jobs, errors = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(fn, arg): name for name, fn, arg in tasks}
        for fut in concurrent.futures.as_completed(futures):
            name = futures[fut]
            try:
                jobs.extend(fut.result())
            except Exception as exc:  # one bad board shouldn't sink the digest
                errors.append(f"{name}: {exc}")
    return jobs, sorted(errors)


# --------------------------------------------------------------------------- #
# Similarity scoring (TF-IDF over unigrams + bigrams)
# --------------------------------------------------------------------------- #

STOPWORDS = set("""
a about above across after again against all also am an and any are as at be because been before being
below between both but by can could did do does doing down during each either etc few for from further
had has have having he her here hers him his how i if in into is it its itself just like may me might
more most must my no nor not of off on once only or other our ours out over own per same she should so
some such than that the their them then there these they this those through to too under until up upon
us very via was we well were what when where which while who whom why will with within without would you
your yours able across ability using use used work working works including include includes new one two
role team teams join help make across strong experience years year plus etc e.g i.e will based within
we're you'll you're it's what's who's that's
""".split())

_TOKEN_RE = re.compile(r"[a-z][a-z0-9+#]*(?:\.[a-z0-9]+)?")


def tokenize(text: str) -> list[str]:
    words = [w for w in _TOKEN_RE.findall(text.lower()) if w not in STOPWORDS and len(w) > 1]
    return words + [f"{a} {b}" for a, b in zip(words, words[1:])]


class Scorer:
    def __init__(self, target_title: str, target_text: str, corpus: list[str]):
        docs = [Counter(tokenize(t)) for t in corpus]
        n = len(docs) + 1
        df = Counter()
        for d in docs:
            df.update(d.keys())
        target = Counter(tokenize(f"{target_title} {target_title} {target_text}"))
        df.update(target.keys())
        self.idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
        self.target_vec = self._vec(target)
        self.target_norm = _norm(self.target_vec)
        self.title_tokens = set(tokenize(target_title))

    def _vec(self, counts: Counter) -> dict[str, float]:
        return {t: (1 + math.log(c)) * self.idf.get(t, 1.0) for t, c in counts.items()}

    def score(self, job: Job) -> tuple[float, list[str]]:
        vec = self._vec(Counter(tokenize(f"{job.title} {job.title} {job.description}")))
        norm = _norm(vec)
        if not norm or not self.target_norm:
            return 0.0, []
        overlap = {t: vec[t] * self.target_vec[t] for t in vec.keys() & self.target_vec.keys()}
        cosine = sum(overlap.values()) / (norm * self.target_norm)

        title_sim = 0.0
        if self.title_tokens:
            jt = set(tokenize(job.title))
            title_sim = len(jt & self.title_tokens) / len(self.title_tokens | jt) if jt else 0.0

        top = [t for t, _ in sorted(overlap.items(), key=lambda kv: -kv[1])]
        # prefer phrases; drop single words already covered by a shown phrase
        shown: list[str] = []
        for t in top:
            if " " not in t and any(t in s.split() for s in shown):
                continue
            shown.append(t)
            if len(shown) == 6:
                break
        return round(100 * (0.7 * cosine + 0.3 * title_sim), 1), shown


def _norm(vec: dict[str, float]) -> float:
    return math.sqrt(sum(v * v for v in vec.values()))


# --------------------------------------------------------------------------- #
# Filtering, state, output
# --------------------------------------------------------------------------- #

def passes_filters(job: Job, f: dict, today: dt.date) -> bool:
    title = job.title.lower()
    loc = job.location.lower()
    if any(k.lower() in title for k in f.get("exclude_title_keywords", [])):
        return False
    req = f.get("require_any_title_keywords", [])
    if req and not any(k.lower() in title for k in req):
        return False
    locs = f.get("locations", [])
    if locs and not any(l.lower() in loc for l in locs):
        return False
    max_age = f.get("max_age_days")
    if max_age and job.posted and (today - job.posted).days > max_age:
        return False
    return True


def load_state(path: Path) -> dict[str, str]:
    if path.exists():
        return json.loads(path.read_text())
    return {}


def save_state(path: Path, seen: dict[str, str], today: dt.date, keep_days: int = 120) -> None:
    cutoff = (today - dt.timedelta(days=keep_days)).isoformat()
    pruned = {k: v for k, v in seen.items() if v >= cutoff}
    path.write_text(json.dumps(pruned, indent=0, sort_keys=True) + "\n")


def render_markdown(jobs: list[Job], cfg: dict, today: dt.date, stats: dict, errors: list[str]) -> str:
    title = cfg["target"].get("title") or "target job"
    lines = [
        f"# Job matches for “{title}” — {today.isoformat()}",
        "",
        f"{len(jobs)} new match(es) · {stats['fetched']} listings scanned · "
        f"{stats['filtered']} passed filters · {stats['already_seen']} already sent before · "
        f"min score {cfg.get('min_score', 0)}",
        "",
    ]
    if not jobs:
        lines.append("_No new matching listings today._")
    for i, j in enumerate(jobs, 1):
        meta = [j.company, j.location or "location n/a"]
        if j.posted:
            meta.append(f"posted {j.posted.isoformat()}")
        if j.salary:
            meta.append(j.salary)
        lines += [
            f"### {i}. [{j.title}]({j.url}) — score {j.score}",
            " · ".join(meta) + f" · _{j.source}_",
            "",
            f"Overlap: {', '.join(j.matched_terms) or '—'}",
            "",
        ]
    if errors:
        lines += ["---", "", "Sources that failed this run:", ""] + [f"- {e}" for e in errors]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def load_target(cfg: dict, base: Path) -> tuple[str, str]:
    target = cfg.get("target", {})
    title = target.get("title", "").strip()
    text = target.get("description", "")
    if target.get("description_file"):
        p = (base / target["description_file"]).resolve()
        text += "\n" + p.read_text(encoding="utf-8")
    # ignore comment lines in the description file
    text = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    if not title or len(text.split()) < 30:
        sys.exit(
            "Target job is not set up yet: put the job title in config.json -> target.title and paste "
            "the full job description into the description file (at least ~30 words)."
        )
    return title, text


def run(cfg: dict, base: Path, use_state: bool = True, top: int | None = None,
        today: dt.date | None = None) -> tuple[str, list[Job]]:
    today = today or dt.date.today()
    title, text = load_target(cfg, base)

    jobs, errors = fetch_all(cfg.get("sources", {}))
    # de-duplicate the same role cross-posted (same title + company)
    uniq: dict[tuple[str, str], Job] = {}
    for j in jobs:
        uniq.setdefault((j.title.lower().strip(), j.company.lower().strip()), j)
    jobs = list(uniq.values())
    fetched = len(jobs)

    filtered = [j for j in jobs if passes_filters(j, cfg.get("filters", {}), today)]
    scorer = Scorer(title, text, [f"{j.title} {j.description}" for j in jobs])
    for j in filtered:
        j.score, j.matched_terms = scorer.score(j)
    matches = sorted((j for j in filtered if j.score >= cfg.get("min_score", 0)),
                     key=lambda j: (-j.score, j.title))

    state_path = (base / cfg.get("state_file", "seen_jobs.json")).resolve()
    seen = load_state(state_path) if use_state else {}
    new = [j for j in matches if j.key not in seen]
    already = len(matches) - len(new)
    new = new[: top or cfg.get("max_results", 25)]

    md = render_markdown(new, cfg, today, {"fetched": fetched, "filtered": len(filtered),
                                            "already_seen": already}, errors)
    if use_state:
        for j in new:
            seen[j.key] = today.isoformat()
        save_state(state_path, seen, today)
    return md, new


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--no-state", action="store_true", help="don't read or update the seen-jobs file")
    ap.add_argument("--top", type=int, help="override max_results")
    ap.add_argument("--out", help="digest path (default: <output_dir>/YYYY-MM-DD.md)")
    ap.add_argument("--stdout", action="store_true", help="print the digest instead of writing a file")
    args = ap.parse_args(argv)

    cfg_path = Path(args.config).resolve()
    cfg = json.loads(cfg_path.read_text())
    base = cfg_path.parent
    md, new = run(cfg, base, use_state=not args.no_state, top=args.top)

    if args.stdout:
        print(md)
    else:
        out = Path(args.out) if args.out else base / cfg.get("output_dir", "digests") / f"{dt.date.today()}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(f"Wrote {len(new)} match(es) to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
