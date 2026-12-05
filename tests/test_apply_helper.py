import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import apply_helper as ah  # noqa: E402
from sources import Job  # noqa: E402


@pytest.fixture
def profile():
    return yaml.safe_load((Path(ah.__file__).parent / "profile.example.yaml").read_text())


def test_load_profile_from_env(monkeypatch, profile):
    monkeypatch.setenv("PROFILE_YAML", yaml.safe_dump(profile))
    assert ah.load_profile()["name"] == "Nama Lengkap Lo"
    monkeypatch.setenv("PROFILE_YAML", "")
    monkeypatch.setattr(ah, "ROOT", Path("/nonexistent"))
    assert ah.load_profile() is None


def test_match_uses_description(profile):
    job = Job("Kalibrr", "1", "Magang Backend Developer", "PT A", "", "",
              extra={"desc": "Menguasai PHP, MySQL dan Git. Nilai plus: Docker."})
    m = ah.match(job, profile)
    assert m.matched == ["git", "sql"] and m.missing == ["docker", "php"] and m.from_desc


def test_data_role_scores_higher(profile):
    data = ah.match(Job("x", "1", "Data Analyst Intern", "A", "", ""), profile)
    web = ah.match(Job("x", "2", "Frontend Intern", "A", "", ""), profile)
    assert data.score > web.score


def test_letter_language_and_content(profile):
    en = ah.cover_letter(Job("x", "1", "Data Analyst Intern", "PT Data", "", ""), profile)
    idn = ah.cover_letter(Job("x", "2", "Magang Data Analyst", "PT Data", "", ""), profile)
    assert en.startswith("Dear Hiring Team at PT Data,") and "Data Analyst Intern" in en
    assert idn.startswith("Yth. Tim Rekrutmen PT Data,") and "IPK" in idn
    assert "{" not in en + idn  # semua placeholder terisi


def test_format_helper_escapes_html(profile):
    msg = ah.format_helper(Job("x", "1", "Data <Intern>", "A&B", "", ""), profile)
    assert "Data &lt;Intern&gt;" in msg and "A&amp;B" in msg and "<pre>" in msg
