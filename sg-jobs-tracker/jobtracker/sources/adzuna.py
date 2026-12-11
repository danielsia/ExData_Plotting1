"""Adzuna job search API (developer.adzuna.com): official, needs a free app_id/app_key.

Endpoint: GET https://api.adzuna.com/v1/api/jobs/{country}/search/{page}
I couldn't confirm "sg" on Adzuna's official country list (only a third-party
source lists it). The first request will tell you: an unsupported country fails.

Notes:
* `description` is a short snippet (a few hundred chars), so extracted skills are partial.
* `salary_is_predicted == "1"` means Adzuna estimated the salary, not the employer.
  Those rows are stored with salary_is_estimate=1 and left out of salary stats by default.
* Adzuna generally gives annual figures. Values that look monthly (under 30k SGD)
  are treated as monthly as a safety net.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Iterator

from ..http import get_json
from ..models import Job
from ..normalize import extract_skills, fill_monthly_sgd, html_to_text

BASE = "https://api.adzuna.com/v1/api/jobs"

_CONTRACT = {"permanent": "Permanent", "contract": "Contract"}
_TIME = {"full_time": "Full Time", "part_time": "Part Time"}


def parse(r: dict, currency: str = "SGD") -> Job:
    smin, smax = r.get("salary_min"), r.get("salary_max")
    ref = smax or smin
    interval = None
    if ref:
        interval = "month" if float(ref) < 30_000 else "year"
    title = html_to_text(r.get("title"))
    desc = html_to_text(r.get("description"))
    emp = ", ".join(x for x in (_TIME.get(r.get("contract_time") or ""),
                                _CONTRACT.get(r.get("contract_type") or "")) if x)
    job = Job(
        source="adzuna",
        source_id=str(r.get("id")),
        title=title,
        company=((r.get("company") or {}).get("display_name") or "").strip(),
        url=r.get("redirect_url") or "",
        location=(r.get("location") or {}).get("display_name") or "",
        description=desc,
        posted_at=r.get("created"),
        employment_type=emp,
        categories=[c for c in [(r.get("category") or {}).get("label")] if c],
        salary_min=float(smin) if smin else None,
        salary_max=float(smax) if smax else None,
        salary_currency=currency if ref else None,
        salary_interval=interval,
        salary_is_estimate=str(r.get("salary_is_predicted", "0")) == "1",
        skills=extract_skills(f"{title}\n{desc}"),
        skills_source="extracted",
        raw_json=json.dumps(r, ensure_ascii=False),
    )
    fill_monthly_sgd(job)
    return job


def fetch(
    query: str | None = None,
    *,
    country: str = "sg",
    max_pages: int = 3,
    page_size: int = 50,
    max_days_old: int | None = 30,
    app_id: str | None = None,
    app_key: str | None = None,
    http_get: Callable[..., Any] = get_json,
) -> Iterator[Job]:
    app_id = app_id or os.environ.get("ADZUNA_APP_ID")
    app_key = app_key or os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        raise RuntimeError(
            "Adzuna needs ADZUNA_APP_ID and ADZUNA_APP_KEY (free at developer.adzuna.com)."
        )
    for page in range(1, max_pages + 1):
        data = http_get(
            f"{BASE}/{country}/search/{page}",
            {
                "app_id": app_id,
                "app_key": app_key,
                "results_per_page": page_size,
                "what": query,
                "max_days_old": max_days_old,
                "sort_by": "date",
                "content-type": "application/json",
            },
        )
        results = (data or {}).get("results") or []
        for r in results:
            if r.get("id") is not None:
                yield parse(r)
        if len(results) < page_size:
            break
