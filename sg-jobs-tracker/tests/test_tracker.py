"""Offline tests: parsers run against sample responses, plus an end-to-end pipeline into SQLite.

Run from the sg-jobs-tracker folder:  python -m unittest -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jobtracker import cli
from jobtracker.http import HttpError
from jobtracker.normalize import (
    dedupe_key,
    extract_skills,
    html_to_text,
    salary_from_text,
    to_monthly,
)
from jobtracker.sources import adzuna, ats, mcf
from jobtracker.store import Store

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def fake_get(responses: dict):
    """Return an http_get stand-in that serves fixtures by URL substring."""
    calls = []

    def _get(url, params=None, **kw):
        calls.append((url, params))
        for key, value in responses.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL {url}")

    _get.calls = calls
    return _get


class NormalizeTests(unittest.TestCase):
    def test_html_to_text_handles_escaped_html(self):
        self.assertEqual(html_to_text("&lt;p&gt;A &amp;amp; B&lt;/p&gt;"), "A & B")
        self.assertEqual(html_to_text("<ul><li>x</li><li>y</li></ul>"), "x\ny")

    def test_skill_boundaries(self):
        text = "Java, C++ and C# developer. Node.js, .NET. Excellent communication. k8s"
        skills = extract_skills(text)
        for s in ["Java", "C++", "C#", "Node.js", ".NET", "Kubernetes"]:
            self.assertIn(s, skills)
        self.assertNotIn("JavaScript", skills)
        self.assertNotIn("Excel", skills)          # "Excellent" must not match
        self.assertNotIn("SQL", extract_skills("MySQL only"))

    def test_salary_from_text(self):
        self.assertEqual(salary_from_text("Salary: SGD 9,000 - 13,000 per month."),
                         (9000, 13000, "month"))
        self.assertEqual(salary_from_text("S$120k–150k p.a."), (120000, 150000, "year"))
        self.assertEqual(salary_from_text("up to S$6500"), (6500, None, "month"))
        self.assertEqual(salary_from_text("no salary here"), (None, None, None))
        # Real false positives seen in live data:
        self.assertEqual(salary_from_text("market projected to hit US$175 trillion"),
                         (None, None, None))
        self.assertEqual(salary_from_text("raised SGD 260 million"), (None, None, None))

    def test_strip_boilerplate(self):
        from jobtracker.normalize import strip_boilerplate
        about = "About us: we are a leading cybersecurity and compliance company."
        docs = [f"{about}\nRole {i}: build things with Python." for i in range(6)]
        out = strip_boilerplate(docs)
        self.assertNotIn("cybersecurity", out[0])
        self.assertIn("Python", out[0])
        self.assertEqual(strip_boilerplate(docs[:2]), docs[:2])   # too few to judge

    def test_to_monthly(self):
        self.assertEqual(to_monthly(120000, "year"), 10000)
        self.assertIsNone(to_monthly(5000, None))

    def test_dedupe_key_ignores_company_suffix_and_brackets(self):
        self.assertEqual(dedupe_key("ACME ANALYTICS PTE. LTD.", "Senior Data Engineer"),
                         dedupe_key("Acme Analytics Pte Ltd", "Senior Data Engineer (Hybrid)"))


class SourceParserTests(unittest.TestCase):
    def test_mcf(self):
        jobs = list(mcf.fetch("data", max_pages=1,
                              http_get=fake_get({"/v2/jobs": load("mcf_jobs.json")})))
        self.assertEqual(len(jobs), 2)
        j = jobs[0]
        self.assertEqual(j.company, "ACME ANALYTICS PTE. LTD.")
        self.assertEqual(j.company_uen, "201912345A")
        self.assertEqual((j.salary_min_monthly_sgd, j.salary_max_monthly_sgd), (7000, 10000))
        self.assertEqual(j.skills_source, "tagged")
        self.assertIn("Apache Spark", j.skills)
        self.assertEqual(j.seniority, "Senior Executive")
        self.assertIn("Python & SQL", j.description)
        # Agency posting: the employer is hiringCompany, not the agency.
        self.assertEqual(jobs[1].company, "Lion City Logistics Pte Ltd")

    def test_mcf_falls_back_to_post_search(self):
        get = fake_get({"/v2/jobs": HttpError("x", 404)})
        posted = []

        def post(url, body, params=None, **kw):
            posted.append((url, body, params))
            return load("mcf_jobs.json")

        jobs = list(mcf.fetch("data", max_pages=1, http_get=get, http_post=post))
        self.assertEqual(len(jobs), 2)
        self.assertTrue(posted[0][0].endswith("/v2/search"))

    def test_adzuna(self):
        get = fake_get({"/sg/search/1": load("adzuna_search.json")})
        jobs = list(adzuna.fetch("data", max_pages=1, app_id="id", app_key="key", http_get=get))
        j = jobs[0]
        self.assertEqual(j.title, "Data Engineer (AWS)")       # <strong> stripped
        self.assertEqual(j.salary_interval, "year")
        self.assertEqual(j.salary_min_monthly_sgd, 7000)
        self.assertIn("Kafka", j.skills)
        self.assertTrue(jobs[1].salary_is_estimate)
        self.assertEqual(get.calls[0][1]["what"], "data")

    def test_adzuna_requires_keys(self):
        with self.assertRaises(RuntimeError):
            list(adzuna.fetch("x", app_id=None, app_key=None,
                              http_get=fake_get({})))

    def test_greenhouse_filters_singapore_and_reads_salary_text(self):
        get = fake_get({"greenhouse.io": load("greenhouse_jobs.json")})
        jobs = list(ats.fetch_greenhouse("examplepay", "ExamplePay", http_get=get))
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j.source_id, "examplepay:7000001")
        self.assertEqual((j.salary_min_monthly_sgd, j.salary_max_monthly_sgd), (9000, 13000))
        self.assertTrue({"Golang", "Kubernetes", "PostgreSQL", "Kafka"} <= set(j.skills))
        all_jobs = list(ats.fetch_greenhouse("examplepay", "ExamplePay",
                                             singapore_only=False, http_get=get))
        self.assertEqual(len(all_jobs), 2)

    def test_lever(self):
        get = fake_get({"lever.co": load("lever_postings.json")})
        jobs = list(ats.fetch_lever("examplemusic", "Example Music", http_get=get))
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j.salary_interval, "year")
        self.assertAlmostEqual(j.salary_min_monthly_sgd, 10000)
        self.assertIn("Figma", j.skills)
        self.assertTrue(j.posted_at.startswith("2025-12-06"))

    def test_ashby(self):
        get = fake_get({"ashbyhq.com": load("ashby_board.json")})
        jobs = list(ats.fetch_ashby("exampleai", "Example AI", http_get=get))
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j.employment_type, "Full Time")
        self.assertEqual((j.salary_min_monthly_sgd, j.salary_max_monthly_sgd), (15000, 20000))
        self.assertIn("LLM", j.skills)


class PipelineTests(unittest.TestCase):
    def test_store_dedupes_and_tracks_first_seen(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "t.db")
            mcf_jobs = list(mcf.fetch(max_pages=1,
                                      http_get=fake_get({"/v2/jobs": load("mcf_jobs.json")})))
            adz = list(adzuna.fetch(max_pages=1, app_id="i", app_key="k",
                                    http_get=fake_get({"search/1": load("adzuna_search.json")})))
            self.assertEqual(store.upsert_jobs(mcf_jobs, now="2026-12-01T00:00:00+00:00"), (2, 2))
            self.assertEqual(store.upsert_jobs(mcf_jobs, now="2026-12-02T00:00:00+00:00"), (2, 0))
            store.upsert_jobs(adz)
            row = store.conn.execute(
                "SELECT first_seen, last_seen FROM jobs WHERE source='mcf' LIMIT 1").fetchone()
            self.assertEqual(row["first_seen"], "2026-12-01T00:00:00+00:00")
            self.assertNotEqual(row["first_seen"], row["last_seen"])

            s = store.summary()
            self.assertEqual(s["total"], 4)
            # "Senior Data Engineer" (MCF) and "Data Engineer (AWS)" (Adzuna) differ by title,
            # so they stay separate; all four are unique.
            self.assertEqual(s["unique"], 4)
            skills = {r["skill"]: r["listings"] for r in store.top_skills(50)}
            self.assertEqual(skills["Python"], 2)
            # Predicted (estimated) Adzuna salary excluded by default.
            self.assertEqual(len(store.salary_midpoints()), 3)
            self.assertEqual(len(store.salary_midpoints(include_estimates=True)), 4)

            out = Path(d) / "out.csv"
            self.assertEqual(store.export_csv(out), 4)
            self.assertIn("Apache Spark", out.read_text(encoding="utf-8"))
            store.close()

    def test_build_app(self):
        from jobtracker.app import build
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "t.db")
            store.upsert_jobs(mcf.fetch(max_pages=1,
                                        http_get=fake_get({"/v2/jobs": load("mcf_jobs.json")})))
            gh = list(ats.fetch_greenhouse(
                "examplepay", "ExamplePay",
                http_get=fake_get({"greenhouse.io": load("greenhouse_jobs.json")})))
            store.upsert_jobs(gh)
            store.close()
            meta = build(Path(d) / "t.db", Path(d) / "app")
            jobs = json.loads((Path(d) / "app" / "jobs.json").read_text(encoding="utf-8"))
            links = json.loads((Path(d) / "app" / "links.json").read_text(encoding="utf-8"))
            for r, (sid, link) in zip(jobs, links):
                r[1], r[12] = sid, link
            self.assertEqual(meta["count"], 3)
            self.assertTrue((Path(d) / "app" / "index.html").exists())
            rec = next(r for r in jobs if r[0] == 0 and r[2] == "Senior Data Engineer")
            self.assertEqual((rec[4], rec[5]), (7000, 10000))
            self.assertEqual(meta["companies"][rec[3]], "Acme Analytics Pte. Ltd.")  # tidied caps
            # MCF link is stored without its prefix and job id; the page rebuilds it.
            self.assertEqual(meta["mcf_job_prefix"] + rec[12] + rec[1],
                             "https://www.mycareersfuture.gov.sg/job/information-technology/"
                             "senior-data-engineer-acme-analytics-a1b2c3d4e5f60718293a4b5c6d7e8f90")
            self.assertIn("Apache Spark", [meta["skills"][i] for i in rec[11]])

    def test_cli_report_runs(self):
        with tempfile.TemporaryDirectory() as d:
            db = str(Path(d) / "t.db")
            store = Store(db)
            store.upsert_jobs(mcf.fetch(max_pages=1,
                                        http_get=fake_get({"/v2/jobs": load("mcf_jobs.json")})))
            store.close()
            self.assertEqual(cli.main(["--db", db, "report", "--keyword", "engineer"]), 0)


if __name__ == "__main__":
    unittest.main()
