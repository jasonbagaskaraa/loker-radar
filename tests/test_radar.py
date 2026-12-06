import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import radar  # noqa: E402
import sources  # noqa: E402
from sources import Job  # noqa: E402

LINKEDIN_HTML = """
<li>
  <div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4012345678">
    <a class="base-card__full-link" href="https://id.linkedin.com/jobs/view/software-engineer-intern-at-acme-4012345678?trk=x"></a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">  Software Engineer Intern </h3>
      <h4 class="base-search-card__subtitle"><a>PT Acme Teknologi</a></h4>
      <span class="job-search-card__location">Jakarta, Indonesia</span>
      <time class="job-search-card__listdate--new" datetime="2026-12-04">1 hour ago</time>
    </div>
  </div>
</li>
<li>
  <div class="base-card" data-entity-urn="urn:li:jobPosting:4099999999">
    <a class="base-card__full-link" href="https://id.linkedin.com/jobs/view/x-4099999999"></a>
    <h3 class="base-search-card__title">Senior Data Engineer</h3>
    <h4 class="base-search-card__subtitle">Foo</h4>
  </div>
</li>
"""

JOBSTREET_JSON = {
    "data": [
        {
            "id": "80001234",
            "title": "Data Analyst Intern",
            "advertiser": {"description": "PT Data Nusantara"},
            "locations": [{"label": "Bandung, Jawa Barat"}],
            "listingDate": "2026-12-04T02:15:00Z",
        },
        {"id": "80001235", "title": "Magang Admin Gudang", "companyName": "CV Maju"},
        {"title": "no id -> skipped"},
    ]
}

KALIBRR_JSON = {
    "jobs": [
        {
            "id": 271828,
            "name": "Backend Developer Internship",
            "company": {"code": "kodeku", "name": "Kodeku"},
            "google_location": {"address_components": {"city": "Surabaya", "region": "Jawa Timur"}},
            "activation_date": "2026-12-04T01:00:00+00:00",
        }
    ]
}


def test_parse_linkedin():
    jobs = sources.parse_linkedin(LINKEDIN_HTML)
    assert len(jobs) == 2
    j = jobs[0]
    assert (j.id, j.title, j.company, j.location) == (
        "4012345678", "Software Engineer Intern", "PT Acme Teknologi", "Jakarta, Indonesia")
    assert j.url == "https://www.linkedin.com/jobs/view/4012345678/"


def test_parse_jobstreet():
    jobs = sources.parse_jobstreet(JOBSTREET_JSON)
    assert [j.id for j in jobs] == ["80001234", "80001235"]
    assert jobs[0].company == "PT Data Nusantara"
    assert jobs[0].location == "Bandung, Jawa Barat"
    assert jobs[1].company == "CV Maju"
    with pytest.raises(sources.SourceError):
        sources.parse_jobstreet({"error": "blocked"})


def test_parse_kalibrr():
    (j,) = sources.parse_kalibrr(KALIBRR_JSON)
    assert j.url == "https://www.kalibrr.com/c/kodeku/jobs/271828/backend-developer-internship"
    assert j.location == "Surabaya, Jawa Timur"
    with pytest.raises(sources.SourceError):
        sources.parse_kalibrr({})


def test_parse_ats():
    gh = sources.parse_greenhouse({"jobs": [{"id": 1, "title": "Data Intern", "absolute_url": "u",
                                            "location": {"name": "Jakarta"}}]}, "acme")
    lv = sources.parse_lever([{"id": "a", "text": "Software Engineer Intern", "hostedUrl": "u",
                               "categories": {"location": "Jakarta"}, "createdAt": 1764800000000}], "acme")
    ab = sources.parse_ashby({"jobs": [{"id": "z", "title": "ML Intern", "jobUrl": "u"}]}, "acme")
    assert gh[0].title == "Data Intern" and lv[0].location == "Jakarta" and ab[0].id == "z"


