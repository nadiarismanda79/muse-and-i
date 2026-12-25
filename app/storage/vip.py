"""Channel private VIP, hak akses hybrid (per-channel/all-access/premium),
dan pelacakan keanggotaan untuk join-request gate serta auto-kick.

Mixin ini berbagi self.conn dan self._lock milik DB;
semua penulisan tetap lewat _run yang rollback saat exception.
"""
from __future__ import annotations

import time

from .schema import LIFETIME_UNTIL


class VipMixin:
    def upsert_vip_channel(self, channel_id: int, name: str,
                           description: str | None, plans_str: str,
                           invite_link: str | None, created_by: int,
                           now=None):
        now = int(now if now is not None else time.time())
        self._run(
            "INSERT INTO vip_channels(channel_id,name,description,plans,"
            "invite_link,active,created_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,1,?,?,?) "
            "ON CONFLICT(channel_id) DO UPDATE SET "
            "name=excluded.name, description=excluded.description, "
            "plans=excluded.plans, invite_link=COALESCE(excluded.invite_link,"
            "vip_channels.invite_link), active=1, updated_at=excluded.updated_at",
            (int(channel_id), name, description, plans_str, invite_link,
             int(created_by), now, now))

    def update_vip_channel(self, channel_id: int, name=None, description=None,
                           plans_str=None, invite_link=None, active=None,
                           now=None) -> bool:
        sets, params = [], []
        if name is not None:
            sets.append("name=?")
            params.append(name)
        if description is not None:
            sets.append("description=?")
            params.append(description)
        if plans_str is not None:
            sets.append("plans=?")
            params.append(plans_str)
        if invite_link is not None:
            sets.append("invite_link=?")
            params.append(invite_link)
        if active is not None:
            sets.append("active=?")
            params.append(int(bool(active)))
        if not sets:
            return False
        now = int(now if now is not None else time.time())
        sets.append("updated_at=?")
        params.extend([now, int(channel_id)])
        return self._run(
            f"UPDATE vip_channels SET {', '.join(sets)} WHERE channel_id=?",
            params).rowcount > 0

    def get_vip_channel(self, channel_id: int):
        return self._one(
            "SELECT * FROM vip_channels WHERE channel_id=?",
            (int(channel_id),))

    def list_vip_channels(self, active_only: bool = True):
        sql = "SELECT * FROM vip_channels"
        if active_only:
            sql += " WHERE active=1"
        sql += " ORDER BY created_at, channel_id"
        return self._query(sql)

    def deactivate_vip_channel(self, channel_id: int, now=None):
        row = self.get_vip_channel(channel_id)
        if row is None:
            return None
        now = int(now if now is not None else time.time())
        self._run(
            "UPDATE vip_channels SET active=0, updated_at=? "
            "WHERE channel_id=?", (now, int(channel_id)))
        return row

    # -- entitlement hybrid -----------------------------------------------
    def vip_access_until(self, user_id: int, channel_id: int) -> int:
        row = self._one(
            "SELECT expires_at FROM vip_access "
            "WHERE user_id=? AND channel_id=?",
            (int(user_id), int(channel_id)))
        return int(row[0]) if row and row[0] else 0

    def effective_vip_until(self, user_id: int, channel_id: int,
                            include_premium: bool = True, now=None) -> int:
        """Masa aktif efektif untuk sebuah channel VIP:
        max(All-in-One Premium, All-Access Channel (id=0), Per-Channel)."""
        now = int(now if now is not None else time.time())
        candidates = [
            self.vip_access_until(user_id, 0),
            self.vip_access_until(user_id, channel_id),
        ]
        if include_premium:
            candidates.append(int(self.premium_until(user_id) or 0))
        best = max(candidates)
        return best if best > now else 0

    def has_vip_channel_access(self, user_id: int, channel_id: int,
                               include_premium: bool = True,
                               now=None) -> bool:
        return self.effective_vip_until(
            user_id, channel_id, include_premium=include_premium,
            now=now) > 0

    # -- keanggotaan & pengingat ------------------------------------------
    def record_vip_member(self, channel_id: int, user_id: int,
                          status: str = "member", now=None):
        now = int(now if now is not None else time.time())
        self._run(
            "INSERT INTO vip_members(channel_id,user_id,status,joined_at,"
            "updated_at,reminded_until) VALUES(?,?,?,?,?,0) "
            "ON CONFLICT(channel_id,user_id) DO UPDATE SET "
            "status=excluded.status, updated_at=excluded.updated_at, "
            "reminded_until=CASE WHEN vip_members.status!='member' "
            "AND excluded.status='member' THEN 0 "
            "ELSE vip_members.reminded_until END",
            (int(channel_id), int(user_id), status, now, now))

    def set_vip_member_status(self, channel_id: int, user_id: int,
                              status: str, now=None):
        now = int(now if now is not None else time.time())
        self._run(
            "UPDATE vip_members SET status=?, updated_at=? "
            "WHERE channel_id=? AND user_id=?",
            (status, now, int(channel_id), int(user_id)))

    def active_vip_members(self, channel_id=None, user_id=None):
        sql = "SELECT * FROM vip_members WHERE status='member'"
        params = []
        if channel_id is not None:
            sql += " AND channel_id=?"
            params.append(int(channel_id))
        if user_id is not None:
            sql += " AND user_id=?"
            params.append(int(user_id))
        sql += " ORDER BY updated_at, channel_id, user_id"
        return self._query(sql, params)

    def user_active_vip_channels(self, user_id: int) -> list[int]:
        return [r[0] for r in self._query(
            "SELECT channel_id FROM vip_members "
            "WHERE user_id=? AND status='member'", (int(user_id),))]

    def vip_member_count(self, channel_id: int) -> int:
        return int(self._one(
            "SELECT COUNT(*) FROM vip_members "
            "WHERE channel_id=? AND status='member'",
            (int(channel_id),))[0])

    def mark_vip_member_reminded(self, channel_id: int, user_id: int,
                                 reminded_until: int):
        self._run(
            "UPDATE vip_members SET reminded_until=? "
            "WHERE channel_id=? AND user_id=?",
            (int(reminded_until), int(channel_id), int(user_id)))

    def expiring_premium_users(self, within_seconds: float, now=None,
                               limit: int = 100):
        now = int(now if now is not None else time.time())
        return self._query(
            "SELECT user_id, premium_until FROM users "
            "WHERE banned=0 AND blocked=0 AND premium_until IS NOT NULL "
            "AND premium_until>? AND premium_until<=? "
            "AND premium_until<? AND premium_reminded_until<premium_until "
            "ORDER BY premium_until LIMIT ?",
            (now, now + int(within_seconds), LIFETIME_UNTIL, limit))

    def mark_premium_reminded(self, user_id: int, reminded_until: int):
        self._run(
            "UPDATE users SET premium_reminded_until=? WHERE user_id=?",
            (int(reminded_until), int(user_id)))
