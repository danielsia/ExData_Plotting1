# sg-jobs-tracker (prototype)

Pulls Singapore job listings from several sources into one SQLite database, then reports on
**skills in demand, who's hiring, and salary ranges**. It keeps a history: every listing records
when it was first and last seen, so repeated runs track listings appearing and disappearing.

Plain Python 3.10+ with no third-party packages.

| Source | What it is | Key needed | Salary | Skills |
|---|---|---|---|---|
| `mcf` | [MyCareersFuture](https://www.mycareersfuture.gov.sg), the government job portal | none | yes, usually given (SGD/month) | tagged by employer |
| `adzuna` | [Adzuna](https://developer.adzuna.com) search API (aggregator) | free `app_id`/`app_key` | often (some estimated) | extracted from a short snippet |
| `ats` | Company career pages on Greenhouse / Lever / Ashby | none | when given in a structured field or the description | extracted from full description |

## Quick start

```bash
cd sg-jobs-tracker
python -m unittest -v                     # offline tests, no network needed

cp companies.example.json companies.json  # edit: companies you want to follow
python -m jobtracker fetch -q "data engineer" --sources mcf,ats
python -m jobtracker report --keyword engineer
python -m jobtracker export --out jobs.csv
```

Adzuna:

```bash
export ADZUNA_APP_ID=...  ADZUNA_APP_KEY=...   # free at developer.adzuna.com
python -m jobtracker fetch -q "data engineer" --sources mcf,adzuna,ats
```

Sample `report` output:

```
== Listings (all time) ==
2 listings, 2 unique after cross-source de-duplication
  mcf              2   salary given:  100%

== Top skills (title contains 'engineer') ==
      1  Apache Spark
      1  Python
...
== Monthly salary, SGD (title contains 'engineer') ==
  n=1  p25 S$8,500  median S$8,500  p75 S$8,500
```

Useful flags: `fetch --max-pages N` (MCF returns 100 per page, Adzuna 50), `fetch --all-locations`
(keep non-Singapore openings from company career pages), `report --active-days 3` (only listings a
fetch has seen in the last 3 days, i.e. still open), `report --include-estimates` (count
Adzuna's predicted salaries).

### Run it on a schedule

The "tracking" comes from running `fetch` regularly. For example, with cron, every morning:

```
15 7 * * * cd /path/to/sg-jobs-tracker && python3 -m jobtracker fetch -q "" --sources mcf,ats >> fetch.log 2>&1
```

An empty `-q` asks MCF for all listings, newest first. Raise `--max-pages` to cover more of them.

## How it works

```
sources/mcf.py ─┐
sources/adzuna.py ─┼─► Job (models.py) ─► normalize.py ─► store.py (SQLite) ─► cli.py report / export
sources/ats.py ─┘          one shape      HTML→text, salary→monthly SGD,
                                         skills, dedupe key
```

* **Salary** is stored as given (`salary_min/max`, `currency`, `interval`). When it's in SGD it's
  also converted to `salary_*_monthly_sgd` (year ÷ 12, hour × 173.33, day × 21.67). Non-SGD salaries
  are kept but not converted. If a career page has no structured salary, `salary_from_text`
  looks for one in the description, e.g. "SGD 6,000 – 8,000 per month" or "S$120k–150k p.a.".
* **Skills**: MCF listings use the employer's tags. Other sources match `jobtracker/skills.txt`
  against the description. That file is a plain list with aliases (`Kubernetes | k8s`), so extend it freely.
* **Duplicates across portals**: listings share a `dedupe_key` when the company (minus
  Pte/Ltd/etc.) and the title (minus "(Hybrid)" and the like) match. Reports count unique keys.
* **Tables**: `jobs`, `job_skills`, `fetch_runs` (a log of every fetch with counts and errors).
  `raw_json` keeps each original record so you can re-parse later without re-fetching.

## Caveats (read before relying on it)

* **Untested against live endpoints.** The parsers were written from documented and commonly
  reported response formats and tested offline against sample responses in `tests/fixtures/`,
  because the build environment couldn't reach any of the source APIs. On your first real run,
  check the output. A field that's always empty means the source renamed it. Fix it in the matching
  `parse*()` function, and save a real response as a new fixture.
* **MCF has no documented public API.** `sources/mcf.py` uses the JSON endpoint the website uses
  (`GET /v2/jobs`, falling back to `POST /v2/search`). It can change without notice. Check MCF's terms
  of use and keep request volumes modest: requests are spaced out and retried with backoff.
* **Adzuna's `sg` country code** comes from a third-party source, not Adzuna's official list.
  If it's unsupported, the first fetch fails with an HTTP error.
* **Example company slugs** in `companies.example.json` are illustrative. Check each one opens in a browser.
* JobStreet, LinkedIn, Indeed and Glassdoor have no public read API, so they aren't included.

## Ideas for next steps

* Add JSearch (Google for Jobs via RapidAPI) as a source to reach LinkedIn/Indeed listings indirectly.
* Better skill extraction: MCF's tags give a large labelled set to grow `skills.txt` from or to train on.
* Fuzzy title matching for de-duplication ("Sr." vs "Senior").
* A small web dashboard over the SQLite file (e.g. FastAPI, or Datasette for zero code).
