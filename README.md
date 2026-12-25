<div align="center">

# 🤖 muse-and-i

### Gudang file Telegram-mu. Satu link. Kendali penuh di tanganmu.
### *Your Telegram file vault. One link. Total control in your hands.*

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Telegram-Bot-26A5E4?logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/Database-SQLite%20built--in-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)

**[🇮🇩 Bahasa Indonesia](#-bahasa-indonesia) · [🇬🇧 English](#-english)**

</div>

---

## 🇮🇩 Bahasa Indonesia

### Berhenti mengunggah file yang sama berkali-kali. 🚫📤

Kamu punya ebook, video, dokumen, atau koleksi file yang ingin dibagikan lewat
Telegram — tapi setiap ada yang minta, kamu harus forward manual, file-nya
bocor ke mana-mana, dan kamu tidak tahu siapa yang sudah mengambilnya.

**muse-and-i mengubah semua itu.** Kirim file ke bot sekali saja. Bot
menyimpannya di channel database pribadimu dan memberimu **satu link sakti**.
Siapa pun yang membuka link itu langsung menerima file-nya — dengan syarat
yang **kamu** tentukan: harus join channel-mu dulu, harus tahu password-nya,
link-nya hangus dalam 7 hari, atau hanya boleh dipakai 100 kali. Kamu yang
pegang kendali. Selalu.

> 💡 Bayangkan: gudang file pribadi + petugas keamanan + kasir yang mencatat
> setiap pengambilan — semuanya dalam satu bot Telegram yang kamu miliki sendiri.

### ✨ Kenapa muse-and-i? Karena bot file-sharing biasa tidak cukup.

Bot sejenis (seperti teledrop-bot) hanya bisa membuat link yang kedaluwarsa.
**muse-and-i melangkah jauh lebih jauh:**

| Fitur | Bot biasa | **muse-and-i** |
|---|---|---|
| Link kedaluwarsa + cabut link | ✅ | ✅ masa aktif per-link: `30m` · `12h` · `7d` · `2w` · selamanya |
| 🔐 **Password per-link** | ❌ | ✅ setiap link punya kunci sendiri |
| 🎟️ **Batas unduh / sekali pakai** | ❌ | ✅ `--max 100`, `--once` — link hangus setelah dipakai |
| 📊 **Statistik per-link** | ❌ | ✅ tahu persis berapa unduhan & berapa orang unik |
| ⏳ **Perpanjang masa aktif** | ❌ | ✅ `/extend` — link populer tidak perlu dibuat ulang |
| 🔍 **Cari file tersimpan** | ❌ | ✅ `/search` — temukan file lama dalam sekejap |
| 👥 **Force-subscribe** | 1 channel | ✅ **rotasi otomatis** dari pool 10–20 channel, 2 aktif bergilir tiap 3 hari, 3 mode cek ulang (strict/balanced/loose) |
| 📦 **Batch** | ✅ | ✅ sampai **501 post dalam satu link** |
| 🛡️ **Keamanan token** | tersimpan apa adanya | ✅ hanya hash SHA-256 — database bocor pun link tetap aman |
| 🚫 **Ban + anti-spam** | ❌ | ✅ `/ban` dan rate-limit per user |
| ♻️ **Deteksi duplikat** | ❌ | ✅ file sama tidak menumpuk dua kali |
| 🗑️ **Auto-delete terkirim** | ✅ | ✅ persisten — tetap jalan walau bot restart |
| 🔒 **Protect content** | ❌ | ✅ file tidak bisa di-forward/disimpan penerima |
| 🗄️ **Database** | MongoDB eksternal | ✅ **SQLite bawaan** — nol layanan tambahan, nol biaya |
| 📣 **Broadcast** | ✅ | ✅ + laporan hasil & pembersihan user terblokir |
| 🏷️ **Alias link cantik** | ❌ | ✅ `--alias ebook-bisnis` |
| 📷 **QR code otomatis** | ❌ | ✅ setiap link baru |
| 🔔 **Notifikasi unduhan realtime** | ❌ | ✅ owner tahu saat file diambil |
| ⏰ **Pengingat kedaluwarsa** | ❌ | ✅ sebelum link hangus |
| 🛠️ **Menu admin tombol inline** | ❌ | ✅ `/menu` |
| ⭐ **Jual file via Telegram Stars** | ❌ | ✅ `--price 50` — bayar di bot, file terkirim otomatis |
| 👑 **Tier Premium** | ❌ | ✅ `/premium` — bebas join channel & sponsor |
| 🔒 **Link pribadi per pembeli** | ❌ | ✅ terikat akun pembeli, tidak bisa dibagi |
| 📚 **Katalog kategori & tag** | ❌ | ✅ `/catalog` + daftar terlaris |
| 🔎 **Inline search** | ❌ | ✅ `@bot kata_kunci` di chat mana pun |
| 💾 **Backup & ekspor CSV** | ❌ | ✅ `/backup`, `/export` |

### 🎯 Untuk siapa?

- **Pengelola channel** — jadikan file sebagai magnet: "join channel untuk
  mengunduh" bukan lagi janji kosong, tapi gerbang otomatis.
- **Penjual ebook / kursus / file digital** — satu link per pembeli, berpassword,
  berbatas unduh, tidak bisa di-forward. Produkmu, aturanmu.
- **Komunitas & tim** — bagikan materi, arsip, dan dokumen tanpa mengotori
  grup dan tanpa forward manual ke setiap anggota baru.
- **Siapa pun yang lelah** mengunggah ulang file yang sama untuk keseratus kalinya.

### 🚀 Cara pakai — semudah mengirim pesan

1. **Kirim/forward file apa pun ke bot** → link langsung jadi.
2. **Bagikan link-nya** di channel, grup, atau ke orang tertentu.
3. **Penerima klik link** → bot mengirimkan file-nya, setelah syaratmu
   (join channel / password) terpenuhi.
4. **Pantau & kendalikan** — `/links` untuk statistik, `/revoke` untuk
   mencabut link yang bocor, `/extend` untuk memperpanjang yang laris.

Mau kontrol maksimal dalam satu perintah?

```
/genlink --expires 7d --max 100 --password rahasia123
```

Artinya: link hidup 7 hari, maksimal 100 kali unduh, wajib password.
Satu baris. Kendali penuh. 🔥

### ⚙️ Mulai dalam hitungan menit

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
pip install -r requirements.txt
cp .env.example .env   # isi BOT_TOKEN, API_ID, API_HASH, OWNER_ID, DB_CHANNEL
python main.py
```

Atau dengan Docker:

```bash
cp .env.example .env   # isi kelima nilai wajib
mkdir -p data          # folder persisten database + session
docker compose up -d --build
docker compose logs -f # pastikan muncul "Preflight OK" dan bot online
```

Yang kamu butuhkan hanya: bot dari [@BotFather](https://t.me/BotFather),
`API_ID`/`API_HASH` dari [my.telegram.org](https://my.telegram.org), dan satu
channel privat sebagai database (jadikan bot admin di sana). Tanpa MongoDB,
tanpa server database, tanpa biaya bulanan untuk layanan tambahan.

### 🕹️ Daftar perintah

**Umum:** `/start` · `/help` · `/ping` · `/premium` (beli Premium via Stars)
· `/catalog` (jelajahi katalog; juga `@bot kata_kunci` inline di chat mana pun)

| Perintah admin | Fungsi |
|---|---|
| *(kirim/forward file atau album)* | Otomatis dibuatkan link (album = satu link) |
| `/menu` | Menu admin tombol inline |
| `/genlink --expires 7d --max 100 --password x --once --alias nama --price 50 --category Video --tags a,b --public --label teks --force` | Link dengan aturan khusus; `--public` wajib agar tampil di katalog, `--category/--tags` hanya metadata, `--price` menjual via Stars (`--max` = kuota per pembeli) |
| `/batch <awal> <akhir> [opsi]` | **Owner saja:** satu link untuk rentang post di database channel |
| `/links` | 10 link terakhir + statistik unduh |
| `/revoke <token\|alias\|#id>` | Cabut link seketika |
| `/publish` · `/unpublish <token\|alias\|#id>` | Tampilkan / tarik link dari katalog |
| `/extend <token\|alias\|#id> 7d` | Perpanjang masa aktif (link permanen tidak diubah) |
| `/search <kata>` | Cari dari label/alias/kategori/tag/caption |
| `/stats` · `/users` | Statistik bot |
| `/ban` · `/unban <user_id>` | Blokir / buka blokir user (ban admin khusus owner) |
| `/resetfsub <user_id>` | Reset assignment force-subscribe user |
| `/broadcast` | Umumkan ke semua pengguna (antrean persisten, aman restart) |
| `/backup` · `/export` · `/refund <charge_id>` | **Owner saja:** backup database + checksum, ekspor katalog CSV, refund Stars + cabut entitlement |

### 🔧 Konfigurasi

Semua diatur lewat `.env` (lihat `.env.example`): `DEFAULT_LINK_TTL`,
`AUTO_DELETE_SECONDS`, `PROTECT_CONTENT` (default **menyala**),
`FORCE_SUB_CHANNELS`, dan lainnya. Khusus **video**: link-nya secara default
**selamanya** (`VIDEO_LINK_TTL=never`) dan file terkirim **tidak dihapus**
(`VIDEO_AUTO_DELETE_SECONDS=0`), kecuali admin mengatur lain. Panel akses juga
bisa menampilkan tombol **sponsor berlabel** untuk tier gratis:
`ADS_ENABLED`, `ADS_COUNT` (jumlah tombol), `ADS_LINKS`, `ADS_BUTTON_TEXT`.
⚠️ Jangan pernah commit `.env` — sudah masuk `.gitignore`.


### 💾 Backup & Restore

- **Backup:** owner ketik `/backup` → bot mengirim file database + checksum
  SHA-256. Simpan di tempat aman (file berisi data pengguna & hash password);
  verifikasi checksum sebelum restore.
- **Restore:** 1) matikan bot (`docker compose down`), 2) hapus file lama
  `data/bot.db`, `data/bot.db-wal`, `data/bot.db-shm`, 3) salin file backup
  menjadi `data/bot.db`, 4) nyalakan lagi (`docker compose up -d`),
  5) verifikasi dengan `/stats`. File session Telegram di `data/` tidak
  termasuk backup database — menyalin seluruh folder `data/` berarti juga
  menyalin kredensial session bot, perlakukan seperti token.
