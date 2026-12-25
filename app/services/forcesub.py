"""Force-subscribe: channel wajib, rotasi pool, dan prompt join.

Satu-satunya jalur cek keanggotaan channel; authorize memanggilnya
sebelum delivery apa pun.
"""
from __future__ import annotations

import logging

from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import UserNotParticipant
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..parsing import user_mention
from ..rich_ui import RichButton, esc, html_mention
from ..rotation import required_channels

log = logging.getLogger("muse-and-i")


def required_now(ctx) -> list[int]:
    return required_channels(ctx.cfg.force_sub_fixed, ctx.cfg.force_sub_pool,
                             ctx.cfg.force_sub_active,
                             ctx.cfg.force_sub_rotate_days,
                             ctx.cfg.force_sub_channels, now=int(ctx.now()))


def fixed_channels(ctx) -> list[int]:
    fixed = list(ctx.cfg.force_sub_fixed)
    if not ctx.cfg.force_sub_pool:
        fixed += ctx.cfg.force_sub_channels
    return list(dict.fromkeys(fixed))


# -- force-subscribe ------------------------------------------------------
async def check_channels(ctx, user_id: int, channels: list[int]):
    """Return (missing, error_channels): channel yang belum di-join
    dan channel yang tidak bisa dicek bot (fail-closed)."""
    missing, errors = [], []
    for ch in channels:
        try:
            member = await ctx.app.get_chat_member(ch, user_id)
            if (member.status in (ChatMemberStatus.LEFT,
                                  ChatMemberStatus.BANNED)
                    or (member.status == ChatMemberStatus.RESTRICTED
                        and not getattr(member, "is_member", False))):
                missing.append(ch)
            else:
                ctx.fsub_check_failures.pop((user_id, ch), None)
        except UserNotParticipant:
            missing.append(ch)
            ctx.fsub_check_failures.pop((user_id, ch), None)
        except Exception:
            # Bot tidak bisa mengecek: fail-closed + alarm owner.
            missing.append(ch)
            errors.append(ch)
            log.warning("force-sub channel %s tidak bisa dicek "
                        "(bot admin di sana?)", ch)
            await ctx.alarm_owner(
                f"⚠️ Channel force-sub `{ch}` tidak bisa dicek, "
                "pengguna sementara tertolak (fail-closed). Pastikan "
                "bot jadi admin di channel itu.",
                key=f"fsub-check:{ch}")
    return missing, errors


async def force_sub_ok(ctx, user_id: int) -> list[int]:
    """Channel wajib yang belum di-join user.

    Dua masa yang terpisah:
    - assignment rotasi berlaku FORCE_SUB_LOCK_DAYS hari: pengguna lama
      tetap ditagih channel assignment-nya, bukan channel periode baru.
    - cek-ulang keanggotaan: strict=realtime, balanced=tiap
      FORCE_SUB_RECHECK_HOURS jam, loose=tidak dicek sampai assignment
      berakhir.
    Channel fixed SELALU wajib dan langsung ditagih bila baru ditambah.
    Kegagalan cek oleh bot tidak menghapus assignment user.
    """
    if ctx.is_premium(user_id):
        return []
    fixed = fixed_channels(ctx)
    pool_now = [c for c in required_now(ctx) if c not in fixed]
    if not fixed and not pool_now:
        return []
    ts = int(ctx.now())
    row = ctx.db.get_force_sub_pass(user_id)
    assigned: list[int] = []
    assignment_until = 0
    recheck_until = 0
    pass_fixed: list[int] = []
    if row:
        assigned = [int(c) for c in row["channels"].split(",") if c]
        pass_fixed = [int(c) for c in
                      (row["fixed_channels"] or "").split(",") if c]
        assignment_until = row["assignment_until"] or 0
        recheck_until = row["recheck_until"] or row["valid_until"] or 0
    # Channel assignment yang sudah dikeluarkan owner dari pool
    # tidak ditagih lagi (invite link-nya mungkin ikut dihapus,
    # user bisa terkunci tanpa tombol join). Bila semua assignment
    # gugur, assignment dianggap berakhir dan channel periode
    # berjalan yang ditagih.
    assigned = [c for c in assigned if c in ctx.cfg.force_sub_pool]
    assignment_valid = bool(assigned) and assignment_until > ts
    # Bila pool rotasi sudah dikosongkan owner, jangan terus menagih
    # channel assignment lama sampai masa lock berakhir.
    pool_to_check = assigned if (assignment_valid and pool_now) else pool_now
    # strict: assignment lock tetap dihormati, hanya cache cek-ulang
    # yang tidak pernah dipakai (selalu cek realtime).
    if (ctx.cfg.force_sub_mode != "strict" and row
            and recheck_until > ts and set(pass_fixed) == set(fixed)
            and pool_to_check == assigned):
        return []  # masih dalam masa cek-ulang
    missing, errors = await check_channels(ctx, 
        user_id, fixed + pool_to_check)
    if missing:
        # Kegagalan cek permanen pada channel assignment: setelah 3x
        # assignment direset supaya user tidak terkunci 30 hari ke
        # channel yang bot kehilangan aksesnya.
        reset = False
        for ch in errors:
            if ch in assigned:
                key = (user_id, ch)
                ctx.fsub_check_failures[key] = \
                    ctx.fsub_check_failures.get(key, 0) + 1
                if ctx.fsub_check_failures[key] >= 3:
                    reset = True
        if reset:
            ctx.db.clear_force_sub_pass(user_id)
            for ch in errors:
                ctx.fsub_check_failures.pop((user_id, ch), None)
            await ctx.alarm_owner(
                f"⚠️ Assignment force-sub user {user_id} direset: "
                "channel assignment-nya tidak bisa dicek berulang "
                "kali. Akses berikutnya memakai channel periode "
                "berjalan.",
                key=f"fsub-reset:{user_id}")
            return missing
        # Assignment dipertahankan; cek berikutnya realtime lagi.
        if row:
            ctx.db.set_force_sub_pass(user_id, assigned, ts,
                                  assignment_until, pass_fixed)
        return missing
    if not assignment_valid:
        assigned = pool_now
        assignment_until = ts + ctx.cfg.force_sub_lock_days * 86400
    recheck = (ts + int(ctx.cfg.force_sub_recheck_hours * 3600)
               if ctx.cfg.force_sub_mode == "balanced"
               else assignment_until)
    ctx.db.set_force_sub_pass(user_id, assigned, recheck, assignment_until,
                          fixed)
    return []


