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
3. **Score** each listing from 0 to 100 using three parts:
   - **text (40%)**: TF-IDF cosine similarity (single words and two-word phrases) between the listing and
     the target description,
   - **title (25%)**: how many of the target title's words appear in the listing's title, with rare words
     like "policy" or "APAC" counting for more than "manager",
   - **key phrases (35%)**: the weighted share of the `key_phrases` in `config.json` that the listing
     mentions. Half of the total weight counts as full marks.

   Matching ignores British vs. American spelling and plurals, so "programmes" matches "program".
   Each result lists the matched key phrases first, then the strongest overlapping terms, so you can
   see why it matched. If `key_phrases` is empty, the split is 65% text and 35% title.
4. **Remove repeats.** `seen_jobs.json` remembers which listings were already sent, so each digest shows
   only new matches.

## Setup

The repo is already set up for **Meta's APAC Policy Programs Manager, AI and Wearables** role.
To track a different role:

1. Open `config.json` and set `target.title`.
2. Paste the full job description into `target_job.txt`.
3. In `config.json`, set:
   - `sources.mycareersfuture.queries`: a few search phrases, e.g. `["data scientist", "product analytics"]`.
   - `filters.locations`: substrings to keep, e.g. `["singapore", "remote"]`. Leave the list empty to
     keep every location.
   - `filters.require_any_title_keywords`: optional. Keeps only listings whose title contains at least
     one of these words, e.g. `["policy", "affairs", "partnership"]`. Matching is on whole words, so
     `"intern"` in `exclude_title_keywords` doesn't drop "International ..." titles.
   - `key_phrases`: the phrases that matter most for the role, each with a weight.
4. Run it:

   ```bash
   python3 job_alerts.py                 # writes digests/YYYY-MM-DD.md and updates seen_jobs.json
   python3 job_alerts.py --no-state --stdout --top 40   # preview without marking anything as seen
   ```

5. Tune `min_score` (currently 18) after a preview. Raise it if you get noise and lower it if good
   roles are missing. On 2026-12-16 the closest roles to the Meta target scored between 25 and 52, and
   below about 18 the results were mostly unrelated partnerships and fundraising roles.

## Running it daily

A Claude scheduled task, "Daily job alerts", runs every day at 08:17 Singapore time. Each run starts a
new Claude session that clones this branch (`claude/adoring-cannon-slvuz6`), runs

```bash
python3 job_alerts.py --no-state --posted-yesterday --stdout
```

and replies with the matches. You also get a push notification in the Claude app.

`--posted-yesterday` keeps only listings posted the day before. Because the task runs once a day,
each listing appears in exactly one digest, and nothing has to be saved between runs. A new posting
reaches you the morning after it goes up. A listing that is reposted gets a new date, so it can
appear again. If a run is missed, listings posted on the day before it aren't reported.

To change the schedule, pause it or delete it, use Scheduled tasks in the Claude app, or ask Claude.
To change what it matches, edit `config.json` and `target_job.txt` on this branch and push. The next
run uses the new settings.

For a manual run that remembers what it already showed you, run `python3 job_alerts.py`. It writes
`digests/<date>.md` and updates `seen_jobs.json`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
