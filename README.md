<div align="center">

# 🤖 muse-and-i

### Satu link buat semua file Telegram-mu. Atur akses, tarik subscriber, sampai jualan otomatis — tanpa ribet.
### *One link for all your Telegram files. Gate access, grow channels, and sell on autopilot — zero bloat.*

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Telegram Stars](https://img.shields.io/badge/Payments-Telegram%20Stars-FFB800?logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/Database-SQLite%20Built--in-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Hardened-2496ED?logo=docker&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-94%20Passing-22C55E)

**[🇮🇩 Bahasa Indonesia](#-bahasa-indonesia) · [🇬🇧 English](#-english) · [📐 Architecture](ARCHITECTURE.md)**

</div>

---

## 🇮🇩 Bahasa Indonesia

### Masih forward file manual satu-satu? *Capek banget, kan.* 😮‍💨

Kamu jualan ebook, bagiin video/preset, kelola jaringan channel, atau share materi komunitas di Telegram. Masalahnya selalu muter di situ-situ aja:
- Tiap ada yang minta, harus forward manual lagi.
- File berbayar baru dikirim 5 menit, eh udah nyebar ke grup lain.
- Nyuruh *"join channel dulu ya"* tapi cuma jadi tulisan doang — nggak ada yang ngecek.
- Mau pakai bot file-sharing yang ada di luar? Fiturnya nanggung, wajib sewa MongoDB, atau kodenya rapuh dan bikin deg-degan begitu ada uang masuk.

**Kenalin: `muse-and-i`.**  
Drop file ke bot sekali aja. Bot langsung simpan di channel gudang privatmu dan kasih **satu link pintar**. Dari situ, kamu bebas set aturannya: mau wajib join channel dulu, kunci pakai password, batasi kuota/waktu, sampai **jualan langsung pakai Telegram Stars**.

> ⚡ **Simpelnya:** Gudang file pribadi + satpam gerbang channel + kasir otomatis 24/7 — semuanya jalan di satu bot Telegram milikmu sendiri, **tanpa biaya server database tambahan**.

---

### 🔥 4 Hal yang Bikin `muse-and-i` Beda Kelas

#### 1. 📦 Drop Sekali, Link Langsung Siap Pakai
Kirim atau forward file apa aja — foto, video, dokumen, bahkan **1 album sekaligus** (otomatis jadi 1 link) atau **batch hingga 501 post**. Mau link-nya kelihatan profesional? Kasih alias cantik (`--alias ebook-2026`), judul multi-kata (`--label "Ebook Bisnis 2026"`), dan bot langsung bikinin **QR code otomatis** siap tempel ke story atau poster.  
*Bonus:* File kembar otomatis terdeteksi biar gudangmu nggak penuh sampah, dan khusus **video** link-nya default aktif **selamanya** + nggak kehapus otomatis.

#### 2. 📈 Mesin Growth Channel & Monetisasi Otomatis
- **Force-Sub Rotasi Pintar:** Punya 10–20 channel? Masukkan ke pool. Bot otomatis menggilir channel wajib (misal 2 aktif tiap 3 hari) supaya semua channel kebagian member baru secara adil — tanpa bikin member lama kesal disuruh join ulang terus (assignment lock jalan di semua mode: `strict`, `balanced`, `loose`).
- **Jualan Langsung via Telegram Stars:** Tambah `--price 50` dan produkmu langsung punya checkout resmi Telegram, tanpa ribet integrasi payment gateway luar. Pembeli langsung dapat **link pribadi yang terkunci khusus di akunnya** — dibagi ke teman pun nggak bakal kebuka.
- **Paket Langganan Premium & Sponsor:** Jual akses `/premium` (bebas force-sub, bebas tombol sponsor, opsional langsung buka semua file berbayar). Buat user gratisan, kamu bisa selipin **tombol sponsor berlabel jelas** sebelum konten terbuka.
- **Katalog & Inline Search:** Tampilkan file pilihanmu secara opt-in (`--public`) lengkap dengan kategori, tag, daftar terlaris, dan pencarian instan `@namabot kata_kunci` dari chat mana aja.

#### 3. 🛡️ Keamanan Kelas Produksi (Bukan Skrip Hobi)
- **Anti-Bocor & Anti-Forward:** `PROTECT_CONTENT` menyala secara default (file tidak bisa di-forward atau disimpan ke galeri). Token link cuma disimpan dalam bentuk hash SHA-256, dan resolusi token selalu dicek *sebelum* alias — jadi alias beda kapital nggak bisa membajak link lama.
- **Password Serius:** Hash PBKDF2 600k rounds, sesi tersimpan persisten di DB (tahan restart, nggak akan bocor ter-upload kalau admin lagi login), ada `/cancel`, rate-limit anti-burst, plus kunci otomatis 30 menit + alarm owner kalau ada 20 tebakan salah dalam 10 menit.
- **Anti-Drama Pembayaran & Kuota:** Ledger pembayaran idempoten pakai `charge_id` (nggak mungkin double-charge atau hilang saat bot mati), kuota unduh terpisah dari statistik (owner ngetes link `--once` nggak bakal ngabisin kuota pembeli), dan pengiriman parsial punya jurnal per item dengan retry TTL 7 hari.
- **Hak Akses Rapi:** Admin non-owner cuma bisa pegang link buatannya sendiri, lihat statistik miliknya sendiri, dan nggak bisa sabotase pembeli/premium atau buka ban milik owner.

#### 4. ⚙️ Nol Biaya Tambahan, 2 Menit Langsung Online
Pakai **SQLite bawaan** — lupakan sewa MongoDB atau setup database rumit. Konfigurasi `.env` punya validasi *fail-fast* yang ramah VPS/PaaS (typo di `.env` langsung ketahuan, tapi variabel sistem seperti `DATABASE_URL` atau `API_KEY` milik aplikasi lain nggak bikin crash). Lengkap dengan **94 automated tests**, arsitektur modular bersih ([`ARCHITECTURE.md`](ARCHITECTURE.md)), *single-instance lock* (Linux/Docker & Windows), dan container Docker yang sudah di-*hardening* (non-root, read-only rootfs, healthcheck heartbeat).

---

### ⚔️ Bandingin Sendiri: Bot Biasa vs `muse-and-i`

| Fitur | Bot File-Sharing Biasa | **muse-and-i** |
|---|---|---|
| Link kedaluwarsa & cabut link | ✅ Dasar | ✅ Fleksibel (`30m` · `12h` · `7d` · `2w` · selamanya) + `/extend` |
| 🔐 Password per link | ❌ | ✅ PBKDF2 + sesi persisten + lockout anti-bruteforce + `/cancel` |
| 🎟️ Kuota & sekali pakai | ❌ | ✅ `--max 100`, `--once`, ditolak *sebelum* gate kalau kuota habis |
| 👥 Force-subscribe | 1 channel statis | ✅ **Rotasi otomatis** pool 10–20+ channel + 3 mode + assignment lock |
| ⭐ Jualan via Telegram Stars | ❌ | ✅ Checkout native + link pribadi terikat akun + `/refund` cascade |
| 👑 Tier Premium & Sponsor | ❌ | ✅ `/premium` bebas gate & sponsor + tombol sponsor berlabel |
| 📚 Katalog & Inline Search | ❌ | ✅ `/catalog` opt-in, kategori, tag, terlaris, `@bot kata_kunci` |
| 📦 Batch & Album | Terbatas | ✅ Album otomatis 1 link + `/batch` sampai **501 post** |
| 🛡️ Keamanan & Anti-Forward | Minim | ✅ Hash SHA-256, `protect_content` default ON, isolasi admin ketat |
| 🗄️ Database & Biaya | Butuh MongoDB eksternal | ✅ **SQLite bawaan** — Rp0 biaya layanan tambahan |
| 📣 Broadcast | Rawan putus | ✅ Antrean persisten, tahan restart, `/cancelbroadcast`, auto-skip blocked |
| 💾 Backup & Ekspor | ❌ | ✅ `/backup` + checksum SHA-256 & `/export` katalog CSV |

---

### 🎯 Pas Banget Buat Kamu Yang...

- **Kreator & Penjual Produk Digital** — jual ebook, preset, template, kursus, atau aset digital langsung di Telegram tanpa ribet bikin web checkout.
- **Admin Jaringan Channel** — ubah file jadi magnet subscriber dengan rotasi channel otomatis yang jalan sendiri tiap beberapa hari.
- **Builder Komunitas & Tim** — bagiin arsip, rekaman, dan dokumen rapi lewat satu katalog tanpa bikin grup tenggelam oleh file.
- **Developer / Indie Hacker** — butuh pondasi bot yang bersih, modular, teruji (94 test), dan tinggal `docker compose up`.

---

### 🚀 Cara Pakai — Semudah Kirim Chat

1. **Kirim atau forward file/album ke bot** → link + QR code langsung jadi.
2. **Bagikan link** ke channel, bio, grup, atau pembeli.
3. **Penerima buka link** → bot otomatis cek syarat (kuota, bayar Stars, join channel, password).
4. **Pantau santai** — cek performa di `/links` & `/stats`, matikan link bocor pakai `/revoke`, perpanjang link laris pakai `/extend`.

Mau kontrol maksimal dalam **satu baris perintah**? Reply file-mu lalu kirim:

```text
/genlink --expires 7d --max 100 --password rahasia123 --price 50 --label "Ebook Bisnis 2026" --category "Bisnis Digital" --tags ebook,promo --public --alias ebook-2026
```

Satu baris = link cantik, aktif 7 hari, harga 50 Stars, kuota 100x per pembeli, berpassword, dan langsung tampil rapi di katalog **Bisnis Digital**. 🔥

---

### ⚙️ Deploy dalam 2 Menit

Yang kamu butuhin cuma 3 hal (semuanya gratis):
1. Token bot dari [@BotFather](https://t.me/BotFather)
2. `API_ID` & `API_HASH` dari [my.telegram.org](https://my.telegram.org)
3. Satu channel privat buat gudang file (jadikan bot **Admin** di sana)

#### Opsi 1: Docker (Paling Cepat & Direkomendasikan untuk VPS)

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
cp .env.example .env      # isi API_ID, API_HASH, BOT_TOKEN, OWNER_ID, DB_CHANNEL
chmod 600 .env
docker compose up -d --build
docker compose logs -f    # tunggu sampai muncul "Preflight OK"
```

> Volume persisten (`bot-data`) dibuat dan diatur izinnya otomatis oleh Docker Compose — nggak perlu bikin folder manual atau pusing `PermissionError`.

#### Opsi 2: Python Virtualenv (Lokal / Linux / Windows)

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # isi 5 variabel wajib
.venv/bin/python main.py
```

*(Di Windows PowerShell, ganti `.venv/bin/...` dengan `.venv\Scripts\...`.)*

---

### 🕹️ Daftar Perintah Lengkap

**Untuk Semua User:**  
`/start` · `/help` · `/ping` · `/premium` (beli/perpanjang Premium via Stars) · `/catalog` atau `/katalog` (jelajahi katalog) · `/cancel` (batalkan prompt password aktif) · Inline `@namabot kata_kunci` di chat mana pun.

| Perintah | Akses | Fungsi |
|---|---|---|
| *(kirim/forward file atau album)* | Admin | Otomatis simpan & buat link (album = 1 link) |
| `/menu` | Admin | Menu tombol cepat admin |
| `/genlink [opsi]` | Admin | Reply file untuk buat link kustom (`--expires`, `--max`, `--once`, `--password`, `--alias`, `--price`, `--category`, `--tags`, `--public`, `--label`, `--force`; dukung tanda kutip multi-kata) |
| `/links` | Admin | 10 link terakhir + statistik unduh *(non-owner: milik sendiri)* |
| `/revoke <token\|alias\|#id>` | Admin | Cabut link seketika *(link berbayar: link pribadi pembeli ikut tercabut)* |
| `/publish` · `/unpublish <id>` | Admin | Tampilkan / tarik link dari katalog publik |
| `/extend <id> <durasi>` | Admin | Perpanjang masa aktif *(link permanen tidak diubah; link pembeli ikut diperpanjang)* |
| `/search <kata>` | Admin | Cari file dari label, alias, kategori, tag, atau caption *(non-owner: milik sendiri)* |
| `/stats` | Admin | Ringkasan statistik *(non-owner: link sendiri; owner: global + penjualan Stars)* |
| `/ban` · `/unban <user_id>` | Admin | Blokir / buka blokir user *(non-owner: hanya user biasa non-premium/non-pembeli, dan hanya bisa mencabut ban buatannya sendiri)* |
| `/batch <awal> <akhir> [opsi]` | **Owner** | Buat 1 link untuk rentang hingga 501 post di database channel |
| `/users` | **Owner** | Statistik pengguna & penjualan global |
| `/broadcast` | **Owner** | Reply pesan atau `/broadcast teks` (antrean persisten, aman restart) |
| `/cancelbroadcast <id>` | **Owner** | Hentikan broadcast yang sedang berjalan |
| `/resetfsub <user_id>` | **Owner** | Reset assignment channel force-subscribe user |
| `/backup` | **Owner** | Unduh salinan database SQLite + checksum SHA-256 |
| `/export` | **Owner** | Ekspor seluruh katalog publik ke file CSV |
| `/refund <charge_id>` | **Owner** | Kembalikan Telegram Stars + cabut entitlement otomatis |

---

### 🔧 Konfigurasi, Backup & Operasi

- **Semua pengaturan ada di `.env`** (lihat [`.env.example`](.env.example)): masa aktif default (`DEFAULT_LINK_TTL`), auto-delete (`AUTO_DELETE_SECONDS`), proteksi konten (`PROTECT_CONTENT=true`), aturan video (`VIDEO_LINK_TTL=never`, `VIDEO_AUTO_DELETE_SECONDS=0`), rotasi force-sub (`FORCE_SUB_POOL`, `FORCE_SUB_FIXED`, `FORCE_SUB_MODE`), sponsor (`ADS_ENABLED`, `ADS_LINKS`), hingga harga Premium (`PREMIUM_PRICE_STARS`, `PREMIUM_DAYS`).
- **Fail-fast & ramah VPS:** Typo sekecil apa pun di `.env` langsung ditolak saat start dengan pesan jelas, sementara variabel host dari aplikasi lain (`DATABASE_URL`, `API_KEY`, `DB_HOST`) tidak akan mengganggu bot.
- **Aktifkan Inline Mode sekali saja** di `@BotFather` (`/mybots` → Bot Settings → Inline Mode → ON) supaya pencarian `@namabot kata_kunci` jalan.
- **Backup:** Owner ketik `/backup` → simpan file `.db` + cocokkan checksum SHA-256.
- **Restore (Docker volume `bot-data`):**
  1. `docker compose down`
  2. Salin backup ke volume dan hapus file WAL lama:
     ```bash
     docker compose run --rm -v "$PWD/backup.db:/restore.db:ro" bot sh -c \
       'rm -f /app/data/bot.db /app/data/bot.db-wal /app/data/bot.db-shm && cp /restore.db /app/data/bot.db'
     ```
  3. `docker compose up -d` lalu verifikasi dengan `/stats`.
  *(Jika menjalankan via Python venv lokal, cukup matikan bot, hapus `data/bot.db*`, salin backup menjadi `data/bot.db`, lalu nyalakan lagi.)*
- **Satu instance saja:** Jangan jalankan dua instance bot dengan token/database yang sama bersamaan — proteksi lock aktif otomatis di Linux/Docker (`fcntl`) maupun Windows (`msvcrt`).
- **Ingin lihat jeroan kodenya?** Baca peta modul dan *security invariants* di [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

### ❓ Masih Mikir-Mikir?

- **"Setup-nya ribet nggak?"** — Cuma isi 5 baris di `.env`, jalankan 1 perintah Docker, beres dalam 2 menit.
- **"Aman buat jualan beneran?"** — Transaksi Stars tercatat di ledger idempoten (anti-dobel, tahan restart), link terkunci per pembeli, password PBKDF2, token di-hash, dan sudah lewat 94 automated tests.
- **"Ada biaya bulanan tersembunyi?"** — Nggak ada. 100% open-source dan pakai SQLite bawaan. Kamu cuma butuh VPS murah (RAM 512 MB aja lebih dari cukup).
- **"Kalau link keburu bocor gimana?"** — Ketik `/revoke`, 1 detik langsung mati (termasuk seluruh link pembeli jika produk berbayar, lengkap dengan daftar user terdampak buat refund).

**Ngapain masih kerja manual kalau bot bisa handle semuanya 24/7?**  
⭐ **Star repo ini**, clone, deploy ke VPS-mu, dan biarkan `muse-and-i` kerja buat kamu.

---

## 🇬🇧 English

### Still forwarding files manually one by one? *Yeah, let's stop doing that.* 😮‍💨

Whether you sell digital products, run a Telegram channel network, or share resources with a community, the same headaches always show up:
- Every request means another manual forward.
- Paid files leak into random groups five minutes after delivery.
- "Join my channel first" is just an empty ask unless something enforces it.
- Most open-source file-sharing bots feel half-baked — forcing you to spin up MongoDB, lacking real security, or breaking the moment real money is on the line.

**Meet `muse-and-i`.**  
Drop a file into the bot once. It stores it in your private vault channel and hands back **one smart link**. You set the rules: channel gate, password lock, download quota, expiry timer, or **native checkout via Telegram Stars**.

> ⚡ **TL;DR:** Private file vault + smart channel gatekeeper + 24/7 automated cashier — packed into one self-hosted Telegram bot with **zero external database bills**.

---

### 🔥 4 Reasons Builders Switch to `muse-and-i`

#### 1. 📦 Drop Once, Ship Anywhere
Send or forward any file, an **entire album** (bundled into 1 link automatically), or **batch up to 501 posts**. Add clean aliases (`--alias ebook-2026`), multi-word labels (`--label "Creator Guide 2026"`), and get an **instant QR code** ready for socials or posters. Duplicate uploads are caught automatically, and **videos** default to never expiring and never auto-deleting unless you say otherwise.

#### 2. 📈 Built-In Growth & Monetization Engine
- **Smart Rotating Force-Sub:** Managing 10–20 channels? Drop them into a pool. The bot automatically rotates active required channels (e.g., 2 active every 3 days) so every channel grows fairly — while respecting per-user assignment locks across all modes (`strict`, `balanced`, `loose`).
- **Sell Directly with Telegram Stars:** Add `--price 50` and get instant native Telegram checkout with zero third-party payment gateways. Buyers receive a **private bound link locked strictly to their account** — sharing it does nothing.
- **Premium Tier & Free-Tier Sponsors:** Offer `/premium` subscriptions (skip force-sub, skip sponsor buttons, optionally unlock all paid links). On the free tier, display clearly labeled **sponsor buttons** before delivery.
- **Opt-In Catalog & Inline Search:** Publish selected links (`--public`) with categories, tags, best-sellers, and instant `@yourbot keyword` inline search in any chat.

#### 3. 🛡️ Production-Grade Security (Not a Weekend Script)
- **Anti-Leak Defaults:** `PROTECT_CONTENT` is ON by default (blocks forwarding & saving). Link tokens are stored as SHA-256 hashes only, and exact tokens always resolve *before* case-insensitive aliases so no one can hijack an existing link.
- **Real Password Protection:** PBKDF2 (600k rounds), persistent DB password sessions (survives restarts, never leaks admin passwords to the vault), `/cancel` support, burst rate-limiting, plus 30-minute lockout + owner alert on 20 failed attempts in 10 minutes.
- **Bulletproof Payments & Quotas:** Idempotent payment ledger keyed by `charge_id` (restart-safe, replay-safe), delivery quota (`quota_used`) cleanly separated from analytics (`downloads`), and per-item partial delivery journaling with a 7-day retry TTL.
- **Strict Role Isolation:** Non-owner admins only manage their own links, see only their own stats, and cannot ban paying/premium users or override owner bans.

#### 4. ⚙️ Zero Extra Services, Live in 2 Minutes
Powered by **built-in SQLite** — no MongoDB, no extra containers, no monthly DB bill. Fail-fast `.env` validation catches typos immediately without clashing with unrelated host variables (`DATABASE_URL`, `API_KEY`, `DB_HOST`) on VPS/PaaS platforms. Backed by **94 automated tests**, clean modular architecture ([`ARCHITECTURE.md`](ARCHITECTURE.md)), cross-OS single-instance locking (Linux/Docker & Windows), and a hardened Docker image (non-root, read-only rootfs, heartbeat healthcheck).

---

### ⚔️ Ordinary Bots vs `muse-and-i`

| Feature | Ordinary File-Sharing Bots | **muse-and-i** |
|---|---|---|
| Expiring links & revoke | ✅ Basic | ✅ Flexible (`30m` · `12h` · `7d` · `2w` · forever) + `/extend` |
| 🔐 Per-link password | ❌ | ✅ PBKDF2 + persistent sessions + brute-force lockout + `/cancel` |
| 🎟️ Download limits / one-time | ❌ | ✅ `--max 100`, `--once`, rejected *before* gates when exhausted |
| 👥 Force-subscribe | 1 static channel | ✅ **Auto-rotating** 10–20+ channel pool + 3 modes + assignment lock |
| ⭐ Sell via Telegram Stars | ❌ | ✅ Native checkout + account-bound links + cascading `/refund` |
| 👑 Premium & Sponsor buttons | ❌ | ✅ `/premium` bypass + labeled free-tier sponsor buttons |
| 📚 Catalog & Inline Search | ❌ | ✅ Opt-in `/catalog`, categories, tags, best-sellers, `@bot keyword` |
| 📦 Batch & Albums | Limited | ✅ Auto album bundling + `/batch` up to **501 posts** |
| 🛡️ Security & Anti-Forward | Minimal | ✅ SHA-256 token hashes, `protect_content` default ON, strict admin tiers |
| 🗄️ Database & Cost | External MongoDB | ✅ **Built-in SQLite** — \$0 extra infrastructure cost |
| 📣 Broadcast | Fragile | ✅ Persistent restart-safe queue, `/cancelbroadcast`, auto-skip blocked |
| 💾 Backup & Export | ❌ | ✅ `/backup` + SHA-256 checksum & `/export` CSV catalog |

---

### 🎯 Built For

- **Digital Creators & Sellers** — sell ebooks, presets, templates, courses, or media directly inside Telegram with zero checkout friction.
- **Channel Network Operators** — turn downloads into an automated subscriber engine with fair channel rotation.
- **Communities & Teams** — organize archives and resources in a clean searchable catalog instead of flooding group chats.
- **Indie Hackers & Developers** — a clean, modular, battle-tested Python codebase (94 tests) ready for `docker compose up`.

---

### 🚀 How It Works

1. **Send or forward any file/album to the bot** → get your link + QR code immediately.
2. **Drop the link** in your channel, bio, group, or buyer chat.
3. **Recipients tap the link** → the bot verifies every rule (quota, Stars payment, force-sub, password) automatically.
4. **Stay in control** — check `/links` & `/stats`, kill leaks instantly with `/revoke`, or keep best-sellers alive with `/extend`.

Full control in a single command — reply to any file with:

```text
/genlink --expires 7d --max 100 --password secret123 --price 50 --label "Creator Guide 2026" --category "Digital Business" --tags ebook,promo --public --alias guide-2026
```

One line = pretty alias, 7-day expiry, 50 Stars price, 100 downloads per buyer, password lock, and live in the **Digital Business** catalog. 🔥

---

### ⚙️ Up and Running in 2 Minutes

All you need (all free):
1. A bot token from [@BotFather](https://t.me/BotFather)
2. `API_ID` & `API_HASH` from [my.telegram.org](https://my.telegram.org)
3. One private channel as your file vault (add your bot as **Admin**)

#### Option 1: Docker (Fastest & Recommended for VPS)

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
cp .env.example .env      # fill API_ID, API_HASH, BOT_TOKEN, OWNER_ID, DB_CHANNEL
chmod 600 .env
docker compose up -d --build
docker compose logs -f    # wait for "Preflight OK"
```

> The persistent `bot-data` named volume is created and owned automatically by Docker Compose — no manual folder setup or `PermissionError` crash loops.

#### Option 2: Python Virtualenv (Local / Linux / Windows)

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # fill the 5 required values
.venv/bin/python main.py
```

*(On Windows PowerShell, use `.venv\Scripts\...` instead of `.venv/bin/...`.)*

---

### 🕹️ Command Reference

**Everyone:**  
`/start` · `/help` · `/ping` · `/premium` (buy/extend Premium with Stars) · `/catalog` or `/katalog` (browse catalog) · `/cancel` (cancel active password prompt) · Inline `@yourbot keyword` in any chat.

| Command | Role | What It Does |
|---|---|---|
| *(send/forward file or album)* | Admin | Auto-store & generate link (album = 1 link) |
| `/menu` | Admin | Inline-button admin panel |
| `/genlink [options]` | Admin | Reply to a file for custom rules (`--expires`, `--max`, `--once`, `--password`, `--alias`, `--price`, `--category`, `--tags`, `--public`, `--label`, `--force`; supports quoted multi-word values) |
| `/links` | Admin | Last 10 links + download stats *(non-owner: own links only)* |
| `/revoke <token\|alias\|#id>` | Admin | Kill a link instantly *(paid links cascade to all buyer links)* |
| `/publish` · `/unpublish <id>` | Admin | Show or hide a link in the public catalog |
| `/extend <id> <duration>` | Admin | Extend expiry *(permanent links untouched; buyer links extend too)* |
| `/search <keyword>` | Admin | Search label, alias, category, tags, or caption *(non-owner: own links only)* |
| `/stats` | Admin | Statistics *(non-owner: own links; owner: global + Stars revenue)* |
| `/ban` · `/unban <user_id>` | Admin | Ban / unban users *(non-owner: ordinary non-premium/non-buyer users only, and can only lift their own bans)* |
| `/batch <start> <end> [opts]` | **Owner** | Bundle up to 501 database-channel posts into one link |
| `/users` | **Owner** | Global user & sales statistics |
| `/broadcast` | **Owner** | Reply to a message or `/broadcast text` (persistent restart-safe queue) |
| `/cancelbroadcast <id>` | **Owner** | Stop an active broadcast |
| `/resetfsub <user_id>` | **Owner** | Reset a user's force-subscribe channel assignment |
| `/backup` | **Owner** | Download SQLite database backup + SHA-256 checksum |
| `/export` | **Owner** | Export public catalog to CSV |
| `/refund <charge_id>` | **Owner** | Refund Telegram Stars + revoke buyer entitlement automatically |

---

### 🔧 Configuration, Backup & Operations

- **Everything lives in `.env`** (see [`.env.example`](.env.example)): default TTL (`DEFAULT_LINK_TTL`), auto-delete (`AUTO_DELETE_SECONDS`), content protection (`PROTECT_CONTENT=true`), video defaults (`VIDEO_LINK_TTL=never`, `VIDEO_AUTO_DELETE_SECONDS=0`), rotating force-sub (`FORCE_SUB_POOL`, `FORCE_SUB_FIXED`, `FORCE_SUB_MODE`), sponsor buttons (`ADS_ENABLED`, `ADS_LINKS`), and Premium pricing (`PREMIUM_PRICE_STARS`, `PREMIUM_DAYS`).
- **Fail-fast & PaaS-friendly:** Any typo in `.env` fails startup immediately with the exact variable name, while unrelated host env vars (`DATABASE_URL`, `API_KEY`, `DB_HOST`) won't break your deployment.
- **Enable Inline Mode once** in `@BotFather` (`/mybots` → Bot Settings → Inline Mode → ON) so `@yourbot keyword` works everywhere.
- **Backup:** Owner sends `/backup` → save the `.db` file and verify its SHA-256 checksum.
- **Restore (Docker `bot-data` volume):**
  1. `docker compose down`
  2. Copy backup into the volume and clear old WAL files:
     ```bash
     docker compose run --rm -v "$PWD/backup.db:/restore.db:ro" bot sh -c \
       'rm -f /app/data/bot.db /app/data/bot.db-wal /app/data/bot.db-shm && cp /restore.db /app/data/bot.db'
     ```
  3. `docker compose up -d` and verify with `/stats`.
  *(For local Python venv, stop the bot, remove `data/bot.db*`, copy backup as `data/bot.db`, and restart.)*
- **Single instance enforced:** Running two instances on the same database is automatically blocked on both Linux/Docker (`fcntl`) and Windows (`msvcrt`).
- **Want to inspect the internals?** Read the module map and security invariants in [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

### ❓ Still On The Fence?

- **"Is setup painful?"** — Five lines in `.env`, one Docker command, live in 2 minutes.
- **"Is it actually safe for paid products?"** — Idempotent Stars ledger (no double charges, restart-safe), account-bound buyer links, PBKDF2 passwords, hashed tokens, and 94 automated tests.
- **"Any hidden monthly costs?"** — Zero. 100% open-source with built-in SQLite. Runs effortlessly on a 512 MB RAM VPS.
- **"What if a link leaks?"** — `/revoke`. Dead in one second (and for paid links, every buyer link cascades automatically with an affected-buyer list for refunds).

**Stop doing manually what a bot can run 24/7.**  
⭐ **Star this repo**, clone it, deploy to your VPS, and let `muse-and-i` handle the rest.

---

<div align="center">

**muse-and-i** — *Satu link. Kendali penuh. Jalan sendiri 24/7.*  
*One link. Total control. Runs on autopilot.*

Inspired by [ndofox/teledrop-bot](https://github.com/ndofox/teledrop-bot), rebuilt from scratch for creators, channel operators, and builders.

</div>
