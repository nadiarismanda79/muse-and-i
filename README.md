<div align="center">

# 🤖 muse-and-i

### Gudang file Telegram-mu, mesin pertumbuhan channel-mu, dan kasir Stars-mu — dalam satu bot yang kamu miliki sendiri.
### *Your Telegram file vault, channel-growth engine, and Stars cashier — in one bot you own outright.*

**Satu link. Aturanmu. Subscriber bertambah, file terjual, kamu tidur nyenyak.**
***One link. Your rules. Subscribers grow, files sell, you sleep well.***

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Telegram-Bot-26A5E4?logo=telegram&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-94%20passing-brightgreen)
![SQLite](https://img.shields.io/badge/Database-SQLite%20built--in-003B57?logo=sqlite&logoColor=white)
![Telegram Stars](https://img.shields.io/badge/Telegram%20Stars-payments-FFB800?logo=telegram&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)

**[🇮🇩 Bahasa Indonesia](#-bahasa-indonesia) · [🇬🇧 English](#-english)**

</div>

---

## 🇮🇩 Bahasa Indonesia

### Capek jadi kurir file manual? Berhenti. 🚫📤

Jujur saja, hidupmu sekarang kira-kira begini: ada yang minta ebook, kamu
forward. Ada yang minta video, kamu upload ulang. Link file-mu menyebar ke
grup yang tidak kamu kenal, subscriber channel-mu stagnan karena tidak ada
alasan untuk join, dan kalau mau jualan file digital kamu harus mikirin
payment gateway, server database berbayar, dan risiko uang pembeli nyangkut
kalau server restart di tengah transaksi.

**muse-and-i mengakhiri semua itu.** Kirim file ke bot **sekali saja**. Bot
menyimpannya di channel database pribadimu dan memberimu **satu link sakti**.
Siapa pun yang membuka link itu menerima file-nya — tapi hanya setelah
melewati gerbang yang **kamu** tentukan: join channel-mu dulu, masukkan
password, bayar pakai Telegram Stars, atau cukup klik. Link bisa hangus
dalam 7 hari, hanya boleh dipakai 100 kali, atau hidup selamanya. Kamu yang
pegang kendali. Selalu.

> 💡 Bayangkan punya **gudang pribadi** yang tidak pernah tidur, **satpam**
> yang memeriksa setiap tamu, **kasir** yang mencatat dan menagih dengan
> rapi, dan **mesin promo** yang mengarahkan setiap pengambil file untuk
> join channel-mu — semuanya dalam satu bot Telegram milikmu sendiri,
> tanpa sewa database, tanpa biaya bulanan untuk layanan tambahan.

### 🚀 4 Mesin Utama dalam Satu Bot

#### 📦 1. Vault & Link Pintar — upload sekali, bagikan selamanya

- **Album = 1 link.** Kirim/forward file atau album, link langsung jadi.
- **Batch sampai 501 post** dalam satu link (owner) — cocok untuk koleksi
  besar yang sudah ada di database channel.
- **Alias cantik** (`--alias ebook-2026`) yang mudah diingat dan dibagikan,
  plus **QR code otomatis** untuk setiap link baru — siap ditempel di
  poster atau story.
- **Deteksi duplikat**: file yang sama tidak menumpuk dua kali di gudang.
- **Opsi multi-kata bertanda kutip**: `--label "Ebook Bisnis 2026"`,
  `--category "Bisnis Digital"` — label dan kategori manusiawi, bukan
  kode-kodean.
- **Aturan khusus video selamanya**: link video secara default tidak
  kedaluwarsa dan file video terkirim tidak di-auto-delete, kecuali kamu
  mengatur lain. Konten andalanmu tidak hilang diam-diam.
- Masa aktif per-link fleksibel (`30m` · `12h` · `7d` · `2w` · selamanya),
  `/extend` untuk memperpanjang yang laris, `/revoke` untuk mencabut yang
  bocor — dalam satu detik.

#### 🛡️ 2. Keamanan Kelas Produksi — bukan skrip hobi

- **Token link hanya disimpan sebagai hash SHA-256**, dan token dicek
  **sebelum** alias. Database bocor pun, tidak ada link yang bisa dipanen.
- **Password per-link di-hash PBKDF2** (600.000 putaran), dengan
  **lockout**: 20 tebakan salah dalam 10 menit mengunci link 30 menit dan
  meng-alarm owner. Sesi prompt password **persisten di database** dan bisa
  dibatalkan dengan `/cancel` — teks password tidak akan pernah ter-upload
  jadi file gudang, bahkan setelah bot restart.
- **`protect_content` aktif secara default**: file terkirim tidak bisa
  di-forward atau disimpan penerima.
- **Kuota terpisah dari statistik**: batas unduh (`--max`, `--once`) tidak
  pernah rusak oleh angka statistik, dan sebaliknya.
- **Pengiriman parsial berjurnal**: kalau koneksi putus di tengah batch,
  retry hanya mengirim sisa file — dan hak retry itu hidup **7 hari**,
  bukan selamanya menggantung.
- **Owner vs admin non-owner super ketat**: admin hanya mengelola link
  buatannya sendiri, hanya melihat statistik linknya, hanya bisa ban user
  biasa non-premium/non-pembeli, dan hanya bisa mencabut ban buatannya
  sendiri. `/batch`, `/users`, broadcast, backup, ekspor, dan refund
  khusus owner. Satu admin nakal tidak bisa menguras gudangmu.

#### 📈 3. Mesin Pertumbuhan & Monetisasi — file-mu bekerja untukmu

- **Mesin pertumbuhan channel otomatis**: rotasi force-subscribe dari pool
  **10–20 channel**, digilir secara adil (default 2 aktif, berganti tiap
  3 hari) **tanpa mengusir anggota lama** — assignment lock menjaga user
  lama tetap ditagih channel yang ditugaskan saat pertama lolos. Tiga mode
  cek ulang: **strict / balanced / loose**, plus channel utama yang selalu
  wajib di luar rotasi.
- **Ubah bot jadi mesin jualan 24/7 tanpa payment gateway**: jual file
  langsung via **Telegram Stars** (`--price 50`). Link pembeli **terkunci
  ke akunnya** dan tidak bisa dibagi, pembelian yang sama **tidak pernah
  ditagih dua kali**, dan pembayaran yang terputus karena server mati di
  tengah transaksi **dilanjutkan otomatis** — uang pembeli tidak nyangkut,
  file tidak hilang. Refund mencabut entitlement secara cascade, dan
  revoke link induk ikut mencabut akses semua pembeli.
- **Paket Premium** via `/premium`: bebas join channel dan bebas tombol
  sponsor — dan secara default (bisa dimatikan) Premium juga membuka semua
  link berbayar, model langganan sekali bayar.
- **Tombol sponsor berlabel** di panel akses untuk tier gratis: monetisasi
  tambahan yang jujur, jelas terlabel, dan hilang untuk user Premium.
- **Katalog publik opt-in ketat** (`/catalog` atau `/katalog`) per kategori
  dan tag, lengkap dengan daftar Terlaris — hanya link `--public` eksplisit
  yang tampil, link rahasia tidak pernah bocor ke katalog. Plus
  **inline search** `@bot kata_kunci` di chat mana pun.

#### ⚙️ 4. Nol Ribet, Nol Biaya Bulanan — jalan, lalu lupakan

- **SQLite bawaan.** Tanpa MongoDB, tanpa server database terpisah, tanpa
  tagihan bulanan untuk layanan tambahan. Satu file database, selesai.
- **Validasi `.env` fail-fast yang ramah VPS/PaaS**: konfigurasi salah =
  bot menolak start sambil menyebut variabel yang bermasalah; typo
  tertangkap, tapi variabel environment generik milik layanan lain di
  host-mu tidak membuat bot menolak jalan.
- **Backup + checksum SHA-256** (`/backup`) dan **ekspor katalog CSV**
  (`/export`) — datamu bisa diverifikasi dan dibawa pergi kapan pun.
- **Single-instance lock** di Linux/Docker maupun Windows: instance kedua
  dengan database yang sama ditolak otomatis, tidak ada drama dua bot
  berebut.
- **Docker hardened**: non-root, filesystem read-only, named volume
  otomatis, healthcheck berbasis heartbeat. Dibangun sekelas sistem
  produksi, bukan skrip hobi: arsitektur modular rapi (lihat
  [ARCHITECTURE.md](ARCHITECTURE.md)), diverifikasi **94 test otomatis**,
  diaudit berlapis, dan siap jalan di VPS via Docker dalam hitungan menit.

### ⚔️ Bot Biasa vs muse-and-i

Bot file-sharing biasa hanya bisa membuat link yang kedaluwarsa. Bandingkan
sendiri:

| Fitur | Bot biasa | **muse-and-i** |
|---|---|---|
| Link kedaluwarsa + cabut link | ✅ | ✅ masa aktif per-link: `30m` · `12h` · `7d` · `2w` · selamanya |
| 🔐 **Password per-link** | ❌ | ✅ PBKDF2 + lockout + alarm owner |
| 🎟️ **Batas unduh / sekali pakai** | ❌ | ✅ `--max 100`, `--once` — kuota terpisah dari statistik |
| 📊 **Statistik per-link** | ❌ | ✅ unduhan & user unik, scoped per admin |
| ⏳ **Perpanjang masa aktif** | ❌ | ✅ `/extend`, termasuk link pembeli |
| 🔍 **Cari file tersimpan** | ❌ | ✅ `/search` label/alias/kategori/tag/caption |
| 👥 **Force-subscribe** | 1 channel | ✅ **rotasi otomatis** pool 10–20 channel, assignment lock, 3 mode |
| 📦 **Batch** | ✅ | ✅ sampai **501 post dalam satu link** (owner) |
| 🛡️ **Keamanan token** | tersimpan apa adanya | ✅ hash SHA-256 saja, token dicek sebelum alias |
| 🚫 **Ban + anti-spam** | ❌ | ✅ `/ban` bertingkat + rate-limit per user |
| ♻️ **Deteksi duplikat** | ❌ | ✅ file sama tidak menumpuk dua kali |
| 🗑️ **Auto-delete terkirim** | ✅ | ✅ persisten — tetap jalan walau bot restart |
| 🔒 **Protect content** | ❌ | ✅ aktif default, tidak bisa di-forward/disimpan |
| 🗄️ **Database** | MongoDB eksternal | ✅ **SQLite bawaan** — nol layanan tambahan, nol biaya |
| 📣 **Broadcast** | ✅ | ✅ antrean persisten + laporan + pembersihan user terblokir |
| 🏷️ **Alias link cantik** | ❌ | ✅ `--alias ebook-2026` |
| 📷 **QR code otomatis** | ❌ | ✅ setiap link baru |
| 🔔 **Notifikasi unduhan realtime** | ❌ | ✅ owner tahu saat file diambil |
| ⏰ **Pengingat kedaluwarsa** | ❌ | ✅ sebelum link hangus |
| 🛠️ **Menu admin tombol inline** | ❌ | ✅ `/menu` |
| ⭐ **Jual file via Telegram Stars** | ❌ | ✅ `--price 50`, anti-dobel tagih, anti-hilang saat restart |
| 👑 **Tier Premium** | ❌ | ✅ `/premium` — bebas join channel & sponsor |
| 🔒 **Link pribadi per pembeli** | ❌ | ✅ terikat akun pembeli, tidak bisa dibagi |
| 📚 **Katalog kategori & tag** | ❌ | ✅ opt-in ketat, `/catalog` + Terlaris |
| 🔎 **Inline search** | ❌ | ✅ `@bot kata_kunci` di chat mana pun |
| 💾 **Backup & ekspor CSV** | ❌ | ✅ `/backup` + checksum SHA-256, `/export` |
| 🧪 **Test otomatis** | ❌ | ✅ **94 test** hijau |

### 🎯 Cocok untuk siapa?

- **Pengelola jaringan channel** — *"File ini gratis, tapi join dulu ya."*
  Dengan rotasi pool, 10–20 channel-mu kebagian subscriber bergantian
  secara adil, tanpa kamu atur manual dan tanpa mengusir anggota lama.
- **Penjual ebook / kursus / aset digital** — satu link per pembeli,
  terikat akunnya, berpassword bila mau, berbatas unduh, tidak bisa
  di-forward. Bayar via Stars, file terkirim otomatis, kamu tidak perlu
  online. Produkmu, aturanmu, kasirmu tidak pernah tidur.
- **Komunitas & tim** — materi, arsip, dan dokumen dibagikan lewat satu
  link katalog yang rapi, bukan forward manual ke setiap anggota baru dan
  bukan mengotori grup.
- **Creator** — jadikan file bonus sebagai magnet subscriber, jual karya
  premium langsung di Telegram, dan biarkan katalog + inline search
  mempromosikan karyamu di chat mana pun.

### 🪄 Cara pakai & perintah sakti

1. **Kirim/forward file atau album ke bot** → link langsung jadi
   (album = satu link), lengkap dengan QR code.
2. **Bagikan link-nya** di channel, grup, atau ke orang tertentu.
3. **Penerima klik link** → bot memeriksa syaratmu (join channel /
   password / pembayaran), lalu mengirimkan file-nya.
4. **Pantau & kendalikan** — `/links` untuk statistik, `/revoke` untuk
   mencabut link yang bocor, `/extend` untuk memperpanjang yang laris.

Mau kontrol maksimal dalam satu perintah? Reply file-nya dengan:

```
/genlink --expires 7d --max 100 --password rahasia123 --price 50 --label "Ebook Bisnis 2026" --category "Bisnis Digital" --tags ebook,promo --public --alias ebook-2026
```

Artinya: link hidup 7 hari, kuota 100 unduh per pembeli, wajib password,
dijual seharga 50 Stars, tampil di katalog kategori "Bisnis Digital"
dengan label dan tag yang manusiawi, dan bisa dibuka lewat alias
`ebook-2026`. Satu baris. Kendali penuh. 🔥

### ⚡ Quickstart 2 menit

Yang kamu butuhkan hanya: bot dari [@BotFather](https://t.me/BotFather),
`API_ID`/`API_HASH` dari [my.telegram.org](https://my.telegram.org), dan
satu channel privat sebagai database (jadikan bot admin di sana). Isi lima
nilai wajib di `.env`, dan bot-mu hidup.

**Docker (disarankan untuk VPS):**

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
cp .env.example .env   # isi BOT_TOKEN, API_ID, API_HASH, OWNER_ID, DB_CHANNEL
docker compose up -d --build
docker compose logs -f # pastikan muncul "Preflight OK" dan bot online
```

Tidak perlu membuat folder data manual — `docker-compose.yml` memakai
**named volume `bot-data`** yang dibuat otomatis dan terpasang di
`/app/data`, jadi database dan session aman dari crash-loop kepemilikan
folder.

**Python langsung** (≥3.10, disarankan 3.12):

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # isi kelima nilai wajib
.venv/bin/python main.py
```

### 🕹️ Daftar perintah lengkap

**Umum** — untuk semua pengguna:

| Perintah | Fungsi |
|---|---|
| `/start` | Mulai / ambil file dari link |
| `/help` | Panduan perintah |
| `/ping` | Cek bot aktif |
| `/premium` | Beli/perpanjang Premium via Telegram Stars |
| `/catalog` (`/katalog`) | Jelajahi katalog publik per kategori + Terlaris |
| `/cancel` | Batalkan prompt password yang sedang aktif |
| `@bot kata_kunci` | Inline search katalog di chat mana pun |

**Admin** — owner otomatis admin; admin tambahan lewat `ADMINS` di `.env`.
Admin non-owner hanya mengelola link buatannya sendiri:

| Perintah | Fungsi |
|---|---|
| *(kirim/forward file atau album)* | Otomatis dibuatkan link (album = satu link) + QR |
| `/menu` | Menu admin tombol inline |
| `/genlink [opsi]` | Reply file: buat link beraturan khusus — `--expires 7d --max 100 --password x --once --alias nama --price 50 --category "Bisnis Digital" --tags ebook,promo --public --label "Ebook Bisnis 2026" --force`; opsi multi-kata memakai tanda kutip, `--public` wajib agar tampil di katalog, `--price` menjual via Stars (`--max` = kuota per pembeli) |
| `/links` | 10 link terakhir + statistik unduh (non-owner: milik sendiri) |
| `/revoke <token\|alias\|#id>` | Cabut link seketika; link berbayar ikut mencabut akses semua pembeli |
| `/publish` · `/unpublish <token\|alias\|#id>` | Tampilkan / tarik link dari katalog |
| `/extend <token\|alias\|#id> 7d` | Perpanjang masa aktif (link permanen tidak diubah; link pembeli ikut) |
| `/search <kata>` | Cari label/alias/kategori/tag/caption (non-owner: milik sendiri) |
| `/stats` | Statistik — non-owner: ringkasan link sendiri; owner: global + penjualan Stars + Premium aktif |
| `/ban` · `/unban <user_id>` | Blokir / buka blokir — non-owner hanya user biasa non-premium/non-pembeli, dan hanya mencabut ban buatannya sendiri |

**Khusus owner:**

| Perintah | Fungsi |
|---|---|
| `/batch <awal> <akhir> [opsi]` | Satu link untuk rentang post database channel (maks. 501 post) |
| `/users` | Statistik user global |
| `/broadcast` | Umumkan ke semua pengguna (reply pesan atau `/broadcast teks`; antrean persisten, aman restart) |
| `/cancelbroadcast <id>` | Batalkan broadcast yang sedang berjalan |
| `/resetfsub <user_id>` | Reset assignment force-subscribe user |
| `/backup` | Backup database + checksum SHA-256 |
| `/export` | Ekspor katalog publik ke CSV |
| `/refund <charge_id>` | Refund Stars + cabut entitlement pembelian |

### 🔧 Konfigurasi

Semua diatur lewat `.env` — salin dari [`.env.example`](.env.example) yang
sudah berkomentar lengkap per variabel. Yang paling sering disentuh:

| Variabel | Artinya |
|---|---|
| `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID`, `DB_CHANNEL` | Lima nilai wajib; bot tidak jalan tanpanya |
| `ADMINS` | ID admin tambahan (non-owner, hak terbatas) |
| `FORCE_SUB_CHANNELS` / `FORCE_SUB_POOL` + `FORCE_SUB_FIXED` | Channel wajib tetap, atau pool rotasi + channel utama |
| `FORCE_SUB_ACTIVE`, `FORCE_SUB_ROTATE_DAYS` | Berapa channel aktif per periode dan seberapa sering berganti (default 2 / 3 hari) |
| `FORCE_SUB_MODE`, `FORCE_SUB_RECHECK_HOURS`, `FORCE_SUB_LOCK_DAYS` | Mode strict/balanced/loose, jeda cek ulang, masa assignment lock |
| `DEFAULT_LINK_TTL`, `AUTO_DELETE_SECONDS` | Masa aktif default link dan auto-delete file terkirim |
| `PROTECT_CONTENT` | Default **menyala**: file tidak bisa di-forward/disimpan |
| `VIDEO_LINK_TTL`, `VIDEO_AUTO_DELETE_SECONDS` | Khusus video: default `never` dan `0` (selamanya, tidak dihapus) |
| `ADS_ENABLED`, `ADS_COUNT`, `ADS_LINKS`, `ADS_BUTTON_TEXT` | Tombol sponsor berlabel untuk tier gratis |
| `PREMIUM_PRICE_STARS`, `PREMIUM_DAYS`, `PREMIUM_INCLUDES_PAID_LINKS` | Harga/masa Premium dan apakah Premium membuka link berbayar |
| `NOTIFY_DOWNLOADS`, `EXPIRY_REMINDER_HOURS`, `QR_ENABLED` | Notifikasi unduhan, pengingat kedaluwarsa, QR otomatis |
| `DATABASE_PATH` | Lokasi SQLite (default `data/bot.db`; di Docker di named volume `bot-data`) |

Konfigurasi yang salah membuat bot **menolak start** dengan pesan yang
menyebut variabelnya — tidak ada nilai yang diubah diam-diam, dan typo
variabel khas bot tertangkap. Sebaliknya, variabel environment generik
milik layanan lain di VPS/PaaS-mu tidak akan membuat bot menolak jalan.
⚠️ Jangan pernah commit `.env` — sudah masuk `.gitignore`; `chmod 600 .env`.

### 💾 Backup & Restore

- **Backup:** owner ketik `/backup` → bot mengirim file database + checksum
  SHA-256. Simpan di tempat aman (berisi data pengguna & hash password);
  verifikasi checksum-nya sebelum restore: `sha256sum <file-backup>`.
- **Restore (Python langsung):** 1) matikan bot, 2) hapus `data/bot.db`,
  `data/bot.db-wal`, `data/bot.db-shm`, 3) salin file backup menjadi
  `data/bot.db`, 4) nyalakan lagi, 5) verifikasi dengan `/stats`.
