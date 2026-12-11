"""Company career pages hosted on recruiting platforms (ATS) that publish public JSON.

These are official, read-only, keyless endpoints that companies expose for their own job pages:
  Greenhouse  GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
  Lever       GET https://api.lever.co/v0/postings/{site}?mode=json
  Ashby       GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true

Each feed is a company's full list of openings worldwide, so we keep the Singapore ones
(turn that off with singapore_only=False). The company slug is the last part of its job
board URL, e.g. job-boards.greenhouse.io/<token>, jobs.lever.co/<site>, jobs.ashbyhq.com/<board>.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Iterator

from ..http import get_json
from ..models import Job
from ..normalize import (
    epoch_ms_to_iso,
    extract_skills,
    fill_monthly_sgd,
    html_to_text,
    is_singapore,
    normalize_interval,
    salary_from_text,
    strip_boilerplate,
)


def _finish(job: Job, skill_text: str | None = None) -> Job:
    """Shared post-processing: skills from text, salary from text if none given."""
    text = job.description if skill_text is None else skill_text
    job.skills = extract_skills(f"{job.title}\n{text}")
    job.skills_source = "extracted"
    if job.salary_min == 0:
        job.salary_min = None
    if job.salary_min is None and job.salary_max is None:
        lo, hi, interval = salary_from_text(job.description)
        if lo is not None:
            job.salary_min, job.salary_max = lo, hi
            job.salary_currency, job.salary_interval = "SGD", interval
    fill_monthly_sgd(job)
    return job


# ------------------------------------------------------------------ Greenhouse

def parse_greenhouse(r: dict, token: str, company: str) -> Job:
    offices = r.get("offices") or []
    office_txt = "; ".join(
        " ".join(x for x in (o.get("name"), o.get("location")) if x) for o in offices
    )
    loc = (r.get("location") or {}).get("name") or ""
    if office_txt and not is_singapore(loc) and is_singapore(office_txt):
        loc = f"{loc} · {office_txt}" if loc else office_txt   # e.g. "Hybrid · Singapore"
    return _finish(Job(
        source="greenhouse",
        source_id=f"{token}:{r.get('id')}",
        title=(r.get("title") or "").strip(),
        company=r.get("company_name") or company,
        url=r.get("absolute_url") or "",
        location=loc,
        description=html_to_text(r.get("content")),
        posted_at=r.get("first_published") or r.get("updated_at"),
        categories=[d["name"] for d in r.get("departments") or [] if d.get("name")],
        raw_json=json.dumps(r, ensure_ascii=False),
    ))


def _greenhouse_is_sg(r: dict) -> bool:
    offices = r.get("offices") or []
    return is_singapore(
        (r.get("location") or {}).get("name"),
        *[o.get("name") for o in offices],
        *[o.get("location") for o in offices],
    )


def fetch_greenhouse(token: str, company: str, *, singapore_only: bool = True,
                     http_get: Callable[..., Any] = get_json) -> Iterator[Job]:
    data = http_get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
                    {"content": "true"})
    for r in (data or {}).get("jobs") or []:
        if not singapore_only or _greenhouse_is_sg(r):
            yield parse_greenhouse(r, token, company)


# ------------------------------------------------------------------ Lever

def parse_lever(r: dict, site: str, company: str) -> Job:
    cats = r.get("categories") or {}
    locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
    parts = [r.get("descriptionPlain") or html_to_text(r.get("description"))]
    for lst in r.get("lists") or []:
        parts.append(lst.get("text") or "")
        parts.append(html_to_text(lst.get("content")))
    parts.append(r.get("additionalPlain") or html_to_text(r.get("additional")))
    sal = r.get("salaryRange") or {}
    job = Job(
        source="lever",
        source_id=f"{site}:{r.get('id')}",
        title=(r.get("text") or "").strip(),
        company=company,
        url=r.get("hostedUrl") or "",
        location="; ".join(locs),
        description="\n".join(p for p in parts if p).strip(),
        posted_at=epoch_ms_to_iso(r.get("createdAt")),
        employment_type=cats.get("commitment") or "",
        categories=[c for c in (cats.get("department"), cats.get("team")) if c],
        salary_min=sal.get("min"),
        salary_max=sal.get("max"),
        salary_currency=sal.get("currency") if sal else None,
        salary_interval=normalize_interval(sal.get("interval")) if sal else None,
        raw_json=json.dumps(r, ensure_ascii=False),
    )
    return _finish(job)


def _lever_is_sg(r: dict) -> bool:
    cats = r.get("categories") or {}
    return (str(r.get("country") or "").upper() == "SG") or is_singapore(
        cats.get("location"), *(cats.get("allLocations") or [])
    )


def fetch_lever(site: str, company: str, *, singapore_only: bool = True,
                http_get: Callable[..., Any] = get_json) -> Iterator[Job]:
    data = http_get(f"https://api.lever.co/v0/postings/{site}", {"mode": "json"})
    for r in data or []:
        if not singapore_only or _lever_is_sg(r):
            yield parse_lever(r, site, company)


# ------------------------------------------------------------------ Ashby

_ASHBY_EMP = {"FullTime": "Full Time", "PartTime": "Part Time", "Contract": "Contract",
              "Intern": "Internship", "Temporary": "Temporary"}


def _ashby_locations(r: dict) -> list[str]:
    locs = [r.get("location")]
    for s in r.get("secondaryLocations") or []:
        locs.append(s.get("location") if isinstance(s, dict) else s)
    pa = ((r.get("address") or {}).get("postalAddress") or {})
    locs.append(pa.get("addressCountry"))
    return [x for x in locs if x]


def parse_ashby(r: dict, board: str, company: str) -> Job:
    salary = None
    for comp in ((r.get("compensation") or {}).get("summaryComponents") or []):
        if comp.get("compensationType") == "Salary":
            salary = comp
            break
    job = Job(
        source="ashby",
        source_id=f"{board}:{r.get('id') or r.get('jobUrl')}",
        title=(r.get("title") or "").strip(),
        company=company,
        url=r.get("jobUrl") or r.get("applyUrl") or "",
        location="; ".join(dict.fromkeys(_ashby_locations(r))),
        description=r.get("descriptionPlain") or html_to_text(r.get("descriptionHtml")),
        posted_at=r.get("publishedAt"),
        employment_type=_ASHBY_EMP.get(r.get("employmentType") or "", r.get("employmentType") or ""),
        categories=[c for c in (r.get("department"), r.get("team")) if c],
        salary_min=(salary or {}).get("minValue"),
        salary_max=(salary or {}).get("maxValue"),
        salary_currency=(salary or {}).get("currencyCode"),
        salary_interval=normalize_interval((salary or {}).get("interval")),
        raw_json=json.dumps(r, ensure_ascii=False),
    )
    return _finish(job)


def fetch_ashby(board: str, company: str, *, singapore_only: bool = True,
                http_get: Callable[..., Any] = get_json) -> Iterator[Job]:
    data = http_get(f"https://api.ashbyhq.com/posting-api/job-board/{board}",
                    {"includeCompensation": "true"})
    for r in (data or {}).get("jobs") or []:
        if r.get("isListed") is False:
            continue
        if not singapore_only or is_singapore(*_ashby_locations(r)):
            yield parse_ashby(r, board, company)


def _without_boilerplate(jobs: Iterator[Job]) -> Iterator[Job]:
    """Re-extract each board's skills after removing text shared across its listings."""
    jobs = list(jobs)
    for job, text in zip(jobs, strip_boilerplate([j.description for j in jobs])):
        job.skills = extract_skills(f"{job.title}\n{text}")
        yield job


def _board(fetcher):
    def run(slug: str, company: str, **kw) -> Iterator[Job]:
        return _without_boilerplate(fetcher(slug, company, **kw))
    run.__name__ = fetcher.__name__
    return run


FETCHERS = {"greenhouse": _board(fetch_greenhouse), "lever": _board(fetch_lever),
            "ashby": _board(fetch_ashby)}
