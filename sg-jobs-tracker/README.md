# sg-jobs-tracker (prototype)

Pulls Singapore job listings from several sources into one SQLite database, then reports on
**skills in demand, who's hiring, and salary ranges**. It keeps a history: every listing records
when it was first and last seen, so repeated runs track listings appearing and disappearing.

It also builds a **dashboard app**: a static web page where you search and filter every listing
and see skills in demand, what they pay, the pay distribution and the top employers.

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

cp companies.example.json companies.json  # 36 companies hiring in Singapore; edit freely

# Everything: all ~87,000 MyCareersFuture listings (~45 min at a polite pace) + career pages
python -m jobtracker fetch --sources mcf,ats --max-pages 0
# ...or a quick, targeted pull
python -m jobtracker fetch -q "data engineer" --sources mcf,ats

python -m jobtracker report --keyword engineer   # text summary
python -m jobtracker export --out jobs.csv       # spreadsheet
python -m jobtracker build-app --out app         # dashboard
cd app && python3 -m http.server 8000            # open http://localhost:8000
```

### The app

`build-app` writes `index.html`, `meta.json`, `jobs.json` and `links.json` (loaded only when a
listing is opened) into a folder. Serve the folder
with any static web server; opening `index.html` straight from disk won't load the data.
Everything runs in the browser:

* Filter by keyword, category, level, employment type, minimum pay, source and any number of
  skills. You can also hide recruitment-agency postings or show only roles with pay.
* **Skills in demand, and what they pay**: the top 20 skills for the current filter, with
  the middle-half pay band and the median for each. Click one to filter by it.
* Pay histogram, top employers with median pay, and pay by job category.
* The list of roles, sortable by newest, highest pay, or most or fewest applicants. Click a role
  for its skills, location, experience and a link to the original listing.
* Generic skills ("Team Player", "Communication"...) are hidden from the skills chart by
  default; untick the box to see them.
* Filters are remembered in the browser.

The data is a snapshot from the last `fetch`. Re-run `fetch` then `build-app` to refresh it.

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

* **Checked against live data in December 2026.** MyCareersFuture, Greenhouse, Lever and Ashby
  all returned real listings in the formats the parsers expect. Adzuna was not tried, since it needs a key.
  If a source changes its format, a field will come back empty: fix it in the matching
  `parse*()` function and add a real response to `tests/fixtures/`.
* **MCF has no documented public API.** `sources/mcf.py` uses the JSON endpoint the website uses
  (`GET /v2/jobs`, falling back to `POST /v2/search`). It can change without notice. Check MCF's terms
  of use and keep request volumes modest: requests are spaced out and retried with backoff.
* **Adzuna's `sg` country code** comes from a third-party source, not Adzuna's official list.
  If it's unsupported, the first fetch fails with an HTTP error.
* **Company list**: each company in `companies.example.json` had Singapore openings when
  checked in December 2026. Some roles are tied to several offices (e.g. "Hong Kong; Singapore") and count
  as Singapore roles.
* **Recruitment agencies** post a large share of MCF listings under their own name. The app
  can hide them; they're spotted from the employer's registered industry.
* JobStreet, LinkedIn, Indeed and Glassdoor have no public read API, so they aren't included.

## Ideas for next steps

* Add JSearch (Google for Jobs via RapidAPI) as a source to reach LinkedIn/Indeed listings indirectly.
* Better skill extraction: MCF's tags give a large labelled set to grow `skills.txt` from or to train on.
* Fuzzy title matching for de-duplication ("Sr." vs "Senior").
* A small web dashboard over the SQLite file (e.g. FastAPI, or Datasette for zero code).
