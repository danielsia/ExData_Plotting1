# Daily job alerts

Finds new job listings that are similar to one target job and writes a daily Markdown digest.
It uses only the Python standard library and needs no API keys.

## How it works

1. **Fetch** listings from public job-board APIs:
   - **MyCareersFuture** (Singapore's national job portal). Meta posts its Singapore roles here as
     *FACEBOOK SINGAPORE PTE. LTD.*, along with most other Singapore employers. It runs one search per
     query in `sources.mycareersfuture.queries`, newest first.
   - **Greenhouse**, **Lever** and **Ashby** company boards, such as Stripe, Databricks, Airbnb, Palantir,
     OpenAI and Snowflake. To add a company, put its board name in the matching list (the name in
     `boards.greenhouse.io/<name>`, `jobs.lever.co/<name>` or `jobs.ashbyhq.com/<name>`).
2. **Filter** by location, title keywords and posting age (`filters`).
3. **Score** each listing from 0 to 100. The score is 70% TF-IDF cosine similarity (single words and
   two-word phrases) between the listing and the target description, and 30% title overlap.
   Each result shows the overlapping terms that contributed most, so you can see why it matched.
4. **Remove repeats.** `seen_jobs.json` remembers which listings were already sent, so each digest shows
   only new matches.

## Setup

1. Open `config.json` and set `target.title`, for example `"Data Scientist, Product Analytics"`.
2. Paste the full job description into `target_job.txt`.
3. In `config.json`, set:
   - `sources.mycareersfuture.queries`: a few search phrases, e.g. `["data scientist", "product analytics"]`.
   - `filters.locations`: substrings to keep, e.g. `["singapore", "remote"]`. Leave the list empty to
     keep every location.
   - `filters.require_any_title_keywords`: optional. Keeps only listings whose title contains at least
     one of these words, e.g. `["data", "analytics"]`.
4. Run it:

   ```bash
   python3 job_alerts.py                 # writes digests/YYYY-MM-DD.md and updates seen_jobs.json
   python3 job_alerts.py --no-state --stdout --top 40   # preview without marking anything as seen
   ```

5. Tune `min_score` (default 15) after the first preview. Raise it if you get noise and lower it if good
   roles are missing. The best matches usually score between 25 and 45.

## Running it daily

`.github/workflows/job-alerts.yml` runs every day at 00:17 UTC (08:17 in Singapore). Each run:

- commits `digests/<date>.md` and `seen_jobs.json`, and
- opens a GitHub issue titled "Job matches <date>" when there are new matches. GitHub emails you about
  the new issue.

GitHub runs scheduled workflows **only on the repository's default branch**, so the workflow starts
running once this code is merged there. You can also trigger it by hand from the Actions tab
(`workflow_dispatch`).

## Tests

```bash
python3 -m unittest discover -s tests -v
```