@pytest.fixture(scope="module")
def flt():
    import yaml
    cfg = yaml.safe_load((Path(radar.__file__).parent / "config.yaml").read_text())
    return radar.JobFilter(cfg["filters"])


@pytest.mark.parametrize("title,ok", [
    ("Software Engineer Intern", True),
    ("Data Analyst Internship", True),
    ("Magang Backend Developer", True),
    ("IT Support Intern", True),
    ("AI/ML Engineer Interns", True),
    ("Front End Developer (Intern)", True),
    ("Business Intelligence Intern - Jakarta", True),
    ("Digital Marketing Intern", False),      # "it" tidak cocok dengan "Digital"
    ("Finance Intern", False),                # bukan SWE/Data
    ("Software Engineer", False),             # bukan magang
    ("Senior Data Engineer Intern Lead", False),
    ("Internal Audit Data Officer", False),   # "Internal" bukan "intern"
    ("Magang Admin Gudang", False),
    ("DevSecOps Intern (Next Level Internship)", True),
    ("Test Engineer Intern", True),
    ("Mechanical Engineer Intern", False),
])
def test_filter(flt, title, ok):
    assert flt.match(Job("t", "1", title, "", "", "")) is ok


def test_dedupe_key_cross_source():
    a = Job("LinkedIn", "1", "Data Analyst Intern", "PT Data Nusantara", "", "")
    b = Job("JobStreet", "2", "Data Analyst - Intern", "Data Nusantara, PT", "", "")
    c = Job("JobStreet", "3", "Data Analyst Intern", "Other Co", "", "")
    assert radar.dedupe_key(a) == radar.dedupe_key(b) != radar.dedupe_key(c)


def test_format_job_escapes_html():
    msg = radar.format_job(Job("Kalibrr", "1", "Dev <Intern> & co", "A&B", "Jkt", "https://x/?a=1&b=2",
                               "2026-12-04T02:15:00Z"))
    assert "Dev &lt;Intern&gt; &amp; co" in msg
    assert 'href="https://x/?a=1&amp;b=2"' in msg
    assert "04 Dec 2026 09:15 WIB" in msg


class FakeTG:
    def __init__(self):
        self.sent = []

    def send(self, text):
        self.sent.append(text)


def test_end_to_end(tmp_path, monkeypatch):
    import yaml
    monkeypatch.setattr(radar, "STATE_PATH", tmp_path / "seen.json")
    cfg = yaml.safe_load(radar.CONFIG_PATH.read_text())
    for name, scfg in cfg["sources"].items():
        scfg.pop("min_interval_seconds", None)
        scfg["enabled"] = True
    cfg["sources"]["company_boards"]["boards"] = [{"platform": "lever", "name": "x"}]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg))
    monkeypatch.setattr(radar, "CONFIG_PATH", tmp_path / "config.yaml")
    feed = {"jobs": [
        Job("LinkedIn", "1", "Software Engineer Intern", "Acme", "Jakarta", "u1"),
        Job("JobStreet", "9", "Finance Intern", "Acme", "Jakarta", "u9"),
    ]}
    fail = {"kalibrr": False}

    def fake_linkedin(session, cfg):
        return list(feed["jobs"])

    def fake_kalibrr(session, cfg):
        if fail["kalibrr"]:
            raise sources.SourceError("HTTP 403")
        return []

    monkeypatch.setattr(radar, "FETCHERS", {
        "linkedin": fake_linkedin, "jobstreet": lambda s, c: [], "kalibrr": fake_kalibrr,
        "company_boards": lambda s, c: []})

    # Run 1: bootstrap -> pesan "aktif" + contoh, gak spam
    tg = FakeTG()
    radar.run_once(tg)
    assert "Loker Radar aktif" in tg.sent[0] and len(tg.sent) == 2

    # Run 2: gak ada yang baru -> gak ada pesan
    tg = FakeTG()
    assert radar.run_once(tg) == 0 and tg.sent == []

    # Run 3: loker baru + loker sama di sumber lain -> dikirim sekali saja
    feed["jobs"] += [
        Job("LinkedIn", "2", "Data Scientist Intern", "Beta", "Remote", "u2"),
        Job("JobStreet", "77", "Data Scientist - Intern", "PT Beta", "Remote", "u77"),
    ]
    tg = FakeTG()
    assert radar.run_once(tg) == 1
    assert "Data Scientist Intern" in tg.sent[0]

    # Kalibrr gagal terus -> 1 peringatan setelah 6x, lalu pesan pulih
    fail["kalibrr"] = True
    warns = []
    for _ in range(8):
        tg = FakeTG()
        radar.run_once(tg)
        warns += tg.sent
    assert len(warns) == 1 and "kalibrr gagal 6x" in warns[0]
    fail["kalibrr"] = False
    tg = FakeTG()
    radar.run_once(tg)
    assert tg.sent == ["✅ Sumber kalibrr udah normal lagi."]

    state = json.loads((tmp_path / "seen.json").read_text())
    assert "LinkedIn:2" in state["seen"] and state["initialized"]


