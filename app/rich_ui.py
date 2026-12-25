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
import types
import urllib.error
import urllib.request
from dataclasses import dataclass

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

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


class RichUI:
    """Wrapper Bot API HTTPS untuk Rich Tables + Colored Buttons + Edit."""

    def __init__(self, bot_token: str, enabled: bool = True, http_post=None):
        self.bot_token = bot_token
        self.enabled = enabled
        self.http_post = http_post
        self.recorded: list[dict] = []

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
        desc = str(res.get("description") or "").lower()
        if "message is not modified" in desc:
            return {"ok": True, "not_modified": True}
        log.warning("Bot API %s ditolak: %s", method, res.get("description"))
        return None

    async def send_rich(self, msg, html_body: str, fallback_text: str,
                        buttons: list[list[RichButton]] | None = None,
                        *, edit: bool = False):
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
                    return _msg_handle(chat_id, msg_id, msg)
            payload = {
                "chat_id": chat_id,
                "rich_message": {"html": html_body},
            }
            if api_markup:
                payload["reply_markup"] = api_markup
            res = await self._api_call("sendRichMessage", payload)
            if res is not None:
                mid = (res.get("result") or {}).get("message_id", msg_id or 0)
                return _msg_handle(chat_id, mid, msg)

        if edit:
            try:
                return await msg.edit(fallback_text, reply_markup=pyro_markup)
            except Exception:
                pass
        return await msg.reply(fallback_text, reply_markup=pyro_markup)

    async def send_styled(self, msg, html_text: str, fallback_text: str,
                          buttons: list[list[RichButton]] | None = None,
                          *, edit: bool = False):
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
                    return _msg_handle(chat_id, msg_id, msg)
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
                return _msg_handle(chat_id, mid, msg)

        if edit:
            try:
                return await msg.edit(fallback_text, reply_markup=pyro_markup)
            except Exception:
                pass
        return await msg.reply(fallback_text, reply_markup=pyro_markup)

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
