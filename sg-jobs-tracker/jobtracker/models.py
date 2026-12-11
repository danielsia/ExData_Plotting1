"""The one normalized shape every source is converted into."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Job:
    source: str                      # "mcf", "adzuna", "greenhouse", "lever", "ashby"
    source_id: str                   # id unique within the source
    title: str
    company: str
    url: str = ""
    location: str = ""
    description: str = ""            # plain text, HTML stripped
    posted_at: str | None = None     # ISO 8601 date or datetime (UTC where known)
    employment_type: str = ""        # "Full Time", "Contract", ...
    seniority: str = ""              # "Senior Executive", "Manager", ...
    categories: list[str] = field(default_factory=list)

    # Salary exactly as the source gave it...
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_interval: str | None = None   # "month", "year", "hour", "day", "week"
    salary_is_estimate: bool = False     # e.g. Adzuna's predicted salaries
    # ...and converted to monthly SGD when the currency is SGD (see normalize.py).
    salary_min_monthly_sgd: float | None = None
    salary_max_monthly_sgd: float | None = None

    # Skills tagged by the source (MCF) or extracted from the description.
    skills: list[str] = field(default_factory=list)
    skills_source: str = ""              # "tagged" or "extracted"

    company_uen: str | None = None       # Singapore business registration no. (MCF only)
    industry: str = ""                   # employer's industry (MCF: SSIC description)
    region: str = ""                     # MCF district region: Central, East, Islandwide, ...
    min_years_experience: int | None = None
    vacancies: int | None = None
    applications: int | None = None      # MCF only: applicants so far
    views: int | None = None             # MCF only: listing views so far
    raw_json: str | None = None          # original record, for re-parsing later
