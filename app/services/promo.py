"""Layanan cover promo hybrid & auto-share link ke channel target.

Aturan prioritas cover:
1. Foto bawaan konten yang di-upload (single foto / album video+foto / batch)
   SELALU dipakai apa adanya dan tidak pernah ditimpa cover DB/lokal/URL.
2. Jika konten tidak punya foto: gabungkan DB promo_images + folder lokal
   untuk kategori link; bila kosong fallback ke pool 'default' (+ PROMO_IMAGE_URLS).
3. Pemilihan acak menghindari pengulangan cover terakhir pada pool yang sama.
"""
from __future__ import annotations

import logging
import pathlib
import random
import time

from pyrogram.errors import FloodWait

from ..parsing import CARD_SEP
from ..rich_ui import RichButton, esc
from ..storage.promo import normalize_promo_category
from ..tokens import format_duration

log = logging.getLogger("muse-and-i")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_PHOTO_CAPTION = 1024
PENDING_SHARE_TTL_SECONDS = 86400
_MEDIA_ATTRS = ("document", "video", "audio", "photo", "animation",
                "voice", "video_note", "sticker")


def extract_uploaded_photo_id(messages) -> str | None:
    """Ambil file_id foto pertama dari pesan upload/album/batch."""
    for m in messages or ():
        photo = getattr(m, "photo", None)
        fid = getattr(photo, "file_id", None) if photo is not None else None
        if fid:
            return str(fid)
    return None


def extract_real_caption(messages, label: str | None = None) -> str | None:
    """Ambil caption asli user atau --label (tidak pernah fallback ke nama file)."""
    if label and str(label).strip():
        return str(label).strip()
    for m in messages or ():
        cap = getattr(m, "caption", None)
        if cap and str(cap).strip():
            return str(cap).strip()
    for m in messages or ():
        has_media = any(getattr(m, a, None) is not None for a in _MEDIA_ATTRS)
        txt = getattr(m, "text", None)
        if not has_media and txt and str(txt).strip():
            return str(txt).strip()
    return None


def _is_safe_subdir_name(name: str) -> bool:
    if not name or name in (".", ".."):
        return False
    return "/" not in name and "\\" not in name and ".." not in name


