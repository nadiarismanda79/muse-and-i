# muse-and-i 🤖

Bot Telegram file-sharing: admin kirim/forward file → bot menyalinnya ke
database channel dan mengembalikan **deep link**. Siapa pun yang membuka link
menerima salinan file-nya.

Terinspirasi dari konsep [ndofox/teledrop-bot](https://github.com/ndofox/teledrop-bot),
ditulis ulang dari nol dengan fitur tambahan:

| Fitur | teledrop-bot | muse-and-i |
|---|---|---|
| Link kedaluwarsa + `/revoke` | ✅ | ✅ (durasi per-link: `30m`/`12h`/`7d`/`2w`/`never`) |
| Batch banyak post satu link | ✅ | ✅ (sampai 501 post) |
| Force-subscribe | 1 channel | **banyak channel** sekaligus |
| Broadcast | ✅ | ✅ + laporan hasil & pembersihan user terblokir |
| Auto-delete file terkirim | ✅ | ✅ persisten (tetap jalan setelah restart) |
| Database | MongoDB (eksternal) | **SQLite bawaan** — deploy tanpa layanan tambahan |
| Keamanan token | token tersimpan apa adanya | **hanya hash SHA-256 token yang disimpan** |
| Password per-link | ❌ | ✅ (PBKDF2) |
| Batas unduh / link sekali pakai | ❌ | ✅ `--max 100`, `--once` |
| Statistik per-link | ❌ | ✅ jumlah unduh + user unik (`/links`) |
| Perpanjang masa aktif | ❌ | ✅ `/extend` |
| Cari file tersimpan | ❌ | ✅ `/search kata_kunci` |
| Deteksi file duplikat | ❌ | ✅ via `file_unique_id` (`--force` untuk memaksa) |
| Ban user + rate limit | ❌ | ✅ `/ban`, token-bucket per user |
| Protect content | ❌ | ✅ opsional via env |
| Test + CI | sebagian | ✅ unit test inti + GitHub Actions |

## Cara kerja

1. Buat bot lewat [@BotFather](https://t.me/BotFather), ambil `BOT_TOKEN`.
2. Ambil `API_ID`/`API_HASH` dari [my.telegram.org](https://my.telegram.org).
3. Buat channel privat sebagai database, jadikan bot admin di sana,
   catat ID-nya (format `-100xxxxxxxxxx`) sebagai `DB_CHANNEL`.
4. (Opsional) Channel force-subscribe: jadikan bot admin, isi
   `FORCE_SUB_CHANNELS` (pisahkan koma untuk banyak channel).

## Jalankan

```bash
git clone https://github.com/nadiarismanda79/muse-and-i
cd muse-and-i
pip install -r requirements.txt
cp .env.example .env   # isi semua REPLACE_*
python main.py
```

Atau Docker:

```bash
docker compose up -d --build
```

## Command

**Umum:** `/start`, `/help`, `/ping`

**Admin:**

| Command | Fungsi |
|---|---|
| *(kirim/forward file)* | Otomatis dibuatkan link |
| `/genlink` | Reply file: `/genlink --expires 7d --max 100 --password rahasia --once` |
| `/batch <awal> <akhir>` | Satu link untuk rentang post di database channel |
| `/links` | 10 link terakhir + statistik unduh |
| `/revoke <token\|link>` | Cabut link |
| `/extend <token\|link> 7d` | Perpanjang masa aktif |
| `/search <kata>` | Cari file dari caption/nama |
| `/stats` | Statistik bot |
| `/ban` `/unban <user_id>` | Blokir/buka blokir user |
| `/broadcast` | Reply pesan, atau `/broadcast teks` |

## Konfigurasi (`.env`)

Lihat `.env.example`. Yang penting: `DEFAULT_LINK_TTL` (default `7d`),
`AUTO_DELETE_SECONDS` (0 = file terkirim tidak dihapus),
`PROTECT_CONTENT` (true = file tidak bisa di-forward/disimpan user).

> ⚠️ Jangan pernah commit `.env` — file itu sudah masuk `.gitignore`.
> Token link hanya disimpan sebagai hash, jadi link yang hilang tidak bisa
> ditampilkan ulang; buat link baru dengan `--force` bila perlu.

## Test

```bash
python -m unittest discover -s tests -v
```