- **Satu instance saja:** jangan jalankan dua bot dengan token/database yang
  sama (mis. lokal + VPS bersamaan); instance kedua ditolak otomatis.
- **Izin file:** `chmod 600 .env`; folder `data/` hanya untuk user bot.
- **Konfigurasi salah = bot menolak start** dengan pesan yang menyebut
  variabelnya (tidak ada nilai yang diubah diam-diam), termasuk channel
  force-subscribe privat tanpa invite link (`FORCE_SUB_INVITE_LINKS`).

### ❓ Masih ragu?

- *"Ribet nggak setup-nya?"* — Lima nilai di `.env`, satu perintah jalan.
  Docker bahkan lebih singkat.
- *"Aman nggak?"* — Token link hanya disimpan sebagai hash, password di-hash
  PBKDF2, ada ban + rate-limit, dan file bisa dibuat tidak bisa di-forward.
- *"Mahal nggak?"* — Gratis dan open-source. Database-nya SQLite bawaan;
  tidak ada layanan eksternal yang harus dibayar.
- *"Kalau link bocor?"* — `/revoke`. Selesai dalam satu detik.

**Tidak ada lagi alasan untuk forward file manual.** ⭐ Star repo ini, clone,
dan biarkan bot yang bekerja untukmu.

---

### 🛡️ Catatan keamanan & operasi (v1.2.0)