- **Restore (Docker, named volume `bot-data`):** database tinggal di volume,
  bukan di folder project. Taruh file backup di folder project sebagai
  `backup.db`, lalu:

  ```bash
  docker compose down
  docker compose run --rm --no-deps -v "$PWD:/restore:ro" bot sh -c \
    'rm -f /app/data/bot.db /app/data/bot.db-wal /app/data/bot.db-shm && cp /restore/backup.db /app/data/bot.db'
  docker compose up -d
  ```

  Lalu verifikasi dengan `/stats`. File session Telegram di volume yang
  sama tidak termasuk backup database — menyalin seluruh volume berarti
  juga menyalin kredensial session bot, perlakukan seperti token.
- **Migrasi data lama dari `./data`** (sebelum named volume) sebelum start
  pertama: `docker compose run --rm -v "$PWD/data:/lama" bot sh -c 'cp -a /lama/. /app/data/'`.

### 🛡️ Catatan operasi

- **Satu instance saja** per token/database (mis. jangan lokal + VPS
  bersamaan); instance kedua ditolak otomatis oleh single-instance lock
  (Linux/Docker dan Windows).
- **Inline mode** diaktifkan sekali di @BotFather (`/mybots` → Bot Settings
  → Inline Mode → ON) agar `@namabot kata_kunci` bekerja; katalog juga bisa
  dibuka dengan `/catalog` atau `/katalog`.
