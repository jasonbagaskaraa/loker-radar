"""Loker Radar: cari loker magang baru dan kirim ke Telegram secepatnya.

Pemakaian:
  python radar.py                  # cek sekali (dipakai GitHub Actions)
  python radar.py --loop 120       # cek terus tiap 120 detik (laptop/VPS)
  python radar.py --dry-run        # cek tanpa kirim Telegram & tanpa simpan
  python radar.py --test-telegram  # kirim pesan tes ke Telegram
  python radar.py --get-chat-id    # cari chat ID lo (setelah chat bot-nya)

Butuh environment variable TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

import apply_helper
import sources
from sources import FETCHERS, Job, SourceError

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "state" / "seen.json"
KEEP_DAYS = 60
WIB = timezone(timedelta(hours=7))


def log(msg: str) -> None:
    print(f"[{datetime.now(WIB):%H:%M:%S}] {msg}", flush=True)


# ------------------------------------------------------------------ filter
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def _word_re(words: list[str]) -> re.Pattern | None:
    words = [w.strip().lower() for w in words or [] if str(w).strip()]
    if not words:
        return None
    alts = "|".join(re.escape(w).replace(r"\ ", r"[\s\-]+") for w in words)
    # Kata utuh, boleh diakhiri "s" (intern -> interns).
    return re.compile(rf"(?<![a-z0-9])(?:{alts})s?(?![a-z0-9])")


class JobFilter:
    def __init__(self, cfg: dict):
        self.must = _word_re(cfg.get("must_include_any"))
        self.role = _word_re(cfg.get("role_keywords"))
        self.exclude = _word_re(cfg.get("exclude_any"))

    def match(self, job: Job) -> bool:
        t = _norm(job.title)
        if self.must and not self.must.search(t):
            return False
        if self.role and not self.role.search(t):
            return False
        if self.exclude and self.exclude.search(t):
            return False
        return True


def parse_posted(posted: str) -> datetime | None:
    if not posted:
        return None
    try:
        if posted.isdigit():  # epoch ms (Lever)
            return datetime.fromtimestamp(int(posted) / 1000, timezone.utc)
        dt = datetime.fromisoformat(posted.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=WIB)
    except ValueError:
        return None


def is_stale(job: Job, max_age_days: float) -> bool:
    """True kalau loker diposting lebih lama dari max_age_days. Tanpa tanggal = dianggap baru."""
    dt = parse_posted(job.posted)
    if not dt or max_age_days <= 0:
        return False
    return datetime.now(timezone.utc) - dt > timedelta(days=max_age_days)


def dedupe_key(job: Job) -> str:
    """Kunci lintas-sumber: loker yang sama di LinkedIn & JobStreet cuma dikirim sekali."""
    title = re.sub(r"[^a-z0-9]+", " ", _norm(job.title)).strip()
    comp = re.sub(r"\b(pt|tbk|cv|inc|ltd)\b|[^a-z0-9]+", " ", _norm(job.company))
    return f"x:{title}|{' '.join(comp.split())}"


# ------------------------------------------------------------------- state
def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except ValueError:
            log("seen.json rusak, mulai dari awal")
    return {}


def save_state(state: dict) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in state.get("seen", {}).items() if v >= cutoff}
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False))
    tmp.replace(STATE_PATH)


# ---------------------------------------------------------------- telegram
class Telegram:
    def __init__(self, token: str, chat_id: str, session: requests.Session):
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        self.s = session

    def send(self, text: str) -> None:
        for attempt in range(5):
            r = self.s.post(
                f"{self.base}/sendMessage",
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if r.status_code == 429:
                wait = r.json().get("parameters", {}).get("retry_after", 3)
                time.sleep(wait + 1)
                continue
            if r.status_code != 200:
                raise RuntimeError(f"Telegram error {r.status_code}: {r.text[:200]}")
            time.sleep(1.1)  # batas aman Telegram: ~1 pesan/detik per chat
            return
        raise RuntimeError("Telegram terus kena rate limit")


def format_posted(posted: str) -> str:
    if not posted:
        return ""
    try:
        if posted.isdigit():  # epoch ms (Lever)
            dt = datetime.fromtimestamp(int(posted) / 1000, timezone.utc)
        else:
            dt = datetime.fromisoformat(posted.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return dt.strftime("%d %b %Y")
        return dt.astimezone(WIB).strftime("%d %b %Y %H:%M WIB")
    except ValueError:
        return posted[:16]


def format_job(job: Job) -> str:
    e = html.escape
    lines = [f"🆕 <b>{e(job.title)}</b>"]
    if job.company:
        lines.append(f"🏢 {e(job.company)}")
    if job.location:
        lines.append(f"📍 {e(job.location)}")
    posted = format_posted(job.posted)
    lines.append(f"🔎 {e(job.source)}" + (f" · diposting {e(posted)}" if posted else ""))
    lines.append(f'👉 <a href="{e(job.url, quote=True)}">Lamar sekarang</a>')
    return "\n".join(lines)


# ------------------------------------------------------------------- radar
def fetch_all(
    cfg: dict, session: requests.Session, state: dict | None = None
) -> tuple[list[Job], dict[str, str], list[str], dict[str, int]]:
    enabled = {
        name: scfg
        for name, scfg in (cfg.get("sources") or {}).items()
        if name in FETCHERS and (scfg or {}).get("enabled", True)
    }
    # company_boards tanpa board apa pun = gak usah dicek.
    if "company_boards" in enabled and not (enabled["company_boards"] or {}).get("boards"):
        enabled.pop("company_boards")

    # Sumber yang punya min_interval_seconds dilewati kalau belum waktunya
    # (biar gak dianggap spam / diblokir, mis. LinkedIn).
    last = (state if state is not None else {}).setdefault("last_fetch", {})
    now = time.time()
    for name in list(enabled):
        gap = int((enabled[name] or {}).get("min_interval_seconds", 0))
        if gap and now - last.get(name, 0) < gap - 15:
            enabled.pop(name)
    for name in enabled:
        last[name] = now
    sources.PARTIAL_ERRORS.clear()
    sources.QUERY_DIAG.clear()

    jobs: list[Job] = []
    errors: dict[str, str] = {}
    counts: dict[str, int] = {}

    def run(name):
        t0 = time.time()
        res = FETCHERS[name](session, enabled[name] or {})
        return name, res, time.time() - t0

    with ThreadPoolExecutor(max_workers=max(1, len(enabled))) as ex:
        futures = {ex.submit(run, n): n for n in enabled}
        for fut, name in futures.items():
            try:
                _, res, dt = fut.result()
                log(f"{name}: {len(res)} loker ({dt:.1f} dtk)")
                jobs += res
                counts[name] = len(res)
            except SourceError as e:
                errors[name] = str(e)
                log(f"{name}: GAGAL - {e}")
            except Exception as e:  # bug/format tak terduga: jangan bikin semua mati
                errors[name] = f"{type(e).__name__}: {e}"
                log(f"{name}: ERROR - {type(e).__name__}: {e}")
    return jobs, errors, list(enabled), counts


def _src_name(job: Job) -> str:
    """'LinkedIn' -> 'linkedin', 'Lever/acme' -> 'company_boards'."""
    return "company_boards" if "/" in job.source else job.source.lower()


def update_health(state: dict, cfg: dict, enabled: list[str], errors: dict) -> list[str]:
    """Return pesan peringatan yang perlu dikirim."""
    limit = int((cfg.get("health") or {}).get("warn_after_consecutive_failures", 6))
    health = state.setdefault("health", {})
    msgs = []
    for name in enabled:
        h = health.setdefault(name, {"fails": 0, "warned": False})
        if name in errors:
            h["fails"] += 1
            if h["fails"] >= limit and not h["warned"]:
                h["warned"] = True
                msgs.append(
                    f"⚠️ <b>Sumber {html.escape(name)} gagal {h['fails']}x berturut-turut.</b>\n"
                    f"Error terakhir: <code>{html.escape(errors[name][:300])}</code>\n"
                    "Sumber lain tetap jalan. Mungkin situsnya ngeblokir atau ganti format."
                )
        else:
            if h["warned"]:
                msgs.append(f"✅ Sumber {html.escape(name)} udah normal lagi.")
            h["fails"], h["warned"] = 0, False
    return msgs


def run_once(tg: Telegram | None, dry_run: bool = False) -> int:
    cfg = yaml.safe_load(CONFIG_PATH.read_text())
    session = requests.Session()
    state = load_state()
    first_run = not state.get("initialized")
    seen: dict = state.setdefault("seen", {})
    now = datetime.now(timezone.utc).isoformat()

    jobs, errors, ran, counts = fetch_all(cfg, session, state)
    flt = JobFilter(cfg.get("filters") or {})

    new: list[Job] = []
    batch_keys: set[str] = set()
    stale = 0
    max_age_days = float((cfg.get("filters") or {}).get("max_age_days", 3))
    rejected: list[str] = []
    for job in jobs:
        if not flt.match(job):
            rejected.append(job.title)
            continue
        keys = {job.key, dedupe_key(job)}
        if keys & batch_keys or any(k in seen for k in keys):
            continue
        batch_keys |= keys
        if is_stale(job, max_age_days):
            # Loker lama yang baru ketemu (mis. dari halaman lain): catat aja, jangan dikirim.
            seen[job.key] = seen[dedupe_key(job)] = now
            stale += 1
            continue
        new.append(job)

    log(f"total {len(jobs)} loker, {len(new)} baru & cocok, {stale} lama dilewati")
    # Ringkasan per sumber disimpan di state biar bisa dicek tanpa buka log.
    status = state.setdefault("source_status", {})
    for n in ran:
        status[n] = {
            "at": now,
            "fetched": counts.get(n, 0),
            "error": (errors.get(n) or sources.PARTIAL_ERRORS.get(n, ""))[:300],
            "sample_titles": [j.title for j in jobs if _src_name(j) == n][:5],
            "unique_ids": len({j.id for j in jobs if _src_name(j) == n}),
            "newest_posted": max((j.posted for j in jobs if _src_name(j) == n and j.posted), default=""),
            "oldest_posted": min((j.posted for j in jobs if _src_name(j) == n and j.posted), default=""),
        }
    if sources.QUERY_DIAG:
        state.setdefault("query_diag", {}).update(sources.QUERY_DIAG)
    state["last_run"] = {
        "at": now,
        "checked": ran,
        "matched_new": len(new),
        "skipped_old": stale,
        "passed_filter": len(jobs) - len(rejected),
        # Contoh judul yang dibuang filter, buat ngecek filter gak kekencengan.
        "rejected_sample": sorted(set(rejected))[:200],
        # Cuma true/false (isi profil gak ditulis), buat ngecek Secret PROFILE_YAML kebaca.
        "profile_loaded": apply_helper.load_profile() is not None,
    }
    if dry_run:
        profile = apply_helper.load_profile()
        for j in new:
            print("\n" + format_job(j))
            if profile:
                print(apply_helper.format_helper(j, profile))
        return len(new)

    warnings = update_health(state, cfg, ran, errors)

    if first_run:
        # Run pertama: catat semua yang ada, jangan spam ratusan pesan.
        if not set(ran) - set(errors):
            log("run pertama tapi semua sumber gagal; dicoba lagi nanti")
            save_state(state)
            return 0
        state["initialized"] = now
        for j in new:
            seen[j.key] = seen[dedupe_key(j)] = now
        if tg:
            tg.send(
                "✅ <b>Loker Radar aktif!</b>\n"
                f"{len(new)} loker magang yang cocok udah ada sekarang dan dicatat.\n"
                "Mulai sekarang, tiap ada loker BARU lo bakal langsung dikabarin di sini."
            )
            for j in sorted(new, key=lambda x: x.posted, reverse=True)[:5]:
                tg.send("(contoh loker terbaru)\n" + format_job(j))
        save_state(state)
        return len(new)

    profile = apply_helper.load_profile()
    sent = 0
    try:
        for j in new:
            if tg:
                tg.send(format_job(j))
            seen[j.key] = seen[dedupe_key(j)] = now
            sent += 1
            if tg and profile:
                send_helper(tg, j, profile)
        for w in warnings:
            if tg:
                tg.send(w)
    finally:
        save_state(state)  # simpan walau di tengah jalan error, biar gak kirim dobel
    return sent


def send_helper(tg: Telegram, job: Job, profile: dict) -> None:
    """Pesan kedua: skor kecocokan + cover letter. Gagal di sini gak boleh ganggu notif utama."""
    try:
        tg.send(apply_helper.format_helper(job, profile))
    except Exception as e:
        log(f"gagal bikin/kirim cover letter: {type(e).__name__}: {e}")


def make_telegram(session: requests.Session) -> Telegram:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        sys.exit("Set dulu TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID (lihat README).")
    return Telegram(token, chat, session)


def get_chat_id() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("Set dulu TELEGRAM_BOT_TOKEN.")
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20).json()
    chats = {
        (u.get("message") or {}).get("chat", {}).get("id"): (u.get("message") or {}).get("chat", {})
        for u in r.get("result", [])
    }
    chats.pop(None, None)
    if not chats:
        print("Belum ada pesan. Buka bot lo di Telegram, kirim 'halo', lalu jalankan lagi.")
    for cid, c in chats.items():
        print(f"TELEGRAM_CHAT_ID = {cid}   ({c.get('first_name') or c.get('title')})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--loop", type=int, metavar="DETIK", help="cek terus tiap N detik")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-telegram", action="store_true")
    ap.add_argument("--get-chat-id", action="store_true")
    a = ap.parse_args()

    if a.get_chat_id:
        return get_chat_id()
    tg = None if a.dry_run else make_telegram(requests.Session())
    if a.test_telegram:
        tg.send("👋 Tes dari <b>Loker Radar</b>. Kalau pesan ini masuk, notifikasi udah siap!")
        return print("Pesan tes terkirim.")

    if not a.loop:
        run_once(tg, a.dry_run)
        return
    interval = max(60, a.loop)
    log(f"mode loop: cek tiap {interval} detik (Ctrl+C buat berhenti)")
    while True:
        try:
            run_once(tg, a.dry_run)
        except Exception as e:
            log(f"error: {type(e).__name__}: {e}")
        time.sleep(interval)


if __name__ == "__main__":
    main()