- **Python ≥3.10** (rekomendasi 3.12). Pakai venv: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python main.py`.
- **Inline mode**: aktifkan sekali di @BotFather (`/mybots` → Bot Settings → Inline Mode → ON) agar pencarian `@namabot kata_kunci` bekerja. Katalog juga bisa dibuka dengan `/catalog` atau `/katalog`.
- **Admin non-owner** hanya mengelola link buatannya sendiri, hanya melihat statistik linknya, dan hanya bisa ban user biasa non-premium/non-pembeli serta mencabut ban buatannya sendiri; **/batch, /users, broadcast, /cancelbroadcast, /resetfsub, /backup, /export, /refund khusus owner**.
- **Revoke link berbayar** mencabut link pribadi semua pembeli; owner menerima daftar pembeli terdampak untuk refund. `/extend` induk ikut memperpanjang link pembeli.
- **Password** minimal 6 karakter dan tidak boleh berbentuk perintah bot (`/premium` dll.); 20 tebakan salah/10 menit mengunci link 30 menit dan meng-alarm owner.
- **Pengiriman parsial** memakai jurnal per item: retry hanya mengirim sisa file, kuota hanya kembali bila nol file terkirim.
- **Update offline** (pembayaran/refund/perintah saat bot mati) diputar ulang saat start; perintah di-dedup persisten, pembayaran/refund idempoten lewat ledger `charge_id`.
- **Docker** memakai named volume `bot-data` (uid 1000) supaya tidak crash-loop karena kepemilikan folder. Migrasi data lama dari `./data`: `docker compose run --rm -v "$PWD/data:/lama" bot sh -c 'cp -a /lama/. /app/data/'` sebelum start pertama, atau tetap pakai bind-mount dengan `chown 1000:1000 data`. Status `unhealthy` tidak otomatis me-restart container — pasang monitoring eksternal bila perlu.

## 🇬🇧 English

### Stop uploading the same file over and over again. 🚫📤

You have ebooks, videos, documents, or a whole file collection to share on
Telegram — but every request means forwarding manually, your files leak
everywhere, and you never know who actually grabbed them.

**muse-and-i changes everything.** Send a file to the bot once. It stores it
in your private database channel and hands you **one magic link**. Anyone who
opens that link instantly receives the file — under rules **you** set: join
your channel first, know the password, link expires in 7 days, or only 100
downloads allowed. You hold the keys. Always.

> 💡 Think of it as a private file vault + a security guard + a cashier who
> logs every pickup — all inside one Telegram bot that you own.

### ✨ Why muse-and-i? Because ordinary file-sharing bots aren't enough.

Similar bots (like teledrop-bot) can only make expiring links.
**muse-and-i goes far beyond:**

| Feature | Ordinary bots | **muse-and-i** |
|---|---|---|
| Expiring links + revoke | ✅ | ✅ per-link lifetime: `30m` · `12h` · `7d` · `2w` · forever |
| 🔐 **Per-link password** | ❌ | ✅ every link has its own key |
| 🎟️ **Download limits / one-time links** | ❌ | ✅ `--max 100`, `--once` — the link burns after use |
| 📊 **Per-link statistics** | ❌ | ✅ know exactly how many downloads & unique users |
| ⏳ **Extend lifetime** | ❌ | ✅ `/extend` — popular links never need recreating |
| 🔍 **Search stored files** | ❌ | ✅ `/search` — find old files in a blink |
| 👥 **Force-subscribe** | 1 channel | ✅ **automatic rotation** from a 10–20 channel pool, 2 active rotating every 3 days, 3 recheck modes (strict/balanced/loose) |
| 📦 **Batch links** | ✅ | ✅ up to **501 posts in a single link** |
| 🛡️ **Token security** | stored as-is | ✅ SHA-256 hashes only — a leaked database leaks no links |
| 🚫 **Ban + anti-spam** | ❌ | ✅ `/ban` and per-user rate limiting |
| ♻️ **Duplicate detection** | ❌ | ✅ the same file never piles up twice |
| 🗑️ **Auto-delete deliveries** | ✅ | ✅ persistent — survives bot restarts |
| 🔒 **Protect content** | ❌ | ✅ recipients can't forward or save the file |
| 🗄️ **Database** | external MongoDB | ✅ **built-in SQLite** — zero extra services, zero cost |
| 📣 **Broadcast** | ✅ | ✅ + result report & blocked-user cleanup |
| 🏷️ **Pretty link aliases** | ❌ | ✅ `--alias ebook-business` |
| 📷 **Automatic QR codes** | ❌ | ✅ for every new link |
| 🔔 **Realtime download notifications** | ❌ | ✅ the owner knows the moment a file is taken |
| ⏰ **Expiry reminders** | ❌ | ✅ before a link dies |
| 🛠️ **Inline admin menu** | ❌ | ✅ `/menu` |
| ⭐ **Sell files via Telegram Stars** | ❌ | ✅ `--price 50` — pay in-bot, file delivered automatically |
| 👑 **Premium tier** | ❌ | ✅ `/premium` — no channel joins, no sponsor buttons |
| 🔒 **Per-buyer private links** | ❌ | ✅ bound to the buyer's account, cannot be shared |
| 📚 **Category & tag catalog** | ❌ | ✅ `/catalog` + best-sellers list |
| 🔎 **Inline search** | ❌ | ✅ `@bot keyword` in any chat |
| 💾 **Backup & CSV export** | ❌ | ✅ `/backup`, `/export` |

### 🎯 Who is it for?

- **Channel owners** — turn files into magnets: "join to download" stops being
  an empty promise and becomes an automatic gate.
- **Sellers of ebooks / courses / digital goods** — one password-protected,
  download-limited, non-forwardable link per buyer. Your product, your rules.
- **Communities & teams** — share materials and archives without flooding the
  group or forwarding manually to every new member.
- **Anyone tired** of re-uploading the same file for the hundredth time.

### 🚀 How it works — as easy as sending a message

1. **Send/forward any file to the bot** → your link is ready instantly.
2. **Share the link** in your channel, group, or with specific people.
3. **They click the link** → the bot delivers the file, once your conditions
   (join channel / password) are met.
4. **Monitor & control** — `/links` for statistics, `/revoke` to kill a leaked
   link, `/extend` to keep a bestseller alive.

Maximum control in a single command:

```
/genlink --expires 7d --max 100 --password secret123
```

That means: the link lives 7 days, allows at most 100 downloads, and requires
a password. One line. Total control. 🔥

### ⚙️ Up and running in minutes

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
pip install -r requirements.txt
cp .env.example .env   # fill in BOT_TOKEN, API_ID, API_HASH, OWNER_ID, DB_CHANNEL
python main.py
```