- **Bot harus admin** di database channel dan di setiap channel
  force-subscribe; channel privat butuh invite link di
  `FORCE_SUB_INVITE_LINKS`. Preflight saat start menolak jalan bila ada
  channel yang tidak bisa diakses/di-join.
- **Password** minimal 6 karakter dan tidak boleh berbentuk perintah bot
  (`/premium` dll.); 20 tebakan salah/10 menit mengunci link 30 menit +
  alarm owner.
- **Update offline** (pembayaran/refund/perintah saat bot mati) diputar
  ulang saat start; perintah di-dedup persisten, pembayaran/refund
  idempoten lewat ledger `charge_id`.
- **Docker** berjalan non-root dengan filesystem read-only; status
  `unhealthy` tidak otomatis me-restart container — pasang monitoring
  eksternal bila perlu.
- Mau melihat struktur modular dan invariants keamanannya? Baca
  [ARCHITECTURE.md](ARCHITECTURE.md).

### ❓ Masih ragu?

- *"Ribet nggak setup-nya?"* — Lima nilai di `.env`, satu perintah jalan.
  Docker bahkan lebih singkat, tanpa bikin folder data manual.
- *"Kenapa nggak pakai bot file-sharing yang sudah ada?"* — Karena bot
  biasa berhenti di link kedaluwarsa. Di sini kamu dapat rotasi
  force-subscribe, jualan Stars anti-nyangkut, katalog, Premium, sponsor,
  dan keamanan kelas produksi — dalam satu bot milikmu sendiri.
