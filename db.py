import json
import time
import aiosqlite
from typing import Any, Optional
from config import DB_PATH


async def get_db() -> aiosqlite.Connection:
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA foreign_keys=ON")
    return db


async def init_db() -> None:
    db = await get_db()
    try:
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS guilds (
                guild_id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT 'Server',
                icon TEXT DEFAULT '',
                member_count INTEGER DEFAULT 0,
                log_channel_id TEXT DEFAULT '',
                transcript_channel_id TEXT DEFAULT '',
                max_tickets_per_user INTEGER DEFAULT 3,
                auto_close_hours INTEGER DEFAULT 0,
                lock_to_claimer INTEGER DEFAULT 0,
                dm_rating_enabled INTEGER DEFAULT 1,
                fivem_enabled INTEGER DEFAULT 0,
                fivem_endpoint TEXT DEFAULT '',
                fivem_secret TEXT DEFAULT '',
                ticket_counter INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL,
                emoji TEXT DEFAULT '🎫',
                description TEXT DEFAULT '',
                support_role_ids_json TEXT DEFAULT '[]',
                allowed_role_ids_json TEXT DEFAULT '[]',
                discord_category_id TEXT DEFAULT '',
                channel_naming TEXT DEFAULT 'ticket-{num}',
                welcome_message TEXT DEFAULT 'Hello {user}, our 2002store support team will be with you shortly!',
                questions_json TEXT DEFAULT '[]',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS panels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                color TEXT DEFAULT '#e11d48',
                footer TEXT DEFAULT '2002store Ticket Tool',
                footer_icon_url TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                thumbnail_url TEXT DEFAULT '',
                style TEXT DEFAULT 'buttons',
                category_ids_json TEXT DEFAULT '[]',
                channel_id TEXT DEFAULT '',
                message_id TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                ticket_number INTEGER NOT NULL,
                channel_id TEXT DEFAULT '',
                category_id INTEGER,
                opener_id TEXT NOT NULL,
                opener_name TEXT NOT NULL,
                opener_avatar TEXT DEFAULT '',
                subject TEXT DEFAULT '',
                form_answers_json TEXT DEFAULT '[]',
                status TEXT DEFAULT 'open',
                claimer_id TEXT DEFAULT '',
                claimer_name TEXT DEFAULT '',
                closer_id TEXT DEFAULT '',
                closer_name TEXT DEFAULT '',
                close_reason TEXT DEFAULT '',
                added_user_ids_json TEXT DEFAULT '[]',
                created_at INTEGER NOT NULL,
                first_staff_reply_at INTEGER DEFAULT 0,
                closed_at INTEGER DEFAULT 0,
                last_activity_at INTEGER NOT NULL,
                message_count INTEGER DEFAULT 0,
                rating INTEGER DEFAULT 0,
                rating_feedback TEXT DEFAULT '',
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                discord_message_id TEXT DEFAULT '',
                author_id TEXT NOT NULL,
                author_name TEXT NOT NULL,
                author_avatar TEXT DEFAULT '',
                is_staff INTEGER DEFAULT 0,
                is_bot INTEGER DEFAULT 0,
                content TEXT DEFAULT '',
                attachments_json TEXT DEFAULT '[]',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                created_by TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                UNIQUE(guild_id, name),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS auto_replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                keyword TEXT NOT NULL,
                match_type TEXT DEFAULT 'contains',
                response TEXT NOT NULL,
                enabled INTEGER DEFAULT 1,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS blacklist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                username TEXT DEFAULT '',
                reason TEXT DEFAULT '',
                added_by TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                UNIQUE(guild_id, user_id),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS fivem_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                ticket_id INTEGER,
                staff_id TEXT NOT NULL,
                staff_name TEXT NOT NULL,
                action TEXT NOT NULL,
                target_player TEXT NOT NULL,
                params_json TEXT DEFAULT '{}',
                result TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                user_name TEXT NOT NULL,
                action TEXT NOT NULL,
                details TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                sid TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auto_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                title TEXT DEFAULT '',
                message TEXT NOT NULL,
                media_url TEXT DEFAULT '',
                interval_minutes INTEGER DEFAULT 20,
                enabled INTEGER DEFAULT 1,
                last_sent_at INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS share_settings (
                guild_id TEXT PRIMARY KEY,
                panel_channel_id TEXT DEFAULT '',
                waiting_channel_id TEXT DEFAULT '',
                ticket_category_id TEXT DEFAULT '',
                allowed_role_ids_json TEXT DEFAULT '[]',
                admin_role_ids_json TEXT DEFAULT '[]',
                panel_title TEXT DEFAULT '↷﹕หาหารเซ็ตติ้ง ₊˚⊹',
                panel_desc TEXT DEFAULT '┆ กดปุ่มด้านล่างเพื่อเปิดหรือเข้าร่วมหาร\n  ﹒ครบคนระบบเปิด Ticket ห้องเดียวกันให้ทันที',
                panel_color TEXT DEFAULT '#18181b',
                btn_join_text TEXT DEFAULT 'หาหาร / เข้าร่วม',
                btn_join_emoji TEXT DEFAULT '🤝',
                btn_waiting_text TEXT DEFAULT 'ห้องที่รออยู่',
                btn_waiting_emoji TEXT DEFAULT '📋',
                ticket_naming TEXT DEFAULT 'share-{num}',
                welcome_message TEXT DEFAULT 'สวัสดี {users} ห้องหาร **{item}** ({slots} คน · ฿{price}/คน) ครบคนแล้ว ทีมงานจะเข้ามาดูแลต่อครับ!',
                banner_url TEXT DEFAULT '',
                footer_text TEXT DEFAULT 'Powered by 2002store',
                footer_icon_url TEXT DEFAULT '',
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS share_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL,
                slots INTEGER DEFAULT 2,
                price TEXT DEFAULT '0',
                description TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS share_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                slots INTEGER NOT NULL,
                price TEXT NOT NULL,
                channel_id TEXT DEFAULT '',
                message_id TEXT DEFAULT '',
                member_ids_json TEXT DEFAULT '[]',
                status TEXT DEFAULT 'waiting',
                ticket_channel_id TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );
            """
        )
        try:
            await db.execute("ALTER TABLE categories ADD COLUMN allowed_role_ids_json TEXT DEFAULT '[]'")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE panels ADD COLUMN footer_icon_url TEXT DEFAULT ''")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE auto_messages ADD COLUMN media_url TEXT DEFAULT ''")
        except Exception:
            pass
        for col_sql in (
            "ALTER TABLE share_settings ADD COLUMN panel_color TEXT DEFAULT '#18181b'",
            "ALTER TABLE share_settings ADD COLUMN btn_join_text TEXT DEFAULT 'หาหาร / เข้าร่วม'",
            "ALTER TABLE share_settings ADD COLUMN btn_waiting_text TEXT DEFAULT 'ห้องที่รออยู่'",
            "ALTER TABLE share_settings ADD COLUMN btn_join_emoji TEXT DEFAULT '🤝'",
            "ALTER TABLE share_settings ADD COLUMN btn_waiting_emoji TEXT DEFAULT '📋'",
            "ALTER TABLE share_settings ADD COLUMN ticket_naming TEXT DEFAULT 'share-{num}'",
            "ALTER TABLE share_settings ADD COLUMN welcome_message TEXT DEFAULT 'สวัสดี {users} ห้องหาร **{item}** ({slots} คน · ฿{price}/คน) ครบคนแล้ว ทีมงานจะเข้ามาดูแลต่อครับ!'",
        ):
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        await db.commit()
    finally:
        await db.close()


async def ensure_guild(guild_id: str, name: str = "Server", icon: str = "", member_count: int = 0) -> dict[str, Any]:
    now = int(time.time())
    db = await get_db()
    try:
        cur = await db.execute("SELECT * FROM guilds WHERE guild_id = ?", (guild_id,))
        row = await cur.fetchone()
        if row is None:
            await db.execute(
                "INSERT INTO guilds (guild_id, name, icon, member_count, updated_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, name, icon, member_count, now),
            )
            # Create a default General Support category for convenience
            await db.execute(
                """INSERT INTO categories (guild_id, name, emoji, description, channel_naming, welcome_message, questions_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    guild_id,
                    "General Support",
                    "🎫",
                    "Open a ticket for general help from 2002store staff.",
                    "ticket-{num}",
                    "Hello {user}, welcome to **{server}**! Please describe your issue while our team responds.",
                    json.dumps([
                        {"label": "Subject / หัวข้อ", "placeholder": "Briefly describe your issue", "style": "short", "required": True},
                        {"label": "Details / รายละเอียด", "placeholder": "Provide any helpful details or order ID", "style": "paragraph", "required": False},
                    ]),
                    now,
                ),
            )
            await db.commit()
            cur = await db.execute("SELECT * FROM guilds WHERE guild_id = ?", (guild_id,))
            row = await cur.fetchone()
        else:
            if name and (row["name"] != name or row["icon"] != icon or (member_count and row["member_count"] != member_count)):
                await db.execute(
                    "UPDATE guilds SET name = ?, icon = ?, member_count = ?, updated_at = ? WHERE guild_id = ?",
                    (name, icon, member_count or row["member_count"], now, guild_id),
                )
                await db.commit()
                cur = await db.execute("SELECT * FROM guilds WHERE guild_id = ?", (guild_id,))
                row = await cur.fetchone()
        return dict(row)
    finally:
        await db.close()


