# Arsitektur muse-and-i

Bot Telegram file-vault (Python/Pyrofork/SQLite): admin mengirim file,
bot menyalinnya ke database channel dan memberi deep link; penerima
membuka link setelah cek force-subscribe/password/pembayaran, lalu
menerima salinan yang bisa auto-delete.

## Struktur

```
main.py                  entrypoint: config, supervisi worker, shutdown
app/
  bot.py                 facade + build_client(): rakit BotContext, register handler
  context.py             BotContext: state per-client + guard terpusat
  parsing.py             fungsi murni: parse_options, format, HELP_TEXT, konstanta
  config.py  tokens.py  ratelimit.py  rotation.py  healthcheck.py
  db.py                  facade DB (rakitan mixin storage)
  storage/               mixin SQLite per domain (satu conn + satu RLock)
    schema.py            SCHEMA_VERSION=5, skema, migrasi, normalisasi
    users.py  links.py  delivery.py  payments.py
    catalog.py  broadcast.py
  services/
    forcesub.py          channel wajib, rotasi pool, prompt join
    delivery.py          gerbang otorisasi + pengiriman file
    payments.py          invoice Stars, pre-checkout, fulfillment, refund
  handlers/              register(ctx) per domain
    catalog.py  links.py  admin.py  user.py
  workers/
    broadcast.py         antrean broadcast persisten + worker
    maintenance.py       heartbeat, cleanup/sweeper, preflight
tests/
  helpers.py             FakeClient/FakeMessage/FakeUser, make_app, payment_msg
  test_units.py  test_db.py  test_handlers.py  test_regressions.py
```

Facade publik tidak berubah: `from app.bot import build_client,
parse_options, ...` dan `from app.db import DB, SCHEMA_VERSION, ...`
tetap bekerja; atribut internal di client (`_db`, `_handlers`,
`_open_link`, `_authorize`, `_force_sub_ok`, worker, album tasks)
tetap terpasang untuk `main.py` dan test.

## Alur request utama

1. `build_client()` membuat `BotContext` (state: limiter, pending
   delivery, lock per (link,user), album buffer, handler registry),
   lalu memanggil `register(ctx)` berurutan: payments, catalog,
   admin, user, broadcast, links. Handler command spesifik selalu
   terdaftar sebelum `admin_upload` (catch-all); `password_reply`
   tetap `group=-1`; `paid`/`payment_refunded` tanpa `mutating=True`.
2. Admin mengirim file → `handlers/links.py` menyalin ke DB channel,
   membuat link (token ter-hash, alias, kuota, password, harga).
3. Penerima membuka deep link/katalog/panel/password/pembayaran →
   semuanya masuk satu gerbang `services/delivery.py:authorize()`
   lalu `open_link()`; basis akses (`token`/`catalog`/`purchase`/
   `panel`) menentukan bukti hak yang dituntut.
4. `deliver()` mengunci per (link,user), mereservasi kuota+jurnal
   dalam satu transaksi DB, menyalin item, dan menjadwalkan
   auto-delete. Pembayaran Stars lewat `services/payments.py`;
   fulfillment membuat bound link pribadi pembeli.

## Invariants keamanan inti

- Satu gerbang otorisasi untuk semua jalur; handler tidak
  mengimplementasikan ulang aturan akses.
- `/batch` owner-only; admin non-owner hanya mengelola link dan
  statistiknya sendiri, dan tidak bisa membuka ban owner.
- Kuota (`quota_used`) terpisah dari statistik (`downloads`);
  reservasi parsial hanya bisa di-retry dalam TTL 7 hari.
- Ledger pembayaran idempoten via `charge_id` UNIQUE; dedup
  claim-first tidak dipakai untuk pembayaran/refund.
- Sesi password persisten di DB (satu per user, `/cancel` untuk
  membatalkan) agar teks password tidak ter-upload ke gudang;
  tebakan password dibatasi limiter dan lockout per link.
- Handler mutating di-dedup persisten (`claim_update`) agar replay
  update offline tidak menggandakan efek.
- Katalog hanya menampilkan link `public=1` eksplisit; kategori/tag
  murni metadata. Token dicek sebelum alias.
- DB satu instance (file lock), folder/file data privat (0700/0600
  untuk yang baru dibuat bot), skema berversi dan migrasi di tempat.
