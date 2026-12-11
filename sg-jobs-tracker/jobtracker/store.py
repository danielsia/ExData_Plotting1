"""SQLite storage. One row per (source, source_id); history kept via first_seen/last_seen."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .models import Job
from .normalize import dedupe_key, normalize_company

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    source                  TEXT NOT NULL,
    source_id               TEXT NOT NULL,
    title                   TEXT NOT NULL,
    company                 TEXT NOT NULL,
    company_norm            TEXT NOT NULL,
    company_uen             TEXT,
    url                     TEXT,
    location                TEXT,
    description             TEXT,
    posted_at               TEXT,
    employment_type         TEXT,
    seniority               TEXT,
    categories              TEXT,      -- JSON list
    salary_min              REAL,
    salary_max              REAL,
    salary_currency         TEXT,
    salary_interval         TEXT,
    salary_is_estimate      INTEGER NOT NULL DEFAULT 0,
    salary_min_monthly_sgd  REAL,
    salary_max_monthly_sgd  REAL,
    skills_source           TEXT,
    industry                TEXT,
    region                  TEXT,
    min_years_experience    INTEGER,
    vacancies               INTEGER,
    applications            INTEGER,
    views                   INTEGER,
    dedupe_key              TEXT NOT NULL,
    first_seen              TEXT NOT NULL,
    last_seen               TEXT NOT NULL,
    raw_json                TEXT,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS ix_jobs_dedupe ON jobs (dedupe_key);
CREATE INDEX IF NOT EXISTS ix_jobs_company ON jobs (company_norm);
CREATE INDEX IF NOT EXISTS ix_jobs_last_seen ON jobs (last_seen);

CREATE TABLE IF NOT EXISTS job_skills (
    source     TEXT NOT NULL,
    source_id  TEXT NOT NULL,
    skill      TEXT NOT NULL,
    PRIMARY KEY (source, source_id, skill),
    FOREIGN KEY (source, source_id) REFERENCES jobs (source, source_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_skills_skill ON job_skills (skill);

CREATE TABLE IF NOT EXISTS fetch_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    source      TEXT NOT NULL,
    query       TEXT,
    fetched     INTEGER NOT NULL DEFAULT 0,
    new         INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# Columns added after the first version; created on older databases at open.
_ADDED_COLUMNS = {
    "industry": "TEXT", "region": "TEXT", "min_years_experience": "INTEGER",
    "vacancies": "INTEGER", "applications": "INTEGER", "views": "INTEGER",
}


class Store:
    def __init__(self, path: str | Path = "jobs.db", keep_raw: bool = False):
        self.keep_raw = keep_raw
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(jobs)")}
        for col, typ in _ADDED_COLUMNS.items():
            if col not in have:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ writes

    def upsert_jobs(self, jobs: Iterable[Job], now: str | None = None) -> tuple[int, int]:
        """Insert or refresh jobs. Returns (seen, newly_inserted)."""
        now = now or utcnow()
        seen = new = 0
        with self.conn:
            for j in jobs:
                seen += 1
                exists = self.conn.execute(
                    "SELECT 1 FROM jobs WHERE source=? AND source_id=?",
                    (j.source, j.source_id),
                ).fetchone()
                if not exists:
                    new += 1
                self.conn.execute(
                    """
                    INSERT INTO jobs (source, source_id, title, company, company_norm,
                        company_uen, url, location, description, posted_at,
                        employment_type, seniority, categories, salary_min, salary_max,
                        salary_currency, salary_interval, salary_is_estimate,
                        salary_min_monthly_sgd, salary_max_monthly_sgd, skills_source,
                        industry, region, min_years_experience, vacancies, applications,
                        views, dedupe_key, first_seen, last_seen, raw_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT (source, source_id) DO UPDATE SET
                        title=excluded.title, company=excluded.company,
                        company_norm=excluded.company_norm, company_uen=excluded.company_uen,
                        url=excluded.url, location=excluded.location,
                        description=excluded.description, posted_at=excluded.posted_at,
                        employment_type=excluded.employment_type,
                        seniority=excluded.seniority, categories=excluded.categories,
                        salary_min=excluded.salary_min, salary_max=excluded.salary_max,
                        salary_currency=excluded.salary_currency,
                        salary_interval=excluded.salary_interval,
                        salary_is_estimate=excluded.salary_is_estimate,
                        salary_min_monthly_sgd=excluded.salary_min_monthly_sgd,
                        salary_max_monthly_sgd=excluded.salary_max_monthly_sgd,
                        skills_source=excluded.skills_source,
                        industry=excluded.industry, region=excluded.region,
                        min_years_experience=excluded.min_years_experience,
                        vacancies=excluded.vacancies, applications=excluded.applications,
                        views=excluded.views,
                        dedupe_key=excluded.dedupe_key,
                        last_seen=excluded.last_seen, raw_json=excluded.raw_json
                    """,
                    (
                        j.source, j.source_id, j.title, j.company,
                        normalize_company(j.company), j.company_uen, j.url, j.location,
                        j.description, j.posted_at, j.employment_type, j.seniority,
                        json.dumps(j.categories), j.salary_min, j.salary_max,
                        j.salary_currency, j.salary_interval, int(j.salary_is_estimate),
                        j.salary_min_monthly_sgd, j.salary_max_monthly_sgd,
                        j.skills_source, j.industry, j.region, j.min_years_experience,
                        j.vacancies, j.applications, j.views,
                        dedupe_key(j.company, j.title), now, now,
                        j.raw_json if self.keep_raw else None,
                    ),
                )
                self.conn.execute(
                    "DELETE FROM job_skills WHERE source=? AND source_id=?",
                    (j.source, j.source_id),
                )
                self.conn.executemany(
                    "INSERT OR IGNORE INTO job_skills (source, source_id, skill) VALUES (?,?,?)",
                    [(j.source, j.source_id, s) for s in j.skills],
                )
        return seen, new

    def log_run(self, source: str, query: str | None, fetched: int, new: int,
                error: str | None = None, started_at: str | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO fetch_runs (started_at, source, query, fetched, new, error) "
                "VALUES (?,?,?,?,?,?)",
                (started_at or utcnow(), source, query, fetched, new, error),
            )

    # ------------------------------------------------------------ reads

    def _active_clause(self, active_days: int | None) -> tuple[str, list]:
        """A listing counts as open if some fetch saw it in the last N days."""
        if not active_days:
            return "1=1", []
        cutoff = (datetime.now(timezone.utc) - timedelta(days=active_days)).isoformat()
        return "j.last_seen >= ?", [cutoff]

    def summary(self, active_days: int | None = None) -> dict:
        where, args = self._active_clause(active_days)
        c = self.conn
        total = c.execute(f"SELECT COUNT(*) FROM jobs j WHERE {where}", args).fetchone()[0]
        unique = c.execute(
            f"SELECT COUNT(DISTINCT dedupe_key) FROM jobs j WHERE {where}", args
        ).fetchone()[0]
        by_source = c.execute(
            f"""SELECT source, COUNT(*) n,
                       SUM(salary_min IS NOT NULL OR salary_max IS NOT NULL) with_salary
                FROM jobs j WHERE {where} GROUP BY source ORDER BY n DESC""",
            args,
        ).fetchall()
        return {"total": total, "unique": unique, "by_source": [dict(r) for r in by_source]}

    def top_skills(self, limit: int = 20, keyword: str | None = None,
                   active_days: int | None = None) -> list[dict]:
        where, args = self._active_clause(active_days)
        if keyword:
            where += " AND j.title LIKE ?"
            args.append(f"%{keyword}%")
        rows = self.conn.execute(
            f"""SELECT s.skill, COUNT(DISTINCT j.dedupe_key) AS listings
                FROM job_skills s JOIN jobs j USING (source, source_id)
                WHERE {where}
                GROUP BY LOWER(s.skill) ORDER BY listings DESC, s.skill LIMIT ?""",
            [*args, limit],
        ).fetchall()
        return [dict(r) for r in rows]

    def top_companies(self, limit: int = 20, active_days: int | None = None) -> list[dict]:
        where, args = self._active_clause(active_days)
        rows = self.conn.execute(
            f"""SELECT MIN(company) AS company, COUNT(DISTINCT dedupe_key) AS listings,
                       GROUP_CONCAT(DISTINCT source) AS sources
                FROM jobs j WHERE {where}
                GROUP BY company_norm ORDER BY listings DESC LIMIT ?""",
            [*args, limit],
        ).fetchall()
        return [dict(r) for r in rows]

    def salary_midpoints(self, keyword: str | None = None, include_estimates: bool = False,
                         active_days: int | None = None) -> list[float]:
        """Monthly-SGD midpoints, one per unique listing (dedupe_key)."""
        where, args = self._active_clause(active_days)
        if keyword:
            where += " AND j.title LIKE ?"
            args.append(f"%{keyword}%")
        if not include_estimates:
            where += " AND j.salary_is_estimate = 0"
        rows = self.conn.execute(
            f"""SELECT dedupe_key,
                       AVG((COALESCE(salary_min_monthly_sgd, salary_max_monthly_sgd) +
                            COALESCE(salary_max_monthly_sgd, salary_min_monthly_sgd)) / 2.0) AS mid
                FROM jobs j
                WHERE {where} AND (salary_min_monthly_sgd IS NOT NULL
                                   OR salary_max_monthly_sgd IS NOT NULL)
                GROUP BY dedupe_key""",
            args,
        ).fetchall()
        return sorted(r["mid"] for r in rows if r["mid"] is not None)

    def new_since(self, days: int = 7, limit: int = 20) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = self.conn.execute(
            """SELECT source, title, company, salary_min_monthly_sgd, salary_max_monthly_sgd,
                      first_seen, url
               FROM jobs WHERE first_seen >= ? ORDER BY first_seen DESC LIMIT ?""",
            (cutoff, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def export_csv(self, path: str | Path) -> int:
        rows = self.conn.execute(
            """SELECT j.source, j.source_id, j.title, j.company, j.company_uen, j.location,
                      j.employment_type, j.seniority, j.categories, j.posted_at,
                      j.salary_min, j.salary_max, j.salary_currency, j.salary_interval,
                      j.salary_is_estimate, j.salary_min_monthly_sgd,
                      j.salary_max_monthly_sgd, j.skills_source,
                      (SELECT GROUP_CONCAT(skill, '; ') FROM job_skills s
                        WHERE s.source=j.source AND s.source_id=j.source_id) AS skills,
                      j.url, j.dedupe_key, j.first_seen, j.last_seen
               FROM jobs j ORDER BY j.last_seen DESC, j.company"""
        ).fetchall()
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if rows:
                w.writerow(rows[0].keys())
            for r in rows:
                w.writerow(list(r))
        return len(rows)