- *"Aman nggak?"* — Token hanya hash SHA-256, password PBKDF2 + lockout,
  `protect_content` aktif default, ban bertingkat, rate-limit, dan admin
  non-owner tidak bisa menguras gudangmu.
- *"Mahal nggak?"* — Gratis dan open-source. Database-nya SQLite bawaan;
  tidak ada MongoDB atau layanan eksternal yang harus dibayar bulanan.
- *"Kalau server mati di tengah pembayaran?"* — Pembayaran dilanjutkan
  otomatis saat pembeli membuka lagi link-nya. Tidak dobel tagih, tidak
  hilang.
- *"Kalau link bocor?"* — `/revoke`. Selesai dalam satu detik, termasuk
  mencabut akses semua pembeli link berbayar.

**Tidak ada lagi alasan untuk forward file manual, membiarkan subscriber
stagnan, atau menyerahkan penjualanmu ke platform orang lain.** ⭐ Star
repo ini, clone, isi lima nilai, dan biarkan bot yang bekerja untukmu —
24 jam sehari, 7 hari seminggu.

---


## 🇬🇧 English

### Tired of being a manual file courier? Stop. 🚫📤

Be honest — your life probably looks like this right now: someone asks for
an ebook, you forward it. Someone asks for a video, you re-upload it. Your
file links spread to groups you've never heard of, your channel subscribers
stagnate because there's no reason to join, and selling digital files means
thinking about payment gateways, paid database servers, and the risk of a
buyer's money getting stuck when your server restarts mid-transaction.