Or with Docker:

```bash
cp .env.example .env   # fill in the five required values
mkdir -p data          # persistent database + session folder
docker compose up -d --build
docker compose logs -f # look for "Preflight OK" and the bot online
```

All you need: a bot from [@BotFather](https://t.me/BotFather),
`API_ID`/`API_HASH` from [my.telegram.org](https://my.telegram.org), and one
private channel as the database (make the bot an admin there). No MongoDB,
no database server, no monthly bill for extra services.

### 🕹️ Commands

**Everyone:** `/start` · `/help` · `/ping` · `/premium` (buy Premium with
Stars) · `/catalog` (browse the catalog; also `@bot keyword` inline anywhere)

| Admin command | What it does |
|---|---|
| *(send/forward a file or album)* | Link created automatically (album = one link) |
| `/menu` | Inline-button admin menu |
| `/genlink --expires 7d --max 100 --password x --once --alias name --price 50 --category Video --tags a,b --public --label text --force` | Link with custom rules; `--public` is required to appear in the catalog, `--category/--tags` are metadata only, `--price` sells via Stars (`--max` = per-buyer quota) |
| `/batch <start> <end> [options]` | **Owner only:** one link for a range of database-channel posts |
| `/links` | Last 10 links + download statistics |
| `/revoke <token\|alias\|#id>` | Revoke a link instantly |
| `/publish` · `/unpublish <token\|alias\|#id>` | Show / hide a link in the catalog |
| `/extend <token\|alias\|#id> 7d` | Extend a link's lifetime (permanent links are untouched) |
| `/search <keyword>` | Search label/alias/category/tags/caption |
| `/stats` · `/users` | Bot statistics |
| `/ban` · `/unban <user_id>` | Block / unblock a user (banning admins is owner-only) |
| `/resetfsub <user_id>` | Reset a user's force-subscribe assignment |
| `/broadcast` | Announce to all users (persistent queue, restart-safe) |
| `/backup` · `/export` · `/refund <charge_id>` | **Owner only:** database backup + checksum, catalog CSV export, Stars refund + entitlement revocation |

### 🔧 Configuration

Everything lives in `.env` (see `.env.example`): `DEFAULT_LINK_TTL`,
`AUTO_DELETE_SECONDS`, `PROTECT_CONTENT` (**on** by default),
`FORCE_SUB_CHANNELS`, and more. For **videos** specifically: links last
**forever** by default (`VIDEO_LINK_TTL=never`) and delivered files are
**never auto-deleted** (`VIDEO_AUTO_DELETE_SECONDS=0`) unless the admin
configures otherwise. The access panel can also show clearly-labelled
**sponsor buttons** for the free tier: `ADS_ENABLED`, `ADS_COUNT`,
`ADS_LINKS`, `ADS_BUTTON_TEXT`.
⚠️ Never commit `.env` — it's already in `.gitignore`.


### 💾 Backup & Restore

- **Backup:** the owner sends `/backup` → the bot replies with the database
  file + SHA-256 checksum. Store it safely (it contains user data and
  password hashes); verify the checksum before restoring.
- **Restore:** 1) stop the bot (`docker compose down`), 2) delete
  `data/bot.db`, `data/bot.db-wal`, `data/bot.db-shm`, 3) copy the backup
  in as `data/bot.db`, 4) start again (`docker compose up -d`),
  5) verify with `/stats`. The Telegram session file in `data/` is not part
  of the database backup — copying the whole `data/` folder also copies bot
  session credentials; treat it like the token.
