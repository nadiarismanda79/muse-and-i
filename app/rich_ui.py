"""Lapisan presentasi Hybrid Rich UI (Telegram Bot API 9.4+ / 10.1+).

Mengirim tabel native (sendRichMessage / editMessageText dengan rich_message)
dan tombol berwarna (InlineKeyboardButton.style) lewat HTTPS stdlib tanpa
menambah dependensi pip. Semua jalur otomatis fallback ke Pyrofork bila
endpoint gagal atau klien belum mendukung Rich Messages.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import mimetypes
import pathlib
import types
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:
    from pyrogram.errors import FloodWait
except Exception:  # pragma: no cover
    FloodWait = None

log = logging.getLogger("muse-and-i")
_VALID_STYLES = (None, "primary", "success", "danger")


class RawHTML(str):
    """Penanda string HTML yang sudah aman (escaped) untuk sel tabel."""


def esc(text) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def html_mention(user) -> str:
    name = esc(getattr(user, "first_name", None) or "teman")
    uid = getattr(user, "id", None)
    return f'<a href="tg://user?id={uid}">{name}</a>' if uid else name


@dataclass(frozen=True)
class RichButton:
    text: str
    callback_data: str | None = None
    url: str | None = None
    style: str | None = None

    def __post_init__(self):
        if self.style not in _VALID_STYLES:
            raise ValueError(f"style tombol tidak dikenal: {self.style!r}")

    def to_api_dict(self) -> dict:
        btn: dict = {"text": self.text}
        if self.callback_data is not None:
            btn["callback_data"] = self.callback_data
        elif self.url is not None:
            btn["url"] = self.url
        if self.style is not None:
            btn["style"] = self.style
        return btn

    def to_pyrogram(self) -> InlineKeyboardButton:
        if self.callback_data is not None:
            return InlineKeyboardButton(
                self.text, callback_data=self.callback_data)
        return InlineKeyboardButton(self.text, url=self.url)


def to_api_markup(buttons: list[list[RichButton]] | None) -> dict | None:
    if not buttons:
        return None
    return {"inline_keyboard": [[b.to_api_dict() for b in row]
                                for row in buttons if row]}


def to_pyro_markup(
        buttons: list[list[RichButton]] | None
) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    rows = [[b.to_pyrogram() for b in row] for row in buttons if row]
    return InlineKeyboardMarkup(rows) if rows else None


def _cell_html(value) -> str:
    if isinstance(value, RawHTML):
        return str(value)
    return esc(value)


def build_rich_table(headers: list[str], rows: list[list], *,
                     bordered: bool = True, striped: bool = False,
                     compact: bool = False) -> str:
    attrs = []
    if bordered:
        attrs.append("bordered")
    if striped:
        attrs.append("striped")
    if compact:
        attrs.append("compact")
    open_tag = f"<table {' '.join(attrs)}>" if attrs else "<table>"
    parts = [open_tag]
    if headers:
        th = "".join(f"<th>{_cell_html(h)}</th>" for h in headers)
        parts.append(f"<tr>{th}</tr>")
    for row in rows:
        td = "".join(f"<td>{_cell_html(c)}</td>" for c in row)
        parts.append(f"<tr>{td}</tr>")
    parts.append("</table>")
    return "\n".join(parts)


def build_rich_doc(title: str | RawHTML | None = None,
                   intro: str | RawHTML | None = None,
                   table_html: str | None = None,
                   sections: list[tuple[str | RawHTML | None, str]] | None = None,
                   footer: str | RawHTML | None = None) -> str:
    parts = []
    if title is not None:
        inner = str(title) if isinstance(title, RawHTML) else esc(title)
        parts.append(f"<p><b>{inner}</b></p>")
    if intro is not None:
        inner = str(intro) if isinstance(intro, RawHTML) else esc(intro)
        parts.append(f"<p>{inner}</p>")
    if table_html:
        parts.append(table_html)
    if sections:
        for heading, sec_html in sections:
            if heading is not None:
                h_inner = (str(heading) if isinstance(heading, RawHTML)
                           else esc(heading))
                parts.append(f"<p><b>{h_inner}</b></p>")
            if sec_html:
                parts.append(sec_html)
    if footer is not None:
        inner = str(footer) if isinstance(footer, RawHTML) else esc(footer)
        parts.append(f"<p>{inner}</p>")
    return "\n".join(parts)


def _msg_handle(chat_id: int, message_id: int, fallback_msg=None):
    return types.SimpleNamespace(
        chat=types.SimpleNamespace(id=chat_id),
        id=message_id,
        from_user=getattr(fallback_msg, "from_user", None),
    )


def _default_http_post(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except ValueError:
            return {"ok": False, "description": f"HTTP {e.code}: {raw[:200]}"}


def _http_post_multipart(url: str, fields: dict, file_field: str,
                         file_path: pathlib.Path) -> dict:
    """Upload file lokal via multipart/form-data stdlib (tanpa dependensi)."""
    boundary = f"----museandi{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        if v is None:
            continue
        val = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8"))
    ctype = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    file_bytes = file_path.read_bytes()
    safe_name = file_path.name.replace('"', "_")
    chunks.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; '
        f'filename="{safe_name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except ValueError:
            return {"ok": False, "description": f"HTTP {e.code}: {raw[:200]}"}


def _extract_photo_file_id(res: dict | None) -> str | None:
    if not isinstance(res, dict):
        return None
    photos = (res.get("result") or {}).get("photo")
    if isinstance(photos, list) and photos:
        fid = photos[-1].get("file_id")
        return str(fid) if fid else None
    return None


class RichUI:
    """Wrapper Bot API HTTPS untuk Rich Tables + Colored Buttons + Edit."""

    def __init__(self, bot_token: str, enabled: bool = True, http_post=None,
                 on_sent=None):
        self.bot_token = bot_token
        self.enabled = enabled
        self.http_post = http_post
        self.on_sent = on_sent
        self.recorded: list[dict] = []

    async def _notify_sent(self, chat_id: int | None, handle, *,
                           edit: bool, track: str) -> None:
        if self.on_sent is None or track == "none":
            return
        mid = getattr(handle, "id", None)
        hchat = getattr(getattr(handle, "chat", None), "id", None) or chat_id
        if not hchat or not mid:
            return
        try:
            await self.on_sent(int(hchat), int(mid), edit=edit, track=track)
        except Exception:
            log.exception("hook on_sent gagal untuk %s/%s", hchat, mid)

    def _record(self, kind: str, edit: bool, content: str,
                buttons: list[list[RichButton]] | None):
        if not self.enabled or self.http_post is not None:
            self.recorded.append({
                "kind": kind,
                "edit": bool(edit),
                "html": content,
                "buttons": buttons or [],
            })

    async def _api_call(self, method: str, payload: dict) -> dict | None:
        url = f"https://api.telegram.org/bot{self.bot_token}/{method}"
        poster = self.http_post or _default_http_post
        try:
            res = await asyncio.to_thread(poster, url, payload)
        except Exception as e:
            log.warning("Bot API %s gagal: %s", method, e)
            return None
        if not isinstance(res, dict):
            return None
        if res.get("ok"):
            return res
        if res.get("error_code") == 429 and FloodWait is not None:
            retry_after = int(
                (res.get("parameters") or {}).get("retry_after") or 30)
            raise FloodWait(value=retry_after)
        desc = str(res.get("description") or "").lower()
        if "message is not modified" in desc:
            return {"ok": True, "not_modified": True}
        log.warning("Bot API %s ditolak: %s", method, res.get("description"))
        return None

    async def _send_photo_api(self, chat_id: int, cover: tuple[str, str],
                              html_caption: str,
                              api_markup: dict | None) -> dict | None:
        kind, value = cover
        url = f"https://api.telegram.org/bot{self.bot_token}/sendPhoto"
        if kind == "local" and self.http_post is None:
            fields: dict = {
                "chat_id": chat_id,
                "caption": html_caption,
                "parse_mode": "HTML",
            }
            if api_markup:
                fields["reply_markup"] = api_markup
            try:
                res = await asyncio.to_thread(
                    _http_post_multipart, url, fields, "photo",
                    pathlib.Path(value))
            except Exception as e:
                log.warning("Bot API sendPhoto multipart gagal: %s", e)
                return None
            if not isinstance(res, dict):
                return None
            if res.get("ok"):
                return res
            if res.get("error_code") == 429 and FloodWait is not None:
                retry_after = int(
                    (res.get("parameters") or {}).get("retry_after") or 30)
                raise FloodWait(value=retry_after)
            log.warning("Bot API sendPhoto ditolak: %s",
                        res.get("description"))
            return None
        payload: dict = {
            "chat_id": chat_id,
            "photo": f"local:{value}" if kind == "local" else value,
            "caption": html_caption,
            "parse_mode": "HTML",
        }
        if api_markup:
            payload["reply_markup"] = api_markup
        return await self._api_call("sendPhoto", payload)

    async def send_photo_styled(self, msg, cover: tuple[str, str] | None,
                                html_caption: str, fallback_caption: str,
                                buttons: list[list[RichButton]] | None = None):
        """Kirim kartu foto + tombol berwarna (Bot API 9.4+), fallback Pyrofork.
        Jika cover None, kirim kartu teks bersih via send_styled.
        Return (sent_msg_handle, telegram_file_id_or_None)."""
        if cover is None:
            sent = await self.send_styled(
                msg, html_caption, fallback_caption, buttons=buttons)
            return sent, None
        self._record("photo_styled", False, html_caption, buttons)
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        api_markup = to_api_markup(buttons)
        pyro_markup = to_pyro_markup(buttons)
        if self.enabled and chat_id is not None:
            res = await self._send_photo_api(
                chat_id, cover, html_caption, api_markup)
            if res is not None:
                mid = (res.get("result") or {}).get("message_id", 0)
                return _msg_handle(chat_id, mid, msg), _extract_photo_file_id(res)
        sent = await msg.reply_photo(
            cover[1], caption=fallback_caption, reply_markup=pyro_markup)
        fid = getattr(getattr(sent, "photo", None), "file_id", None)
        return sent, fid

    async def push_photo_styled(self, app, chat_id: int,
                                cover: tuple[str, str] | None,
                                html_caption: str, fallback_caption: str,
                                buttons: list[list[RichButton]] | None = None):
        """Kirim kartu promo ke channel/chat target via Bot API sendPhoto,
        fallback ke Pyrofork. Return (sent_msg_handle, file_id_or_None)."""
        api_markup = to_api_markup(buttons)
        pyro_markup = to_pyro_markup(buttons)
        if cover is None:
            self._record("push_styled", False, html_caption, buttons)
            if self.enabled:
                payload: dict = {
                    "chat_id": chat_id,
                    "text": html_caption,
                    "parse_mode": "HTML",
                }
                if api_markup:
                    payload["reply_markup"] = api_markup
                res = await self._api_call("sendMessage", payload)
                if res is not None:
                    mid = (res.get("result") or {}).get("message_id", 0)
                    return _msg_handle(chat_id, mid), None
            sent = await app.send_message(
                chat_id, fallback_caption, reply_markup=pyro_markup)
            return sent, None
        self._record("push_photo_styled", False, html_caption, buttons)
        if self.enabled:
            res = await self._send_photo_api(
                chat_id, cover, html_caption, api_markup)
            if res is not None:
                mid = (res.get("result") or {}).get("message_id", 0)
                return _msg_handle(chat_id, mid), _extract_photo_file_id(res)
        sent = await app.send_photo(
            chat_id, cover[1], caption=fallback_caption,
            reply_markup=pyro_markup)
        fid = getattr(getattr(sent, "photo", None), "file_id", None)
        return sent, fid

    async def send_rich(self, msg, html_body: str, fallback_text: str,
                        buttons: list[list[RichButton]] | None = None,
                        *, edit: bool = False, track: str = "panel"):
        """Kirim atau edit pesan sebagai Rich Table (Bot API 10.1+),
        dengan fallback berjenjang ke sendMessage(HTML) lalu Pyrofork."""
        self._record("rich", edit, html_body, buttons)
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        msg_id = getattr(msg, "id", None)
        api_markup = to_api_markup(buttons)
        pyro_markup = to_pyro_markup(buttons)

        if self.enabled and chat_id is not None:
            if edit and msg_id is not None:
                payload = {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "rich_message": {"html": html_body},
                }
                if api_markup:
                    payload["reply_markup"] = api_markup
                res = await self._api_call("editMessageText", payload)
                if res is not None:
                    handle = _msg_handle(chat_id, msg_id, msg)
                    await self._notify_sent(chat_id, handle, edit=True, track=track)
                    return handle
            payload = {
                "chat_id": chat_id,
                "rich_message": {"html": html_body},
            }
            if api_markup:
                payload["reply_markup"] = api_markup
            res = await self._api_call("sendRichMessage", payload)
            if res is not None:
                mid = (res.get("result") or {}).get("message_id", msg_id or 0)
                handle = _msg_handle(chat_id, mid, msg)
                await self._notify_sent(chat_id, handle, edit=False, track=track)
                return handle

        if edit:
            try:
                handle = await msg.edit(fallback_text, reply_markup=pyro_markup)
                await self._notify_sent(chat_id, handle, edit=True, track=track)
                return handle
            except Exception:
                pass
        handle = await msg.reply(fallback_text, reply_markup=pyro_markup)
        await self._notify_sent(chat_id, handle, edit=False, track=track)
        return handle

    async def send_styled(self, msg, html_text: str, fallback_text: str,
                          buttons: list[list[RichButton]] | None = None,
                          *, edit: bool = False, track: str = "panel"):
        """Kirim atau edit pesan teks HTML dengan tombol berwarna (Bot API 9.4+),
        fallback ke Pyrofork bila endpoint gagal."""
        self._record("styled", edit, html_text, buttons)
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        msg_id = getattr(msg, "id", None)
        api_markup = to_api_markup(buttons)
        pyro_markup = to_pyro_markup(buttons)

        if self.enabled and chat_id is not None:
            if edit and msg_id is not None:
                payload = {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": html_text,
                    "parse_mode": "HTML",
                }
                if api_markup:
                    payload["reply_markup"] = api_markup
                res = await self._api_call("editMessageText", payload)
                if res is not None:
                    handle = _msg_handle(chat_id, msg_id, msg)
                    await self._notify_sent(chat_id, handle, edit=True, track=track)
                    return handle
            payload = {
                "chat_id": chat_id,
                "text": html_text,
                "parse_mode": "HTML",
            }
            if api_markup:
                payload["reply_markup"] = api_markup
            res = await self._api_call("sendMessage", payload)
            if res is not None:
                mid = (res.get("result") or {}).get("message_id", msg_id or 0)
                handle = _msg_handle(chat_id, mid, msg)
                await self._notify_sent(chat_id, handle, edit=False, track=track)
                return handle

        if edit:
            try:
                handle = await msg.edit(fallback_text, reply_markup=pyro_markup)
                await self._notify_sent(chat_id, handle, edit=True, track=track)
                return handle
            except Exception:
                pass
        handle = await msg.reply(fallback_text, reply_markup=pyro_markup)
        await self._notify_sent(chat_id, handle, edit=False, track=track)
        return handle

    async def push_rich(self, app, chat_id: int, html_body: str,
                        fallback_text: str,
                        buttons: list[list[RichButton]] | None = None,
                        *, edit_message_id: int | None = None):
        """Untuk DM proaktif (decline join, pengingat H-1, kick, broadcast)."""
        self._record("push_rich", edit_message_id is not None,
                     html_body, buttons)
        api_markup = to_api_markup(buttons)
        pyro_markup = to_pyro_markup(buttons)

        if self.enabled:
            if edit_message_id is not None:
                payload = {
                    "chat_id": chat_id,
                    "message_id": edit_message_id,
                    "rich_message": {"html": html_body},
                }
                if api_markup:
                    payload["reply_markup"] = api_markup
                res = await self._api_call("editMessageText", payload)
                if res is not None:
                    return _msg_handle(chat_id, edit_message_id)
            payload = {
                "chat_id": chat_id,
                "rich_message": {"html": html_body},
            }
            if api_markup:
                payload["reply_markup"] = api_markup
            res = await self._api_call("sendRichMessage", payload)
            if res is not None:
                mid = (res.get("result") or {}).get("message_id", 0)
                return _msg_handle(chat_id, mid)

        if edit_message_id is not None:
            try:
                return await app.edit_message_text(
                    chat_id, edit_message_id, fallback_text)
            except Exception:
                pass
        return await app.send_message(
            chat_id, fallback_text, reply_markup=pyro_markup)
