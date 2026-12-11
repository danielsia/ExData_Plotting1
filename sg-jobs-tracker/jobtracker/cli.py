"""Command line: fetch listings into SQLite, then report on or export them.

  python -m jobtracker fetch  --query "data engineer" --sources mcf,adzuna,ats
  python -m jobtracker report --keyword engineer
  python -m jobtracker export --out jobs.csv
  python -m jobtracker build-app --out app
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Callable, Iterable

from .models import Job
from .sources import adzuna, ats, mcf
from .store import Store, utcnow

ALL_SOURCES = ("mcf", "adzuna", "ats")


def _run(store: Store, label: str, query: str | None, produce: Callable[[], Iterable[Job]],
         batch: int = 500) -> None:
    """Save in batches so a failure late in a long fetch keeps everything before it."""
    started = utcnow()
    seen = new = 0
    buf: list[Job] = []
    try:
        for job in produce():
            buf.append(job)
            if len(buf) >= batch:
                s, n = store.upsert_jobs(buf, now=started)
                seen, new, buf = seen + s, new + n, []
        if buf:
            s, n = store.upsert_jobs(buf, now=started)
            seen, new = seen + s, new + n
    except Exception as e:  # keep going with the other sources
        print(f"  ✗ {label}: {e} (kept {seen} saved before the error)", file=sys.stderr)
        store.log_run(label, query, seen, new, error=str(e), started_at=started)
        return
    store.log_run(label, query, seen, new, started_at=started)
    print(f"  ✓ {label}: {seen} listings ({new} new)")


def _mcf_progress(page: int, total: int | None) -> None:
    if page == 1 or page % 25 == 0:
        pages = f"/{-(-total // 100)}" if total else ""
        print(f"    mcf page {page}{pages} (total listings: {total})", flush=True)


def cmd_fetch(args: argparse.Namespace) -> int:
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    unknown = set(sources) - set(ALL_SOURCES)
    if unknown:
        print(f"Unknown source(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    store = Store(args.db, keep_raw=args.keep_raw)
    q = args.query
    print(f"Fetching into {args.db} ...")

    if "mcf" in sources:
        _run(store, "mcf", q, lambda: mcf.fetch(q, max_pages=args.max_pages,
                                                progress=_mcf_progress))
    if "adzuna" in sources:
        _run(store, "adzuna", q, lambda: adzuna.fetch(q, max_pages=args.max_pages or 20,
                                                      country=args.adzuna_country))
    if "ats" in sources:
        cfg_path = Path(args.companies)
        if not cfg_path.exists():
            print(f"  - ats: skipped, {cfg_path} not found "
                  f"(copy companies.example.json to companies.json)", file=sys.stderr)
        else:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            for platform, fetcher in ats.FETCHERS.items():
                for slug, name in (cfg.get(platform) or {}).items():
                    _run(store, f"{platform}:{slug}", None,
                         lambda f=fetcher, s=slug, n=name: f(
                             s, n, singapore_only=not args.all_locations))
    store.close()
    return 0


def _money(v: float | None) -> str:
    return "-" if v is None else f"S${v:,.0f}"


def _pct(sorted_vals: list[float], p: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    return statistics.quantiles(sorted_vals, n=100, method="inclusive")[int(p) - 1]


def cmd_report(args: argparse.Namespace) -> int:
    store = Store(args.db)
    days = args.active_days
    s = store.summary(days)
    scope = f"seen in last {days} days" if days else "all time"
    print(f"\n== Listings ({scope}) ==")
    print(f"{s['total']} listings, {s['unique']} unique after cross-source de-duplication")
    for r in s["by_source"]:
        pct = 100 * (r["with_salary"] or 0) / r["n"] if r["n"] else 0
        print(f"  {r['source']:<11} {r['n']:>6}   salary given: {pct:4.0f}%")

    kw = f" (title contains '{args.keyword}')" if args.keyword else ""
    print(f"\n== Top skills{kw} ==")
    for r in store.top_skills(args.top, args.keyword, days):
        print(f"  {r['listings']:>5}  {r['skill']}")

    print("\n== Top hiring companies ==")
    for r in store.top_companies(args.top, days):
        print(f"  {r['listings']:>5}  {r['company']}  [{r['sources']}]")

    mids = store.salary_midpoints(args.keyword, args.include_estimates, days)
    print(f"\n== Monthly salary, SGD{kw} ==")
    if mids:
        print(f"  n={len(mids)}  p25 {_money(_pct(mids, 25))}  "
              f"median {_money(statistics.median(mids))}  p75 {_money(_pct(mids, 75))}")
    else:
        print("  no listings with an SGD salary yet")

    print(f"\n== New in the last {args.new_days} days ==")
    for r in store.new_since(args.new_days, args.top):
        sal = ""
        if r["salary_min_monthly_sgd"] or r["salary_max_monthly_sgd"]:
            sal = f"  {_money(r['salary_min_monthly_sgd'])}–{_money(r['salary_max_monthly_sgd'])}/mth"
        print(f"  [{r['source']}] {r['title']} — {r['company']}{sal}")
    store.close()
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = Store(args.db)
    n = store.export_csv(args.out)
    store.close()
    print(f"Wrote {n} rows to {args.out}")
    return 0


def cmd_build_app(args: argparse.Namespace) -> int:
    from .app import build
    meta = build(args.db, args.out, active_days=args.active_days)
    mb = meta["jobs_bytes"] / 1e6
    print(f"Built {args.out}/ with {meta['count']:,} listings ({mb:.1f} MB of data).")
    print(f"Open it with:  cd {args.out} && python3 -m http.server 8000   "
          f"then visit http://localhost:8000")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jobtracker", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default="jobs.db", help="SQLite file (default: jobs.db)")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="pull listings from sources")
    f.add_argument("--query", "-q", help='search terms, e.g. "data engineer" (mcf, adzuna)')
    f.add_argument("--sources", default="mcf,ats",
                   help=f"comma list of {','.join(ALL_SOURCES)} (default: mcf,ats)")
    f.add_argument("--max-pages", type=int, default=3,
                   help="pages per search source (mcf: 100/page, adzuna: 50/page); "
                        "0 = all pages (mcf only)")
    f.add_argument("--companies", default="companies.json",
                   help="company career-page config for the ats source")
    f.add_argument("--all-locations", action="store_true",
                   help="ats: keep non-Singapore openings too")
    f.add_argument("--adzuna-country", default="sg")
    f.add_argument("--keep-raw", action="store_true",
                   help="also store each source record as JSON (much larger database)")
    f.set_defaults(func=cmd_fetch)

    r = sub.add_parser("report", help="print skills / companies / salary summary")
    r.add_argument("--keyword", "-k", help="only titles containing this text")
    r.add_argument("--top", type=int, default=15)
    r.add_argument("--active-days", type=int, default=None,
                   help="only listings seen by a fetch in the last N days")
    r.add_argument("--new-days", type=int, default=7)
    r.add_argument("--include-estimates", action="store_true",
                   help="include Adzuna's predicted salaries in salary stats")
    r.set_defaults(func=cmd_report)

    e = sub.add_parser("export", help="write every listing to CSV")
    e.add_argument("--out", default="jobs.csv")
    e.set_defaults(func=cmd_export)
    b = sub.add_parser("build-app", help="build the dashboard web app from the database")
    b.add_argument("--out", default="app", help="output folder (default: app)")
    b.add_argument("--active-days", type=int, default=3,
                   help="include listings seen within N days of the latest fetch")
    b.set_defaults(func=cmd_build_app)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