async def force_sub_rich_buttons(ctx, missing: list[int],
                                 retry_link_id: int | None = None
                                 ) -> list[list[RichButton]]:
    join_buttons: list[RichButton] = []
    for ch in missing:
        url = ctx.cfg.force_sub_invite_links.get(ch)
        if not url:
            try:
                chat = await ctx.app.get_chat(ch)
                if chat.username:
                    url = f"https://t.me/{chat.username}"
            except Exception:
                log.warning("get_chat channel force-sub %s gagal", ch)
        if url:
            join_buttons.append(RichButton(
                f"Channel {len(join_buttons) + 1}", url=url))
        else:
            await ctx.alarm_owner(
                f"⚠️ Channel force-sub `{ch}` tidak punya @username dan "
                "tidak ada di FORCE_SUB_INVITE_LINKS; pengguna tidak "
                "bisa join. Isi invite link-nya di .env.",
                key=f"fsub-invite:{ch}")
    buttons = [join_buttons[i:i + 2] for i in range(0, len(join_buttons), 2)]
    if retry_link_id is not None:
        buttons.append([RichButton(
            "Saya Sudah Join",
            callback_data=f"fsub_retry:{retry_link_id}",
            style="success")])
        buttons.append([RichButton(
            "Skip Join (Premium)",
            callback_data="buy_premium")])
    return buttons


async def force_sub_markup(ctx, missing: list[int],
                           retry_link_id: int | None = None
                           ) -> InlineKeyboardMarkup | None:
    rows = await force_sub_rich_buttons(
        ctx, missing, retry_link_id=retry_link_id)
    if not rows:
        return None
    return InlineKeyboardMarkup(
        [[b.to_pyrogram() for b in r] for r in rows])


async def force_sub_prompt(ctx, msg, missing: list[int],
                           retry_link_id: int | None = None,
                           user=None):
    buttons = await force_sub_rich_buttons(
        ctx, missing, retry_link_id=retry_link_id)
    who = user or getattr(msg, "from_user", None)
    text = ctx.cfg.force_sub_message.replace(
        "{first_name}", user_mention(who))
    html_txt = esc(ctx.cfg.force_sub_message).replace(
        "{first_name}", html_mention(who)).replace(
        "**Akses Terkunci**", "<b>Akses Terkunci</b>").replace(
        "**Saya Sudah Join**", "<b>Saya Sudah Join</b>")
    await ctx.ui.send_styled(
        msg, html_txt, text, buttons=buttons, track="transient")