**muse-and-i ends all of that.** Send a file to the bot **once**. It stores
it in your private database channel and hands you **one magic link**. Anyone
who opens that link receives the file — but only after passing the gate
**you** set: join your channel first, enter a password, pay with Telegram
Stars, or simply click. The link can expire in 7 days, allow only 100
downloads, or live forever. You hold the keys. Always.

> 💡 Imagine a **private vault** that never sleeps, a **security guard** who
> checks every guest, a **cashier** who logs and charges neatly, and a
> **promo engine** that routes every downloader into your channel — all
> inside one Telegram bot that you own, with no rented database and no
> monthly bill for extra services.

### 🚀 4 Engines in One Bot

#### 📦 1. Vault & Smart Links — upload once, share forever

- **Album = 1 link.** Send/forward a file or an album and the link is ready.
- **Batch up to 501 posts** in a single link (owner) — perfect for large
  collections already sitting in your database channel.
- **Pretty aliases** (`--alias ebook-2026`) that are easy to remember and
  share, plus an **automatic QR code** for every new link — ready for
  posters and stories.
- **Duplicate detection**: the same file never piles up twice in the vault.
- **Quoted multi-word options**: `--label "Ebook Bisnis 2026"`,
  `--category "Bisnis Digital"` — human labels and categories, not codes.
- **Videos last forever by default**: video links don't expire and
  delivered videos aren't auto-deleted unless you configure otherwise.
  Your flagship content never vanishes silently.
- Flexible per-link lifetimes (`30m` · `12h` · `7d` · `2w` · forever),
  `/extend` to keep a bestseller alive, `/revoke` to kill a leaked link —
  in one second.

#### 🛡️ 2. Production-Grade Security — not a hobby script

- **Link tokens are stored only as SHA-256 hashes**, and the token is
  checked **before** the alias. Even a leaked database yields no links.
- **Per-link passwords are PBKDF2-hashed** (600,000 rounds) with a
  **lockout**: 20 wrong guesses in 10 minutes lock the link for 30 minutes
  and alarm the owner. The password prompt session is **persistent in the
  database** and cancellable with `/cancel` — password text can never be
  uploaded into the vault, even after a bot restart.
- **`protect_content` is on by default**: delivered files can't be
  forwarded or saved by recipients.
- **Quota is separate from statistics**: download limits (`--max`,
  `--once`) are never corrupted by stats numbers, and vice versa.
- **Journaled partial deliveries**: if the connection drops mid-batch, a
  retry sends only the missing files — and that retry right lives for
  **7 days**, not forever in limbo.
- **Owner vs non-owner admins, strictly separated**: admins manage only
  their own links, see only their own link statistics, can only ban
  ordinary non-premium/non-buyer users, and can only lift their own bans.
  `/batch`, `/users`, broadcast, backup, export, and refunds are
  owner-only. One rogue admin cannot drain your vault.

