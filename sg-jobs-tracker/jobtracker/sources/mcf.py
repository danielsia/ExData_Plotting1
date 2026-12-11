"""MyCareersFuture (mycareersfuture.gov.sg), Singapore's government job portal.

There is no documented public API. The website reads JSON from api.mycareersfuture.gov.sg,
and third-party tools report `GET /v2/jobs?search=&limit=&page=`, which needs no key.
The parser reads fields defensively because that format is undocumented and can change.
If the GET endpoint is refused we fall back to `POST /v2/search`, which the web app uses.
Check MCF's terms of use before pulling at scale, and keep request rates low.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Iterator

from ..http import HttpError, get_json, post_json
from ..models import Job
from ..normalize import canonical_skill, fill_monthly_sgd, html_to_text, normalize_interval

BASE = "https://api.mycareersfuture.gov.sg/v2"
SITE = "https://www.mycareersfuture.gov.sg"


def _names(items: Any, key: str) -> list[str]:
    """[{key: 'x'}, ...] -> ['x', ...], tolerating strings and missing keys."""
    out = []
    for it in items or []:
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, dict) and it.get(key):
            out.append(str(it[key]))
    return out


def parse(r: dict) -> Job:
    meta = r.get("metadata") or {}
    uuid = r.get("uuid") or meta.get("jobPostId") or r.get("id")
    # When an agency posts for a client, hiringCompany is the actual employer.
    company_obj = r.get("hiringCompany") or r.get("postedCompany") or {}
    salary = r.get("salary") or {}
    sal_type = (salary.get("type") or {}).get("salaryType") if isinstance(salary.get("type"), dict) \
        else salary.get("type")
    if (meta.get("isHideSalary")):        # employer chose not to show pay; respect that
        salary = {}
    address = r.get("address") or {}
    regions = sorted({d.get("region") for d in address.get("districts") or []
                      if isinstance(d, dict) and d.get("region")})
    if address.get("isOverseas"):
        location = address.get("overseasCountry") or "Overseas"
    else:
        location = "Singapore" + (f" {address['postalCode']}" if address.get("postalCode") else "")

    job = Job(
        source="mcf",
        source_id=str(uuid),
        title=(r.get("title") or "").strip(),
        company=(company_obj.get("name") or "").strip(),
        company_uen=company_obj.get("uen"),
        url=meta.get("jobDetailsUrl") or f"{SITE}/job/{uuid}",
        location=location,
        description=html_to_text(r.get("description")),
        posted_at=meta.get("newPostingDate") or meta.get("originalPostingDate")
        or meta.get("createdAt"),
        employment_type=", ".join(_names(r.get("employmentTypes"), "employmentType")),
        seniority=", ".join(_names(r.get("positionLevels"), "position")),
        categories=_names(r.get("categories"), "category"),
        salary_min=salary.get("minimum"),
        salary_max=salary.get("maximum"),
        salary_currency="SGD" if (salary.get("minimum") or salary.get("maximum")) else None,
        salary_interval=normalize_interval(sal_type) or ("month" if salary else None),
        skills=sorted({canonical_skill(s) for s in _names(r.get("skills"), "skill")},
                      key=str.lower),
        skills_source="tagged",
        industry=(r.get("postedCompany") or {}).get("ssicDescription2020")
        or (r.get("postedCompany") or {}).get("ssicDescription") or "",
        region=", ".join(regions),
        min_years_experience=r.get("minimumYearsExperience"),
        vacancies=r.get("numberOfVacancies"),
        applications=meta.get("totalNumberJobApplication"),
        views=meta.get("totalNumberOfView"),
        raw_json=json.dumps(r, ensure_ascii=False),
    )
    fill_monthly_sgd(job)
    return job


def fetch(
    query: str | None = None,
    *,
    max_pages: int = 3,
    page_size: int = 100,
    http_get: Callable[..., Any] = get_json,
    http_post: Callable[..., Any] = post_json,
    progress: Callable[[int, int | None], None] | None = None,
) -> Iterator[Job]:
    """Yield listings page by page. max_pages=0 means every page (~870 for all of MCF)."""
    use_post = False
    page = -1
    while max_pages <= 0 or page + 1 < max_pages:
        page += 1
        if not use_post:
            try:
                data = http_get(f"{BASE}/jobs",
                                {"search": query, "limit": page_size, "page": page})
            except HttpError as e:
                if page == 0 and e.status and 400 <= e.status < 500:
                    use_post = True
                else:
                    raise
        if use_post:
            data = http_post(
                f"{BASE}/search",
                {"search": query or "", "sortBy": ["new_posting_date"]},
                {"limit": page_size, "page": page},
            )
        results = (data or {}).get("results") or []
        total = (data or {}).get("total")
        if progress:
            progress(page + 1, total)
        for r in results:
            if isinstance(r, dict) and (r.get("uuid") or (r.get("metadata") or {}).get("jobPostId")):
                yield parse(r)
        if len(results) < page_size or (total is not None and (page + 1) * page_size >= total):
            break