def test_min_interval_skips_source(monkeypatch):
    calls = []
    monkeypatch.setattr(radar, "FETCHERS", {
        "linkedin": lambda s, c: calls.append("li") or [],
        "kalibrr": lambda s, c: calls.append("kb") or []})
    cfg = {"sources": {"linkedin": {"min_interval_seconds": 600}, "kalibrr": {}}}
    state = {}
    _, _, ran, _ = radar.fetch_all(cfg, None, state)
    assert sorted(ran) == ["kalibrr", "linkedin"]
    _, _, ran, _ = radar.fetch_all(cfg, None, state)   # langsung cek lagi
    assert ran == ["kalibrr"]                           # LinkedIn belum waktunya
    state["last_fetch"]["linkedin"] -= 600
    _, _, ran, _ = radar.fetch_all(cfg, None, state)
    assert "linkedin" in ran


def test_linkedin_rotates_queries(monkeypatch):
    seen = []
    monkeypatch.setattr(sources, "_get", lambda s, url: seen.append(url) or type("R", (), {"text": ""})())
    monkeypatch.setattr(sources, "_pause", lambda *a: None)
    cfg = {"queries": ["a", "b", "c"], "queries_per_check": 1, "min_interval_seconds": 600}
    got = set()
    for t in range(3):
        monkeypatch.setattr(sources.time, "time", lambda t=t: 600 * t + 5)
        seen.clear()
        sources.fetch_linkedin(None, cfg)
        assert len(seen) == 1
        got.add(seen[0].split("keywords=")[1][0])
    assert got == {"a", "b", "c"}


def test_kalibrr_paginates(monkeypatch):
    def page(offset, n):
        return {"count": 120, "jobs": [{"id": offset + i, "name": f"Intern {offset + i}"} for i in range(n)]}

    pages = {0: page(0, 50), 50: page(50, 50), 100: page(100, 20)}
    urls = []

    class R:
        def __init__(self, d): self.d = d
        def json(self): return self.d

    def fake_get(session, url):
        urls.append(url)
        off = int(url.split("offset=")[1].split("&")[0])
        return R(pages[off])

    monkeypatch.setattr(sources, "_get", fake_get)
    monkeypatch.setattr(sources, "_pause", lambda *a: None)
    jobs = sources.fetch_kalibrr(None, {"queries": ["intern"]})
    assert len(jobs) == 120 and len(urls) == 3
    assert sources.QUERY_DIAG["kalibrr:intern"]["pages"] == 3


def test_is_stale():
    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    fresh = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    mk = lambda p: Job("x", "1", "Data Intern", "", "", "", p)
    assert radar.is_stale(mk(old), 3) and not radar.is_stale(mk(fresh), 3)
    assert not radar.is_stale(mk(""), 3)          # tanpa tanggal: tetap dikirim
    assert not radar.is_stale(mk(old), 0)          # 0 = fitur mati
