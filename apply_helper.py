"""Bantuan apply: nilai kecocokan loker dengan profil + draft cover letter.

Gak pakai AI / API key. Semua disusun dari profil lo (PROFILE_YAML) pakai
pencocokan kata kunci dan template. Profil berisi data pribadi, jadi JANGAN
di-commit: taruh di GitHub Secret `PROFILE_YAML` atau file lokal `profile.yaml`
(sudah di-.gitignore). Contoh format: profile.example.yaml.
"""

from __future__ import annotations

import html
import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from sources import Job

ROOT = Path(__file__).resolve().parent

# Skill yang sering muncul di loker magang tech/data. Dipakai buat nyari skill
# yang diminta loker tapi belum ada di profil lo.
SKILL_VOCAB = {
    "python": ["python"],
    "sql": ["sql", "mysql", "postgresql", "postgres"],
    "excel": ["excel", "spreadsheet"],
    "data analysis": ["data analysis", "analisis data", "data analytics"],
    "data mining": ["data mining"],
    "machine learning": ["machine learning", "ml"],
    "deep learning": ["deep learning"],
    "statistics": ["statistics", "statistik", "statistical"],
    "database": ["database", "basis data", "dbms", "rdbms"],
    "erd": ["erd", "data modeling", "data modelling"],
    "git": ["git", "github", "gitlab"],
    "tableau": ["tableau"],
    "power bi": ["power bi", "powerbi"],
    "looker": ["looker", "looker studio", "google data studio"],
    "r": ["r programming", "rstudio"],
    "pandas": ["pandas", "numpy"],
    "tensorflow/pytorch": ["tensorflow", "pytorch", "keras"],
    "java": ["java"],
    "javascript": ["javascript", "typescript", "node.js", "nodejs"],
    "react": ["react", "react.js", "reactjs"],
    "go": ["golang"],
    "php": ["php", "laravel"],
    "docker": ["docker", "kubernetes"],
    "cloud": ["aws", "gcp", "google cloud", "azure"],
    "linux": ["linux"],
    "figma": ["figma"],
    "ui/ux": ["ui/ux", "ux", "user experience"],
}

CATEGORIES = {
    "data": ["data", "analyst", "analytics", "machine learning", "ml", "ai",
             "artificial intelligence", "business intelligence", "bi", "scientist",
             "database", "sql"],
    "security": ["security", "cyber", "devsecops", "soc"],
    "software": ["software", "developer", "engineer", "backend", "frontend",
                 "fullstack", "full stack", "web", "mobile", "devops", "qa", "test",
                 "it", "programmer"],
}

ID_MARKERS = ["magang", "lowongan", "staf", "analis", "pengembang", "program magang",
              "praktik kerja", "mahasiswa"]


def _has(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text) is not None


def load_profile() -> dict | None:
    raw = os.environ.get("PROFILE_YAML", "").strip()
    if not raw and (ROOT / "profile.yaml").exists():
        raw = (ROOT / "profile.yaml").read_text()
    if not raw:
        return None
    prof = yaml.safe_load(raw) or {}
    return prof if prof.get("name") else None


def category(job: Job) -> str:
    t = job.title.lower()
    for cat in ("data", "security", "software"):
        if any(_has(t, w) for w in CATEGORIES[cat]):
            return cat
    return "software"


@dataclass
class Match:
    score: int
    matched: list[str]
    missing: list[str]
    from_desc: bool


def _profile_skills(profile: dict) -> set[str]:
    text = " ".join(str(s) for s in profile.get("skills", [])).lower()
    return {k for k, aliases in SKILL_VOCAB.items() if any(_has(text, a) for a in aliases)}


def match(job: Job, profile: dict) -> Match:
    desc = (job.extra or {}).get("desc", "")
    text = f"{job.title} {desc}".lower()
    mine = _profile_skills(profile)
    wanted = {k for k, aliases in SKILL_VOCAB.items() if any(_has(text, a) for a in aliases)}
    matched = sorted(wanted & mine)
    missing = sorted(wanted - mine)

    score = 5
    prefs = [p.lower() for p in profile.get("preferred_categories", ["data"])]
    cat = category(job)
    if cat in prefs:
        score += 2 if prefs.index(cat) == 0 else 1
    score += min(3, len(matched))
    score -= min(3, len(missing))
    return Match(max(1, min(10, score)), matched, missing, bool(desc))


def language(job: Job, profile: dict) -> str:
    pref = str(profile.get("letter_language", "auto")).lower()
    if pref in ("id", "en"):
        return pref
    text = f"{job.title} {(job.extra or {}).get('desc', '')[:400]}".lower()
    return "id" if any(_has(text, w) for w in ID_MARKERS) else "en"


def _join(items: list[str], lang: str) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    sep = " dan " if lang == "id" else " and "
    return ", ".join(items[:-1]) + sep + items[-1]


def cover_letter(job: Job, profile: dict, m: Match | None = None) -> str:
    m = m or match(job, profile)
    lang = language(job, profile)
    L = profile.get("letter", {}).get(lang, {})
    cat = category(job)
    company = job.company.strip() or ("perusahaan Anda" if lang == "id" else "your company")

    # Skill yang disebut: yang cocok sama loker dulu, sisanya dari skill utama.
    top = list(dict.fromkeys(
        [s for s in profile.get("skills", []) if s.lower() in m.matched or
         any(_has(s.lower(), a) for k in m.matched for a in SKILL_VOCAB.get(k, []))]
        + list(profile.get("top_skills", []))
    ))[:4]

    fill = {
        "title": job.title.strip(),
        "company": company,
        "skills": _join(top, lang),
        "university": profile.get("university", ""),
        "degree": profile.get("degree", ""),
        "gpa": profile.get("gpa", ""),
        "name": profile.get("name", ""),
    }
    parts = [
        L.get("greeting", "").format(**fill),
        L.get("intro", "").format(**fill),
        L.get("experience", "").format(**fill),
        (L.get("pitch", {}) or {}).get(cat, "").format(**fill),
        L.get("closing", "").format(**fill),
        L.get("signature", "").format(**fill).strip()
        + "".join(f"\n{c}" for c in profile.get("contact", [])),
    ]
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def format_helper(job: Job, profile: dict) -> str:
    """Pesan kedua di Telegram: skor kecocokan + cover letter siap copy."""
    m = match(job, profile)
    e = html.escape
    lines = [f"⭐ <b>Kecocokan: {m.score}/10</b>" + ("" if m.from_desc else " <i>(dari judul aja)</i>")]
    if m.matched:
        lines.append(f"✅ Cocok: {e(', '.join(m.matched))}")
    if m.missing:
        lines.append(f"⚠️ Diminta tapi belum ada di CV: {e(', '.join(m.missing))}")
    lines.append("✉️ <b>Cover letter</b> (tap buat copy, cek dulu sebelum kirim):")
    lines.append(f"<pre>{e(cover_letter(job, profile, m))}</pre>")
    return "\n".join(lines)