#### 📈 3. Growth & Monetization Engine — your files work for you

- **An automatic channel-growth engine**: force-subscribe rotation from a
  pool of **10–20 channels**, dealt fairly (default 2 active, rotating
  every 3 days) **without kicking out old members** — an assignment lock
  keeps existing users on the channel they were assigned when they first
  passed. Three recheck modes: **strict / balanced / loose**, plus a main
  channel that is always required outside the rotation.
- **Turn the bot into a 24/7 sales machine with no payment gateway**: sell
  files directly via **Telegram Stars** (`--price 50`). The buyer's link
  is **bound to their account** and cannot be shared, the same purchase is
  **never charged twice**, and a payment interrupted by a server dying
  mid-transaction **resumes automatically** — the buyer's money never gets
  stuck, the file never gets lost. Refunds revoke entitlements in a
  cascade, and revoking a parent link revokes every buyer's access.
- **Premium tier** via `/premium`: no channel joins, no sponsor buttons —
  and by default (configurable) Premium also unlocks every paid link, a
  pay-once subscription model.
- **Clearly-labelled sponsor buttons** on the access panel for the free
  tier: honest extra monetization that disappears for Premium users.
- **A strictly opt-in public catalog** (`/catalog` or `/katalog`) by
  category and tag, complete with a Best Sellers list — only explicit
  `--public` links appear; secret links never leak into the catalog. Plus
  **inline search** with `@bot keyword` in any chat.

#### ⚙️ 4. Zero Hassle, Zero Monthly Cost — run it and forget it

- **Built-in SQLite.** No MongoDB, no separate database server, no monthly
  bill for extra services. One database file, done.
- **Fail-fast `.env` validation that is VPS/PaaS-friendly**: bad
  configuration means the bot refuses to start while naming the offending
  variable; typos are caught, yet generic environment variables belonging
  to other services on your host won't stop the bot from running.
- **Backup with SHA-256 checksum** (`/backup`) and **catalog CSV export**
  (`/export`) — your data can be verified and taken elsewhere any time.
- **Single-instance lock** on Linux/Docker and Windows alike: a second
  instance on the same database is refused automatically — no two bots
  fighting.
- **Hardened Docker**: non-root, read-only filesystem, automatic named
  volume, heartbeat-based healthcheck. Built like a production system, not
  a hobby script: a clean modular architecture (see
  [ARCHITECTURE.md](ARCHITECTURE.md)), verified by **94 automated tests**,
  audited in layers, and ready to run on a VPS via Docker in minutes.

### ⚔️ Ordinary Bots vs muse-and-i

Ordinary file-sharing bots stop at expiring links. Compare for yourself:

| Feature | Ordinary bots | **muse-and-i** |
|---|---|---|
| Expiring links + revoke | ✅ | ✅ per-link lifetime: `30m` · `12h` · `7d` · `2w` · forever |
| 🔐 **Per-link password** | ❌ | ✅ PBKDF2 + lockout + owner alarm |
| 🎟️ **Download limits / one-time links** | ❌ | ✅ `--max 100`, `--once` — quota separate from statistics |
| 📊 **Per-link statistics** | ❌ | ✅ downloads & unique users, scoped per admin |
| ⏳ **Extend lifetime** | ❌ | ✅ `/extend`, including buyer links |
| 🔍 **Search stored files** | ❌ | ✅ `/search` label/alias/category/tags/caption |
| 👥 **Force-subscribe** | 1 channel | ✅ **automatic rotation** from a 10–20 channel pool, assignment lock, 3 modes |
| 📦 **Batch links** | ✅ | ✅ up to **501 posts in a single link** (owner) |
| 🛡️ **Token security** | stored as-is | ✅ SHA-256 hashes only, token checked before alias |
| 🚫 **Ban + anti-spam** | ❌ | ✅ tiered `/ban` + per-user rate limiting |
| ♻️ **Duplicate detection** | ❌ | ✅ the same file never piles up twice |
| 🗑️ **Auto-delete deliveries** | ✅ | ✅ persistent — survives bot restarts |
| 🔒 **Protect content** | ❌ | ✅ on by default, can't be forwarded or saved |
| 🗄️ **Database** | external MongoDB | ✅ **built-in SQLite** — zero extra services, zero cost |
| 📣 **Broadcast** | ✅ | ✅ persistent queue + report + blocked-user cleanup |
| 🏷️ **Pretty link aliases** | ❌ | ✅ `--alias ebook-2026` |
| 📷 **Automatic QR codes** | ❌ | ✅ for every new link |
| 🔔 **Realtime download notifications** | ❌ | ✅ the owner knows the moment a file is taken |
| ⏰ **Expiry reminders** | ❌ | ✅ before a link dies |
| 🛠️ **Inline admin menu** | ❌ | ✅ `/menu` |
| ⭐ **Sell files via Telegram Stars** | ❌ | ✅ `--price 50`, no double charge, no loss on restart |
| 👑 **Premium tier** | ❌ | ✅ `/premium` — no channel joins, no sponsor buttons |
| 🔒 **Per-buyer private links** | ❌ | ✅ bound to the buyer's account, cannot be shared |
| 📚 **Category & tag catalog** | ❌ | ✅ strictly opt-in, `/catalog` + Best Sellers |
| 🔎 **Inline search** | ❌ | ✅ `@bot keyword` in any chat |
| 💾 **Backup & CSV export** | ❌ | ✅ `/backup` + SHA-256 checksum, `/export` |
| 🧪 **Automated tests** | ❌ | ✅ **94 tests** passing |

### 🎯 Who is it for?

