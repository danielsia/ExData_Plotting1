"""Build the dashboard app: a static folder (index.html + meta.json + jobs.json) from the DB.

  python -m jobtracker build-app --out app
  cd app && python -m http.server 8000      # then open http://localhost:8000

jobs.json is one array with a record per line. Each record is a compact positional list,
with repeated strings (companies, skills, categories...) stored once in meta.json:

  [source, "", title, company, pay_min, pay_max, [categories], level, [types], location,
   posted, [skills], "", min_years_exp, applicants, is_agency]

links.json holds [id, link] for each record, in the same order. It is a separate file that
the page loads only when someone opens a listing, which keeps the first load smaller.

Pay is monthly SGD. Values outside a plausible range (S$500-150,000 a month) are dropped
as data-entry errors.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

from .store import Store

TEMPLATE = Path(__file__).with_name("app_template.html")
MCF_JOB_PREFIX = "https://www.mycareersfuture.gov.sg/job/"
SOURCES = ["mcf", "greenhouse", "lever", "ashby", "adzuna"]
PAY_RANGE = (500, 150_000)

_SMALL = {"and", "of", "the", "for", "in", "to", "a", "an", "or", "at", "on", "with"}
_KEEP_UPPER = {"IT", "HR", "UX", "UI", "AI", "ML", "QA", "PR", "F&B", "SAP", "AWS", "CEO",
               "CFO", "CTO", "COO", "VP", "SVP", "APAC", "SEA", "GST", "ICT", "IOS", "MRO",
               "M&E", "ACMV", "NDT", "R&D", "PHP", "SQL", "BIM", "ESG", "KYC", "AML", "II",
               "III", "IV", "MNC", "ERP", "CRM", "SG", "B2B", "B2C", "DBS", "OCBC", "UOB"}


def _tidy(s: str) -> str:
    """Title-case ALL-CAPS text ('SENIOR COOK' -> 'Senior Cook'); leave mixed case alone."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    letters = [c for c in s if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.8:
        return s
    out = []
    for i, w in enumerate(s.split(" ")):
        core = re.sub(r"[^\w&]", "", w).upper()
        if core in _KEEP_UPPER:
            out.append(w.upper())
        elif i and w.lower() in _SMALL:
            out.append(w.lower())
        else:
            out.append("-".join(p[:1].upper() + p[1:].lower() for p in w.split("-")))
    t = " ".join(out)
    return re.sub(r"\bPte\.? Ltd\.?", "Pte. Ltd.", t)


class _Dict:
    """String -> index table, written to meta.json."""

    def __init__(self):
        self.items: list[str] = []
        self.idx: dict[str, int] = {}

    def __call__(self, s: str | None) -> int:
        if not s:
            return -1
        if s not in self.idx:
            self.idx[s] = len(self.items)
            self.items.append(s)
        return self.idx[s]


def _pay(v: float | None) -> int | None:
    if v is None or not (PAY_RANGE[0] <= v <= PAY_RANGE[1]):
        return None
    return int(round(v))


def build(db: str | Path, out: str | Path, active_days: int = 3) -> dict:
    store = Store(db)
    c = store.conn
    newest = c.execute("SELECT MAX(last_seen) FROM jobs").fetchone()[0]
    if not newest:
        raise SystemExit("The database is empty: run `fetch` first.")
    # Listings seen within `active_days` of the latest fetch count as still open.
    rows = c.execute(
        """SELECT * FROM jobs
           WHERE julianday(last_seen) >= julianday(?) - ?
           ORDER BY (source = 'mcf') DESC,
                    (salary_min_monthly_sgd IS NOT NULL OR salary_max_monthly_sgd IS NOT NULL) DESC""",
        (newest, active_days),
    ).fetchall()
    skills_by_job: dict[tuple, list[str]] = defaultdict(list)
    for s in c.execute("SELECT source, source_id, skill FROM job_skills"):
        skills_by_job[(s[0], s[1])].append(s[2])

    # One display spelling per skill, whichever casing is most common.
    spelling: dict[str, Counter] = defaultdict(Counter)
    for lst in skills_by_job.values():
        for sk in lst:
            spelling[sk.lower()][sk] += 1
    display = {k: v.most_common(1)[0][0] for k, v in spelling.items()}

    companies, cats, levels, types, locs, skills = (_Dict() for _ in range(6))
    seen_keys: set[str] = set()
    records, dropped_dupes = [], 0
    per_source = Counter()
    for r in rows:
        # Same opening on MCF and on a company's career page: keep the MCF one (it has pay).
        if r["source"] == "mcf":
            seen_keys.add(r["dedupe_key"])
        elif r["dedupe_key"] in seen_keys:
            dropped_dupes += 1
            continue
        per_source[r["source"]] += 1
        sid = r["source_id"]
        url = r["url"] or ""
        if r["source"] == "mcf" and url.startswith(MCF_JOB_PREFIX) and url.endswith(sid):
            link = url[len(MCF_JOB_PREFIX):-len(sid)]         # rebuilt in the page
        else:
            link = url
        pmin, pmax = _pay(r["salary_min_monthly_sgd"]), _pay(r["salary_max_monthly_sgd"])
        if pmin and pmax and pmin > pmax:
            pmin, pmax = pmax, pmin
        industry = (r["industry"] or "").upper()
        agency = int("EMPLOYMENT AGENCIES" in industry or "EMPLOYMENT PLACEMENT" in industry)
        loc = r["region"] if r["source"] == "mcf" else (r["location"] or "")
        sk = sorted({skills(display[s.lower()]) for s in skills_by_job.get((r["source"], sid), [])})
        records.append([
            SOURCES.index(r["source"]) if r["source"] in SOURCES else -1,
            sid,
            _tidy(r["title"]) if r["source"] == "mcf" else r["title"],
            companies(_tidy(r["company"]) if r["source"] == "mcf" else r["company"]),
            pmin,
            pmax,
            [cats(x) for x in json.loads(r["categories"] or "[]")] if r["source"] == "mcf" else [],
            levels(r["seniority"]) if r["source"] == "mcf" else -1,
            sorted({types(t.strip()) for t in (r["employment_type"] or "").split(",") if t.strip()}),
            locs(loc[:80]),
            (r["posted_at"] or "")[:10],
            sk,
            link,
            r["min_years_experience"],
            r["applications"],
            agency,
        ])

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    links = [[rec[1], rec[12]] for rec in records]
    for rec in records:
        rec[1] = rec[12] = ""

    def dump(path: Path, rows: list) -> None:
        with open(path, "w", encoding="utf-8") as f:
            f.write("[\n")
            f.write(",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":"))
                               for r in rows))
            f.write("\n]\n")

    jobs_path = out / "jobs.json"
    dump(jobs_path, records)
    dump(out / "links.json", links)

    tracked = [dict(r) for r in c.execute(
        """SELECT source, COUNT(*) AS runs, MAX(started_at) AS last_run, error
           FROM fetch_runs GROUP BY source ORDER BY source""")]
    meta = {
        "generated_at": newest,
        "active_days": active_days,
        "jobs_bytes": jobs_path.stat().st_size,
        "count": len(records),
        "per_source": dict(per_source),
        "dropped_duplicates": dropped_dupes,
        "career_pages": sorted({t["source"] for t in tracked if ":" in t["source"]}),
        "mcf_job_prefix": MCF_JOB_PREFIX,
        "sources": SOURCES,
        "companies": companies.items,
        "categories": cats.items,
        "levels": levels.items,
        "types": types.items,
        "locations": locs.items,
        "skills": skills.items,
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    shutil.copyfile(TEMPLATE, out / "index.html")
    store.close()
    return meta