async def add_audit_log(guild_id: str, user_id: str, user_name: str, action: str, details: str = "") -> None:
    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO audit_logs (guild_id, user_id, user_name, action, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, user_name, action, details, int(time.time())),
        )
        await db.commit()
    finally:
        await db.close()


async def get_global_stats() -> dict[str, Any]:
    db = await get_db()
    try:
        cur = await db.execute("SELECT COUNT(*) AS c, COALESCE(SUM(member_count), 0) AS m FROM guilds")
        g_row = await cur.fetchone()
        cur = await db.execute("SELECT COUNT(*) AS total, SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) AS open_cnt FROM tickets")
        t_row = await cur.fetchone()
        return {
            "servers": g_row["c"] or 0,
            "members": g_row["m"] or 0,
            "tickets_handled": t_row["total"] or 0,
            "open_now": t_row["open_cnt"] or 0,
        }
    finally:
        await db.close()


async def get_guild_analytics(guild_id: str) -> dict[str, Any]:
    db = await get_db()
    try:
        cur = await db.execute(
            """SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) AS open_count,
                SUM(CASE WHEN status='closed' THEN 1 ELSE 0 END) AS closed_count,
                AVG(CASE WHEN first_staff_reply_at > 0 THEN first_staff_reply_at - created_at ELSE NULL END) AS avg_first_reply_sec,
                AVG(CASE WHEN closed_at > 0 THEN closed_at - created_at ELSE NULL END) AS avg_resolution_sec,
                AVG(CASE WHEN rating > 0 THEN rating ELSE NULL END) AS avg_rating,
                COUNT(CASE WHEN rating > 0 THEN 1 ELSE NULL END) AS rating_count
               FROM tickets WHERE guild_id = ?""",
            (guild_id,),
        )
        summary = dict(await cur.fetchone())

        # Daily counts for last 14 days
        fourteen_days_ago = int(time.time()) - 14 * 86400
        cur = await db.execute(
            """SELECT date(created_at, 'unixepoch', 'localtime') AS day, COUNT(*) AS cnt
               FROM tickets
               WHERE guild_id = ? AND created_at >= ?
               GROUP BY day ORDER BY day ASC""",
            (guild_id, fourteen_days_ago),
        )
        daily = [dict(r) for r in await cur.fetchall()]

        # Staff leaderboard
        cur = await db.execute(
            """SELECT claimer_id AS staff_id, claimer_name AS staff_name,
                      COUNT(*) AS claimed,
                      SUM(CASE WHEN status='closed' THEN 1 ELSE 0 END) AS closed,
                      AVG(CASE WHEN rating > 0 THEN rating ELSE NULL END) AS avg_rating
               FROM tickets
               WHERE guild_id = ? AND claimer_id != ''
               GROUP BY claimer_id
               ORDER BY claimed DESC LIMIT 10""",
            (guild_id,),
        )
        staff = [dict(r) for r in await cur.fetchall()]

        return {
            "summary": summary,
            "daily": daily,
            "staff": staff,
        }
    finally:
        await db.close()