- **Channel-network owners** — *"This file is free, but join first."* With
  pool rotation, your 10–20 channels take fair turns gaining subscribers,
  with no manual juggling and no kicking out old members.
- **Sellers of ebooks / courses / digital assets** — one link per buyer,
  bound to their account, password-protected if you want, download-limited,
  non-forwardable. They pay with Stars, the file delivers itself, and you
  don't need to be online. Your product, your rules, a cashier that never
  sleeps.
- **Communities & teams** — materials, archives, and documents shared
  through one tidy catalog link, not forwarded manually to every new
  member and not flooding the group.
- **Creators** — turn bonus files into subscriber magnets, sell premium
  work directly inside Telegram, and let the catalog + inline search
  promote your work in any chat.

### 🪄 How it works & the power command

1. **Send/forward a file or album to the bot** → your link is ready
   instantly (album = one link), QR code included.
2. **Share the link** in your channel, group, or with specific people.
3. **They click the link** → the bot checks your conditions (join channel /
   password / payment), then delivers the file.
4. **Monitor & control** — `/links` for statistics, `/revoke` to kill a
   leaked link, `/extend` to keep a bestseller alive.

Maximum control in a single command? Reply to the file with:

```
/genlink --expires 7d --max 100 --password rahasia123 --price 50 --label "Ebook Bisnis 2026" --category "Bisnis Digital" --tags ebook,promo --public --alias ebook-2026
```

That means: the link lives 7 days, allows a quota of 100 downloads per
buyer, requires a password, sells for 50 Stars, appears in the
"Bisnis Digital" catalog category with a human label and tags, and opens
via the `ebook-2026` alias. One line. Total control. 🔥

### ⚡ 2-minute quickstart

All you need: a bot from [@BotFather](https://t.me/BotFather),
`API_ID`/`API_HASH` from [my.telegram.org](https://my.telegram.org), and one
private channel as the database (make the bot an admin there). Fill in five
required values in `.env`, and your bot is alive.

**Docker (recommended for a VPS):**

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
cp .env.example .env   # fill in BOT_TOKEN, API_ID, API_HASH, OWNER_ID, DB_CHANNEL
docker compose up -d --build
docker compose logs -f # look for "Preflight OK" and the bot online
```

No manual data folder needed — `docker-compose.yml` uses a **`bot-data`
named volume** that is created automatically and mounted at `/app/data`,
so the database and session are safe from folder-ownership crash-loops.

**Plain Python** (≥3.10, 3.12 recommended):

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # fill in the five required values
.venv/bin/python main.py
```

### 🕹️ Full command list

**Everyone:**

| Command | What it does |
|---|---|
| `/start` | Start / claim a file from a link |
| `/help` | Command guide |
| `/ping` | Check the bot is alive |
| `/premium` | Buy/extend Premium with Telegram Stars |
| `/catalog` (`/katalog`) | Browse the public catalog by category + Best Sellers |
| `/cancel` | Cancel an active password prompt |
| `@bot keyword` | Inline catalog search in any chat |

**Admins** — the owner is automatically an admin; extra admins come from
`ADMINS` in `.env`. Non-owner admins manage only their own links:

| Command | What it does |
|---|---|
| *(send/forward a file or album)* | Link created automatically (album = one link) + QR |
| `/menu` | Inline-button admin menu |
| `/genlink [options]` | Reply to a file: create a link with custom rules — `--expires 7d --max 100 --password x --once --alias name --price 50 --category "Bisnis Digital" --tags ebook,promo --public --label "Ebook Bisnis 2026" --force`; multi-word options use quotes, `--public` is required to appear in the catalog, `--price` sells via Stars (`--max` = per-buyer quota) |
| `/links` | Last 10 links + download statistics (non-owner: own only) |
| `/revoke <token\|alias\|#id>` | Revoke instantly; a paid link also revokes every buyer's access |
| `/publish` · `/unpublish <token\|alias\|#id>` | Show / hide a link in the catalog |
| `/extend <token\|alias\|#id> 7d` | Extend a link's lifetime (permanent links untouched; buyer links included) |
| `/search <keyword>` | Search label/alias/category/tags/caption (non-owner: own only) |
| `/stats` | Statistics — non-owner: own-link summary; owner: global + Stars sales + active Premium |
| `/ban` · `/unban <user_id>` | Block / unblock — non-owners only ordinary non-premium/non-buyer users, and only lift their own bans |

**Owner only:**

| Command | What it does |
|---|---|
| `/batch <start> <end> [options]` | One link for a range of database-channel posts (max 501 posts) |
| `/users` | Global user statistics |
| `/broadcast` | Announce to all users (reply to a message or `/broadcast text`; persistent queue, restart-safe) |
| `/cancelbroadcast <id>` | Cancel a running broadcast |
| `/resetfsub <user_id>` | Reset a user's force-subscribe assignment |
| `/backup` | Database backup + SHA-256 checksum |
| `/export` | Export the public catalog to CSV |
| `/refund <charge_id>` | Refund Stars + revoke that purchase's entitlement |

### 🔧 Configuration

Everything lives in `.env` — copy [`.env.example`](.env.example), which
documents every variable inline. The ones you'll touch most:

| Variable | Meaning |
|---|---|
| `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID`, `DB_CHANNEL` | The five required values; the bot won't run without them |
| `ADMINS` | Extra admin IDs (non-owner, limited rights) |
| `FORCE_SUB_CHANNELS` / `FORCE_SUB_POOL` + `FORCE_SUB_FIXED` | Fixed required channels, or a rotation pool + main channel |
| `FORCE_SUB_ACTIVE`, `FORCE_SUB_ROTATE_DAYS` | How many channels are active per period and how often they rotate (default 2 / 3 days) |
| `FORCE_SUB_MODE`, `FORCE_SUB_RECHECK_HOURS`, `FORCE_SUB_LOCK_DAYS` | strict/balanced/loose mode, recheck interval, assignment-lock days |
| `DEFAULT_LINK_TTL`, `AUTO_DELETE_SECONDS` | Default link lifetime and delivered-file auto-delete |
| `PROTECT_CONTENT` | **On** by default: files can't be forwarded or saved |
| `VIDEO_LINK_TTL`, `VIDEO_AUTO_DELETE_SECONDS` | Videos specifically: default `never` and `0` (forever, never deleted) |
| `ADS_ENABLED`, `ADS_COUNT`, `ADS_LINKS`, `ADS_BUTTON_TEXT` | Clearly-labelled sponsor buttons for the free tier |
| `PREMIUM_PRICE_STARS`, `PREMIUM_DAYS`, `PREMIUM_INCLUDES_PAID_LINKS` | Premium price/duration and whether Premium unlocks paid links |
| `NOTIFY_DOWNLOADS`, `EXPIRY_REMINDER_HOURS`, `QR_ENABLED` | Download notifications, expiry reminders, automatic QR |
| `DATABASE_PATH` | SQLite location (default `data/bot.db`; in Docker inside the `bot-data` named volume) |

Bad configuration makes the bot **refuse to start** with a message naming
the variable — nothing is silently clamped, and typos in bot-specific
variables are caught. Conversely, generic environment variables belonging
to other services on your VPS/PaaS won't stop the bot from running.
⚠️ Never commit `.env` — it's already in `.gitignore`; `chmod 600 .env`.

### 💾 Backup & Restore

- **Backup:** the owner sends `/backup` → the bot replies with the database
  file + SHA-256 checksum. Store it safely (it contains user data and
  password hashes); verify the checksum before restoring:
  `sha256sum <backup-file>`.
- **Restore (plain Python):** 1) stop the bot, 2) delete `data/bot.db`,
  `data/bot.db-wal`, `data/bot.db-shm`, 3) copy the backup in as
  `data/bot.db`, 4) start again, 5) verify with `/stats`.
