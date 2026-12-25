"""Helper bersama test handler: fake client Pyrogram dan make_app.

FakeClient merekam kiriman/invoice/copy tanpa jaringan; make_app
merakit build_client dengan DB in-memory dan clock opsional.
"""
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Config
from app.db import DB

import importlib.util

HAS_PYROGRAM = importlib.util.find_spec("pyrogram") is not None

if HAS_PYROGRAM:
    from pyrogram.enums import ChatMemberStatus
    from pyrogram.errors import FloodWait, UserNotParticipant

    from app.bot import build_client

    class FakeUser:
        def __init__(self, uid, username=None, first_name="User"):
            self.id = uid
            self.username = username or f"user{uid}"
            self.first_name = first_name

    class FakeMessage:
        _next_id = [1000]

        def __init__(self, user, text=None, chat_id=None, command=None):
            FakeMessage._next_id[0] += 1
            self.id = FakeMessage._next_id[0]
            self.from_user = user
            self.chat = types.SimpleNamespace(
                id=chat_id if chat_id is not None else user.id)
            self.text = text
            self.command = command or []
            self.caption = None
            self.media = None
            self.media_group_id = None
            self.reply_to_message = None
            self.empty = False
            self.service = None
            self.successful_payment = None
            self.payment_refunded = None
            for attr in ("document", "video", "audio", "photo", "animation",
                         "voice", "video_note", "sticker"):
                setattr(self, attr, None)
            self.replies = []
            self.documents = []
            self.photos = []
            self.photo_kwargs = []
            self.edits = []
            self.markup_edits = []
            self.deleted = False

        async def reply(self, text, **kwargs):
            self.replies.append((text, kwargs))
            return FakeMessage(self.from_user, chat_id=self.chat.id)

        async def reply_document(self, document, caption=None, **kwargs):
            self.documents.append((document, caption))
            return FakeMessage(self.from_user, chat_id=self.chat.id)

        async def reply_photo(self, photo, caption=None, **kwargs):
            self.photos.append((photo, caption))
            self.photo_kwargs.append(kwargs)
            return FakeMessage(self.from_user, chat_id=self.chat.id)

        async def edit(self, text, **kwargs):
            self.edits.append(text)
            return self

        async def edit_reply_markup(self, reply_markup=None):
            self.markup_edits.append(reply_markup)
            return self

        async def delete(self):
            self.deleted = True

        async def copy(self, chat_id, **kwargs):
            copied = FakeMessage(self.from_user, chat_id=chat_id)
            copied.caption = self.caption
            copied.photo = self.photo
            copied.video = self.video
            copied.document = self.document
            copied.text = self.text
            copied.media = self.media
            return copied

    class FakeQuery:
        def __init__(self, user, data, message=None):
            self.from_user = user
            self.data = data
            self.message = message or FakeMessage(user)
            self.answers = []

        async def answer(self, *args, **kwargs):
            self.answers.append((args, kwargs))

    class FakeJoinRequest:
        def __init__(self, chat_id, user):
            self.chat = types.SimpleNamespace(id=chat_id)
            self.from_user = user

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            self.sent = []
            self.photos_sent = []
            self.photo_failures = {}  # chat_id -> exception (sekali)
            self.invoices = []
            self.copies = []
            self.deleted = []
            self.pre_checkout_answers = []
            self.refunds = []
            self.joined = {}  # user_id -> set(channel_id); absen = semua join
            self.copy_failures = {}  # message_id -> exception (sekali)
            self.delete_error = None
            self.history = []
            self.private_channels = {-1001}
            self.bot_privileges = types.SimpleNamespace(
                can_invite_users=True, can_restrict_members=True,
                can_post_messages=True)
            self.invite_links = []
            self.revoked_invites = []
            self.approved_joins = []
            self.declined_joins = []
            self.banned_members = []
            self.unbanned_members = []

        def on_message(self, filter_=None, group=0):
            def decorator(func):
                return func
            return decorator

        def on_callback_query(self, filter_=None):
            def decorator(func):
                return func
            return decorator

        def on_chat_join_request(self, filter_=None):
            def decorator(func):
                return func
            return decorator

        def add_handler(self, handler):
            pass

        async def get_me(self):
            return types.SimpleNamespace(id=999, username="testbot")

        async def get_chat(self, chat_id):
            from pyrogram.enums import ChatType
            is_private = (chat_id in self.private_channels
                          or str(chat_id).startswith("-1009"))
            return types.SimpleNamespace(
                id=chat_id, title=f"Channel {chat_id}", type=ChatType.CHANNEL,
                # DB channel (-1001) & VIP (-1009*) privat; force-sub publik.
                username=None if is_private else f"chan{abs(chat_id)}")

        async def get_chat_member(self, chat_id, user_id):
            if user_id == 999:
                return types.SimpleNamespace(
                    status=ChatMemberStatus.ADMINISTRATOR, is_member=True,
                    privileges=self.bot_privileges)
            joined = self.joined.get(user_id)
            if joined is not None and chat_id not in joined:
                raise UserNotParticipant()
            return types.SimpleNamespace(
                status=ChatMemberStatus.MEMBER, is_member=True)

        async def create_chat_invite_link(self, chat_id, name=None,
                                          creates_join_request=None, **kwargs):
            url = f"https://t.me/+vip{abs(chat_id)}_{len(self.invite_links) + 1}"
            self.invite_links.append((chat_id, url, name, creates_join_request))
            return types.SimpleNamespace(
                invite_link=url, creates_join_request=creates_join_request)

        async def revoke_chat_invite_link(self, chat_id, invite_link):
            self.revoked_invites.append((chat_id, invite_link))
            return types.SimpleNamespace(invite_link=invite_link)

        async def approve_chat_join_request(self, chat_id, user_id):
            self.approved_joins.append((chat_id, user_id))
            return True

        async def decline_chat_join_request(self, chat_id, user_id):
            self.declined_joins.append((chat_id, user_id))
            return True

        async def ban_chat_member(self, chat_id, user_id, **kwargs):
            self.banned_members.append((chat_id, user_id))
            return True

        async def unban_chat_member(self, chat_id, user_id):
            self.unbanned_members.append((chat_id, user_id))
            return True

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def send_photo(self, chat_id, photo, caption=None, **kwargs):
            if chat_id in self.photo_failures:
                raise self.photo_failures.pop(chat_id)
            self.photos_sent.append((chat_id, photo, caption, kwargs))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def send_invoice(self, chat_id, **kwargs):
            self.invoices.append((chat_id, kwargs))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def copy_message(self, chat_id, from_chat_id, message_id,
                               **kwargs):
            if message_id in self.copy_failures:
                raise self.copy_failures.pop(message_id)
            self.copies.append((chat_id, from_chat_id, message_id, kwargs))
            return FakeMessage(FakeUser(999), chat_id=chat_id)

        async def delete_messages(self, chat_id, message_id):
            if self.delete_error is not None:
                raise self.delete_error
            if isinstance(message_id, (list, tuple)):
                for mid in message_id:
                    self.deleted.append((chat_id, mid))
            else:
                self.deleted.append((chat_id, message_id))

        async def edit_message_text(self, chat_id, message_id, text):
            self.sent.append((chat_id, text))

        async def answer_pre_checkout_query(self, query_id, success,
                                            error=None):
            self.pre_checkout_answers.append((query_id, success, error))

        async def refund_star_payment(self, user_id, charge_id):
            self.refunds.append((user_id, charge_id))

        async def get_chat_history(self, chat_id, limit=0, offset_id=0):
            for message in self.history[:limit]:
                yield message

    def make_app(clock=None, **cfg_overrides):
        tmp = tempfile.mkdtemp()
        cfg_overrides.setdefault("link_preview_mode", "none")
        cfg_overrides.setdefault("idle_clean_minutes", 0)
        cfg_overrides.setdefault("single_active_panel", False)
        cfg = Config(
            api_id=1, api_hash="x", bot_token="1:x", owner_id=1,
            db_channel=-1001, admins=[2],
            database_path=os.path.join(tmp, "bot.db"),
            qr_enabled=False, **cfg_overrides)
        db = DB(":memory:")
        app = build_client(cfg, client_factory=FakeClient, db=db,
                           clock=clock)
        return app, db, cfg

    def payment_msg(user, payload, amount, charge, currency="XTR"):
        msg = FakeMessage(user)
        msg.successful_payment = types.SimpleNamespace(
            currency=currency, total_amount=amount,
            payload=payload, telegram_payment_charge_id=charge,
            provider_payment_charge_id="prov")
        return msg
