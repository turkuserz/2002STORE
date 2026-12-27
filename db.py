import json
import re
import time
import aiosqlite
from typing import Any
import config

if config.DATABASE_URL:
    import psycopg
    from psycopg.rows import dict_row


def _translate_sql_pg(sql: str) -> tuple[str, bool]:
    s = sql.strip()
    s = s.replace("?", "%s")
    s = re.sub(
        r"date\(created_at,\s*'unixepoch',\s*'localtime'\)",
        "to_char(to_timestamp(created_at), 'YYYY-MM-DD')",
        s,
        flags=re.IGNORECASE,
    )
    if re.match(r"^INSERT\s+OR\s+IGNORE\s+INTO\s+", s, flags=re.IGNORECASE):
        s = re.sub(r"^INSERT\s+OR\s+IGNORE\s+INTO\s+", "INSERT INTO ", s, flags=re.IGNORECASE)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + " ON CONFLICT DO NOTHING"
    if re.match(r"^INSERT\s+OR\s+REPLACE\s+INTO\s+sessions\s+", s, flags=re.IGNORECASE):
        s = re.sub(r"^INSERT\s+OR\s+REPLACE\s+INTO\s+sessions\s+", "INSERT INTO sessions ", s, flags=re.IGNORECASE)
        s = s.rstrip(";") + " ON CONFLICT(sid) DO UPDATE SET data_json=excluded.data_json, expires_at=excluded.expires_at"

    wants_id = False
    m_ins = re.match(r"^INSERT\s+INTO\s+(\w+)", s, flags=re.IGNORECASE)
    if m_ins and m_ins.group(1).lower() in {
        "categories", "panels", "tickets", "messages", "tags",
        "auto_replies", "auto_messages", "blacklist", "fivem_logs",
        "audit_logs", "share_items", "share_rooms", "sent_messages",
    } and "RETURNING" not in s.upper():
        s = s.rstrip(";") + " RETURNING id"
        wants_id = True
    return s, wants_id


class _PgCursor:
    def __init__(self, cur: Any, lastrowid: Any = None) -> None:
        self._cur = cur
        self.lastrowid = lastrowid

    async def fetchone(self) -> Any:
        return await self._cur.fetchone()

    async def fetchall(self) -> list[Any]:
        return await self._cur.fetchall()


class _PgConn:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def execute(self, sql: str, params: tuple | list = ()) -> _PgCursor:
        pg_sql, wants_id = _translate_sql_pg(sql)
        cur = await self._conn.execute(pg_sql, tuple(params))
        last_id = None
        if wants_id:
            row = await cur.fetchone()
            if row:
                last_id = row["id"]
        return _PgCursor(cur, last_id)

    async def commit(self) -> None:
        await self._conn.commit()

    async def close(self) -> None:
        await self._conn.close()


