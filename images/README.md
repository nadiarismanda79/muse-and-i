# Folder Cover Promo (`./images/`)

Letakkan file gambar `.jpg`, `.jpeg`, `.png`, atau `.webp` di sini sebagai cover cadangan saat bot membuat preview/postingan auto-share untuk konten tanpa foto.

- `images/default/` — cover umum (juga membaca gambar langsung di root `images/`).
- `images/<kategori>/` — cover khusus kategori link (huruf kecil, mis. `images/video/`, `images/ebook/`).

Catatan prioritas:
1. Jika konten yang di-upload sudah mengandung foto (single foto atau album `video + foto`), foto kiriman itu **selalu** dipakai sebagai cover.
2. Jika tanpa foto, bot memilih acak (anti-ulang) dari database `/coveradd` + subfolder kategori lokal, lalu fallback ke pool `default` (+ `PROMO_IMAGE_URLS`).
3. Di Docker Compose, folder ini di-mount read-only (`./images:/app/images:ro`), jadi tambah/ganti gambar tidak perlu rebuild image.