- **One instance only:** never run two bots on the same token/database
  (e.g. local + VPS); the second instance is refused automatically.
- **File permissions:** `chmod 600 .env`; keep `data/` private to the bot user.
- **Bad configuration = the bot refuses to start** with a message naming the
  variable (nothing is silently clamped), including private force-subscribe
  channels without an invite link (`FORCE_SUB_INVITE_LINKS`).

### ❓ Still hesitating?

- *"Is setup complicated?"* — Five values in `.env`, one command to run.
  Docker is even shorter.
- *"Is it safe?"* — Link tokens are stored only as hashes, passwords are
  PBKDF2-hashed, ban + rate limiting are built in, and files can be made
  non-forwardable.
- *"Is it expensive?"* — Free and open-source. The database is built-in
  SQLite; there is no external service to pay for.
- *"What if a link leaks?"* — `/revoke`. Done in one second.

**There is no reason left to forward files manually.** ⭐ Star this repo,
clone it, and let the bot do the work for you.

---

<div align="center">

**muse-and-i** — *Satu link. Kendali penuh. Tanpa ribet.*
*One link. Total control. Zero hassle.*

Inspired by the concept of [ndofox/teledrop-bot](https://github.com/ndofox/teledrop-bot),
rewritten from scratch with a whole new league of features.

</div>

### 🛡️ Security & operations notes (v1.2.0)

- **Python ≥3.10** (3.12 recommended); use a venv.
- Enable **inline mode** once in @BotFather for `@botname keyword` catalog search; `/catalog` and `/katalog` also work.
- **Non-owner admins** manage only their own links, see only their own link statistics, and can only ban ordinary non-premium/non-buyer users and lift their own bans; **/batch, /users, broadcast, /cancelbroadcast, /resetfsub, /backup, /export, /refund are owner-only**.
- Revoking a paid link cascades to every buyer's private link (owner gets the affected-buyer list for refunds); extending the parent extends buyer links.
- Passwords need ≥6 characters and must not look like a bot command (`/premium` etc.); 20 wrong guesses/10 min locks the link for 30 min with an owner alarm.
- Partial deliveries use a per-item journal: retries send only the missing files; quota is returned only when zero files were delivered.
- Offline updates replay on startup; commands use persistent dedup, payments/refunds are idempotent via the `charge_id` ledger.
- Docker uses the named volume `bot-data` (uid 1000) to avoid bind-mount ownership crash-loops; migrate an old `./data` folder before first start (see Indonesian section) or `chown 1000:1000 data` if you keep a bind mount. An `unhealthy` status does not auto-restart the container.