- **Restore (Docker, `bot-data` named volume):** the database lives in the
  volume, not in the project folder. Put the backup file in the project
  folder as `backup.db`, then:

  ```bash
  docker compose down
  docker compose run --rm --no-deps -v "$PWD:/restore:ro" bot sh -c \
    'rm -f /app/data/bot.db /app/data/bot.db-wal /app/data/bot.db-shm && cp /restore/backup.db /app/data/bot.db'
  docker compose up -d
  ```

  Then verify with `/stats`. The Telegram session file in the same volume
  is not part of the database backup — copying the whole volume also copies
  bot session credentials; treat it like the token.
- **Migrating old `./data`** (from before the named volume) before the first
  start: `docker compose run --rm -v "$PWD/data:/lama" bot sh -c 'cp -a /lama/. /app/data/'`.

### 🛡️ Operations notes

- **One instance only** per token/database (e.g. not local + VPS at once);
  the second instance is refused automatically by the single-instance lock
  (Linux/Docker and Windows).
- **Inline mode** is enabled once in @BotFather (`/mybots` → Bot Settings →
  Inline Mode → ON) so `@botname keyword` works; the catalog also opens
  with `/catalog` or `/katalog`.
- **The bot must be an admin** in the database channel and in every
  force-subscribe channel; private channels need an invite link in
  `FORCE_SUB_INVITE_LINKS`. Startup preflight refuses to run if a channel
  can't be accessed or joined.
- **Passwords** need at least 6 characters and must not look like a bot
  command (`/premium` etc.); 20 wrong guesses in 10 minutes lock the link
  for 30 minutes + owner alarm.
- **Offline updates** (payments/refunds/commands while the bot was down)
  replay on startup; commands use persistent dedup, payments/refunds are
  idempotent via the `charge_id` ledger.
- **Docker** runs non-root with a read-only filesystem; an `unhealthy`
  status does not auto-restart the container — add external monitoring if
  you need it.
- Want the modular structure and security invariants? Read
  [ARCHITECTURE.md](ARCHITECTURE.md).

### ❓ Still hesitating?

- *"Is setup complicated?"* — Five values in `.env`, one command to run.
  Docker is even shorter, with no manual data folder.
- *"Why not use an existing file-sharing bot?"* — Because ordinary bots
  stop at expiring links. Here you get force-subscribe rotation, Stars
  sales that can't get stuck, a catalog, Premium, sponsors, and
  production-grade security — in one bot you own.
- *"Is it safe?"* — Tokens are SHA-256 hashes only, passwords are PBKDF2
  with lockout, `protect_content` is on by default, bans are tiered, rate
  limiting is built in, and non-owner admins can't drain your vault.
- *"Is it expensive?"* — Free and open-source. The database is built-in
  SQLite; there is no MongoDB or external service to pay for monthly.
- *"What if the server dies mid-payment?"* — The payment resumes
  automatically when the buyer opens the link again. No double charge, no
  loss.
- *"What if a link leaks?"* — `/revoke`. Done in one second, including
  revoking every buyer's access to a paid link.

**There is no reason left to forward files manually, let subscribers
stagnate, or hand your sales over to someone else's platform.** ⭐ Star
this repo, clone it, fill in five values, and let the bot work for you —
24 hours a day, 7 days a week.

---

<div align="center">

**muse-and-i** — *Satu link. Kendali penuh. Tanpa ribet.*
*One link. Total control. Zero hassle.*

Inspired by the concept of [ndofox/teledrop-bot](https://github.com/ndofox/teledrop-bot),
rewritten from scratch with a whole new league of features.

</div>
