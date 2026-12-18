import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import job_alerts as ja  # noqa: E402

TODAY = dt.date(2026, 12, 16)
TARGET = (
    "Data Scientist working on product analytics: define product metrics, design and analyse A/B tests, "
    "experimentation and causal inference, build dashboards in SQL and Python, partner with product managers "
    "and engineers, and communicate insights to leadership at a large consumer internet company."
)


def job(i, title, desc, loc="Singapore", posted=TODAY):
    return ja.Job("test", str(i), title, f"Co{i}", loc, f"https://x/{i}", desc, posted)


class HelperTests(unittest.TestCase):
    def test_strip_html_handles_double_escaped_markup(self):
        self.assertEqual(ja.strip_html("&lt;p&gt;Hello &amp;amp; bye&lt;/p&gt;"), "Hello & bye")

    def test_parse_date_variants(self):
        self.assertEqual(ja.parse_date("2026-12-15T17:31:45-05:00"), dt.date(2026, 12, 15))
        self.assertEqual(ja.parse_date(1786469891368), dt.date(2026, 8, 11))
        self.assertIsNone(ja.parse_date("garbage"))
        self.assertIsNone(ja.parse_date(None))

    def test_filters(self):
        f = {"locations": ["singapore", "remote"], "exclude_title_keywords": ["intern"],
             "require_any_title_keywords": ["data"], "max_age_days": 30}
        self.assertTrue(ja.passes_filters(job(1, "Data Scientist", ""), f, TODAY))
        self.assertFalse(ja.passes_filters(job(2, "Data Science Intern", ""), f, TODAY))
        self.assertFalse(ja.passes_filters(job(3, "Data Scientist", "", loc="London"), f, TODAY))
        self.assertFalse(ja.passes_filters(job(4, "Sales Manager", ""), f, TODAY))
        old = job(5, "Data Scientist", "", posted=TODAY - dt.timedelta(days=45))
        self.assertFalse(ja.passes_filters(old, f, TODAY))

    def test_title_keywords_match_whole_words(self):
        f = {"exclude_title_keywords": ["intern"], "require_any_title_keywords": ["program"]}
        self.assertTrue(ja.passes_filters(job(1, "International Programmes Manager", ""), f, TODAY))
        self.assertFalse(ja.passes_filters(job(2, "Programs Intern", ""), f, TODAY))

    def test_salary_formatting(self):
        self.assertEqual(ja._salary("SGD", 8000, 9000, "Monthly"), "SGD 8,000–9,000 Monthly")
        self.assertEqual(ja._salary("SGD", None, 9000, "Monthly"), "SGD 9,000 Monthly")
        self.assertEqual(ja._salary("SGD", None, None, "Monthly"), "")


class ScorerTests(unittest.TestCase):
    def test_similar_job_outranks_unrelated(self):
        similar = job(1, "Product Data Scientist", "Own product metrics, run A/B tests and experimentation, "
                      "SQL and Python dashboards, partner with product managers on causal inference.")
        unrelated = job(2, "Account Executive", "Sell enterprise software, manage pipeline, hit quota, "
                        "negotiate contracts with customers.")
        scorer = ja.Scorer("Data Scientist, Product Analytics", TARGET,
                           [f"{j.title} {j.description}" for j in (similar, unrelated)])
        s1, terms = scorer.score(similar)
        s2, _ = scorer.score(unrelated)
        self.assertGreater(s1, s2)
        self.assertTrue(terms)

    def test_key_phrases_raise_score_and_are_reported_first(self):
        a = job(1, "Policy Programs Manager", "Lead our AI literacy programmes with governments across APAC.")
        b = job(2, "Policy Programs Manager", "Lead our programmes with partners.")
        corpus = [f"{j.title} {j.description}" for j in (a, b)]
        scorer = ja.Scorer("Policy Programs Manager", TARGET, corpus, {"ai literacy": 3, "apac": 1})
        sa, terms = scorer.score(a)
        sb, _ = scorer.score(b)
        self.assertGreater(sa, sb)
        self.assertEqual(terms[:2], ["ai literacy", "apac"])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "target.txt").write_text("# comment line\n" + TARGET)
        self.cfg = {"target": {"title": "Data Scientist, Product Analytics", "description_file": "target.txt"},
                    "sources": {}, "filters": {}, "min_score": 5, "max_results": 10}
        self.jobs = [
            job(1, "Data Scientist, Product", TARGET),
            job(2, "Data Scientist, Product", TARGET),  # same title, different company: both kept
            job(3, "Account Executive", "Sell software and manage a sales pipeline to hit quota every quarter."),
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, **kw):
        with mock.patch.object(ja, "fetch_all", return_value=([ja.Job(**vars(j)) for j in self.jobs], [])):
            return ja.run(self.cfg, self.base, today=TODAY, **kw)

    def test_state_suppresses_repeats(self):
        md, first = self._run()
        self.assertEqual({j.id for j in first}, {"1", "2"})
        self.assertIn("Data Scientist, Product", md)
        _, second = self._run()
        self.assertEqual(second, [])
        state = json.loads((self.base / "seen_jobs.json").read_text())
        self.assertEqual(set(state), {"test:1", "test:2"})

    def test_posted_yesterday_keeps_only_yesterdays_listings(self):
        self.jobs[0].posted = TODAY - dt.timedelta(days=1)
        md, new = self._run(use_state=False, posted_yesterday=True)
        self.assertEqual([j.id for j in new], ["1"])
        self.assertIn("posted on 2026-12-15", md)

    def test_no_state_mode_leaves_no_file(self):
        self._run(use_state=False)
        self.assertFalse((self.base / "seen_jobs.json").exists())

    def test_unconfigured_target_exits_with_message(self):
        self.cfg["target"]["title"] = ""
        with self.assertRaises(SystemExit) as ctx:
            self._run()
        self.assertIn("not set up", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
