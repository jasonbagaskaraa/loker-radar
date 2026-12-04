# 📡 Loker Radar

Sistem yang otomatis nyariin **lowongan magang Software Engineering & Data di seluruh Indonesia**
dan langsung ngirim notif ke **Telegram** begitu ada loker baru, biar lo bisa jadi pendaftar awal.

**Sumber:** LinkedIn (sudah difilter level *Internship*), JobStreet, Kalibrr, plus (opsional)
halaman karier perusahaan incaran lo (Greenhouse / Lever / Ashby).

**Cara kerjanya:**
1. Tiap ±5 menit, GitHub Actions ngecek semua sumber secara paralel.
2. Loker disaring: judulnya harus magang/intern **dan** bidang SWE/Data (atur di `config.yaml`).
3. Loker yang udah pernah dikirim dicatat di `state/seen.json`, jadi gak bakal dikirim dua kali.
   Loker yang sama dari dua situs juga cuma dikirim sekali.
4. Kalau ada sumber yang gagal terus (diblokir / formatnya berubah), lo dapet 1 pesan peringatan.

Contoh notif:

```
🆕 Software Engineer Intern
🏢 PT Acme Teknologi
📍 Jakarta, Indonesia
🔎 LinkedIn · diposting 04 Dec 2026
👉 Lamar sekarang
```

---

## Setup (±10 menit)

### 1. Bikin bot Telegram
1. Di Telegram, chat **@BotFather**, kirim `/newbot`, kasih nama bebas.
2. BotFather ngasih **token** (contoh: `123456:ABC-xyz...`). Simpan, **jangan disebar**.
3. Buka bot lo (link-nya dikasih BotFather), tekan **Start**, kirim pesan apa aja, misal `halo`.
4. Buka di browser (ganti `<TOKEN>`): `https://api.telegram.org/bot<TOKEN>/getUpdates`
   Cari bagian `"chat":{"id": 123456789 ...`. Angka itu **chat ID** lo.

### 2. Taruh di GitHub
1. Bikin repo baru di GitHub, lalu upload semua file di folder ini (termasuk folder `.github`).
2. **Settings → Secrets and variables → Actions → New repository secret**, bikin 2 secret:
   - `TELEGRAM_BOT_TOKEN` = token dari BotFather
   - `TELEGRAM_CHAT_ID` = chat ID lo
3. Buka tab **Actions** dan aktifkan workflow kalau diminta. Klik **Loker Radar → Run workflow**
   buat nyalain pertama kali.

Run pertama ngirim pesan **"Loker Radar aktif!"** plus 5 contoh loker terbaru. Loker lama gak
dikirim semua biar HP lo gak dibanjiri. Setelah itu, cuma loker **baru** yang dikirim.

> **Public atau private?** Repo **public** gratis tanpa batas menit Actions. Token & chat ID tetap
> aman di Secrets, tapi `config.yaml` dan daftar loker yang udah dikirim bisa dilihat orang.
> Repo **private** cuma dapet 2.000 menit gratis per bulan. Cek tiap 5 menit makan ±8.600
> menit, jadi kalau private, ganti cron di `.github/workflows/radar.yml` jadi `"*/30 * * * *"`.

---

## Mau lebih cepet lagi? Jalanin di laptop / VPS

Jadwal GitHub kadang telat beberapa menit pas servernya sibuk. Buat kecepatan maksimal, jalanin
mode loop di komputer yang nyala terus. Contoh di bawah ngecek tiap 2 menit:

```bash
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="token-lo"
export TELEGRAM_CHAT_ID="chat-id-lo"
python radar.py --loop 120
```

Kalau jalan di laptop, matiin workflow GitHub-nya (**Actions → Loker Radar → ⋯ → Disable workflow**)
biar notifnya gak dobel. Dua tempat itu punya catatan `seen.json` masing-masing.

Perintah lain:

| Perintah | Fungsi |
|---|---|
| `python radar.py --dry-run` | Lihat loker yang cocok di layar, tanpa kirim Telegram |
| `python radar.py --test-telegram` | Kirim pesan tes ke Telegram |
| `python radar.py --get-chat-id` | Cari chat ID lo (setelah chat bot-nya) |
| `python -m pytest` | Jalankan tes |

---

## Ngatur filter (`config.yaml`)

- **`must_include_any`**: judul harus mengandung salah satu (intern, magang, dll).
- **`role_keywords`**: bidang yang lo cari. Tambahin misal `ui/ux` atau `product` kalau mau melebar.
- **`exclude_any`**: kata yang bikin loker dibuang (senior, manager, dll).
- **`company_boards`**: pantau langsung halaman karier perusahaan incaran. Ini sumber paling
  cepet. Kalau URL kariernya `jobs.lever.co/namaperusahaan`, tambahin
  `- { platform: lever, name: namaperusahaan }`.

Keyword dicocokkan per kata utuh, jadi `it` cocok dengan "IT Support Intern" tapi gak cocok
dengan "Digital Marketing Intern".

---

## Catatan penting

- **LinkedIn, JobStreet, dan Kalibrr gak punya API resmi buat ini.** Radar baca halaman publik
  mereka. Kalau situsnya ganti format atau ngeblokir, sumber itu berhenti dan lo dapet pesan
  ⚠️. Sumber lain tetap jalan. LinkedIn paling sering ngeblokir IP server seperti GitHub Actions.
- Pakai buat diri sendiri aja dan jangan perkecil interval di bawah 1–2 menit, biar gak dianggap
  spam oleh situsnya.
- Kalau mau reset (kirim ulang dari awal), isi `state/seen.json` dengan `{}`.
