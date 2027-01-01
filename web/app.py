import json
import secrets
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

import config
import db
from transcript import render_html_transcript

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
serializer = URLSafeTimedSerializer(config.SESSION_SECRET)

SESSION_COOKIE = "2002store_session"
SESSION_MAX_AGE = 7 * 86400  # 7 days

# Reference to the running Discord bot (set by main.py)
bot_instance: Any = None


def set_bot(bot: Any) -> None:
    global bot_instance
    bot_instance = bot


def create_app() -> FastAPI:
    app = FastAPI(title=config.BOT_FULL_NAME)
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    @app.on_event("startup")
    async def _startup() -> None:
        await db.init_db()

    async def _get_session(request: Request) -> Optional[dict[str, Any]]:
        raw = request.cookies.get(SESSION_COOKIE)
        if not raw:
            return None
        try:
            payload = serializer.loads(raw, max_age=SESSION_MAX_AGE)
            sid = payload.get("sid") if isinstance(payload, dict) else None
            if not sid:
                return payload if isinstance(payload, dict) else None
            conn = await db.get_db()
            try:
                cur = await conn.execute(
                    "SELECT data_json, expires_at FROM sessions WHERE sid = ?", (sid,)
                )
                row = await cur.fetchone()
            finally:
                await conn.close()
            if not row or row["expires_at"] < int(time.time()):
                return None
            return json.loads(row["data_json"])
        except (BadSignature, SignatureExpired, Exception):
            return None

    async def _set_session_cookie(resp: Response, data: dict[str, Any]) -> None:
        sid = secrets.token_urlsafe(24)
        expires_at = int(time.time()) + SESSION_MAX_AGE
        conn = await db.get_db()
        try:
            await conn.execute(
                "INSERT OR REPLACE INTO sessions (sid, data_json, expires_at) VALUES (?, ?, ?)",
                (sid, json.dumps(data), expires_at),
            )
            await conn.commit()
        finally:
            await conn.close()
        token = serializer.dumps({"sid": sid})
        resp.set_cookie(
            key=SESSION_COOKIE,
            value=token,
            max_age=SESSION_MAX_AGE,
            httponly=True,
            samesite="lax",
        )

    def _is_oauth_configured() -> bool:
        return bool(
            config.DISCORD_CLIENT_ID
            and config.DISCORD_CLIENT_SECRET
            and "your_discord_" not in config.DISCORD_CLIENT_ID
            and "your_discord_" not in config.DISCORD_CLIENT_SECRET
        )

    def _invite_url(guild_id: str = "") -> str:
        cid = config.DISCORD_CLIENT_ID if _is_oauth_configured() else "0"
        base = f"https://discord.com/oauth2/authorize?client_id={cid}&permissions=268823632&scope=bot+applications.commands"
        if guild_id:
            base += f"&guild_id={guild_id}&disable_guild_select=true"
        return base

    async def _require_user(request: Request) -> dict[str, Any]:
        sess = await _get_session(request)
        if not sess or "user" not in sess:
            raise HTTPException(status_code=401, detail="Not authenticated")
        return sess

    async def _require_guild_access(request: Request, guild_id: str) -> dict[str, Any]:
        sess = await _require_user(request)
        guild_ids = {str(g["id"]) for g in sess.get("guilds", [])}
        if str(guild_id) not in guild_ids:
            raise HTTPException(status_code=403, detail="No permission for this server")
        return sess

    async def _ensure_demo_seed() -> dict[str, Any]:
        demo_gid = "200200000000000001"
        await db.ensure_guild(demo_gid, "2002store Official", "", 1280)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT COUNT(*) AS c FROM tickets WHERE guild_id = ?", (demo_gid,))
            if (await cur.fetchone())["c"] == 0:
                now = int(time.time())
                await conn.execute(
                    """INSERT INTO panels (guild_id, title, description, color, footer, style, category_ids_json, created_at)
                       VALUES (?, ?, ?, ?, ?, 'buttons', '[1]', ?)""",
                    (demo_gid, "2002store Support Center", "Click a button below to open a support ticket with our team.", "#e11d48", "2002store Ticket Tool", now),
                )
                await conn.execute(
                    """INSERT INTO tickets (guild_id, ticket_number, channel_id, category_id, opener_id, opener_name, subject, status, claimer_id, claimer_name, created_at, first_staff_reply_at, closed_at, last_activity_at, message_count, rating, rating_feedback)
                       VALUES (?, 1, '1001', 1, '999001', 'DemoCustomer', 'Order #2002-8812 Verification', 'open', '999000', '2002store Admin', ?, ?, 0, ?, 4, 0, '')""",
                    (demo_gid, now - 3600, now - 3420, now - 300),
                )
                await conn.execute(
                    """INSERT INTO messages (ticket_id, author_id, author_name, is_staff, is_bot, content, created_at)
                       VALUES (1, '999001', 'DemoCustomer', 0, 0, 'สวัสดีครับ ต้องการสอบถามเรื่องออเดอร์ #2002-8812 ครับ', ?),
                              (1, '999000', '2002store Admin', 1, 0, 'สวัสดีครับแอดมิน 2002store รับเรื่องแล้วครับ ขอตรวจสอบสักครู่นะครับ', ?)""",
                    (now - 3600, now - 3420),
                )
                await conn.execute(
                    "INSERT OR IGNORE INTO tags (guild_id, name, content, created_by, created_at) VALUES (?, 'welcome', 'สวัสดีครับ {user} ยินดีต้อนรับสู่ {server} Ticket #{ticket_num} ครับ!', '2002store Admin', ?)",
                    (demo_gid, now),
                )
                await conn.execute(
                    "INSERT INTO auto_replies (guild_id, keyword, match_type, response, enabled, created_at) VALUES (?, 'ราคา', 'contains', 'สามารถดูรายการสินค้าและราคาได้ที่เว็บไซต์หลักของ 2002store ได้เลยครับ!', 1, ?)",
                    (demo_gid, now),
                )
                await conn.execute("UPDATE guilds SET ticket_counter = 1 WHERE guild_id = ?", (demo_gid,))
                await conn.commit()
        finally:
            await conn.close()
        return {
            "user": {"id": "999000", "username": "2002store Admin", "avatar": ""},
            "guilds": [{"id": demo_gid, "name": "2002store Official", "icon": "", "permissions": 8}],
            "demo": True,
        }

    # ---------------- AUTH ROUTES ----------------
    @app.get("/auth/login")
    async def auth_login(request: Request, next: str = "/servers") -> Response:
        if not _is_oauth_configured():
            if config.ALLOW_DEV_LOGIN:
                sess = await _ensure_demo_seed()
                resp = RedirectResponse(url=next or "/servers", status_code=302)
                await _set_session_cookie(resp, sess)
                return resp
            raise HTTPException(status_code=500, detail="Discord OAuth2 is not configured in .env")

        state = secrets.token_urlsafe(16)
        params = urlencode({
            "client_id": config.DISCORD_CLIENT_ID,
            "redirect_uri": config.DISCORD_REDIRECT_URI,
            "response_type": "code",
            "scope": "identify guilds",
            "state": f"{state}|{next}",
        })
        resp = RedirectResponse(url=f"https://discord.com/oauth2/authorize?{params}", status_code=302)
        resp.set_cookie("2002_oauth_state", state, max_age=600, httponly=True, samesite="lax")
        return resp

    @app.get("/auth/callback")
    async def auth_callback(request: Request, code: str = "", state: str = "") -> Response:
        if not code:
            return RedirectResponse(url="/", status_code=302)
        expected_state = request.cookies.get("2002_oauth_state", "")
        raw_state, _, next_url = state.partition("|")
        if not expected_state or raw_state != expected_state:
            raise HTTPException(status_code=403, detail="Invalid OAuth2 CSRF state")

        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                "https://discord.com/api/v10/oauth2/token",
                data={
                    "client_id": config.DISCORD_CLIENT_ID,
                    "client_secret": config.DISCORD_CLIENT_SECRET,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": config.DISCORD_REDIRECT_URI,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if token_resp.status_code != 200:
                raise HTTPException(status_code=400, detail="Failed to exchange Discord OAuth2 code")
            access_token = token_resp.json()["access_token"]
            headers = {"Authorization": f"Bearer {access_token}"}
            user_resp = await client.get("https://discord.com/api/v10/users/@me", headers=headers)
            guilds_resp = await client.get("https://discord.com/api/v10/users/@me/guilds", headers=headers)

        u = user_resp.json()
        raw_guilds = guilds_resp.json() if guilds_resp.status_code == 200 else []
        manageable = []
        for g in raw_guilds:
            perms = int(g.get("permissions", 0))
            if g.get("owner") or (perms & 0x8) or (perms & 0x20):
                manageable.append({
                    "id": g["id"],
                    "name": g["name"],
                    "icon": f"https://cdn.discordapp.com/icons/{g['id']}/{g['icon']}.png" if g.get("icon") else "",
                    "permissions": perms,
                })

        avatar_url = f"https://cdn.discordapp.com/avatars/{u['id']}/{u['avatar']}.png" if u.get("avatar") else ""
        sess = {
            "user": {"id": u["id"], "username": u.get("global_name") or u["username"], "avatar": avatar_url},
            "guilds": manageable,
            "demo": False,
        }
        resp = RedirectResponse(url=next_url or "/servers", status_code=302)
        resp.delete_cookie("2002_oauth_state")
        await _set_session_cookie(resp, sess)
        return resp

    @app.get("/auth/logout")
    async def auth_logout() -> Response:
        resp = RedirectResponse(url="/", status_code=302)
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    # ---------------- HTML PAGES ----------------
    async def _base_ctx(request: Request) -> dict[str, Any]:
        sess = await _get_session(request)
        return {
            "request": request,
            "bot_name": config.BOT_NAME,
            "bot_full_name": config.BOT_FULL_NAME,
            "user": sess["user"] if sess else None,
            "is_demo": sess.get("demo", False) if sess else False,
            "invite_url": _invite_url(),
            "support_invite": config.SUPPORT_SERVER_INVITE,
            "oauth_configured": _is_oauth_configured(),
        }

    async def _live_stats() -> dict[str, Any]:
        stats = await db.get_global_stats()
        online = bool(bot_instance and bot_instance.is_ready())
        if online:
            stats["servers"] = len(bot_instance.guilds)
            stats["members"] = sum((g.member_count or 0) for g in bot_instance.guilds)
        stats["online"] = online
        return stats

    @app.get("/", response_class=HTMLResponse)
    async def page_home(request: Request) -> Response:
        stats = await _live_stats()
        ctx = await _base_ctx(request)
        ctx.update({"stats": stats, "bot_online": stats["online"]})
        return templates.TemplateResponse(request, "home.html", ctx)

    @app.get("/servers", response_class=HTMLResponse)
    async def page_servers(request: Request) -> Response:
        sess = await _get_session(request)
        if not sess:
            return RedirectResponse(url="/?next=%2Fservers", status_code=302)

        bot_guild_ids = {str(g.id) for g in bot_instance.guilds} if (bot_instance and bot_instance.is_ready()) else set()
        servers = []
        for g in sess.get("guilds", []):
            gid = str(g["id"])
            bot_in = gid in bot_guild_ids or sess.get("demo", False)
            servers.append({
                "id": gid,
                "name": g["name"],
                "icon": g.get("icon", ""),
                "bot_in": bot_in,
                "invite_url": _invite_url(gid),
            })

        ctx = await _base_ctx(request)
        ctx.update({"servers": servers})
        return templates.TemplateResponse(request, "servers.html", ctx)

    @app.get("/servers/{guild_id}", response_class=HTMLResponse)
    async def page_server_dashboard(request: Request, guild_id: str) -> Response:
        sess = await _get_session(request)
        if not sess:
            return RedirectResponse(url=f"/auth/login?next=/servers/{guild_id}", status_code=302)
        await _require_guild_access(request, guild_id)
        guild_meta = next((g for g in sess["guilds"] if str(g["id"]) == str(guild_id)), {"name": "Server", "icon": ""})
        await db.ensure_guild(guild_id, guild_meta["name"], guild_meta.get("icon", ""))

        ctx = await _base_ctx(request)
        ctx.update({"guild_id": guild_id, "guild_meta": guild_meta})
        return templates.TemplateResponse(request, "dashboard.html", ctx)

    @app.get("/tickets", response_class=HTMLResponse)
    async def page_my_tickets(request: Request) -> Response:
        sess = await _get_session(request)
        if not sess:
            return RedirectResponse(url="/auth/login?next=/tickets", status_code=302)
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """SELECT t.*, g.name AS guild_name, c.name AS category_name
                   FROM tickets t
                   LEFT JOIN guilds g ON t.guild_id = g.guild_id
                   LEFT JOIN categories c ON t.category_id = c.id
                   WHERE t.opener_id = ?
                   ORDER BY t.created_at DESC LIMIT 100""",
                (str(sess["user"]["id"]),),
            )
            tickets = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        ctx = await _base_ctx(request)
        ctx.update({"tickets": tickets})
        return templates.TemplateResponse(request, "my_tickets.html", ctx)

    @app.get("/tickets/{ticket_id}", response_class=HTMLResponse)
    async def page_ticket_detail(request: Request, ticket_id: int) -> Response:
        sess = await _require_user(request)
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """SELECT t.*, g.name AS guild_name, g.fivem_enabled, c.name AS category_name
                   FROM tickets t
                   LEFT JOIN guilds g ON t.guild_id = g.guild_id
                   LEFT JOIN categories c ON t.category_id = c.id
                   WHERE t.id = ?""",
                (ticket_id,),
            )
            ticket = await cur.fetchone()
            if not ticket:
                raise HTTPException(status_code=404, detail="Ticket not found")
            ticket = dict(ticket)

            guild_ids = {str(g["id"]) for g in sess.get("guilds", [])}
            is_staff = str(ticket["guild_id"]) in guild_ids
            if not is_staff and str(ticket["opener_id"]) != str(sess["user"]["id"]):
                raise HTTPException(status_code=403, detail="Access denied")

            cur = await conn.execute("SELECT * FROM messages WHERE ticket_id = ? ORDER BY created_at ASC", (ticket_id,))
            messages = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()

        ctx = await _base_ctx(request)
        ctx.update({"ticket": ticket, "messages": messages, "is_staff": is_staff})
        return templates.TemplateResponse(request, "ticket_detail.html", ctx)

    @app.get("/terms", response_class=HTMLResponse)
    async def page_terms(request: Request) -> Response:
        return templates.TemplateResponse(request, "legal.html", {**await _base_ctx(request), "doc_type": "terms"})

    @app.get("/privacy", response_class=HTMLResponse)
    async def page_privacy(request: Request) -> Response:
        return templates.TemplateResponse(request, "legal.html", {**await _base_ctx(request), "doc_type": "privacy"})

    # ---------------- REST API ----------------
    @app.get("/api/stats")
    async def api_stats() -> JSONResponse:
        return JSONResponse(await _live_stats())

    @app.get("/api/guilds/{guild_id}/bootstrap")
    async def api_guild_bootstrap(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_count,
                    AVG(CASE WHEN first_reply_at IS NOT NULL THEN first_reply_at - created_at END) AS avg_first_reply,
                    AVG(CASE WHEN closed_at IS NOT NULL THEN closed_at - created_at END) AS avg_resolution,
                    AVG(CASE WHEN rating IS NOT NULL THEN rating END) AS avg_rating
                   FROM tickets WHERE guild_id = ?""",
                (guild_id,),
            )
            ov = dict(await cur.fetchone() or {})
            cur = await conn.execute(
                """SELECT t.*, c.name AS category_name FROM tickets t
                   LEFT JOIN categories c ON t.category_id = c.id
                   WHERE t.guild_id = ? ORDER BY t.created_at DESC LIMIT 100""",
                (guild_id,),
            )
            tickets = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM categories WHERE guild_id = ? ORDER BY id ASC", (guild_id,))
            categories = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM panels WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            panels = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM tags WHERE guild_id = ? ORDER BY name ASC", (guild_id,))
            tags = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM auto_replies WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            auto_replies = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM auto_messages WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            auto_messages = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (guild_id,))
            s_row = await cur.fetchone()
            cur = await conn.execute("SELECT * FROM share_items WHERE guild_id = ? ORDER BY id ASC", (guild_id,))
            share_items = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM blacklist WHERE guild_id = ? ORDER BY created_at DESC", (guild_id,))
            blacklist = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM guilds WHERE guild_id = ?", (guild_id,))
            g_row = await cur.fetchone()
            cur = await conn.execute("SELECT * FROM audit_logs WHERE guild_id = ? ORDER BY created_at DESC LIMIT 50", (guild_id,))
            audit_logs = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM sent_messages WHERE guild_id = ? ORDER BY created_at DESC LIMIT 30", (guild_id,))
            sent_messages = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({
            "overview": ov,
            "tickets": tickets,
            "categories": categories,
            "panels": panels,
            "tags": tags,
            "auto_replies": auto_replies,
            "auto_messages": auto_messages,
            "sent_messages": sent_messages,
            "share": {"settings": dict(s_row) if s_row else {}, "items": share_items},
            "blacklist": blacklist,
            "settings": dict(g_row) if g_row else {},
            "audit_logs": audit_logs,
        })

    @app.get("/api/guilds/{guild_id}/discord-meta")
    async def api_discord_meta(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        channels, forums, categories, roles, emojis = [], [], [], [], []
        if bot_instance and bot_instance.is_ready() and guild_id.isdigit():
            guild = bot_instance.get_guild(int(guild_id))
            if guild:
                channels = [{"id": str(c.id), "name": c.name} for c in guild.text_channels]
                for th in guild.threads:
                    channels.append({"id": str(th.id), "name": f"🧵 {th.name}"})
                for vc in guild.voice_channels:
                    channels.append({"id": str(vc.id), "name": f"🔊 {vc.name}"})
                forums = [{"id": str(f.id), "name": f"💬 {f.name}"} for f in getattr(guild, "forums", [])]
                categories = [{"id": str(c.id), "name": c.name} for c in guild.categories]
                roles = [{"id": str(r.id), "name": r.name} for r in guild.roles if not r.is_default()]
                emojis = [
                    {
                        "id": str(e.id),
                        "name": e.name,
                        "animated": e.animated,
                        "tag": f"<{'a' if e.animated else ''}:{e.name}:{e.id}>",
                        "url": str(e.url),
                    }
                    for e in guild.emojis
                ]
        return JSONResponse({"channels": channels, "forums": forums, "categories": categories, "roles": roles, "emojis": emojis, "bot_online": bool(bot_instance and bot_instance.is_ready())})

    @app.post("/api/bot/sync-logo")
    async def api_sync_bot_logo(request: Request) -> JSONResponse:
        await _require_user(request)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        logo_path = config.BASE_DIR / "web" / "static" / "img" / "2002-logo.jpg"
        if not logo_path.exists():
            raise HTTPException(status_code=404, detail="2002-logo.jpg not found")
        try:
            await bot_instance.user.edit(avatar=logo_path.read_bytes())
            return JSONResponse({"ok": True})
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/guilds/{guild_id}/overview")
    async def api_overview(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        data = await db.get_guild_analytics(guild_id)
        return JSONResponse(data)

    # Categories
    @app.get("/api/guilds/{guild_id}/categories")
    async def api_list_categories(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM categories WHERE guild_id = ? ORDER BY id ASC", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/categories")
    async def api_save_category(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        cat_id = body.get("id")
        now = int(time.time())
        conn = await db.get_db()
        try:
            if cat_id:
                await conn.execute(
                    """UPDATE categories SET name=?, emoji=?, description=?, support_role_ids_json=?, allowed_role_ids_json=?,
                       discord_category_id=?, channel_naming=?, welcome_message=?, questions_json=?
                       WHERE id=? AND guild_id=?""",
                    (
                        body["name"], body.get("emoji", "🎫"), body.get("description", ""),
                        json.dumps(body.get("support_role_ids", [])),
                        json.dumps(body.get("allowed_role_ids", [])),
                        body.get("discord_category_id", ""), body.get("channel_naming", "ticket-{num}"),
                        body.get("welcome_message", ""), json.dumps(body.get("questions", [])),
                        cat_id, guild_id,
                    ),
                )
            else:
                cur = await conn.execute(
                    """INSERT INTO categories (guild_id, name, emoji, description, support_role_ids_json, allowed_role_ids_json, discord_category_id, channel_naming, welcome_message, questions_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        guild_id, body["name"], body.get("emoji", "🎫"), body.get("description", ""),
                        json.dumps(body.get("support_role_ids", [])),
                        json.dumps(body.get("allowed_role_ids", [])),
                        body.get("discord_category_id", ""), body.get("channel_naming", "ticket-{num}"),
                        body.get("welcome_message", ""), json.dumps(body.get("questions", [])), now,
                    ),
                )
                cat_id = cur.lastrowid
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "save_category", body["name"])
        return JSONResponse({"ok": True, "id": cat_id})

    @app.delete("/api/guilds/{guild_id}/categories/{cat_id}")
    async def api_delete_category(request: Request, guild_id: str, cat_id: int) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM categories WHERE id = ? AND guild_id = ?", (cat_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "delete_category", f"ID {cat_id}")
        return JSONResponse({"ok": True})

    # Panels
    @app.get("/api/guilds/{guild_id}/panels")
    async def api_list_panels(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM panels WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/panels")
    async def api_save_panel(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        panel_id = body.get("id")
        now = int(time.time())
        conn = await db.get_db()
        try:
            if panel_id:
                await conn.execute(
                    """UPDATE panels SET title=?, description=?, color=?, footer=?, footer_icon_url=?, image_url=?, thumbnail_url=?, style=?, category_ids_json=?
                       WHERE id=? AND guild_id=?""",
                    (
                        body["title"], body.get("description", ""), body.get("color", "#e11d48"),
                        body.get("footer", "2002store Ticket Tool"), body.get("footer_icon_url", ""), body.get("image_url", ""),
                        body.get("thumbnail_url", ""), body.get("style", "buttons"),
                        json.dumps(body.get("category_ids", [])), panel_id, guild_id,
                    ),
                )
            else:
                cur = await conn.execute(
                    """INSERT INTO panels (guild_id, title, description, color, footer, footer_icon_url, image_url, thumbnail_url, style, category_ids_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        guild_id, body["name"] if "name" in body else body["title"], body.get("description", ""), body.get("color", "#e11d48"),
                        body.get("footer", "2002store Ticket Tool"), body.get("footer_icon_url", ""), body.get("image_url", ""),
                        body.get("thumbnail_url", ""), body.get("style", "buttons"),
                        json.dumps(body.get("category_ids", [])), now,
                    ),
                )
                panel_id = cur.lastrowid
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "save_panel", body["title"])
        edited_discord = False
        if panel_id and bot_instance and bot_instance.is_ready():
            try:
                ok_ref, _ = await bot_instance.refresh_ticket_panel(int(panel_id))
                edited_discord = bool(ok_ref)
            except Exception:
                pass
        return JSONResponse({"ok": True, "id": panel_id, "edited_discord": edited_discord})

    @app.post("/api/guilds/{guild_id}/panels/{panel_id}/refresh")
    async def api_refresh_panel(request: Request, guild_id: str, panel_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        ok, msg = await bot_instance.refresh_ticket_panel(panel_id)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return JSONResponse({"ok": True, "message_id": msg})

    @app.post("/api/guilds/{guild_id}/panels/{panel_id}/send")
    async def api_send_panel(request: Request, guild_id: str, panel_id: int) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        channel_id = str(body.get("channel_id", "")).strip()
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline. Set DISCORD_BOT_TOKEN in .env and restart.")
        ok, msg = await bot_instance.send_panel_to_channel(panel_id, channel_id)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "send_panel", f"Panel {panel_id} -> #{channel_id}")
        return JSONResponse({"ok": True, "message_id": msg})

    @app.delete("/api/guilds/{guild_id}/panels/{panel_id}")
    async def api_delete_panel(request: Request, guild_id: str, panel_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM panels WHERE id = ? AND guild_id = ?", (panel_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    # Tickets
    @app.get("/api/guilds/{guild_id}/tickets")
    async def api_list_tickets(request: Request, guild_id: str, status: str = "all") -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            if status in ("open", "closed"):
                cur = await conn.execute(
                    """SELECT t.*, c.name AS category_name FROM tickets t
                       LEFT JOIN categories c ON t.category_id = c.id
                       WHERE t.guild_id = ? AND t.status = ? ORDER BY t.created_at DESC LIMIT 100""",
                    (guild_id, status),
                )
            else:
                cur = await conn.execute(
                    """SELECT t.*, c.name AS category_name FROM tickets t
                       LEFT JOIN categories c ON t.category_id = c.id
                       WHERE t.guild_id = ? ORDER BY t.created_at DESC LIMIT 100""",
                    (guild_id,),
                )
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    async def _require_ticket_access(request: Request, ticket_id: int, staff_only: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        sess = await _require_user(request)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
            row = await cur.fetchone()
        finally:
            await conn.close()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found")
        ticket = dict(row)
        guild_ids = {str(g["id"]) for g in sess.get("guilds", [])}
        is_staff = str(ticket["guild_id"]) in guild_ids
        if staff_only and not is_staff:
            raise HTTPException(status_code=403, detail="Staff permission required")
        if not is_staff and str(ticket["opener_id"]) != str(sess["user"]["id"]):
            raise HTTPException(status_code=403, detail="Access denied")
        return sess, ticket

    @app.post("/api/tickets/{ticket_id}/reply")
    async def api_ticket_reply(request: Request, ticket_id: int) -> JSONResponse:
        sess, _ = await _require_ticket_access(request, ticket_id, staff_only=True)
        body = await request.json()
        content = str(body.get("content", "")).strip()
        if not content:
            raise HTTPException(status_code=400, detail="Message cannot be empty")
        if bot_instance and bot_instance.is_ready():
            ok, msg = await bot_instance.send_staff_reply_from_web(ticket_id, sess["user"]["id"], sess["user"]["username"], content)
            if not ok:
                raise HTTPException(status_code=400, detail=msg)
        else:
            conn = await db.get_db()
            try:
                now = int(time.time())
                await conn.execute(
                    "INSERT INTO messages (ticket_id, author_id, author_name, is_staff, is_bot, content, created_at) VALUES (?, ?, ?, 1, 0, ?, ?)",
                    (ticket_id, sess["user"]["id"], f"{sess['user']['username']} (Web)", content, now),
                )
                await conn.execute("UPDATE tickets SET last_activity_at = ?, message_count = message_count + 1 WHERE id = ?", (now, ticket_id))
                await conn.commit()
            finally:
                await conn.close()
        return JSONResponse({"ok": True})

    @app.post("/api/tickets/{ticket_id}/close")
    async def api_ticket_close(request: Request, ticket_id: int) -> JSONResponse:
        sess, _ = await _require_ticket_access(request, ticket_id, staff_only=True)
        body = await request.json()
        reason = body.get("reason", "Closed from 2002store Dashboard")
        if bot_instance and bot_instance.is_ready():
            ok = await bot_instance.close_ticket(ticket_id, sess["user"]["id"], sess["user"]["username"], reason)
        else:
            conn = await db.get_db()
            try:
                await conn.execute(
                    "UPDATE tickets SET status = 'closed', closer_id = ?, closer_name = ?, close_reason = ?, closed_at = ? WHERE id = ?",
                    (sess["user"]["id"], sess["user"]["username"], reason, int(time.time()), ticket_id),
                )
                await conn.commit()
                ok = True
            finally:
                await conn.close()
        return JSONResponse({"ok": ok})

    @app.post("/api/tickets/{ticket_id}/claim")
    async def api_ticket_claim(request: Request, ticket_id: int) -> JSONResponse:
        sess, _ = await _require_ticket_access(request, ticket_id, staff_only=True)
        conn = await db.get_db()
        try:
            await conn.execute(
                "UPDATE tickets SET claimer_id = ?, claimer_name = ? WHERE id = ?",
                (sess["user"]["id"], sess["user"]["username"], ticket_id),
            )
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    @app.get("/api/tickets/{ticket_id}/transcript.html")
    async def api_ticket_transcript(request: Request, ticket_id: int) -> Response:
        await _require_ticket_access(request, ticket_id, staff_only=False)
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """SELECT t.*, g.name AS guild_name, c.name AS category_name
                   FROM tickets t
                   LEFT JOIN guilds g ON t.guild_id = g.guild_id
                   LEFT JOIN categories c ON t.category_id = c.id
                   WHERE t.id = ?""",
                (ticket_id,),
            )
            ticket = await cur.fetchone()
            if not ticket:
                raise HTTPException(status_code=404, detail="Ticket not found")
            ticket = dict(ticket)
            cur = await conn.execute("SELECT * FROM messages WHERE ticket_id = ? ORDER BY created_at ASC", (ticket_id,))
            msgs = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        html_str = render_html_transcript(ticket, ticket.get("guild_name") or "Server", ticket.get("category_name") or "Support", msgs)
        return Response(
            content=html_str,
            media_type="text/html",
            headers={"Content-Disposition": f'attachment; filename="ticket-{ticket["ticket_number"]}.html"'},
        )

    # Tags
    @app.get("/api/guilds/{guild_id}/tags")
    async def api_list_tags(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tags WHERE guild_id = ? ORDER BY name ASC", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/tags")
    async def api_save_tag(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        tag_id = body.get("id")
        name = str(body.get("name") or "").strip()
        content = str(body.get("content") or "").strip()
        media_url = str(body.get("media_url") or "").strip()
        if not name or (not content and not media_url):
            raise HTTPException(status_code=400, detail="กรุณากรอกชื่อแท็ก และใส่ข้อความหรือรูปภาพอย่างน้อย 1 อย่าง")
        conn = await db.get_db()
        try:
            if tag_id:
                await conn.execute(
                    "UPDATE tags SET name = ?, content = ?, media_url = ? WHERE id = ? AND guild_id = ?",
                    (name, content, media_url, int(tag_id), guild_id),
                )
            else:
                await conn.execute(
                    """INSERT INTO tags (guild_id, name, content, media_url, created_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(guild_id, name) DO UPDATE SET content = excluded.content, media_url = excluded.media_url""",
                    (guild_id, name, content, media_url, sess["user"]["username"], int(time.time())),
                )
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    @app.delete("/api/guilds/{guild_id}/tags/{tag_id}")
    async def api_delete_tag(request: Request, guild_id: str, tag_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM tags WHERE id = ? AND guild_id = ?", (tag_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    # Auto-replies
    @app.get("/api/guilds/{guild_id}/auto-replies")
    async def api_list_autoreplies(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM auto_replies WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/auto-replies")
    async def api_save_autoreply(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        body = await request.json()
        ar_id = body.get("id")
        kw = str(body.get("keyword") or "").strip()
        mt = str(body.get("match_type") or "contains")
        resp = str(body.get("response") or "").strip()
        media_url = str(body.get("media_url") or "").strip()
        if not kw or (not resp and not media_url):
            raise HTTPException(status_code=400, detail="กรุณากรอกคำค้นหา และใส่คำตอบหรือรูปภาพอย่างน้อย 1 อย่าง")
        conn = await db.get_db()
        try:
            if ar_id:
                await conn.execute(
                    "UPDATE auto_replies SET keyword = ?, match_type = ?, response = ?, media_url = ? WHERE id = ? AND guild_id = ?",
                    (kw, mt, resp, media_url, int(ar_id), guild_id),
                )
            else:
                await conn.execute(
                    "INSERT INTO auto_replies (guild_id, keyword, match_type, response, media_url, enabled, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
                    (guild_id, kw, mt, resp, media_url, int(time.time())),
                )
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    @app.delete("/api/guilds/{guild_id}/auto-replies/{ar_id}")
    async def api_delete_autoreply(request: Request, guild_id: str, ar_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM auto_replies WHERE id = ? AND guild_id = ?", (ar_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    # Blacklist
    @app.get("/api/guilds/{guild_id}/blacklist")
    async def api_list_blacklist(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM blacklist WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/blacklist")
    async def api_add_blacklist(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        conn = await db.get_db()
        try:
            await conn.execute(
                """INSERT INTO blacklist (guild_id, user_id, username, reason, added_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(guild_id, user_id) DO UPDATE SET reason = excluded.reason""",
                (guild_id, str(body["user_id"]).strip(), body.get("username", ""), body.get("reason", ""), sess["user"]["username"], int(time.time())),
            )
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "blacklist_add", str(body["user_id"]))
        return JSONResponse({"ok": True})

    @app.delete("/api/guilds/{guild_id}/blacklist/{bl_id}")
    async def api_delete_blacklist(request: Request, guild_id: str, bl_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM blacklist WHERE id = ? AND guild_id = ?", (bl_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    # Settings & Audit Logs
    @app.get("/api/guilds/{guild_id}/settings")
    async def api_get_settings(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM guilds WHERE guild_id = ?", (guild_id,))
            row = dict(await cur.fetchone())
        finally:
            await conn.close()
        return JSONResponse(row)

    @app.post("/api/guilds/{guild_id}/settings")
    async def api_save_settings(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        conn = await db.get_db()
        try:
            await conn.execute(
                """UPDATE guilds SET log_channel_id=?, transcript_channel_id=?, max_tickets_per_user=?,
                   auto_close_hours=?, lock_to_claimer=?, dm_rating_enabled=?, fivem_enabled=?,
                   fivem_endpoint=?, fivem_secret=?, updated_at=? WHERE guild_id=?""",
                (
                    body.get("log_channel_id", ""),
                    body.get("transcript_channel_id", ""),
                    int(body.get("max_tickets_per_user", 3)),
                    int(body.get("auto_close_hours", 0)),
                    1 if body.get("lock_to_claimer") else 0,
                    1 if body.get("dm_rating_enabled", True) else 0,
                    1 if body.get("fivem_enabled") else 0,
                    body.get("fivem_endpoint", ""),
                    body.get("fivem_secret", ""),
                    int(time.time()),
                    guild_id,
                ),
            )
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "update_settings", "Updated server settings")
        return JSONResponse({"ok": True})

    @app.post("/api/guilds/{guild_id}/fivem")
    async def api_fivem_action(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        if not bot_instance:
            raise HTTPException(status_code=503, detail="Bot engine not running")
        ok, res = await bot_instance.execute_fivem_action(
            guild_id,
            body.get("ticket_id"),
            sess["user"]["id"],
            sess["user"]["username"],
            body["action"],
            body["target_player"],
            body.get("params", {}),
        )
        return JSONResponse({"ok": ok, "result": res})

    @app.get("/api/guilds/{guild_id}/audit-logs")
    async def api_audit_logs(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM audit_logs WHERE guild_id = ? ORDER BY created_at DESC LIMIT 50", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    # Auto-Broadcast Messages (Every N minutes, default 20)
    @app.get("/api/guilds/{guild_id}/auto-messages")
    async def api_list_auto_messages(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM auto_messages WHERE guild_id = ? ORDER BY id DESC", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/auto-messages")
    async def api_save_auto_message(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        body = await request.json()
        msg_id_in = body.get("id")
        ch_id = str(body.get("channel_id") or "").strip()
        title = str(body.get("title") or "").strip()
        msg = str(body.get("message") or "").strip()
        media_url = str(body.get("media_url") or "").strip()
        if not ch_id or (not msg and not title and not media_url):
            raise HTTPException(status_code=400, detail="กรุณาเลือกห้องและใส่ข้อความหรือรูปภาพอย่างน้อย 1 อย่าง")
        now = int(time.time())
        interval_min = max(1, int(body.get("interval_minutes") or 20))
        last_msg_id = ""
        old_ch_id = ""
        conn = await db.get_db()
        try:
            if msg_id_in:
                cur_old = await conn.execute("SELECT channel_id, last_message_id FROM auto_messages WHERE id = ? AND guild_id = ?", (int(msg_id_in), guild_id))
                old_row = await cur_old.fetchone()
                if old_row:
                    old_ch_id = str(old_row["channel_id"] or "")
                    last_msg_id = str(old_row["last_message_id"] or "")
                await conn.execute(
                    """UPDATE auto_messages SET channel_id = ?, title = ?, message = ?, media_url = ?, interval_minutes = ?
                       WHERE id = ? AND guild_id = ?""",
                    (ch_id, title, msg, media_url, interval_min, int(msg_id_in), guild_id),
                )
                msg_id = int(msg_id_in)
            else:
                cur = await conn.execute(
                    """INSERT INTO auto_messages (guild_id, channel_id, title, message, media_url, interval_minutes, enabled, last_sent_at, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?)""",
                    (guild_id, ch_id, title, msg, media_url, interval_min, now),
                )
                msg_id = cur.lastrowid
            await conn.commit()
        finally:
            await conn.close()
        edited_discord = False
        if msg_id_in and last_msg_id and old_ch_id == ch_id and bot_instance and bot_instance.is_ready():
            try:
                edited_discord = await bot_instance.edit_channel_message(ch_id, last_msg_id, title, msg, media_url, "2002store Auto-Broadcast")
            except Exception:
                pass
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "edit_auto_message" if msg_id_in else "add_auto_message", f"#{ch_id} every {interval_min}m")
        return JSONResponse({"ok": True, "id": msg_id, "edited_discord": edited_discord})

    @app.post("/api/guilds/{guild_id}/auto-messages/{msg_id}/send")
    async def api_send_auto_message_now(request: Request, guild_id: str, msg_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM auto_messages WHERE id = ? AND guild_id = ?", (msg_id, guild_id))
            row = await cur.fetchone()
        finally:
            await conn.close()
        if not row:
            raise HTTPException(status_code=404, detail="Auto message not found")
        try:
            ok = await bot_instance.send_auto_message_row(dict(row))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"ส่งไม่สำเร็จ: {exc}")
        if not ok:
            raise HTTPException(status_code=400, detail="Could not send to that channel (check channel/permissions)")
        return JSONResponse({"ok": True})

    @app.post("/api/guilds/{guild_id}/send-channel")
    async def api_send_channel_once(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        body = await request.json()
        ch_id = str(body.get("channel_id") or "").strip()
        title = str(body.get("title") or "").strip()
        msg = str(body.get("message") or "").strip()
        media_url = str(body.get("media_url") or "").strip()
        if not ch_id or (not msg and not title and not media_url):
            raise HTTPException(status_code=400, detail="กรุณาเลือกห้องและใส่ข้อความหรือรูปภาพอย่างน้อย 1 อย่าง")
        try:
            sent_msg = await bot_instance.send_channel_message(ch_id, title, msg, media_url, "2002store")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"ส่งไม่สำเร็จ: {exc}")
        if not sent_msg:
            raise HTTPException(status_code=400, detail="ส่งเข้าห้องไม่สำเร็จ (ตรวจสอบสิทธิ์บอทในห้องนั้น)")
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """INSERT INTO sent_messages (guild_id, channel_id, message_id, title, message, media_url, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (guild_id, str(sent_msg.channel.id), str(sent_msg.id), title, msg, media_url, int(time.time())),
            )
            sent_row_id = cur.lastrowid
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "send_channel_once", f"#{ch_id} msg={sent_msg.id}")
        return JSONResponse({"ok": True, "id": sent_row_id, "message_id": str(sent_msg.id)})

    @app.get("/api/guilds/{guild_id}/sent-messages")
    async def api_list_sent_messages(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM sent_messages WHERE guild_id = ? ORDER BY created_at DESC LIMIT 30", (guild_id,))
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"items": rows})

    @app.post("/api/guilds/{guild_id}/sent-messages/edit")
    async def api_edit_sent_message(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        body = await request.json()
        sent_id = body.get("id")
        link = str(body.get("message_link") or "").strip()
        ch_id = str(body.get("channel_id") or "").strip()
        msg_id = str(body.get("message_id") or "").strip()
        if link:
            parts = [p for p in link.split("/") if p]
            if len(parts) >= 2 and parts[-1].isdigit() and parts[-2].isdigit():
                ch_id = parts[-2]
                msg_id = parts[-1]
        title = str(body.get("title") or "").strip()
        msg = str(body.get("message") or "").strip()
        media_url = str(body.get("media_url") or "").strip()
        if not ch_id.isdigit() or not msg_id.isdigit():
            raise HTTPException(status_code=400, detail="กรุณาระบุห้อง + Message ID หรือวางลิงก์ข้อความ Discord ที่ถูกต้อง")
        if not msg and not title and not media_url:
            raise HTTPException(status_code=400, detail="กรุณาใส่ข้อความหรือรูปภาพอย่างน้อย 1 อย่าง")
        try:
            ok = await bot_instance.edit_channel_message(ch_id, msg_id, title, msg, media_url, "2002store")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"แก้ไขข้อความบน Discord ไม่สำเร็จ: {exc}")
        if not ok:
            raise HTTPException(status_code=400, detail="ไม่พบข้อความนี้ใน Discord หรือบอทไม่มีสิทธิ์แก้ไข")
        conn = await db.get_db()
        try:
            if sent_id:
                await conn.execute(
                    "UPDATE sent_messages SET title = ?, message = ?, media_url = ? WHERE id = ? AND guild_id = ?",
                    (title, msg, media_url, int(sent_id), guild_id),
                )
            else:
                await conn.execute(
                    "UPDATE sent_messages SET title = ?, message = ?, media_url = ? WHERE channel_id = ? AND message_id = ? AND guild_id = ?",
                    (title, msg, media_url, ch_id, msg_id, guild_id),
                )
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "edit_sent_message", f"#{ch_id} msg={msg_id}")
        return JSONResponse({"ok": True})

    @app.post("/api/guilds/{guild_id}/dm-broadcast")
    async def api_dm_broadcast(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        body = await request.json()
        role_ids = [str(r) for r in (body.get("role_ids") or [])]
        title = str(body.get("title") or "").strip()
        msg = str(body.get("message") or "").strip()
        media_url = str(body.get("media_url") or "").strip()
        if not msg and not title and not media_url:
            raise HTTPException(status_code=400, detail="กรุณาใส่ข้อความหรือรูปภาพอย่างน้อย 1 อย่าง")
        try:
            result = await bot_instance.send_dm_by_roles(guild_id, role_ids, title, msg, media_url)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"ส่ง DM ไม่สำเร็จ: {exc}")
        await db.add_audit_log(
            guild_id,
            sess["user"]["id"],
            sess["user"]["username"],
            "dm_broadcast",
            f"roles={len(role_ids)} sent={result['sent']}/{result['total']}",
        )
        return JSONResponse({"ok": True, **result})

    @app.post("/api/guilds/{guild_id}/auto-messages/upload")
    async def api_upload_auto_media(request: Request, guild_id: str, file: UploadFile = File(...)) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        ext = Path(file.filename or "").suffix.lower()
        allowed_exts = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".gif", ".png", ".jpg", ".jpeg", ".webp"}
        if ext not in allowed_exts:
            raise HTTPException(status_code=400, detail="Unsupported file type")
        safe_name = f"{guild_id}_{int(time.time())}_{secrets.token_hex(4)}{ext}"
        dest = config.UPLOAD_DIR / safe_name
        data = await file.read()
        if len(data) > 25 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="File too large (max 25MB)")
        dest.write_bytes(data)
        return JSONResponse({"ok": True, "media_ref": f"local:{safe_name}", "filename": file.filename})

    @app.get("/api/guilds/{guild_id}/backup")
    async def api_export_backup(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            out: dict[str, Any] = {}
            for tbl in ("guilds", "categories", "panels", "tags", "auto_replies", "auto_messages", "sent_messages", "blacklist", "share_settings", "share_items", "review_settings"):
                cur = await conn.execute(f"SELECT * FROM {tbl} WHERE guild_id = ?", (guild_id,))
                out[tbl] = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse(out)

    @app.post("/api/guilds/{guild_id}/restore")
    async def api_import_backup(request: Request, guild_id: str) -> JSONResponse:
        sess = await _require_guild_access(request, guild_id)
        data = await request.json()
        allowed_cols = {
            "categories": {"guild_id", "name", "emoji", "description", "support_role_ids_json", "allowed_role_ids_json", "discord_category_id", "channel_naming", "welcome_message", "questions_json", "created_at"},
            "panels": {"guild_id", "title", "description", "color", "footer", "footer_icon_url", "image_url", "thumbnail_url", "style", "category_ids_json", "channel_id", "message_id", "created_at"},
            "tags": {"guild_id", "name", "content", "media_url", "created_by", "created_at"},
            "auto_replies": {"guild_id", "keyword", "match_type", "response", "media_url", "enabled", "created_at"},
            "auto_messages": {"guild_id", "channel_id", "title", "message", "media_url", "interval_minutes", "enabled", "last_sent_at", "last_message_id", "created_at"},
            "sent_messages": {"guild_id", "channel_id", "message_id", "title", "message", "media_url", "created_at"},
            "blacklist": {"guild_id", "user_id", "username", "reason", "added_by", "created_at"},
            "share_items": {"guild_id", "name", "slots", "price", "old_price", "normal_price", "banner_url", "description", "created_at"},
        }
        guild_cols = {"log_channel_id", "transcript_channel_id", "max_tickets_per_user", "auto_close_hours", "lock_to_claimer", "dm_rating_enabled", "fivem_enabled", "fivem_endpoint", "fivem_secret"}
        share_cols = {"guild_id", "panel_channel_id", "waiting_channel_id", "ticket_category_id", "allowed_role_ids_json", "admin_role_ids_json", "panel_title", "panel_desc", "panel_color", "btn_join_text", "btn_join_emoji", "btn_waiting_text", "btn_waiting_emoji", "ticket_naming", "welcome_message", "banner_url", "footer_text", "footer_icon_url", "panel_message_id", "btn_label", "btn_emoji", "updated_at"}
        review_cols = {"guild_id", "review_channel_id", "product_channel_ids_json", "prefix_emoji", "star_emoji", "tag_text", "panel_title", "panel_desc", "panel_channel_id", "panel_message_id", "btn_text", "btn_emoji", "write_btn_emoji", "updated_at"}

        conn = await db.get_db()
        try:
            # 1) Restore guild settings
            g_rows = data.get("guilds") or []
            if isinstance(g_rows, list) and g_rows and isinstance(g_rows[0], dict):
                g_upd = {k: v for k, v in g_rows[0].items() if k in guild_cols}
                if g_upd:
                    sets = ",".join(f"{k}=?" for k in g_upd.keys())
                    await conn.execute(f"UPDATE guilds SET {sets} WHERE guild_id = ?", [*g_upd.values(), guild_id])

            # 2) Restore share_settings & review_settings
            for tbl_s, cols_s in (("share_settings", share_cols), ("review_settings", review_cols)):
                s_rows = data.get(tbl_s) or []
                if isinstance(s_rows, list) and s_rows and isinstance(s_rows[0], dict):
                    s_row = dict(s_rows[0])
                    s_row["guild_id"] = guild_id
                    s_safe = {k: v for k, v in s_row.items() if k in cols_s}
                    if s_safe:
                        await conn.execute(f"DELETE FROM {tbl_s} WHERE guild_id = ?", (guild_id,))
                        cols = ",".join(s_safe.keys())
                        qs = ",".join("?" for _ in s_safe)
                        await conn.execute(f"INSERT INTO {tbl_s} ({cols}) VALUES ({qs})", list(s_safe.values()))

            # 3) Restore categories first and build old_id -> new_id map for panels
            cat_id_map: dict[int, int] = {}
            await conn.execute("DELETE FROM categories WHERE guild_id = ?", (guild_id,))
            for row in data.get("categories", []):
                if not isinstance(row, dict):
                    continue
                old_id = row.get("id")
                row_copy = dict(row)
                row_copy["guild_id"] = guild_id
                safe_row = {k: v for k, v in row_copy.items() if k in allowed_cols["categories"]}
                if not safe_row:
                    continue
                cols = ",".join(safe_row.keys())
                qs = ",".join("?" for _ in safe_row)
                cur = await conn.execute(f"INSERT INTO categories ({cols}) VALUES ({qs})", list(safe_row.values()))
                if old_id is not None and cur.lastrowid:
                    try:
                        cat_id_map[int(old_id)] = int(cur.lastrowid)
                    except Exception:
                        pass

            # 4) Restore remaining tables
            for tbl, valid_cols in allowed_cols.items():
                if tbl == "categories":
                    continue
                await conn.execute(f"DELETE FROM {tbl} WHERE guild_id = ?", (guild_id,))
                for row in data.get(tbl, []):
                    if not isinstance(row, dict):
                        continue
                    row_copy = dict(row)
                    row_copy["guild_id"] = guild_id
                    if tbl == "panels" and cat_id_map and row_copy.get("category_ids_json"):
                        try:
                            old_cids = json.loads(row_copy["category_ids_json"])
                            new_cids = [cat_id_map.get(int(cid), int(cid)) for cid in old_cids]
                            row_copy["category_ids_json"] = json.dumps(new_cids)
                        except Exception:
                            pass
                    safe_row = {k: v for k, v in row_copy.items() if k in valid_cols}
                    if not safe_row:
                        continue
                    cols = ",".join(safe_row.keys())
                    qs = ",".join("?" for _ in safe_row)
                    await conn.execute(f"INSERT INTO {tbl} ({cols}) VALUES ({qs})", list(safe_row.values()))
            await conn.commit()
        finally:
            await conn.close()
        await db.add_audit_log(guild_id, sess["user"]["id"], sess["user"]["username"], "restore_backup", "Restored 100% config & data")
        return JSONResponse({"ok": True})

    @app.delete("/api/guilds/{guild_id}/auto-messages/{msg_id}")
    async def api_delete_auto_message(request: Request, guild_id: str, msg_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM auto_messages WHERE id = ? AND guild_id = ?", (msg_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        return JSONResponse({"ok": True})

    # Share / หาหาร System
    @app.get("/api/guilds/{guild_id}/share")
    async def api_get_share(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (guild_id,))
            s = await cur.fetchone()
            cur = await conn.execute("SELECT * FROM share_items WHERE guild_id = ? ORDER BY id ASC", (guild_id,))
            items = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        return JSONResponse({"settings": dict(s) if s else {}, "items": items})

    @app.post("/api/guilds/{guild_id}/share/settings")
    async def api_save_share_settings(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        body = await request.json()
        conn = await db.get_db()
        try:
            await conn.execute(
                """INSERT INTO share_settings (guild_id, panel_channel_id, waiting_channel_id, ticket_category_id, allowed_role_ids_json, admin_role_ids_json, panel_title, panel_desc, panel_color, btn_join_text, btn_join_emoji, btn_waiting_text, btn_waiting_emoji, ticket_naming, welcome_message, banner_url, footer_text, footer_icon_url)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(guild_id) DO UPDATE SET
                   panel_channel_id=excluded.panel_channel_id, waiting_channel_id=excluded.waiting_channel_id,
                   ticket_category_id=excluded.ticket_category_id, allowed_role_ids_json=excluded.allowed_role_ids_json,
                   admin_role_ids_json=excluded.admin_role_ids_json, panel_title=excluded.panel_title,
                   panel_desc=excluded.panel_desc, panel_color=excluded.panel_color,
                   btn_join_text=excluded.btn_join_text, btn_join_emoji=excluded.btn_join_emoji,
                   btn_waiting_text=excluded.btn_waiting_text, btn_waiting_emoji=excluded.btn_waiting_emoji,
                   ticket_naming=excluded.ticket_naming, welcome_message=excluded.welcome_message,
                   banner_url=excluded.banner_url, footer_text=excluded.footer_text,
                   footer_icon_url=excluded.footer_icon_url""",
                (
                    guild_id, body.get("panel_channel_id", ""), body.get("waiting_channel_id", ""),
                    body.get("ticket_category_id", ""), json.dumps(body.get("allowed_role_ids", [])),
                    json.dumps(body.get("admin_role_ids", [])), body.get("panel_title", ""),
                    body.get("panel_desc", ""), body.get("panel_color", "#18181b"),
                    body.get("btn_join_text", "หาหาร / เข้าร่วม"), body.get("btn_join_emoji", "🤝"),
                    body.get("btn_waiting_text", "ห้องที่รออยู่"), body.get("btn_waiting_emoji", "📋"),
                    body.get("ticket_naming", "share-{num}"), body.get("welcome_message", ""),
                    body.get("banner_url", ""), body.get("footer_text", ""), body.get("footer_icon_url", ""),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()
        if bot_instance and bot_instance.is_ready():
            try:
                await bot_instance.refresh_share_panel(guild_id)
            except Exception:
                pass
        return JSONResponse({"ok": True})

    @app.post("/api/guilds/{guild_id}/share/items")
    async def api_add_share_item(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        body = await request.json()
        item_id = body.get("id")
        conn = await db.get_db()
        try:
            if item_id:
                await conn.execute(
                    "UPDATE share_items SET name=?, slots=?, price=?, old_price=?, normal_price=?, banner_url=?, description=? WHERE id=? AND guild_id=?",
                    (
                        body["name"],
                        int(body.get("slots") or 2),
                        str(body.get("price") or "0"),
                        str(body.get("old_price") or ""),
                        str(body.get("normal_price") or ""),
                        str(body.get("banner_url") or ""),
                        body.get("description", ""),
                        item_id,
                        guild_id,
                    ),
                )
            else:
                await conn.execute(
                    "INSERT INTO share_items (guild_id, name, slots, price, old_price, normal_price, banner_url, description, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        guild_id,
                        body["name"],
                        int(body.get("slots") or 2),
                        str(body.get("price") or "0"),
                        str(body.get("old_price") or ""),
                        str(body.get("normal_price") or ""),
                        str(body.get("banner_url") or ""),
                        body.get("description", ""),
                        int(time.time()),
                    ),
                )
            await conn.commit()
        finally:
            await conn.close()
        if bot_instance and bot_instance.is_ready():
            try:
                await bot_instance.refresh_share_panel(guild_id)
            except Exception:
                pass
        return JSONResponse({"ok": True})

    @app.delete("/api/guilds/{guild_id}/share/items/{item_id}")
    async def api_del_share_item(request: Request, guild_id: str, item_id: int) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            await conn.execute("DELETE FROM share_items WHERE id = ? AND guild_id = ?", (item_id, guild_id))
            await conn.commit()
        finally:
            await conn.close()
        if bot_instance and bot_instance.is_ready():
            try:
                await bot_instance.refresh_share_panel(guild_id)
            except Exception:
                pass
        return JSONResponse({"ok": True})

    @app.post("/api/guilds/{guild_id}/share/upload")
    async def api_upload_share_media(request: Request, guild_id: str, file: UploadFile = File(...)) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        ext = Path(file.filename or "").suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
            raise HTTPException(status_code=400, detail="รองรับเฉพาะไฟล์ .png, .jpg, .gif, .webp")
        data = await file.read()
        if len(data) > 15 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="ไฟล์ใหญ่เกิน 15MB")
        upload_dir = WEB_DIR / "static" / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        safe_name = f"share_{guild_id}_{int(time.time())}_{secrets.token_hex(4)}{ext}"
        (upload_dir / safe_name).write_bytes(data)
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
        url = f"{proto}://{host}/static/uploads/{safe_name}"
        return JSONResponse({"ok": True, "url": url, "filename": file.filename})

    @app.post("/api/guilds/{guild_id}/share/send")
    async def api_send_share_panel(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        body = await request.json()
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        ok, msg = await bot_instance.send_share_panel(guild_id, str(body.get("channel_id", "")))
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return JSONResponse({"ok": True, "message_id": msg})

    @app.post("/api/guilds/{guild_id}/share/refresh")
    async def api_refresh_share_panel(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        ok, msg = await bot_instance.refresh_share_panel(guild_id)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return JSONResponse({"ok": True, "message_id": msg})

    @app.get("/api/guilds/{guild_id}/review")
    async def api_get_review(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM review_settings WHERE guild_id = ?", (guild_id,))
            row = await cur.fetchone()
        finally:
            await conn.close()
        return JSONResponse({"settings": dict(row) if row else {}})

    @app.post("/api/guilds/{guild_id}/review/settings")
    async def api_save_review_settings(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        body = await request.json()
        now = int(time.time())
        conn = await db.get_db()
        try:
            await conn.execute(
                """INSERT INTO review_settings (guild_id, review_channel_id, product_channel_ids_json, prefix_emoji, star_emoji, tag_text, panel_title, panel_desc, btn_text, btn_emoji, write_btn_emoji, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(guild_id) DO UPDATE SET
                     review_channel_id=excluded.review_channel_id,
                     product_channel_ids_json=excluded.product_channel_ids_json,
                     prefix_emoji=excluded.prefix_emoji,
                     star_emoji=excluded.star_emoji,
                     tag_text=excluded.tag_text,
                     panel_title=excluded.panel_title,
                     panel_desc=excluded.panel_desc,
                     btn_text=excluded.btn_text,
                     btn_emoji=excluded.btn_emoji,
                     write_btn_emoji=excluded.write_btn_emoji,
                     updated_at=excluded.updated_at""",
                (
                    guild_id,
                    str(body.get("review_channel_id") or "").strip(),
                    json.dumps([str(x) for x in (body.get("product_channel_ids") or [])]),
                    str(body.get("prefix_emoji") or "✨").strip(),
                    str(body.get("star_emoji") or "⭐").strip(),
                    str(body.get("tag_text") or "").strip(),
                    str(body.get("panel_title") or "⭐ รีวิวสินค้า & บริการ").strip(),
                    str(body.get("panel_desc") or "กดปุ่มด้านล่างเพื่อเลือกดาว เลือกสินค้าที่ซื้อ และพิมพ์ข้อความรีวิวได้เลย!").strip(),
                    str(body.get("btn_text") or "เขียนรีวิว").strip(),
                    str(body.get("btn_emoji") or "⭐").strip(),
                    str(body.get("write_btn_emoji") or "✍️").strip(),
                    now,
                ),
            )
            await conn.commit()
        finally:
            await conn.close()
        if bot_instance and bot_instance.is_ready():
            try:
                await bot_instance.refresh_review_panel(guild_id)
            except Exception:
                pass
        return JSONResponse({"ok": True})

    @app.post("/api/guilds/{guild_id}/review/send")
    async def api_send_review_panel(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        body = await request.json()
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        ok, msg = await bot_instance.send_review_panel(guild_id, str(body.get("channel_id") or ""))
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return JSONResponse({"ok": True, "message_id": msg})

    @app.post("/api/guilds/{guild_id}/review/refresh")
    async def api_refresh_review_panel(request: Request, guild_id: str) -> JSONResponse:
        await _require_guild_access(request, guild_id)
        if not bot_instance or not bot_instance.is_ready():
            raise HTTPException(status_code=503, detail="Discord bot is offline")
        ok, msg = await bot_instance.refresh_review_panel(guild_id)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return JSONResponse({"ok": True, "message_id": msg})

    return app