async def get_db() -> Any:
    if config.DATABASE_URL:
        conn = await psycopg.AsyncConnection.connect(config.DATABASE_URL, row_factory=dict_row)
        return _PgConn(conn)
    db = await aiosqlite.connect(config.DB_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA foreign_keys=ON")
    return db


async def init_db() -> None:
    if config.DATABASE_URL:
        conn = await psycopg.AsyncConnection.connect(config.DATABASE_URL, row_factory=dict_row)
        try:
            stmts = [
                """CREATE TABLE IF NOT EXISTS guilds (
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
                )""",
                """CREATE TABLE IF NOT EXISTS categories (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    emoji TEXT DEFAULT '🎫',
                    description TEXT DEFAULT '',
                    support_role_ids_json TEXT DEFAULT '[]',
                    allowed_role_ids_json TEXT DEFAULT '[]',
                    discord_category_id TEXT DEFAULT '',
                    channel_naming TEXT DEFAULT 'ticket-{num}',
                    welcome_message TEXT DEFAULT 'Hello {user}, our 2002store support team will be with you shortly!',
                    questions_json TEXT DEFAULT '[]',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS panels (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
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
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS tickets (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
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
                    rating_feedback TEXT DEFAULT ''
                )""",
                """CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
                    discord_message_id TEXT DEFAULT '',
                    author_id TEXT NOT NULL,
                    author_name TEXT NOT NULL,
                    author_avatar TEXT DEFAULT '',
                    is_staff INTEGER DEFAULT 0,
                    is_bot INTEGER DEFAULT 0,
                    content TEXT DEFAULT '',
                    attachments_json TEXT DEFAULT '[]',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS tags (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    media_url TEXT DEFAULT '',
                    created_by TEXT DEFAULT '',
                    created_at INTEGER NOT NULL,
                    UNIQUE(guild_id, name)
                )""",
                """CREATE TABLE IF NOT EXISTS auto_replies (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    keyword TEXT NOT NULL,
                    match_type TEXT DEFAULT 'contains',
                    response TEXT NOT NULL DEFAULT '',
                    media_url TEXT DEFAULT '',
                    enabled INTEGER DEFAULT 1,
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS blacklist (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL,
                    username TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    added_by TEXT DEFAULT '',
                    created_at INTEGER NOT NULL,
                    UNIQUE(guild_id, user_id)
                )""",
                """CREATE TABLE IF NOT EXISTS fivem_logs (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL,
                    ticket_id INTEGER,
                    staff_id TEXT NOT NULL,
                    staff_name TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_player TEXT NOT NULL,
                    params_json TEXT DEFAULT '{}',
                    result TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS audit_logs (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    action TEXT NOT NULL,
                    details TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS sessions (
                    sid TEXT PRIMARY KEY,
                    data_json TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS auto_messages (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    channel_id TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    message TEXT NOT NULL,
                    media_url TEXT DEFAULT '',
                    interval_minutes INTEGER DEFAULT 20,
                    enabled INTEGER DEFAULT 1,
                    last_sent_at INTEGER DEFAULT 0,
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS share_settings (
                    guild_id TEXT PRIMARY KEY REFERENCES guilds(guild_id) ON DELETE CASCADE,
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
                    panel_message_id TEXT DEFAULT ''
                )""",
                """CREATE TABLE IF NOT EXISTS share_items (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    slots INTEGER DEFAULT 2,
                    price TEXT DEFAULT '0',
                    old_price TEXT DEFAULT '',
                    normal_price TEXT DEFAULT '',
                    banner_url TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS share_rooms (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    item_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    slots INTEGER NOT NULL,
                    price TEXT NOT NULL,
                    old_price TEXT DEFAULT '',
                    normal_price TEXT DEFAULT '',
                    banner_url TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    message_id TEXT DEFAULT '',
                    member_ids_json TEXT DEFAULT '[]',
                    status TEXT DEFAULT 'waiting',
                    ticket_channel_id TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS sent_messages (
                    id SERIAL PRIMARY KEY,
                    guild_id TEXT NOT NULL REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    channel_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    message TEXT DEFAULT '',
                    media_url TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS review_settings (
                    guild_id TEXT PRIMARY KEY REFERENCES guilds(guild_id) ON DELETE CASCADE,
                    review_channel_id TEXT DEFAULT '',
                    product_channel_ids_json TEXT DEFAULT '[]',
                    prefix_emoji TEXT DEFAULT '✨',
                    star_emoji TEXT DEFAULT '⭐',
                    tag_text TEXT DEFAULT '',
                    panel_title TEXT DEFAULT '⭐ รีวิวสินค้า & บริการ',
                    panel_desc TEXT DEFAULT 'กดปุ่มด้านล่างเพื่อเลือกดาว เลือกสินค้าที่ซื้อ และพิมพ์ข้อความรีวิวได้เลย!',
                    panel_channel_id TEXT DEFAULT '',
                    panel_message_id TEXT DEFAULT '',
                    btn_text TEXT DEFAULT 'เขียนรีวิว',
                    btn_emoji TEXT DEFAULT '⭐',
                    write_btn_emoji TEXT DEFAULT '✍️',
                    updated_at INTEGER DEFAULT 0
                )""",
                """ALTER TABLE tags ADD COLUMN IF NOT EXISTS media_url TEXT DEFAULT ''""",
                """ALTER TABLE auto_replies ADD COLUMN IF NOT EXISTS media_url TEXT DEFAULT ''""",
                """ALTER TABLE auto_messages ADD COLUMN IF NOT EXISTS last_message_id TEXT DEFAULT ''""",
                """ALTER TABLE share_settings ADD COLUMN IF NOT EXISTS panel_message_id TEXT DEFAULT ''""",
                """ALTER TABLE share_items ADD COLUMN IF NOT EXISTS old_price TEXT DEFAULT ''""",
                """ALTER TABLE share_items ADD COLUMN IF NOT EXISTS normal_price TEXT DEFAULT ''""",
                """ALTER TABLE share_items ADD COLUMN IF NOT EXISTS banner_url TEXT DEFAULT ''""",
                """ALTER TABLE share_rooms ADD COLUMN IF NOT EXISTS old_price TEXT DEFAULT ''""",
                """ALTER TABLE share_rooms ADD COLUMN IF NOT EXISTS normal_price TEXT DEFAULT ''""",
                """ALTER TABLE share_rooms ADD COLUMN IF NOT EXISTS banner_url TEXT DEFAULT ''""",
                """ALTER TABLE review_settings ADD COLUMN IF NOT EXISTS panel_channel_id TEXT DEFAULT ''""",
                """ALTER TABLE review_settings ADD COLUMN IF NOT EXISTS panel_message_id TEXT DEFAULT ''""",
                """ALTER TABLE review_settings ADD COLUMN IF NOT EXISTS btn_text TEXT DEFAULT 'เขียนรีวิว'""",
                """ALTER TABLE review_settings ADD COLUMN IF NOT EXISTS btn_emoji TEXT DEFAULT '⭐'""",
                """ALTER TABLE review_settings ADD COLUMN IF NOT EXISTS write_btn_emoji TEXT DEFAULT '✍️'""",
            ]
            for st in stmts:
                await conn.execute(st)
            await conn.commit()
        finally:
            await conn.close()
        return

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
            CREATE TABLE IF NOT EXISTS sent_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                title TEXT DEFAULT '',
                message TEXT DEFAULT '',
                media_url TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS review_settings (
                guild_id TEXT PRIMARY KEY,
                review_channel_id TEXT DEFAULT '',
                product_channel_ids_json TEXT DEFAULT '[]',
                prefix_emoji TEXT DEFAULT '✨',
                star_emoji TEXT DEFAULT '⭐',
                tag_text TEXT DEFAULT '',
                panel_title TEXT DEFAULT '⭐ รีวิวสินค้า & บริการ',
                panel_desc TEXT DEFAULT 'กดปุ่มด้านล่างเพื่อเลือกดาว เลือกสินค้าที่ซื้อ และพิมพ์ข้อความรีวิวได้เลย!',
                panel_channel_id TEXT DEFAULT '',
                panel_message_id TEXT DEFAULT '',
                btn_text TEXT DEFAULT 'เขียนรีวิว',
                btn_emoji TEXT DEFAULT '⭐',
                write_btn_emoji TEXT DEFAULT '✍️',
                updated_at INTEGER DEFAULT 0,
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );
            """
        )
        for col_sql in (
            "ALTER TABLE categories ADD COLUMN allowed_role_ids_json TEXT DEFAULT '[]'",
            "ALTER TABLE panels ADD COLUMN footer_icon_url TEXT DEFAULT ''",
            "ALTER TABLE auto_messages ADD COLUMN media_url TEXT DEFAULT ''",
            "ALTER TABLE auto_messages ADD COLUMN last_message_id TEXT DEFAULT ''",
            "ALTER TABLE tags ADD COLUMN media_url TEXT DEFAULT ''",
            "ALTER TABLE auto_replies ADD COLUMN media_url TEXT DEFAULT ''",
            "ALTER TABLE share_settings ADD COLUMN panel_color TEXT DEFAULT '#18181b'",
            "ALTER TABLE share_settings ADD COLUMN panel_message_id TEXT DEFAULT ''",
            "ALTER TABLE review_settings ADD COLUMN panel_channel_id TEXT DEFAULT ''",
            "ALTER TABLE review_settings ADD COLUMN panel_message_id TEXT DEFAULT ''",
            "ALTER TABLE review_settings ADD COLUMN btn_text TEXT DEFAULT 'เขียนรีวิว'",
            "ALTER TABLE review_settings ADD COLUMN btn_emoji TEXT DEFAULT '⭐'",
            "ALTER TABLE review_settings ADD COLUMN write_btn_emoji TEXT DEFAULT '✍️'",
            "ALTER TABLE share_settings ADD COLUMN btn_join_text TEXT DEFAULT 'หาหาร / เข้าร่วม'",
            "ALTER TABLE share_settings ADD COLUMN btn_join_emoji TEXT DEFAULT '🤝'",
            "ALTER TABLE share_settings ADD COLUMN btn_waiting_text TEXT DEFAULT 'ห้องที่รออยู่'",
            "ALTER TABLE share_settings ADD COLUMN btn_waiting_emoji TEXT DEFAULT '📋'",
            "ALTER TABLE share_settings ADD COLUMN ticket_naming TEXT DEFAULT 'share-{num}'",
            "ALTER TABLE share_settings ADD COLUMN welcome_message TEXT DEFAULT 'สวัสดี {users} ห้องหาร **{item}** ({slots} คน · ฿{price}/คน) ครบคนแล้ว ทีมงานจะเข้ามาดูแลต่อครับ!'",
            "ALTER TABLE share_items ADD COLUMN old_price TEXT DEFAULT ''",
            "ALTER TABLE share_items ADD COLUMN normal_price TEXT DEFAULT ''",
            "ALTER TABLE share_items ADD COLUMN banner_url TEXT DEFAULT ''",
            "ALTER TABLE share_rooms ADD COLUMN old_price TEXT DEFAULT ''",
            "ALTER TABLE share_rooms ADD COLUMN normal_price TEXT DEFAULT ''",
            "ALTER TABLE share_rooms ADD COLUMN banner_url TEXT DEFAULT ''",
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

        fourteen_days_ago = int(time.time()) - 14 * 86400
        cur = await db.execute(
            """SELECT date(created_at, 'unixepoch', 'localtime') AS day, COUNT(*) AS cnt
               FROM tickets
               WHERE guild_id = ? AND created_at >= ?
               GROUP BY day ORDER BY day ASC""",
            (guild_id, fourteen_days_ago),
        )
        daily = [dict(r) for r in await cur.fetchall()]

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