def scan_local_images(base_dir: str,
                      category: str | None = None) -> list[tuple[str, str]]:
    """Scan file gambar aman di <base_dir>/<category>/ (plus root untuk default)."""
    if not base_dir:
        return []
    root = pathlib.Path(base_dir)
    if not root.is_dir():
        return []
    try:
        root_resolved = root.resolve()
    except OSError:
        return []
    cat = normalize_promo_category(category)
    dirs_to_scan: list[pathlib.Path] = []
    if cat == "default":
        sub = root / "default"
        if sub.is_dir():
            dirs_to_scan.append(sub)
        dirs_to_scan.append(root)
    elif _is_safe_subdir_name(cat):
        sub = root / cat
        if sub.is_dir():
            dirs_to_scan.append(sub)
    else:
        return []
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for d in dirs_to_scan:
        try:
            d_resolved = d.resolve()
            if not (d_resolved == root_resolved
                    or root_resolved in d_resolved.parents):
                continue
            entries = sorted(d_resolved.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file() or entry.suffix.lower() not in IMAGE_EXTS:
                continue
            key = str(entry)
            if key not in seen:
                seen.add(key)
                found.append(("local", key))
    return found


def _collect_pool(ctx, cat: str, include_env_urls: bool) -> list[tuple[str, str]]:
    pool: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(item: tuple[str, str]):
        if item not in seen:
            seen.add(item)
            pool.append(item)

    for row in ctx.db.list_promo_images(category=cat, active_only=True):
        _add((row["source_type"], row["source"]))
    for item in scan_local_images(ctx.cfg.promo_images_dir, category=cat):
        _add(item)
    if include_env_urls:
        for url in ctx.cfg.promo_image_urls:
            _add(("url", url))
    return pool


def _pick_non_repeating(ctx, pool_key: str, pool: list[tuple[str, str]],
                        rng=random) -> tuple[str, str]:
    if len(pool) == 1:
        chosen = pool[0]
        ctx.last_cover_used[pool_key] = chosen
        return chosen
    last = ctx.last_cover_used.get(pool_key)
    choices = [p for p in pool if p != last] or pool
    chosen = rng.choice(choices)
    ctx.last_cover_used[pool_key] = chosen
    return chosen


def resolve_promo_cover(ctx, *, uploaded_photo_id: str | None = None,
                        category: str | None = None,
                        rng=random) -> tuple[str, str] | None:
    """Tentukan cover promo dengan prioritas ketat foto upload user."""
    if uploaded_photo_id:
        return ("file_id", str(uploaded_photo_id))
    cat = normalize_promo_category(category)
    if cat != "default":
        cat_pool = _collect_pool(ctx, cat, include_env_urls=False)
        if cat_pool:
            return _pick_non_repeating(ctx, f"cat:{cat}", cat_pool, rng=rng)
    default_pool = _collect_pool(ctx, "default", include_env_urls=True)
    if default_pool:
        return _pick_non_repeating(ctx, "cat:default", default_pool, rng=rng)
    return None


def encode_cover(cover: tuple[str, str] | None) -> str | None:
    if not cover:
        return None
    kind, value = cover
    if kind not in ("file_id", "local", "url") or not value:
        return None
    return f"{kind}:{value}"


def decode_cover(raw: str | None) -> tuple[str, str] | None:
    if not raw or ":" not in raw:
        return None
    kind, value = raw.split(":", 1)
    if kind not in ("file_id", "local", "url") or not value:
        return None
    return (kind, value)


def build_promo_caption(ctx, *, body: str | None, items_count: int = 1,
                        ttl: int | None = None,
                        price_stars: int | None = None,
                        category: str | None = None,
                        tags: str | None = None) -> tuple[str, str]:
    """Bangun (html_caption, plain_caption) promo bersih <= 1024 karakter."""
    body_text = (body or "").strip() or ctx.cfg.auto_share_default_caption
    count = max(1, int(items_count or 1))
    aktif_label = ("Aktif selamanya" if ttl is None
                   else f"Aktif {format_duration(ttl)}")
    konten_parts = [f"{count} file", aktif_label]
    if price_stars:
        konten_parts.append(f"{price_stars} Stars")
    meta_lines = [f"▸ Konten : {' · '.join(konten_parts)}"]

    cat_text = (" ".join(str(category).split()).strip()
                if category and str(category).strip() else "")
    cleaned_tags = (
        [f"#{t.strip().lstrip('#')}"
         for t in str(tags).replace(";", ",").split(",")
         if t.strip().lstrip("#")]
        if tags and str(tags).strip() else []
    )
    if cat_text and cleaned_tags:
        meta_lines.append(
            f"▸ Kategori : {cat_text} · {' '.join(cleaned_tags[:5])}")
    elif cat_text:
        meta_lines.append(f"▸ Kategori : {cat_text}")
    elif cleaned_tags:
        meta_lines.append(f"▸ Tag : {' '.join(cleaned_tags[:5])}")

    footer_text = (ctx.cfg.auto_share_promo_footer or "").strip()
    suffix_parts = ["\n\n" + "\n".join(meta_lines)]
    if footer_text:
        suffix_parts.append(f"\n{CARD_SEP}\n\n{footer_text}")
    suffix = "".join(suffix_parts)

    max_body = MAX_PHOTO_CAPTION - len(suffix)
    if max_body < 20:
        suffix = (f"\n{CARD_SEP}\n\n{footer_text}"[:MAX_PHOTO_CAPTION // 2]
                  if footer_text else "")
        max_body = MAX_PHOTO_CAPTION - len(suffix)
    if len(body_text) > max_body:
        body_text = body_text[:max(0, max_body - 3)].rstrip() + "..."

    plain_caption = f"{body_text}{suffix}"
    html_caption = esc(plain_caption)
    return html_caption, plain_caption


def promo_card_buttons(url: str, bot_username: str) -> list[list[RichButton]]:
    """Tombol kartu promo (Anti-Slop: 1 tombol berwarna, 0 emoji dekoratif)."""
    return [
        [RichButton("Buka Konten", url=url, style="success")],
        [RichButton("Akses Premium",
                    url=f"https://t.me/{bot_username}?start=premium"),
         RichButton("Channel VIP",
                    url=f"https://t.me/{bot_username}?start=vip")],
    ]


def can_auto_share(ctx, user_id: int) -> bool:
    if not ctx.cfg.auto_share_channels:
        return False
    return (user_id == ctx.cfg.owner_id
            or bool(ctx.cfg.auto_share_allow_admins))


def select_target_channels(ctx, rng=random) -> list[int]:
    channels = list(ctx.cfg.auto_share_channels)
    if not channels:
        return []
    strategy = ctx.cfg.auto_share_strategy
    if strategy == "all":
        return channels
    if strategy == "random":
        return [rng.choice(channels)]
    idx = ctx.db.next_share_rr_index(len(channels))
    return [channels[idx]]


async def share_link_to_channels(
    ctx, link_id: int, url: str, html_caption: str, plain_caption: str,
    cover: tuple[str, str] | None, *, shared_by: int,
    bot_username: str, rng=random,
) -> dict:
    """Kirim kartu promo ke channel target; tidak pernah melempar ke caller."""
    targets = select_target_channels(ctx, rng=rng)
    if not targets:
        return {"sent": [], "failed": [], "flood_wait": None, "total": 0}
    buttons = promo_card_buttons(url, bot_username)
    current_cover = cover
    sent: list[int] = []
    failed: list[int] = []
    flood_wait_sec: int | None = None
    now_ts = int(ctx.now())

    for cid in targets:
        try:
            handle, returned_fid = await ctx.ui.push_photo_styled(
                ctx.app, cid, current_cover, html_caption, plain_caption,
                buttons=buttons)
            mid = getattr(handle, "id", None)
            ctx.db.record_share(link_id, cid, mid, shared_by, now=now_ts)
            sent.append(cid)
            if returned_fid and (not current_cover
                                 or current_cover[0] != "file_id"):
                current_cover = ("file_id", str(returned_fid))
        except FloodWait as e:
            flood_wait_sec = int(getattr(e, "value", 30))
            log.warning("auto-share link #%s ke %s kena FloodWait %ss; stop",
                        link_id, cid, flood_wait_sec)
            failed.append(cid)
            break
        except Exception:
            log.exception("auto-share link #%s ke %s gagal", link_id, cid)
            failed.append(cid)

    return {
        "sent": sent,
        "failed": failed,
        "flood_wait": flood_wait_sec,
        "total": len(targets),
    }


def format_share_result(res: dict) -> str:
    sent_n = len(res["sent"])
    total_n = res["total"]
    if total_n == 0:
        return "Tidak ada channel target auto-share."
    msg = f"Terkirim ke {sent_n}/{total_n} channel."
    if res.get("flood_wait"):
        msg += f" Berhenti sementara karena FloodWait {res['flood_wait']} detik."
    elif res.get("failed"):
        msg += f" Gagal di {len(res['failed'])} channel (cek log bot)."
    return msg


def store_pending_share(ctx, link_id: int, *, url: str, html_caption: str,
                        plain_caption: str, cover: tuple[str, str] | None,
                        owner_id: int, bot_username: str) -> None:
    ctx.pending_shares[link_id] = {
        "url": url,
        "html_caption": html_caption,
        "plain_caption": plain_caption,
        "cover": cover,
        "owner_id": owner_id,
        "bot_username": bot_username,
        "shared": False,
        "expires_at": int(ctx.now()) + PENDING_SHARE_TTL_SECONDS,
    }
