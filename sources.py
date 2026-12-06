"""Pengambil loker dari tiap sumber.

Tiap fungsi `fetch_*` mengembalikan list[Job]. Kalau sumbernya error
(diblokir, format berubah, dll.) fungsi akan raise SourceError supaya
radar bisa ngitung kegagalan dan ngasih peringatan.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

TIMEOUT = 20
HEADERS = {
    "User-Agent": "loker-radar/1.0 (+personal job alert)",
    "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
}


class SourceError(Exception):
    pass


# Error sebagian per sumber (sebagian query gagal tapi sisanya berhasil).
# Diisi fetcher, dibaca & dikosongkan radar.py tiap run.
PARTIAL_ERRORS: dict[str, str] = {}
# Info diagnosa per query (jumlah hasil, urutan tanggal). Diisi fetcher.
QUERY_DIAG: dict[str, dict] = {}


@dataclass
class Job:
    source: str
    id: str
    title: str
    company: str
    location: str
    url: str
    posted: str = ""  # ISO date/time kalau tersedia
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"


def _get(session: requests.Session, url: str, **kw) -> requests.Response:
    try:
        r = session.get(url, headers=HEADERS, timeout=TIMEOUT, **kw)
    except requests.RequestException as e:
        raise SourceError(f"request gagal: {e}") from e
    if r.status_code != 200:
        raise SourceError(f"HTTP {r.status_code} dari {url[:80]}")
    return r


def _pause(seconds: float = 1.0):
    # Jeda antar request biar sopan & gak kena rate limit.
    time.sleep(random.uniform(seconds * 0.8, seconds * 1.6))


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ------------------------------------------------------------------ LinkedIn
LINKEDIN_URL = (
    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    "?keywords={kw}&location={loc}&f_E=1&f_TPR=r{secs}&sortBy=DD&start=0"
)


def parse_linkedin(html: str) -> list[Job]:
    soup = BeautifulSoup(html, "html.parser")
    jobs = []
    for card in soup.select("li"):
        root = card.select_one("[data-entity-urn]")
        link = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
        title = card.select_one(".base-search-card__title")
        if not (link and title):
            continue
        urn = root.get("data-entity-urn", "") if root else ""
        m = re.search(r"(\d{6,})", urn) or re.search(r"-(\d{6,})", link.get("href", ""))
        if not m:
            continue
        job_id = m.group(1)
        company = card.select_one(".base-search-card__subtitle")
        loc = card.select_one(".job-search-card__location")
        t = card.select_one("time")
        jobs.append(
            Job(
                source="LinkedIn",
                id=job_id,
                title=title.get_text(" ", strip=True),
                company=company.get_text(" ", strip=True) if company else "",
                location=loc.get_text(" ", strip=True) if loc else "",
                url=f"https://www.linkedin.com/jobs/view/{job_id}/",
                posted=t.get("datetime", "") if t else "",
            )
        )
    return jobs


def fetch_linkedin(session: requests.Session, cfg: dict) -> list[Job]:
    jobs: list[Job] = []
    errors = []
    queries = list(cfg.get("queries", []))
    per_check = int(cfg.get("queries_per_check", 0) or len(queries) or 1)
    if queries and per_check < len(queries):
        # Gantian: tiap cek cuma sebagian query, berputar berdasarkan waktu.
        slot = int(time.time() // max(60, int(cfg.get("min_interval_seconds", 600))))
        start = (slot * per_check) % len(queries)
        queries = (queries + queries)[start:start + per_check]
    for q in queries:
        url = LINKEDIN_URL.format(
            kw=quote(q),
            loc=quote(cfg.get("location", "Indonesia")),
            secs=int(cfg.get("posted_within_seconds", 86400)),
        )
        try:
            jobs += parse_linkedin(_get(session, url).text)
        except SourceError as e:
            errors.append(str(e))
            if "HTTP 429" in str(e):
                break  # lagi dibatesin: berhenti, coba lagi di cek berikutnya
        _pause(float(cfg.get("pause_seconds", 1)))
    if errors and not jobs:
        raise SourceError("; ".join(errors[:2]))
    if errors:
        PARTIAL_ERRORS["linkedin"] = f"{len(errors)} query gagal: {errors[0]}"
    return jobs


# ----------------------------------------------------------------- JobStreet
JOBSTREET_URL = (
    "https://id.jobstreet.com/api/jobsearch/v5/search"
    "?siteKey=ID-Main&sourcesystem=houston&locale=id-ID"
    "&keywords={kw}&sortmode=ListedDate&page=1&pageSize=50"
)


def parse_jobstreet(data: dict) -> list[Job]:
    if not isinstance(data, dict) or "data" not in data:
        raise SourceError("format JobStreet berubah (gak ada field 'data')")
    jobs = []
    for it in data["data"] or []:
        job_id = str(it.get("id", "")).strip()
        title = (it.get("title") or "").strip()
        if not (job_id and title):
            continue
        company = it.get("companyName") or (it.get("advertiser") or {}).get("description") or ""
        locs = it.get("locations") or []
        loc = ""
        if locs and isinstance(locs[0], dict):
            loc = locs[0].get("label") or ""
        loc = loc or it.get("location") or ""
        jobs.append(
            Job(
                source="JobStreet",
                id=job_id,
                title=title,
                company=company.strip(),
                location=loc,
                url=f"https://id.jobstreet.com/id/job/{job_id}",
                posted=it.get("listingDate") or "",
            )
        )
    return jobs


def fetch_jobstreet(session: requests.Session, cfg: dict) -> list[Job]:
    jobs: list[Job] = []
    for q in cfg.get("queries", []):
        r = _get(session, JOBSTREET_URL.format(kw=quote(q)))
        try:
            data = r.json()
        except ValueError as e:
            raise SourceError("JobStreet gak balikin JSON") from e
        jobs += parse_jobstreet(data)
        _pause()
    return jobs


# ------------------------------------------------------------------- Kalibrr
KALIBRR_URL = (
    "https://www.kalibrr.com/kjs/job_board/search"
    "?limit={limit}&offset={offset}&text={kw}&country=Indonesia&sort=Freshness"
)


def parse_kalibrr(data: dict) -> list[Job]:
    if not isinstance(data, dict) or "jobs" not in data:
        raise SourceError("format Kalibrr berubah (gak ada field 'jobs')")
    jobs = []
    for it in data["jobs"] or []:
        job_id = str(it.get("id", "")).strip()
        title = (it.get("name") or "").strip()
        if not (job_id and title):
            continue
        comp = it.get("company") or {}
        company = it.get("company_name") or comp.get("name") or ""
        code = comp.get("code") or ""
        addr = ((it.get("google_location") or {}).get("address_components") or {})
        loc = ", ".join(x for x in [addr.get("city"), addr.get("region")] if x)
        if code:
            url = f"https://www.kalibrr.com/c/{code}/jobs/{job_id}/{_slug(title)}"
        else:
            url = f"https://www.kalibrr.com/job-board/te/{quote(title)}"
        jobs.append(
            Job(
                source="Kalibrr",
                id=job_id,
                title=title,
                company=company.strip(),
                location=loc,
                url=url,
                posted=it.get("activation_date") or it.get("created_at") or "",
                extra={"desc": _html_text(it.get("description"), it.get("qualifications"))},
            )
        )
    return jobs


def _html_text(*parts) -> str:
    """Gabung field deskripsi (bisa HTML) jadi teks polos, dipotong biar ringan."""
    text = " ".join(BeautifulSoup(p, "html.parser").get_text(" ") for p in parts if isinstance(p, str))
    return re.sub(r"\s+", " ", text).strip()[:6000]


def fetch_kalibrr(session: requests.Session, cfg: dict) -> list[Job]:
    # Kalibrr gak ngurutin dari yang terbaru, jadi semua halaman diambil
    # biar loker yang baru tayang gak kelewat.
    limit = 50
    max_pages = int(cfg.get("max_pages", 10))
    jobs: list[Job] = []
    for q in cfg.get("queries", []):
        got: list[Job] = []
        total = None
        for page in range(max_pages):
            r = _get(session, KALIBRR_URL.format(kw=quote(q), limit=limit, offset=page * limit))
            try:
                data = r.json()
            except ValueError as e:
                raise SourceError("Kalibrr gak balikin JSON") from e
            batch = parse_kalibrr(data)
            got += batch
            total = data.get("count") if isinstance(data, dict) else None
            _pause()
            if len(batch) < limit or (isinstance(total, int) and len(got) >= total):
                break
        dates = sorted(j.posted for j in got if j.posted)
        QUERY_DIAG[f"kalibrr:{q}"] = {
            "n": len(got),
            "count": total,
            "pages": page + 1,
            "newest": dates[-1] if dates else "",
        }
        jobs += got
    return jobs


# ------------------------------------------- Halaman karier perusahaan (ATS)
def parse_greenhouse(data: dict, name: str) -> list[Job]:
    return [
        Job(
            source=f"Greenhouse/{name}",
            id=str(j["id"]),
            title=j.get("title", ""),
            company=name,
            location=(j.get("location") or {}).get("name", ""),
            url=j.get("absolute_url", ""),
            posted=j.get("updated_at", ""),
        )
        for j in data.get("jobs", [])
    ]


def parse_lever(data: list, name: str) -> list[Job]:
    return [
        Job(
            source=f"Lever/{name}",
            id=str(j["id"]),
            title=j.get("text", ""),
            company=name,
            location=(j.get("categories") or {}).get("location", "") or "",
            url=j.get("hostedUrl", ""),
            posted=str(j.get("createdAt", "")),
        )
        for j in data
    ]


def parse_ashby(data: dict, name: str) -> list[Job]:
    return [
        Job(
            source=f"Ashby/{name}",
            id=str(j.get("id") or j.get("jobUrl")),
            title=j.get("title", ""),
            company=name,
            location=j.get("location", "") or "",
            url=j.get("jobUrl", ""),
            posted=j.get("publishedAt", "") or "",
        )
        for j in data.get("jobs", [])
    ]


ATS = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{n}/jobs", parse_greenhouse),
    "lever": ("https://api.lever.co/v0/postings/{n}?mode=json", parse_lever),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{n}", parse_ashby),
}


def fetch_company_boards(session: requests.Session, cfg: dict) -> list[Job]:
    jobs: list[Job] = []
    errors = []
    for b in cfg.get("boards") or []:
        platform = str(b.get("platform", "")).lower()
        name = str(b.get("name", ""))
        if platform not in ATS or not name:
            errors.append(f"board gak valid: {b}")
            continue
        url, parser = ATS[platform]
        try:
            jobs += parser(_get(session, url.format(n=quote(name))).json(), name)
        except (SourceError, ValueError, KeyError, TypeError) as e:
            errors.append(f"{platform}/{name}: {e}")
    if errors and not jobs:
        raise SourceError("; ".join(errors[:3]))
    return jobs


FETCHERS = {
    "linkedin": fetch_linkedin,
    "jobstreet": fetch_jobstreet,
    "kalibrr": fetch_kalibrr,
    "company_boards": fetch_company_boards,
}
