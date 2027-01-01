import asyncio
import io
import json
import time
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks
import httpx

import config
import db
from transcript import render_html_transcript


def _parse_emoji(raw: str) -> Any:
    val = (raw or "").strip()
    if not val:
        return "🎫"
    try:
        pe = discord.PartialEmoji.from_str(val)
        return pe if (pe.id or pe.name) else "🎫"
    except Exception:
        return "🎫"


def _format_vars(text: str, *, user: Optional[discord.abc.User] = None, ticket_num: int = 0,
                 category_name: str = "", server_name: str = "", claimer_name: str = "") -> str:
    replacements = {
        "{user}": user.mention if user else "@user",
        "{username}": user.display_name if user else "user",
        "{ticket_num}": f"{ticket_num:04d}",
        "{category}": category_name,
        "{server}": server_name,
        "{claimer}": claimer_name or "Unclaimed",
    }
    for k, v in replacements.items():
        text = text.replace(k, str(v))
    return text


def _is_staff_member(member: discord.Member, support_role_ids: list[str]) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.manage_channels:
        return True
    member_roles = {str(r.id) for r in member.roles}
    return any(rid in member_roles for rid in support_role_ids)


class TicketFormModal(discord.ui.Modal):
    def __init__(self, bot: "Store2002Bot", category: dict[str, Any], questions: list[dict[str, Any]]):
        super().__init__(title=f"{category['name'][:35]} - Ticket Form")
        self.bot = bot
        self.category = category
        self.questions = questions[:5]
        self.inputs: list[tuple[str, discord.ui.TextInput]] = []

        for q in self.questions:
            style = discord.TextStyle.paragraph if q.get("style") == "paragraph" else discord.TextStyle.short
            ti = discord.ui.TextInput(
                label=str(q.get("label", "Question"))[:45],
                placeholder=str(q.get("placeholder", ""))[:100] or None,
                style=style,
                required=bool(q.get("required", False)),
                max_length=1000,
            )
            self.inputs.append((str(q.get("label", "Question")), ti))
            self.add_item(ti)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        answers = [{"question": label, "answer": ti.value} for label, ti in self.inputs]
        await self.bot.create_ticket_from_interaction(interaction, self.category, answers)


class CloseReasonModal(discord.ui.Modal, title="Close Ticket / ปิด Ticket"):
    reason = discord.ui.TextInput(
        label="Close Reason / เหตุผลในการปิด",
        placeholder="Resolved / แก้ไขปัญหาเรียบร้อยแล้ว",
        required=False,
        max_length=300,
    )

    def __init__(self, bot: "Store2002Bot", ticket_id: int):
        super().__init__()
        self.bot = bot
        self.ticket_id = ticket_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("🔒 Closing ticket and generating transcript...", ephemeral=True)
        await self.bot.close_ticket(
            self.ticket_id,
            closer_id=str(interaction.user.id),
            closer_name=interaction.user.display_name,
            reason=self.reason.value or "Closed by staff/user",
        )


class RatingFeedbackModal(discord.ui.Modal, title="2002store · Feedback"):
    feedback = discord.ui.TextInput(
        label="Additional feedback (optional)",
        placeholder="Tell us how our support team did...",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=500,
    )

    def __init__(self, ticket_id: int, stars: int):
        super().__init__()
        self.ticket_id = ticket_id
        self.stars = stars

    async def on_submit(self, interaction: discord.Interaction) -> None:
        conn = await db.get_db()
        try:
            await conn.execute(
                "UPDATE tickets SET rating = ?, rating_feedback = ? WHERE id = ?",
                (self.stars, self.feedback.value or "", self.ticket_id),
            )
            await conn.commit()
        finally:
            await conn.close()
        await interaction.response.send_message(
            f"⭐ Thank you! You rated this ticket **{self.stars}/5**.", ephemeral=True
        )


class TicketControlView(discord.ui.View):
    def __init__(self, bot: "Store2002Bot"):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Claim", style=discord.ButtonStyle.primary, emoji="🙋", custom_id="2002_ticket_claim")
    async def claim_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tickets WHERE channel_id = ? AND status = 'open'", (str(interaction.channel_id),))
            ticket = await cur.fetchone()
            if not ticket:
                await interaction.response.send_message("Ticket not found or already closed.", ephemeral=True)
                return
            ticket = dict(ticket)
            cur = await conn.execute("SELECT * FROM categories WHERE id = ?", (ticket["category_id"],))
            cat = await cur.fetchone()
            support_roles = json.loads(cat["support_role_ids_json"]) if cat else []
            if not _is_staff_member(interaction.user, support_roles):
                await interaction.response.send_message("Only support staff can claim tickets.", ephemeral=True)
                return

            if ticket["claimer_id"] == str(interaction.user.id):
                await conn.execute("UPDATE tickets SET claimer_id = '', claimer_name = '' WHERE id = ?", (ticket["id"],))
                await conn.commit()
                await interaction.response.send_message(f"🔓 {interaction.user.mention} unclaimed this ticket.")
                return

            await conn.execute(
                "UPDATE tickets SET claimer_id = ?, claimer_name = ? WHERE id = ?",
                (str(interaction.user.id), interaction.user.display_name, ticket["id"]),
            )
            cur = await conn.execute("SELECT lock_to_claimer FROM guilds WHERE guild_id = ?", (str(interaction.guild_id),))
            g_row = await cur.fetchone()
            await conn.commit()

            if g_row and g_row["lock_to_claimer"] and isinstance(interaction.channel, discord.TextChannel):
                for rid in support_roles:
                    role = interaction.guild.get_role(int(rid))
                    if role:
                        await interaction.channel.set_permissions(role, view_channel=True, send_messages=False)
                await interaction.channel.set_permissions(interaction.user, view_channel=True, send_messages=True)

            await interaction.response.send_message(f"🙋 Ticket claimed by {interaction.user.mention}!")
        finally:
            await conn.close()

    @discord.ui.button(label="Transcript", style=discord.ButtonStyle.secondary, emoji="📄", custom_id="2002_ticket_transcript")
    async def transcript_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tickets WHERE channel_id = ?", (str(interaction.channel_id),))
            ticket = await cur.fetchone()
            if not ticket:
                await interaction.response.send_message("Ticket not found.", ephemeral=True)
                return
            ticket = dict(ticket)
            cur = await conn.execute("SELECT * FROM messages WHERE ticket_id = ? ORDER BY created_at ASC", (ticket["id"],))
            msgs = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT name FROM categories WHERE id = ?", (ticket["category_id"],))
            cat = await cur.fetchone()
            html_str = render_html_transcript(
                ticket,
                interaction.guild.name if interaction.guild else "Server",
                cat["name"] if cat else "Support",
                msgs,
            )
            file = discord.File(io.BytesIO(html_str.encode("utf-8")), filename=f"ticket-{ticket['ticket_number']}.html")
            await interaction.response.send_message("📄 Here is the current ticket transcript:", file=file, ephemeral=True)
        finally:
            await conn.close()

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="2002_ticket_close")
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT id FROM tickets WHERE channel_id = ? AND status = 'open'", (str(interaction.channel_id),))
            row = await cur.fetchone()
            if not row:
                await interaction.response.send_message("Ticket is already closed.", ephemeral=True)
                return
            await interaction.response.send_modal(CloseReasonModal(self.bot, row["id"]))
        finally:
            await conn.close()


class RatingView(discord.ui.View):
    def __init__(self, ticket_id: int):
        super().__init__(timeout=None)
        self.ticket_id = ticket_id
        for stars in range(1, 6):
            btn = discord.ui.Button(
                label=f"{stars} ★",
                style=discord.ButtonStyle.secondary if stars < 4 else discord.ButtonStyle.success,
                custom_id=f"2002_rate:{ticket_id}:{stars}",
            )
            btn.callback = self._make_cb(stars)
            self.add_item(btn)

    def _make_cb(self, stars: int):
        async def callback(interaction: discord.Interaction) -> None:
            conn = await db.get_db()
            try:
                await conn.execute("UPDATE tickets SET rating = ? WHERE id = ?", (stars, self.ticket_id))
                await conn.commit()
            finally:
                await conn.close()
            await interaction.response.send_modal(RatingFeedbackModal(self.ticket_id, stars))
        return callback


class Store2002Bot(commands.Bot):
    def __init__(self, privileged: bool = True) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = privileged
        intents.message_content = privileged
        super().__init__(command_prefix="!", intents=intents)
        self._ticket_cooldowns: dict[str, float] = {}

    async def setup_hook(self) -> None:
        self.add_view(TicketControlView(self))
        await self._register_commands()
        self.auto_close_loop.start()
        self.auto_message_loop.start()

    async def on_ready(self) -> None:
        print(f"[2002store Bot] Logged in as {self.user} ({len(self.guilds)} guilds)")
        for g in self.guilds:
            icon_url = str(g.icon.url) if g.icon else ""
            await db.ensure_guild(str(g.id), g.name, icon_url, g.member_count or 0)
        try:
            await self.tree.sync()
        except Exception as exc:
            print(f"[2002store Bot] Slash command sync warning: {exc}")
        await self.change_presence(
            activity=discord.Activity(type=discord.ActivityType.watching, name="2002store Tickets")
        )

    async def on_guild_join(self, guild: discord.Guild) -> None:
        icon_url = str(guild.icon.url) if guild.icon else ""
        await db.ensure_guild(str(guild.id), guild.name, icon_url, guild.member_count or 0)

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type == discord.InteractionType.component and interaction.data:
            cid = interaction.data.get("custom_id", "")
            if cid.startswith("2002_panel_cat:"):
                cat_id = int(cid.split(":")[1])
                await self.handle_open_category(interaction, cat_id)
                return
            if cid.startswith("2002_panel_select:"):
                values = interaction.data.get("values", [])
                if values:
                    await self.handle_open_category(interaction, int(values[0]))
                return
            if cid.startswith("2002_rate:"):
                _, t_id, stars = cid.split(":")
                conn = await db.get_db()
                try:
                    await conn.execute("UPDATE tickets SET rating = ? WHERE id = ?", (int(stars), int(t_id)))
                    await conn.commit()
                finally:
                    await conn.close()
                await interaction.response.send_modal(RatingFeedbackModal(int(t_id), int(stars)))
                return
            if cid.startswith("2002_share_open:"):
                await self.handle_share_open(interaction)
                return
            if cid.startswith("2002_review_open:"):
                await self.handle_review_open(interaction)
                return
            if cid.startswith("2002_share_waiting:"):
                await self.handle_share_waiting(interaction)
                return
            if cid.startswith("2002_share_pick:"):
                values = interaction.data.get("values", [])
                if values:
                    await self.handle_share_create_room(interaction, int(values[0]))
                return
            if cid.startswith("2002_share_join:"):
                await self.handle_share_join(interaction, int(cid.split(":")[1]))
                return
            if cid.startswith("2002_share_leave:"):
                await self.handle_share_leave(interaction, int(cid.split(":")[1]))
                return
            if cid.startswith("2002_share_close:"):
                await self.handle_share_close(interaction, int(cid.split(":")[1]))
                return

    async def handle_open_category(self, interaction: discord.Interaction, cat_id: int) -> None:
        if not interaction.guild:
            return
        cd_key = f"{interaction.guild_id}:{interaction.user.id}"
        now_m = time.monotonic()
        last_open = self._ticket_cooldowns.get(cd_key, 0.0)
        if now_m - last_open < 15.0:
            wait_s = int(15.0 - (now_m - last_open)) + 1
            await interaction.response.send_message(
                f"⏳ Please wait **{wait_s}s** before opening another ticket.",
                ephemeral=True,
            )
            return
        self._ticket_cooldowns[cd_key] = now_m
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM categories WHERE id = ? AND guild_id = ?", (cat_id, str(interaction.guild_id)))
            cat = await cur.fetchone()
            if not cat:
                await interaction.response.send_message("❌ This ticket category no longer exists.", ephemeral=True)
                return
            cat = dict(cat)

            # Allowed opener roles check (empty = anyone can open)
            allowed_roles = json.loads(cat.get("allowed_role_ids_json") or "[]")
            if allowed_roles and isinstance(interaction.user, discord.Member):
                member_role_ids = {str(r.id) for r in interaction.user.roles}
                if not interaction.user.guild_permissions.administrator and not any(rid in member_role_ids for rid in allowed_roles):
                    await interaction.response.send_message(
                        "⛔ คุณไม่มียศที่ได้รับอนุญาตให้เปิด Ticket ในหมวดหมู่นี้ (You do not have the required role to open this ticket).",
                        ephemeral=True,
                    )
                    return

            # Blacklist check
            cur = await conn.execute("SELECT reason FROM blacklist WHERE guild_id = ? AND user_id = ?", (str(interaction.guild_id), str(interaction.user.id)))
            bl = await cur.fetchone()
            if bl:
                await interaction.response.send_message(
                    f"⛔ You are blacklisted from opening tickets. Reason: {bl['reason'] or 'No reason provided'}",
                    ephemeral=True,
                )
                return

            # Max tickets check
            cur = await conn.execute("SELECT max_tickets_per_user FROM guilds WHERE guild_id = ?", (str(interaction.guild_id),))
            g_row = await cur.fetchone()
            max_t = g_row["max_tickets_per_user"] if g_row else 3
            cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM tickets WHERE guild_id = ? AND opener_id = ? AND status = 'open'",
                (str(interaction.guild_id), str(interaction.user.id)),
            )
            open_cnt = (await cur.fetchone())["cnt"]
            if max_t > 0 and open_cnt >= max_t:
                await interaction.response.send_message(
                    f"⚠️ You already have **{open_cnt}** open ticket(s) (max {max_t}). Please close one first.",
                    ephemeral=True,
                )
                return
        finally:
            await conn.close()

        questions = json.loads(cat.get("questions_json") or "[]")
        if questions:
            await interaction.response.send_modal(TicketFormModal(self, cat, questions))
        else:
            await self.create_ticket_from_interaction(interaction, cat, [])

    async def create_ticket_from_interaction(
        self, interaction: discord.Interaction, category: dict[str, Any], form_answers: list[dict[str, str]]
    ) -> None:
        if not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        now = int(time.time())

        conn = await db.get_db()
        try:
            await conn.execute("UPDATE guilds SET ticket_counter = ticket_counter + 1 WHERE guild_id = ?", (str(guild.id),))
            cur = await conn.execute("SELECT ticket_counter FROM guilds WHERE guild_id = ?", (str(guild.id),))
            ticket_num = (await cur.fetchone())["ticket_counter"]
            await conn.commit()
        finally:
            await conn.close()

        raw_name = category.get("channel_naming") or "ticket-{num}"
        ch_name = (
            raw_name.replace("{num}", f"{ticket_num:04d}")
            .replace("{user}", interaction.user.name.lower()[:12])
            .replace("{category}", category["name"].lower().replace(" ", "-")[:12])
        )[:95]

        overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, attach_files=True),
            interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True),
        }
        support_roles = json.loads(category.get("support_role_ids_json") or "[]")
        role_mentions = []
        for rid in support_roles:
            try:
                role = guild.get_role(int(rid))
                if role:
                    overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True)
                    role_mentions.append(role.mention)
            except Exception:
                pass

        parent_cat = None
        if category.get("discord_category_id"):
            try:
                parent_cat = guild.get_channel(int(category["discord_category_id"]))
            except Exception:
                parent_cat = None

        channel = await guild.create_text_channel(
            name=ch_name,
            category=parent_cat if isinstance(parent_cat, discord.CategoryChannel) else None,
            overwrites=overwrites,
            reason=f"2002store Ticket #{ticket_num} by {interaction.user}",
        )

        subject = form_answers[0]["answer"][:120] if form_answers else category["name"]
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """INSERT INTO tickets (
                    guild_id, ticket_number, channel_id, category_id, opener_id, opener_name, opener_avatar,
                    subject, form_answers_json, status, created_at, last_activity_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)""",
                (
                    str(guild.id),
                    ticket_num,
                    str(channel.id),
                    category["id"],
                    str(interaction.user.id),
                    interaction.user.display_name,
                    str(interaction.user.display_avatar.url),
                    subject,
                    json.dumps(form_answers),
                    now,
                    now,
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

        welcome = _format_vars(
            category.get("welcome_message") or "Hello {user}, staff will be with you soon!",
            user=interaction.user,
            ticket_num=ticket_num,
            category_name=category["name"],
            server_name=guild.name,
        )
        embed = discord.Embed(
            title=f"{category.get('emoji', '🎫')} {category['name']} · #{ticket_num:04d}",
            description=welcome,
            color=0xE11D48,
        )
        for ans in form_answers:
            embed.add_field(name=ans["question"][:256], value=(ans["answer"] or "-")[:1024], inline=False)
        embed.set_footer(text="2002store Ticket Tool")

        ping_str = f"{interaction.user.mention} " + " ".join(role_mentions)
        await channel.send(content=ping_str.strip(), embed=embed, view=TicketControlView(self))
        await interaction.followup.send(f"✅ Ticket created: {channel.mention}", ephemeral=True)

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild:
            return

        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tickets WHERE channel_id = ? AND status = 'open'", (str(message.channel.id),))
            ticket = await cur.fetchone()
            now = int(time.time())

            if ticket:
                ticket = dict(ticket)
                cur = await conn.execute("SELECT support_role_ids_json FROM categories WHERE id = ?", (ticket["category_id"],))
                cat = await cur.fetchone()
                support_roles = json.loads(cat["support_role_ids_json"]) if cat else []
                is_staff = 1 if (isinstance(message.author, discord.Member) and _is_staff_member(message.author, support_roles) and str(message.author.id) != ticket["opener_id"]) else 0

                atts = [{"filename": a.filename, "url": a.url} for a in message.attachments]
                await conn.execute(
                    """INSERT INTO messages (ticket_id, discord_message_id, author_id, author_name, author_avatar, is_staff, is_bot, content, attachments_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)""",
                    (
                        ticket["id"],
                        str(message.id),
                        str(message.author.id),
                        message.author.display_name,
                        str(message.author.display_avatar.url),
                        is_staff,
                        message.content or "",
                        json.dumps(atts),
                        now,
                    ),
                )
                first_reply_sql = ""
                if is_staff and not ticket["first_staff_reply_at"]:
                    first_reply_sql = f", first_staff_reply_at = {now}"
                await conn.execute(
                    f"UPDATE tickets SET last_activity_at = ?, message_count = message_count + 1{first_reply_sql} WHERE id = ?",
                    (now, ticket["id"]),
                )
                await conn.commit()

            # Keyword auto-replies
            cur = await conn.execute("SELECT * FROM auto_replies WHERE guild_id = ? AND enabled = 1", (str(message.guild.id),))
            rules = await cur.fetchall()
            content_lower = (message.content or "").strip().lower()
            if content_lower:
                for rule in rules:
                    kw = rule["keyword"].strip().lower()
                    matched = (content_lower == kw) if rule["match_type"] == "exact" else (kw in content_lower)
                    if matched:
                        rule_d = dict(rule)
                        reply_text = _format_vars(
                            rule_d.get("response") or "",
                            user=message.author,
                            ticket_num=ticket["ticket_number"] if ticket else 0,
                            server_name=message.guild.name,
                        )
                        content_out, embed, local_file = self._build_media_payload("", reply_text, rule_d.get("media_url") or "", "")
                        if content_out or embed or local_file:
                            await message.reply(
                                content=content_out,
                                embed=embed if embed else discord.utils.MISSING,
                                file=local_file if local_file else discord.utils.MISSING,
                                mention_author=False,
                            )
                        break
        finally:
            await conn.close()

        if (message.content or "").strip().lower() in ("!review", "! review"):
            try:
                await self.send_review_prompt_to_channel(str(message.guild.id), message.channel)
            except Exception:
                pass
            return

        await self.process_commands(message)

    async def close_ticket(self, ticket_id: int, closer_id: str, closer_name: str, reason: str = "") -> bool:
        now = int(time.time())
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
            ticket = await cur.fetchone()
            if not ticket or ticket["status"] == "closed":
                return False
            ticket = dict(ticket)

            await conn.execute(
                "UPDATE tickets SET status = 'closed', closer_id = ?, closer_name = ?, close_reason = ?, closed_at = ? WHERE id = ?",
                (closer_id, closer_name, reason, now, ticket_id),
            )
            await conn.commit()

            cur = await conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
            ticket = dict(await cur.fetchone())
            cur = await conn.execute("SELECT * FROM messages WHERE ticket_id = ? ORDER BY created_at ASC", (ticket_id,))
            msgs = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT * FROM guilds WHERE guild_id = ?", (ticket["guild_id"],))
            guild_row = dict(await cur.fetchone())
            cur = await conn.execute("SELECT name FROM categories WHERE id = ?", (ticket["category_id"],))
            cat = await cur.fetchone()
            cat_name = cat["name"] if cat else "Support"
        finally:
            await conn.close()

        html_str = render_html_transcript(ticket, guild_row["name"], cat_name, msgs)
        guild = self.get_guild(int(ticket["guild_id"])) if ticket["guild_id"].isdigit() else None

        if guild:
            # Send to transcript/log channel
            target_ch_id = guild_row.get("transcript_channel_id") or guild_row.get("log_channel_id")
            if target_ch_id and target_ch_id.isdigit():
                log_ch = guild.get_channel(int(target_ch_id))
                if isinstance(log_ch, discord.TextChannel):
                    embed = discord.Embed(
                        title=f"🔒 Ticket #{ticket['ticket_number']:04d} Closed",
                        color=0xE11D48,
                    )
                    embed.add_field(name="Opener", value=ticket["opener_name"], inline=True)
                    embed.add_field(name="Closed By", value=closer_name, inline=True)
                    embed.add_field(name="Reason", value=reason or "-", inline=False)
                    file = discord.File(io.BytesIO(html_str.encode("utf-8")), filename=f"ticket-{ticket['ticket_number']}.html")
                    await log_ch.send(embed=embed, file=file)

            # DM opener with transcript & rating
            if guild_row.get("dm_rating_enabled", 1) and ticket["opener_id"].isdigit():
                try:
                    opener = guild.get_member(int(ticket["opener_id"])) or await self.fetch_user(int(ticket["opener_id"]))
                    if opener:
                        dm_embed = discord.Embed(
                            title=f"Your ticket #{ticket['ticket_number']:04d} in {guild.name} was closed",
                            description=f"**Reason:** {reason or 'No reason provided'}\n\nPlease rate your support experience below!",
                            color=0xE11D48,
                        )
                        dm_file = discord.File(io.BytesIO(html_str.encode("utf-8")), filename=f"ticket-{ticket['ticket_number']}.html")
                        await opener.send(embed=dm_embed, file=dm_file, view=RatingView(ticket_id))
                except Exception:
                    pass

            # Delete ticket channel
            if ticket["channel_id"] and ticket["channel_id"].isdigit():
                ch = guild.get_channel(int(ticket["channel_id"]))
                if isinstance(ch, discord.TextChannel):
                    try:
                        await ch.send("🔒 Ticket closed. This channel will be deleted in 5 seconds...")
                        await asyncio.sleep(5)
                        await ch.delete(reason=f"Ticket #{ticket['ticket_number']} closed")
                    except Exception:
                        pass
        return True

    async def _build_ticket_panel_payload(self, panel_id: int) -> tuple[discord.Embed | None, discord.ui.View | None, dict[str, Any] | None, str]:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM panels WHERE id = ?", (panel_id,))
            panel = await cur.fetchone()
            if not panel:
                return None, None, None, "Panel not found"
            panel = dict(panel)
            cat_ids = json.loads(panel.get("category_ids_json") or "[]")
            if not cat_ids:
                cur = await conn.execute("SELECT * FROM categories WHERE guild_id = ?", (panel["guild_id"],))
            else:
                placeholders = ",".join("?" for _ in cat_ids)
                cur = await conn.execute(f"SELECT * FROM categories WHERE id IN ({placeholders})", cat_ids)
            cats = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()

        if not cats:
            return None, None, panel, "No categories selected for this panel"

        color_int = int((panel.get("color") or "#e11d48").lstrip("#"), 16)
        embed = discord.Embed(
            title=panel["title"],
            description=panel.get("description") or "Click below to open a support ticket.",
            color=color_int,
        )
        if panel.get("footer"):
            embed.set_footer(text=panel["footer"], icon_url=panel.get("footer_icon_url") or None)
        if panel.get("image_url"):
            embed.set_image(url=panel["image_url"])
        if panel.get("thumbnail_url"):
            embed.set_thumbnail(url=panel["thumbnail_url"])

        view = discord.ui.View(timeout=None)
        if panel.get("style") == "select":
            options = [
                discord.SelectOption(
                    label=c["name"][:100],
                    value=str(c["id"]),
                    description=(c.get("description") or "")[:100] or None,
                    emoji=_parse_emoji(c.get("emoji") or "🎫"),
                )
                for c in cats[:25]
            ]
            view.add_item(discord.ui.Select(placeholder="Select a ticket category...", options=options, custom_id=f"2002_panel_select:{panel_id}"))
        else:
            for c in cats[:25]:
                view.add_item(
                    discord.ui.Button(
                        label=c["name"][:80],
                        emoji=_parse_emoji(c.get("emoji") or "🎫"),
                        style=discord.ButtonStyle.danger,
                        custom_id=f"2002_panel_cat:{c['id']}",
                    )
                )
        return embed, view, panel, ""

    async def send_panel_to_channel(self, panel_id: int, channel_id: str) -> tuple[bool, str]:
        embed, view, _, err = await self._build_ticket_panel_payload(panel_id)
        if not embed or not view:
            return False, err
        if not channel_id.isdigit():
            return False, "Invalid channel ID"
        channel = self.get_channel(int(channel_id)) or await self.fetch_channel(int(channel_id))
        if not hasattr(channel, "send"):
            return False, "Bot cannot find that text channel (make sure the bot is online & in the server)"
        msg = await channel.send(embed=embed, view=view)
        conn = await db.get_db()
        try:
            await conn.execute("UPDATE panels SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, str(msg.id), panel_id))
            await conn.commit()
        finally:
            await conn.close()
        return True, str(msg.id)

    async def refresh_ticket_panel(self, panel_id: int) -> tuple[bool, str]:
        embed, view, panel, err = await self._build_ticket_panel_payload(panel_id)
        if not embed or not view or not panel:
            return False, err
        ch_id = str(panel.get("channel_id") or "")
        msg_id = str(panel.get("message_id") or "")
        if not ch_id.isdigit() or not msg_id.isdigit():
            return False, "แผงนี้ยังไม่เคยส่งเข้า Discord"
        try:
            ch = self.get_channel(int(ch_id)) or await self.fetch_channel(int(ch_id))
            target_msg = await ch.fetch_message(int(msg_id))
            await target_msg.edit(embed=embed, view=view)
            return True, msg_id
        except Exception as exc:
            return False, str(exc)

    async def send_staff_reply_from_web(self, ticket_id: int, staff_id: str, staff_name: str, content: str) -> tuple[bool, str]:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
            ticket = await cur.fetchone()
            if not ticket or ticket["status"] != "open":
                return False, "Ticket is not open"
            ticket = dict(ticket)
            now = int(time.time())
            await conn.execute(
                """INSERT INTO messages (ticket_id, author_id, author_name, is_staff, is_bot, content, created_at)
                   VALUES (?, ?, ?, 1, 0, ?, ?)""",
                (ticket_id, staff_id, f"{staff_name} (Web)", content, now),
            )
            first_reply_sql = f", first_staff_reply_at = {now}" if not ticket["first_staff_reply_at"] else ""
            await conn.execute(
                f"UPDATE tickets SET last_activity_at = ?, message_count = message_count + 1{first_reply_sql} WHERE id = ?",
                (now, ticket_id),
            )
            await conn.commit()
        finally:
            await conn.close()

        if ticket["channel_id"] and ticket["channel_id"].isdigit():
            ch = self.get_channel(int(ticket["channel_id"]))
            if isinstance(ch, discord.TextChannel):
                embed = discord.Embed(description=content, color=0xE11D48)
                embed.set_author(name=f"{staff_name} · 2002store Dashboard")
                await ch.send(embed=embed)
        return True, "Sent"

    async def execute_fivem_action(
        self, guild_id: str, ticket_id: Optional[int], staff_id: str, staff_name: str,
        action: str, target_player: str, params: dict[str, Any]
    ) -> tuple[bool, str]:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT fivem_enabled, fivem_endpoint, fivem_secret FROM guilds WHERE guild_id = ?", (guild_id,))
            g = await cur.fetchone()
            if not g or not g["fivem_enabled"] or not g["fivem_endpoint"]:
                return False, "FiveM integration is not enabled or endpoint is missing."
            endpoint = g["fivem_endpoint"].rstrip("/")
            secret = g["fivem_secret"] or ""
        finally:
            await conn.close()

        result_text = ""
        ok = False
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(
                    f"{endpoint}/2002store/action",
                    json={"action": action, "target": target_player, "params": params, "staff": staff_name},
                    headers={"X-2002store-Secret": secret},
                )
                ok = resp.status_code < 400
                result_text = f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            result_text = f"Connection error: {exc}"

        conn = await db.get_db()
        try:
            await conn.execute(
                """INSERT INTO fivem_logs (guild_id, ticket_id, staff_id, staff_name, action, target_player, params_json, result, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (guild_id, ticket_id, staff_id, staff_name, action, target_player, json.dumps(params), result_text, int(time.time())),
            )
            await conn.commit()
        finally:
            await conn.close()
        return ok, result_text

    @tasks.loop(minutes=5)
    async def auto_close_loop(self) -> None:
        now = int(time.time())
        conn = await db.get_db()
        try:
            cur = await conn.execute(
                """SELECT t.id, t.last_activity_at, g.auto_close_hours
                   FROM tickets t JOIN guilds g ON t.guild_id = g.guild_id
                   WHERE t.status = 'open' AND g.auto_close_hours > 0"""
            )
            rows = await cur.fetchall()
        finally:
            await conn.close()

        for r in rows:
            if now - r["last_activity_at"] >= r["auto_close_hours"] * 3600:
                await self.close_ticket(r["id"], "system", "2002store Auto-Close", "Auto-closed due to inactivity")

    @auto_close_loop.before_loop
    async def _wait_ready(self) -> None:
        await self.wait_until_ready()

    def _build_media_payload(self, title: str, message: str, media_url: str, footer_text: str) -> tuple[str | None, discord.Embed | None, discord.File | None]:
        media = (media_url or "").strip()
        msg_text = (message or "").strip()
        title_text = (title or "").strip()
        local_file: discord.File | None = None
        is_image_file = False

        if media.startswith("local:"):
            fpath = config.UPLOAD_DIR / media.replace("local:", "", 1)
            if fpath.exists() and fpath.is_file():
                local_file = discord.File(str(fpath), filename=fpath.name)
                is_image_file = fpath.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp")

        clean_media = media.lower().split("?")[0]
        is_video = any(clean_media.endswith(ext) for ext in (".mp4", ".mkv", ".mov", ".avi", ".webm"))

        if title_text:
            embed = discord.Embed(title=title_text, description=(msg_text or None), color=0xE5E5E5)
            if local_file and is_image_file:
                embed.set_image(url=f"attachment://{local_file.filename}")
            elif media and not local_file and not is_video and not media.startswith("local:"):
                embed.set_image(url=media)
            embed.set_footer(text=footer_text)
            content_out = media if (is_video and not local_file and not media.startswith("local:")) else None
            return content_out, embed, local_file

        if media and not local_file and not is_video and not media.startswith("local:"):
            embed = discord.Embed(description=(msg_text or None), color=0xE5E5E5)
            embed.set_image(url=media)
            return None, embed, None

        content_parts = [p for p in (msg_text, media if (is_video and not local_file and not media.startswith("local:")) else "") if p]
        content_out = "\n".join(content_parts) if content_parts else None
        return content_out, None, local_file

    async def send_channel_message(self, channel_id: str, title: str, message: str, media_url: str = "", footer_text: str = "2002store") -> discord.Message | None:
        ch_id = str(channel_id or "").strip()
        if not ch_id.isdigit():
            return None
        ch = self.get_channel(int(ch_id))
        if ch is None:
            try:
                ch = await self.fetch_channel(int(ch_id))
            except Exception:
                return None
        if not hasattr(ch, "send"):
            return None
        content_out, embed, local_file = self._build_media_payload(title, message, media_url, footer_text)
        if not content_out and not embed and not local_file:
            return None
        return await ch.send(
            content=content_out,
            embed=embed if embed else discord.utils.MISSING,
            file=local_file if local_file else discord.utils.MISSING,
        )

    async def edit_channel_message(self, channel_id: str, message_id: str, title: str, message: str, media_url: str = "", footer_text: str = "2002store") -> bool:
        ch_id = str(channel_id or "").strip()
        msg_id = str(message_id or "").strip()
        if not ch_id.isdigit() or not msg_id.isdigit():
            return False
        ch = self.get_channel(int(ch_id))
        if ch is None:
            try:
                ch = await self.fetch_channel(int(ch_id))
            except Exception:
                return False
        if not hasattr(ch, "fetch_message"):
            return False
        target_msg = await ch.fetch_message(int(msg_id))
        content_out, embed, local_file = self._build_media_payload(title, message, media_url, footer_text)
        if not content_out and not embed and not local_file:
            return False
        await target_msg.edit(
            content=content_out,
            embed=embed,
            attachments=[local_file] if local_file else [],
        )
        return True

    async def send_auto_message_row(self, row: dict[str, Any]) -> bool:
        sent_msg = await self.send_channel_message(
            str(row.get("channel_id") or ""),
            str(row.get("title") or ""),
            str(row.get("message") or ""),
            str(row.get("media_url") or ""),
            "2002store Auto-Broadcast",
        )
        if not sent_msg:
            return False
        conn = await db.get_db()
        try:
            await conn.execute(
                "UPDATE auto_messages SET last_sent_at = ?, last_message_id = ? WHERE id = ?",
                (int(time.time()), str(sent_msg.id), row["id"]),
            )
            await conn.commit()
        finally:
            await conn.close()
        return True

    async def send_dm_by_roles(self, guild_id: str, role_ids: list[str], title: str, message: str, media_url: str = "") -> dict[str, int]:
        if not str(guild_id).isdigit():
            return {"total": 0, "sent": 0, "failed": 0}
        guild = self.get_guild(int(guild_id))
        if guild is None:
            guild = await self.fetch_guild(int(guild_id))
        members: list[discord.Member] = []
        if self.intents.members:
            try:
                async for m in guild.fetch_members(limit=None):
                    members.append(m)
            except Exception:
                members = list(guild.members)
        else:
            members = list(guild.members)

        wanted = {str(r).strip() for r in (role_ids or []) if str(r).strip()}
        send_all = (not wanted) or ("everyone" in wanted) or (str(guild.id) in wanted)
        targets: list[discord.Member] = []
        seen: set[int] = set()
        for m in members:
            if m.bot or m.id in seen:
                continue
            if send_all or any(str(r.id) in wanted for r in m.roles):
                seen.add(m.id)
                targets.append(m)

        sent = 0
        failed = 0
        for m in targets:
            content_out, embed, local_file = self._build_media_payload(title, message, media_url, f"2002store DM · {guild.name}")
            if not content_out and not embed and not local_file:
                break
            try:
                await m.send(
                    content=content_out,
                    embed=embed if embed else discord.utils.MISSING,
                    file=local_file if local_file else discord.utils.MISSING,
                )
                sent += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.35)
        return {"total": len(targets), "sent": sent, "failed": failed}

    @tasks.loop(minutes=1)
    async def auto_message_loop(self) -> None:
        now = int(time.time())
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM auto_messages WHERE enabled = 1")
            rows = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()

        for r in rows:
            interval_sec = max(1, int(r.get("interval_minutes") or 20)) * 60
            if now - int(r.get("last_sent_at") or 0) >= interval_sec:
                try:
                    await self.send_auto_message_row(r)
                except Exception:
                    pass

    @auto_message_loop.before_loop
    async def _wait_ready_msg(self) -> None:
        await self.wait_until_ready()

    # ---------------- SHARE / หาหาร SYSTEM ----------------
    def _has_any_role(self, member: discord.Member, role_ids: list[str], allow_admin: bool = True) -> bool:
        if allow_admin and member.guild_permissions.administrator:
            return True
        if not role_ids:
            return False
        m_roles = {str(r.id) for r in member.roles}
        return any(rid in m_roles for rid in role_ids)

    def _build_share_room_embed(self, room: dict[str, Any], settings: dict[str, Any]) -> discord.Embed:
        member_ids = json.loads(room.get("member_ids_json") or "[]")
        slots = int(room["slots"])
        count = len(member_ids)
        is_full = room["status"] == "full" or count >= slots
        if room["status"] == "closed":
            status_val = "🔒 ปิดห้องแล้ว"
            color = 0x52525B
        elif is_full:
            ch_ref = f"<#{room['ticket_channel_id']}>" if room.get("ticket_channel_id") else "สร้าง Ticket แล้ว"
            status_val = f"✅ ครบแล้ว\n{ch_ref}"
            color = 0x22C55E
        else:
            status_val = "⏳ รอคนเพิ่ม"
            color = 0x2B2D31

        slot_lines = []
        for idx in range(slots):
            num = f"{idx + 1:02d}"
            if idx < count:
                slot_lines.append(f"> `{num}` 🟢 <@{member_ids[idx]}>")
            else:
                slot_lines.append(f"> `{num}` ⚪ ว่าง — กดปุ่มเข้าร่วมด้านล่าง")

        price_lines = [f"**฿{room['price']} / คน**"]
        if room.get("old_price"):
            price_lines.append(f"(เดิม ~~฿{room['old_price']}~~) 🔥")
        if room.get("normal_price"):
            price_lines.append(f"(ปกติ ~~฿{room['normal_price']}~~)")

        boxes = "■" * count + "□" * max(slots - count, 0)
        author_text = settings.get("panel_title") or "ระบบหารสินค้าอัตโนมัติ"

        embed = discord.Embed(title=f"✦ {room['item_name']}", color=color)
        embed.set_author(name=author_text)
        embed.add_field(name="รายชื่อผู้ร่วมหาร", value="\n".join(slot_lines), inline=False)
        embed.add_field(name="ราคาหาร", value="\n".join(price_lines), inline=True)
        embed.add_field(name="จำนวนคน", value=f"`{count} / {slots}` {boxes}", inline=True)
        embed.add_field(name="สถานะ", value=status_val, inline=True)

        banner = room.get("banner_url") or settings.get("banner_url")
        if banner:
            embed.set_image(url=banner)

        footer_tpl = settings.get("footer_text") or "ครบ {max} คนระบบสร้างห้อง Ticket ชำระเงินอัตโนมัติ"
        embed.set_footer(
            text=footer_tpl.replace("{max}", str(slots)),
            icon_url=settings.get("footer_icon_url") or None,
        )
        return embed

    def _build_share_room_view(self, room_id: int, room: dict[str, Any] | None = None, disabled: bool = False) -> discord.ui.View:
        count = 0
        slots = 2
        if room:
            count = len(json.loads(room.get("member_ids_json") or "[]"))
            slots = int(room.get("slots") or 2)
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(
            label=f"✦ เข้าร่วมหาร ({count}/{slots})",
            style=discord.ButtonStyle.success,
            custom_id=f"2002_share_join:{room_id}",
            disabled=disabled or (count >= slots),
        ))
        view.add_item(discord.ui.Button(
            label="↩ ออกจากคิว",
            style=discord.ButtonStyle.secondary,
            custom_id=f"2002_share_leave:{room_id}",
            disabled=disabled,
        ))
        view.add_item(discord.ui.Button(
            label="🔒 ปิดห้อง (Admin)",
            style=discord.ButtonStyle.danger,
            custom_id=f"2002_share_close:{room_id}",
            disabled=disabled,
        ))
        return view

    async def _build_share_main_payload(self, guild_id: str, fallback_mention: str = "") -> tuple[discord.Embed, discord.ui.View, dict[str, Any]]:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (guild_id,))
            s_row = await cur.fetchone()
            settings = dict(s_row) if s_row else {}
            cur = await conn.execute("SELECT * FROM share_items WHERE guild_id = ? ORDER BY id ASC", (guild_id,))
            items = [dict(r) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT COUNT(*) AS c FROM share_rooms WHERE guild_id = ? AND status = 'waiting'", (guild_id,))
            waiting_cnt = (await cur.fetchone())["c"]
        finally:
            await conn.close()

        items_text = "\n".join(
            f"» **{it['name']}**\n┆ หาร {it['slots']} คน · **฿{it['price']}/คน**"
            for it in items
        ) or "ยังไม่มีรายการหาร"

        waiting_ch_ref = f"<#{settings['waiting_channel_id']}>" if settings.get("waiting_channel_id") else fallback_mention
        desc = (
            f"{settings.get('panel_title') or '↷︰ หาหารเซ็ตติ้ง ₊˚⊹'}\n"
            f"{settings.get('panel_desc') or '┆ กดปุ่มด้านล่างเพื่อเปิดหรือเข้าร่วมหาร'}\n\n"
            f"{items_text}\n\n"
            f"ห้องที่รออยู่ `{waiting_cnt}` ห้อง · {waiting_ch_ref}"
        )
        p_color = int((settings.get("panel_color") or "#18181b").lstrip("#"), 16)
        embed = discord.Embed(description=desc, color=p_color)
        if settings.get("banner_url"):
            embed.set_image(url=settings["banner_url"])
        if settings.get("footer_text"):
            embed.set_footer(text=settings["footer_text"], icon_url=settings.get("footer_icon_url") or None)

        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(
            label=(settings.get("btn_join_text") or "หาหาร / เข้าร่วม")[:80],
            emoji=_parse_emoji(settings.get("btn_join_emoji") or "🤝"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"2002_share_open:{guild_id}",
        ))
        view.add_item(discord.ui.Button(
            label=(settings.get("btn_waiting_text") or "ห้องที่รออยู่")[:80],
            emoji=_parse_emoji(settings.get("btn_waiting_emoji") or "📋"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"2002_share_waiting:{guild_id}",
        ))
        return embed, view, settings

    async def send_share_panel(self, guild_id: str, channel_id: str) -> tuple[bool, str]:
        if not channel_id.isdigit():
            return False, "Invalid channel ID"
        ch = self.get_channel(int(channel_id)) or await self.fetch_channel(int(channel_id))
        if not hasattr(ch, "send"):
            return False, "Bot cannot find that text channel"
        embed, view, _ = await self._build_share_main_payload(guild_id, getattr(ch, "mention", ""))
        msg = await ch.send(embed=embed, view=view)
        conn = await db.get_db()
        try:
            await conn.execute(
                """INSERT INTO share_settings (guild_id, panel_channel_id, panel_message_id)
                   VALUES (?, ?, ?)
                   ON CONFLICT(guild_id) DO UPDATE SET panel_channel_id=excluded.panel_channel_id, panel_message_id=excluded.panel_message_id""",
                (guild_id, str(channel_id), str(msg.id)),
            )
            await conn.commit()
        finally:
            await conn.close()
        return True, str(msg.id)

    async def refresh_share_panel(self, guild_id: str) -> tuple[bool, str]:
        embed, view, settings = await self._build_share_main_payload(guild_id)
        ch_id = str(settings.get("panel_channel_id") or "")
        msg_id = str(settings.get("panel_message_id") or "")
        if not ch_id.isdigit() or not msg_id.isdigit():
            return False, "ยังไม่มีแผงที่ส่งไว้ใน Discord (กรุณากดส่งแผงเข้าห้องก่อน 1 ครั้ง)"
        try:
            ch = self.get_channel(int(ch_id)) or await self.fetch_channel(int(ch_id))
            target_msg = await ch.fetch_message(int(msg_id))
            await target_msg.edit(embed=embed, view=view)
            return True, msg_id
        except Exception as exc:
            return False, str(exc)

    async def _build_review_picker(self, guild: discord.Guild, guild_id: str) -> tuple[discord.ui.View | None, str | None]:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM review_settings WHERE guild_id = ?", (guild_id,))
            r_row = await cur.fetchone()
            cfg = dict(r_row) if r_row else {}
        finally:
            await conn.close()

        raw_ids = json.loads(cfg.get("product_channel_ids_json") or "[]")
        product_opts: list[discord.SelectOption] = []
        for cid in raw_ids[:25]:
            if not str(cid).isdigit():
                continue
            ch = guild.get_channel(int(cid))
            if ch is None:
                try:
                    ch = await guild.fetch_channel(int(cid))
                except Exception:
                    ch = None
            if ch is not None:
                prefix = "💬 " if isinstance(ch, discord.ForumChannel) else "# "
                product_opts.append(discord.SelectOption(label=f"{prefix}{ch.name}"[:100], value=str(ch.id)))

        if not product_opts:
            return None, "⚠️ ยังไม่ได้ตั้งค่ารายการช่องสินค้าในหน้าเว็บ (ไปที่แท็บ **ระบบรีวิว** แล้วติ๊กเลือกเฉพาะช่อง/ฟอรั่มที่ต้องการ)"

        bot_ref = self
        user_states: dict[int, dict[str, Any]] = {}

        def _get_state(uid: int) -> dict[str, Any]:
            if uid not in user_states:
                user_states[uid] = {"stars": 5, "product_ch_id": None}
            return user_states[uid]

        class ReviewTextModal(discord.ui.Modal, title="เขียนข้อความรีวิว"):
            review_msg = discord.ui.TextInput(
                label="ข้อความรีวิวของคุณ",
                placeholder="เช่น ลั่นๆเลย ส่งไว บริการดีมากครับ",
                style=discord.TextStyle.paragraph,
                required=True,
                max_length=500,
            )

            async def on_submit(self, modal_inter: discord.Interaction) -> None:
                await modal_inter.response.defer(ephemeral=True)
                st = _get_state(modal_inter.user.id)
                stars = st["stars"]
                prod_id = st["product_ch_id"]
                prefix_em = (cfg.get("prefix_emoji") or "✨").strip()
                star_em = (cfg.get("star_emoji") or "⭐").strip()
                stars_line = (star_em * stars) if len(star_em) <= 4 else (" ".join([star_em] * stars))
                tag_txt = (cfg.get("tag_text") or "").strip()

                lines = [
                    f"• {prefix_em} **`{self.review_msg.value.strip()}`**",
                    f"{stars_line} ({stars}/5) • รีวิวโดย {modal_inter.user.mention}",
                    f"สินค้าที่ซื้อ : <#{prod_id}>",
                ]
                if tag_txt:
                    lines.append(f"Tags : {tag_txt}")
                out_text = "\n".join(lines)

                target_ch_id = str(cfg.get("review_channel_id") or "").strip()
                dest_ch = None
                if target_ch_id.isdigit():
                    dest_ch = bot_ref.get_channel(int(target_ch_id))
                    if dest_ch is None:
                        try:
                            dest_ch = await bot_ref.fetch_channel(int(target_ch_id))
                        except Exception:
                            dest_ch = None
                if dest_ch is None or not hasattr(dest_ch, "send"):
                    dest_ch = modal_inter.channel

                try:
                    await dest_ch.send(out_text)
                    await modal_inter.followup.send(f"✅ ส่งรีวิวของคุณเรียบร้อยแล้วที่ {dest_ch.mention}!", ephemeral=True)
                except Exception as exc:
                    await modal_inter.followup.send(f"⚠️ ส่งรีวิวไม่สำเร็จ: {exc}", ephemeral=True)

        class ReviewPickerView(discord.ui.View):
            def __init__(self) -> None:
                super().__init__(timeout=300)
                star_sel = discord.ui.Select(
                    placeholder="เลือกคะแนนดาว (ค่าเริ่มต้น 5/5)",
                    options=[
                        discord.SelectOption(label="⭐⭐⭐⭐⭐ (5/5) ดีมาก", value="5", default=True),
                        discord.SelectOption(label="⭐⭐⭐⭐ (4/5) ดี", value="4"),
                        discord.SelectOption(label="⭐⭐⭐ (3/5) ปานกลาง", value="3"),
                        discord.SelectOption(label="⭐⭐ (2/5) พอใช้", value="2"),
                        discord.SelectOption(label="⭐ (1/5) ควรปรับปรุง", value="1"),
                    ],
                )
                star_sel.callback = self._on_star
                self.add_item(star_sel)

                prod_sel = discord.ui.Select(
                    placeholder="เลือกสินค้าที่ซื้อ (ช่อง / ฟอรั่ม)",
                    options=product_opts[:25],
                )
                prod_sel.callback = self._on_prod
                self.add_item(prod_sel)

                self.write_btn = discord.ui.Button(
                    label="พิมพ์ข้อความรีวิว (เลือกสินค้าก่อน)",
                    emoji=_parse_emoji(cfg.get("write_btn_emoji") or "✍️"),
                    style=discord.ButtonStyle.primary,
                    disabled=True,
                )
                self.write_btn.callback = self._on_write
                self.add_item(self.write_btn)

            async def _on_star(self, sel_inter: discord.Interaction) -> None:
                _get_state(sel_inter.user.id)["stars"] = int(sel_inter.data["values"][0])
                await sel_inter.response.defer()

            async def _on_prod(self, sel_inter: discord.Interaction) -> None:
                _get_state(sel_inter.user.id)["product_ch_id"] = str(sel_inter.data["values"][0])
                self.write_btn.disabled = False
                self.write_btn.label = "พิมพ์ข้อความรีวิว"
                await sel_inter.response.edit_message(view=self)

            async def _on_write(self, btn_inter: discord.Interaction) -> None:
                st = _get_state(btn_inter.user.id)
                if not st.get("product_ch_id"):
                    await btn_inter.response.send_message("⚠️ กรุณาเลือก **สินค้าที่ซื้อ** ด้านบนก่อนพิมพ์ข้อความรีวิวครับ!", ephemeral=True)
                    return
                await btn_inter.response.send_modal(ReviewTextModal())

        return ReviewPickerView(), None

    async def send_review_prompt_to_channel(self, guild_id: str, ch: Any) -> discord.Message:
        guild = getattr(ch, "guild", None)
        if guild is not None:
            view, err = await self._build_review_picker(guild, guild_id)
            if view is not None:
                embed = discord.Embed(
                    title="⭐ เขียนรีวิวสินค้า & บริการ",
                    description="1. เลือกคะแนนดาว\n2. เลือกสินค้าที่ซื้อ\n3. กดปุ่ม **พิมพ์ข้อความรีวิว** ได้เลยครับ!",
                    color=0xE5E5E5,
                )
                return await ch.send(embed=embed, view=view)
        return await ch.send(err or "⚠️ กรุณาตั้งค่าช่องสินค้าในแท็บ **ระบบรีวิว** บนหน้าเว็บก่อนครับ")

    async def _build_review_panel_payload(self, guild_id: str) -> tuple[discord.Embed, discord.ui.View, dict[str, Any]]:
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM review_settings WHERE guild_id = ?", (guild_id,))
            r_row = await cur.fetchone()
            cfg = dict(r_row) if r_row else {}
        finally:
            await conn.close()
        embed = discord.Embed(
            title=cfg.get("panel_title") or "⭐ รีวิวสินค้า & บริการ",
            description=cfg.get("panel_desc") or "กดปุ่มด้านล่างเพื่อเลือกดาว เลือกสินค้าที่ซื้อ และพิมพ์ข้อความรีวิวได้เลย!",
            color=0xE5E5E5,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(
            label=(cfg.get("btn_text") or "เขียนรีวิว")[:80],
            emoji=_parse_emoji(cfg.get("btn_emoji") or "⭐"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"2002_review_open:{guild_id}",
        ))
        return embed, view, cfg

    async def send_review_panel(self, guild_id: str, channel_id: str) -> tuple[bool, str]:
        if not channel_id.isdigit():
            return False, "Invalid channel ID"
        ch = self.get_channel(int(channel_id)) or await self.fetch_channel(int(channel_id))
        if not hasattr(ch, "send"):
            return False, "Bot cannot find that channel"
        embed, view, _ = await self._build_review_panel_payload(guild_id)
        msg = await ch.send(embed=embed, view=view)
        conn = await db.get_db()
        try:
            await conn.execute(
                """INSERT INTO review_settings (guild_id, panel_channel_id, panel_message_id)
                   VALUES (?, ?, ?)
                   ON CONFLICT(guild_id) DO UPDATE SET panel_channel_id=excluded.panel_channel_id, panel_message_id=excluded.panel_message_id""",
                (guild_id, str(channel_id), str(msg.id)),
            )
            await conn.commit()
        finally:
            await conn.close()
        return True, str(msg.id)

    async def refresh_review_panel(self, guild_id: str) -> tuple[bool, str]:
        embed, view, cfg = await self._build_review_panel_payload(guild_id)
        ch_id = str(cfg.get("panel_channel_id") or "")
        msg_id = str(cfg.get("panel_message_id") or "")
        if not ch_id.isdigit() or not msg_id.isdigit():
            return False, "ยังไม่มีแผงรีวิวที่ส่งไว้ใน Discord (กรุณากดส่งกล่องปุ่มรีวิวเข้า Discord ก่อน 1 ครั้ง)"
        try:
            ch = self.get_channel(int(ch_id)) or await self.fetch_channel(int(ch_id))
            target_msg = await ch.fetch_message(int(msg_id))
            await target_msg.edit(embed=embed, view=view)
            return True, msg_id
        except Exception as exc:
            return False, str(exc)

    async def handle_review_open(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        view, err = await self._build_review_picker(interaction.guild, str(interaction.guild_id))
        if view is None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await interaction.response.send_message(
            "⭐ **เลือกดาวและสินค้าที่ซื้อ แล้วกด `พิมพ์ข้อความรีวิว` ได้เลยครับ:**",
            view=view,
            ephemeral=True,
        )

    async def handle_share_open(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        gid = str(interaction.guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (gid,))
            s_row = await cur.fetchone()
            settings = dict(s_row) if s_row else {}
            allowed = json.loads(settings.get("allowed_role_ids_json") or "[]")
            if allowed and not self._has_any_role(interaction.user, allowed):
                await interaction.response.send_message("⛔ เฉพาะยศที่ตั้งไว้เท่านั้นที่กดหาหารได้ครับ", ephemeral=True)
                return
            cur = await conn.execute("SELECT * FROM share_items WHERE guild_id = ? ORDER BY id ASC", (gid,))
            items = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()

        if not items:
            await interaction.response.send_message("ยังไม่มีรายการหารในเซิร์ฟเวอร์นี้", ephemeral=True)
            return

        options = [
            discord.SelectOption(
                label=it["name"][:100],
                value=str(it["id"]),
                description=f"หาร {it['slots']} คน · ฿{it['price']}/คน"[:100],
            )
            for it in items[:25]
        ]
        view = discord.ui.View(timeout=120)
        view.add_item(discord.ui.Select(placeholder="เลือกรายการหารด้านล่าง...", options=options, custom_id=f"2002_share_pick:{gid}"))
        await interaction.response.send_message("เลือกรายการหารด้านล่าง:", view=view, ephemeral=True)

    async def handle_share_waiting(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_rooms WHERE guild_id = ? AND status = 'waiting' ORDER BY id DESC LIMIT 15", (str(interaction.guild_id),))
            rooms = [dict(r) for r in await cur.fetchall()]
        finally:
            await conn.close()
        if not rooms:
            await interaction.response.send_message("ตอนนี้ยังไม่มีห้องที่รอคนหารครับ", ephemeral=True)
            return
        lines = []
        for r in rooms:
            cnt = len(json.loads(r.get("member_ids_json") or "[]"))
            lines.append(f"• **{r['item_name']}** ({cnt}/{r['slots']} คน) — ฿{r['price']}/คน <#{r['channel_id']}>")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    async def handle_share_create_room(self, interaction: discord.Interaction, item_id: int) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        gid = str(interaction.guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_items WHERE id = ? AND guild_id = ?", (item_id, gid))
            item = await cur.fetchone()
            if not item:
                await interaction.response.send_message("ไม่พบรายการหารนี้", ephemeral=True)
                return
            item = dict(item)
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (gid,))
            s_row = await cur.fetchone()
            settings = dict(s_row) if s_row else {}

            target_ch = interaction.channel
            if settings.get("waiting_channel_id") and settings["waiting_channel_id"].isdigit():
                found = interaction.guild.get_channel(int(settings["waiting_channel_id"]))
                if isinstance(found, discord.TextChannel):
                    target_ch = found

            now = int(time.time())
            members = [str(interaction.user.id)]
            cur = await conn.execute(
                """INSERT INTO share_rooms (guild_id, item_id, item_name, slots, price, old_price, normal_price, banner_url, channel_id, member_ids_json, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?)""",
                (
                    gid,
                    item["id"],
                    item["name"],
                    item["slots"],
                    item["price"],
                    item.get("old_price") or "",
                    item.get("normal_price") or "",
                    item.get("banner_url") or "",
                    str(target_ch.id),
                    json.dumps(members),
                    now,
                ),
            )
            room_id = cur.lastrowid
            await conn.commit()
            cur = await conn.execute("SELECT * FROM share_rooms WHERE id = ?", (room_id,))
            room = dict(await cur.fetchone())
        finally:
            await conn.close()

        embed = self._build_share_room_embed(room, settings)
        msg = await target_ch.send(embed=embed, view=self._build_share_room_view(room_id, room=room))
        conn = await db.get_db()
        try:
            await conn.execute("UPDATE share_rooms SET message_id = ? WHERE id = ?", (str(msg.id), room_id))
            await conn.commit()
        finally:
            await conn.close()
        await interaction.response.send_message(f"✅ เปิดห้องหาหาร **{item['name']}** แล้วที่ {target_ch.mention}", ephemeral=True)

    async def handle_share_join(self, interaction: discord.Interaction, room_id: int) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        gid = str(interaction.guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (gid,))
            s_row = await cur.fetchone()
            settings = dict(s_row) if s_row else {}
            allowed = json.loads(settings.get("allowed_role_ids_json") or "[]")
            if allowed and not self._has_any_role(interaction.user, allowed):
                await interaction.response.send_message("⛔ เฉพาะยศที่ตั้งไว้เท่านั้นที่กดเข้าร่วมได้ครับ", ephemeral=True)
                return

            cur = await conn.execute("SELECT * FROM share_rooms WHERE id = ?", (room_id,))
            room = await cur.fetchone()
            if not room or room["status"] != "waiting":
                await interaction.response.send_message("ห้องนี้ครบคนหรือปิดไปแล้วครับ", ephemeral=True)
                return
            room = dict(room)
            members = json.loads(room.get("member_ids_json") or "[]")
            uid = str(interaction.user.id)
            if uid in members:
                await interaction.response.send_message("คุณอยู่ในห้องนี้แล้วครับ", ephemeral=True)
                return
            members.append(uid)
            is_full = len(members) >= int(room["slots"])
            new_status = "full" if is_full else "waiting"
            ticket_ch_id = ""

            if is_full:
                overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
                    interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    interaction.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
                }
                for m_id in members:
                    try:
                        mem = interaction.guild.get_member(int(m_id)) or await interaction.guild.fetch_member(int(m_id))
                        if mem:
                            overwrites[mem] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True)
                    except Exception:
                        pass
                for rid in json.loads(settings.get("admin_role_ids_json") or "[]"):
                    role = interaction.guild.get_role(int(rid))
                    if role:
                        overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True)
                await conn.execute("UPDATE guilds SET ticket_counter = ticket_counter + 1 WHERE guild_id = ?", (gid,))
                cur = await conn.execute("SELECT ticket_counter FROM guilds WHERE guild_id = ?", (gid,))
                t_num = (await cur.fetchone())["ticket_counter"]
                raw_t_name = settings.get("ticket_naming") or "share-{num}"
                t_ch_name = raw_t_name.replace("{num}", f"{t_num:04d}").replace("{item}", room["item_name"].lower().replace(" ", "-")[:18])[:95]
                parent = interaction.guild.get_channel(int(settings["ticket_category_id"])) if settings.get("ticket_category_id", "").isdigit() else None
                t_ch = await interaction.guild.create_text_channel(
                    name=t_ch_name,
                    category=parent if isinstance(parent, discord.CategoryChannel) else None,
                    overwrites=overwrites,
                )
                ticket_ch_id = str(t_ch.id)
                now_ts = int(time.time())
                await conn.execute(
                    """INSERT INTO tickets (guild_id, ticket_number, channel_id, opener_id, opener_name, subject, added_user_ids_json, status, created_at, last_activity_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)""",
                    (gid, t_num, ticket_ch_id, str(interaction.user.id), interaction.user.display_name, f"หาหาร: {room['item_name']}", json.dumps(members), now_ts, now_ts),
                )
                mentions = " ".join(f"<@{m}>" for m in members)
                raw_welcome = settings.get("welcome_message") or "สวัสดี {users} ห้องหาร **{item}** ({slots} คน · ฿{price}/คน) ครบคนแล้ว ทีมงานจะเข้ามาดูแลต่อครับ!"
                welcome_desc = (
                    raw_welcome.replace("{users}", mentions)
                    .replace("{item}", str(room["item_name"]))
                    .replace("{slots}", str(room["slots"]))
                    .replace("{price}", str(room["price"]))
                    .replace("{ticket_num}", f"{t_num:04d}")
                    .replace("{server}", interaction.guild.name)
                )
                await t_ch.send(
                    content=mentions,
                    embed=discord.Embed(
                        title=f"🤝 ห้องหารครบแล้ว · {room['item_name']} (#{t_num:04d})",
                        description=welcome_desc,
                        color=0x22C55E,
                    ),
                    view=TicketControlView(self),
                )

            await conn.execute(
                "UPDATE share_rooms SET member_ids_json = ?, status = ?, ticket_channel_id = ? WHERE id = ?",
                (json.dumps(members), new_status, ticket_ch_id, room_id),
            )
            await conn.commit()
            room["member_ids_json"] = json.dumps(members)
            room["status"] = new_status
            room["ticket_channel_id"] = ticket_ch_id
        finally:
            await conn.close()

        await interaction.response.edit_message(embed=self._build_share_room_embed(room, settings), view=self._build_share_room_view(room_id, room=room, disabled=is_full))

    async def handle_share_leave(self, interaction: discord.Interaction, room_id: int) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        gid = str(interaction.guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (gid,))
            s_row = await cur.fetchone()
            settings = dict(s_row) if s_row else {}
            allowed = json.loads(settings.get("allowed_role_ids_json") or "[]")
            if allowed and not self._has_any_role(interaction.user, allowed):
                await interaction.response.send_message("⛔ เฉพาะยศที่ตั้งไว้เท่านั้นที่กดออกได้ครับ", ephemeral=True)
                return

            cur = await conn.execute("SELECT * FROM share_rooms WHERE id = ?", (room_id,))
            room = await cur.fetchone()
            if not room or room["status"] != "waiting":
                await interaction.response.send_message("ไม่สามารถออกจากห้องนี้ได้แล้วครับ", ephemeral=True)
                return
            room = dict(room)
            members = json.loads(room.get("member_ids_json") or "[]")
            uid = str(interaction.user.id)
            if uid not in members:
                await interaction.response.send_message("คุณไม่ได้อยู่ในห้องนี้ครับ", ephemeral=True)
                return
            members.remove(uid)
            await conn.execute("UPDATE share_rooms SET member_ids_json = ? WHERE id = ?", (json.dumps(members), room_id))
            await conn.commit()
            room["member_ids_json"] = json.dumps(members)
        finally:
            await conn.close()

        await interaction.response.edit_message(embed=self._build_share_room_embed(room, settings), view=self._build_share_room_view(room_id, room=room))

    async def handle_share_close(self, interaction: discord.Interaction, room_id: int) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        gid = str(interaction.guild_id)
        conn = await db.get_db()
        try:
            cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (gid,))
            s_row = await cur.fetchone()
            settings = dict(s_row) if s_row else {}
            admin_roles = json.loads(settings.get("admin_role_ids_json") or "[]")
            if not self._has_any_role(interaction.user, admin_roles, allow_admin=True):
                await interaction.response.send_message("🔒 เฉพาะยศสูงสุดที่ตั้งไว้ (หรือแอดมิน) เท่านั้นที่กดปิดห้องได้ครับ", ephemeral=True)
                return

            cur = await conn.execute("SELECT * FROM share_rooms WHERE id = ?", (room_id,))
            room = await cur.fetchone()
            if not room:
                await interaction.response.send_message("ไม่พบห้องนี้", ephemeral=True)
                return
            room = dict(room)
            await conn.execute("UPDATE share_rooms SET status = 'closed' WHERE id = ?", (room_id,))
            await conn.commit()
            room["status"] = "closed"
        finally:
            await conn.close()

        await interaction.response.edit_message(embed=self._build_share_room_embed(room, settings), view=self._build_share_room_view(room_id, room=room, disabled=True))

    async def _register_commands(self) -> None:
        bot = self

        @bot.tree.command(name="close", description="Close the current ticket")
        async def cmd_close(interaction: discord.Interaction, reason: str = "Resolved") -> None:
            conn = await db.get_db()
            try:
                cur = await conn.execute("SELECT id FROM tickets WHERE channel_id = ? AND status = 'open'", (str(interaction.channel_id),))
                row = await cur.fetchone()
            finally:
                await conn.close()
            if not row:
                await interaction.response.send_message("This channel is not an open ticket.", ephemeral=True)
                return
            await interaction.response.send_message("🔒 Closing ticket...", ephemeral=True)
            await bot.close_ticket(row["id"], str(interaction.user.id), interaction.user.display_name, reason)

        @bot.tree.command(name="add", description="Add a user to this ticket")
        async def cmd_add(interaction: discord.Interaction, member: discord.Member) -> None:
            if isinstance(interaction.channel, discord.TextChannel):
                await interaction.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
                await interaction.response.send_message(f"✅ Added {member.mention} to the ticket.")

        @bot.tree.command(name="remove", description="Remove a user from this ticket")
        async def cmd_remove(interaction: discord.Interaction, member: discord.Member) -> None:
            if isinstance(interaction.channel, discord.TextChannel):
                await interaction.channel.set_permissions(member, overwrite=None)
                await interaction.response.send_message(f"🚫 Removed {member.mention} from the ticket.")

        @bot.tree.command(name="transfer", description="Transfer this ticket to another staff member")
        async def cmd_transfer(interaction: discord.Interaction, member: discord.Member) -> None:
            conn = await db.get_db()
            try:
                cur = await conn.execute("SELECT id FROM tickets WHERE channel_id = ? AND status = 'open'", (str(interaction.channel_id),))
                row = await cur.fetchone()
                if not row:
                    await interaction.response.send_message("Not an open ticket.", ephemeral=True)
                    return
                await conn.execute("UPDATE tickets SET claimer_id = ?, claimer_name = ? WHERE id = ?", (str(member.id), member.display_name, row["id"]))
                await conn.commit()
            finally:
                await conn.close()
            await interaction.response.send_message(f"🔁 Ticket transferred to {member.mention}.")

        @bot.tree.command(name="tag", description="Send a saved reply tag with automatic variables")
        async def cmd_tag(interaction: discord.Interaction, name: str) -> None:
            if not interaction.guild:
                return
            conn = await db.get_db()
            try:
                cur = await conn.execute("SELECT content, media_url FROM tags WHERE guild_id = ? AND lower(name) = lower(?)", (str(interaction.guild_id), name))
                tag = await cur.fetchone()
                cur = await conn.execute("SELECT ticket_number, claimer_name FROM tickets WHERE channel_id = ?", (str(interaction.channel_id),))
                t = await cur.fetchone()
            finally:
                await conn.close()
            if not tag:
                await interaction.response.send_message(f"❌ Tag `{name}` not found.", ephemeral=True)
                return
            tag_d = dict(tag)
            text = _format_vars(
                tag_d.get("content") or "",
                user=interaction.user,
                ticket_num=t["ticket_number"] if t else 0,
                server_name=interaction.guild.name,
                claimer_name=t["claimer_name"] if t else "",
            )
            content_out, embed, local_file = self._build_media_payload("", text, tag_d.get("media_url") or "", "")
            await interaction.response.send_message(
                content=content_out,
                embed=embed if embed else discord.utils.MISSING,
                file=local_file if local_file else discord.utils.MISSING,
            )

        @bot.tree.command(name="rename", description="Rename the current ticket channel")
        async def cmd_rename(interaction: discord.Interaction, new_name: str) -> None:
            if not isinstance(interaction.channel, discord.TextChannel):
                return
            await interaction.channel.edit(name=new_name[:95])
            await interaction.response.send_message(f"✏️ Ticket channel renamed to `{new_name[:95]}`.")

        @bot.tree.command(name="panel", description="Send a saved 2002store ticket panel to this channel")
        @app_commands.checks.has_permissions(manage_guild=True)
        async def cmd_panel(interaction: discord.Interaction, panel_id: int, channel: Optional[discord.TextChannel] = None) -> None:
            target = channel or interaction.channel
            if not isinstance(target, discord.TextChannel):
                await interaction.response.send_message("Please select a text channel.", ephemeral=True)
                return
            ok, msg = await bot.send_panel_to_channel(panel_id, str(target.id))
            if ok:
                await interaction.response.send_message(f"✅ Panel #{panel_id} sent to {target.mention}!", ephemeral=True)
            else:
                await interaction.response.send_message(f"❌ {msg}", ephemeral=True)

        @bot.tree.command(name="blacklist", description="Block a user from opening tickets")
        @app_commands.checks.has_permissions(manage_channels=True)
        async def cmd_blacklist(interaction: discord.Interaction, member: discord.Member, reason: str = "Violation of support rules") -> None:
            if not interaction.guild:
                return
            conn = await db.get_db()
            try:
                await conn.execute(
                    """INSERT INTO blacklist (guild_id, user_id, username, reason, added_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(guild_id, user_id) DO UPDATE SET reason = excluded.reason""",
                    (str(interaction.guild_id), str(member.id), member.display_name, reason, interaction.user.display_name, int(time.time())),
                )
                await conn.commit()
            finally:
                await conn.close()
            await interaction.response.send_message(f"🛡️ {member.mention} has been blacklisted (`{reason}`).")

        @bot.tree.command(name="unblacklist", description="Remove a user from the ticket blacklist")
        @app_commands.checks.has_permissions(manage_channels=True)
        async def cmd_unblacklist(interaction: discord.Interaction, member: discord.Member) -> None:
            if not interaction.guild:
                return
            conn = await db.get_db()
            try:
                await conn.execute("DELETE FROM blacklist WHERE guild_id = ? AND user_id = ?", (str(interaction.guild_id), str(member.id)))
                await conn.commit()
            finally:
                await conn.close()
            await interaction.response.send_message(f"✅ {member.mention} has been removed from the blacklist.")

        @bot.tree.command(name="stats", description="Show 2002store ticket statistics for this server")
        async def cmd_stats(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            data = await db.get_guild_analytics(str(interaction.guild_id))
            s = data["summary"]
            embed = discord.Embed(title=f"📊 {interaction.guild.name} · 2002store Stats", color=0xE5E5E5)
            embed.add_field(name="Total Tickets", value=str(s["total"] or 0), inline=True)
            embed.add_field(name="Open Now", value=str(s["open_count"] or 0), inline=True)
            embed.add_field(name="Avg Rating", value=f"{s['avg_rating']:.1f} ★" if s["avg_rating"] else "-", inline=True)
            await interaction.response.send_message(embed=embed)

        @bot.tree.command(name="set-logo", description="Set the bot avatar to the 2002 logo")
        @app_commands.checks.has_permissions(administrator=True)
        async def cmd_set_logo(interaction: discord.Interaction) -> None:
            logo_path = config.BASE_DIR / "web" / "static" / "img" / "2002-logo.jpg"
            if not logo_path.exists():
                await interaction.response.send_message("❌ 2002-logo.jpg not found.", ephemeral=True)
                return
            try:
                await bot.user.edit(avatar=logo_path.read_bytes())
                await interaction.response.send_message("✅ Bot avatar updated to the **2002** logo!", ephemeral=True)
            except Exception as exc:
                await interaction.response.send_message(f"⚠️ Could not update avatar: {exc}", ephemeral=True)

        @bot.tree.command(name="review", description="ส่งกล่องรีวิวให้ลูกค้ารีวิวในห้องนี้")
        async def cmd_review(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            embed, view, _ = await self._build_review_panel_payload(str(interaction.guild_id))
            await interaction.response.send_message(embed=embed, view=view)

        @bot.tree.command(name="fivem", description="Run a FiveM in-game action (revive, teleport, giveitem) from this ticket")
        @app_commands.checks.has_permissions(manage_channels=True)
        async def cmd_fivem(interaction: discord.Interaction, action: str, target_player: str, value: str = "") -> None:
            if not interaction.guild:
                return
            await interaction.response.defer(ephemeral=True)
            conn = await db.get_db()
            try:
                cur = await conn.execute("SELECT id FROM tickets WHERE channel_id = ?", (str(interaction.channel_id),))
                row = await cur.fetchone()
                t_id = row["id"] if row else None
            finally:
                await conn.close()
            ok, res = await bot.execute_fivem_action(
                str(interaction.guild_id),
                t_id,
                str(interaction.user.id),
                interaction.user.display_name,
                action.lower(),
                target_player,
                {"value": value},
            )
            await interaction.followup.send(f"{'✅' if ok else '⚠️'} FiveM `{action}` -> `{target_player}`: {res}", ephemeral=True)

        @bot.tree.command(name="share_add", description="เพิ่มรายการหารใหม่และอัปเดตแผงทันที")
        @app_commands.checks.has_permissions(administrator=True)
        async def cmd_share_add(interaction: discord.Interaction, name: str, slots: int, price: str) -> None:
            if not interaction.guild:
                return
            gid = str(interaction.guild_id)
            conn = await db.get_db()
            try:
                await conn.execute(
                    "INSERT INTO share_items (guild_id, name, slots, price, created_at) VALUES (?, ?, ?, ?, ?)",
                    (gid, name.strip(), max(2, slots), str(price).strip(), int(time.time())),
                )
                await conn.commit()
            finally:
                await conn.close()
            ok, info = await bot.refresh_share_panel(gid)
            await interaction.response.send_message(f"✅ เพิ่มรายการ **{name}** (หาร {max(2, slots)} คน · ฿{price}/คน) แล้ว" + (" และอัปเดตแผงบน Discord เรียบร้อย!" if ok else f" ({info})"), ephemeral=True)

        @bot.tree.command(name="share_edit", description="แก้ไขรายการหารเดิมและอัปเดตแผงทันที")
        @app_commands.checks.has_permissions(administrator=True)
        async def cmd_share_edit(interaction: discord.Interaction, old_name: str, new_name: str, slots: int, price: str) -> None:
            if not interaction.guild:
                return
            gid = str(interaction.guild_id)
            conn = await db.get_db()
            try:
                cur = await conn.execute(
                    "SELECT id FROM share_items WHERE guild_id = ? AND lower(name) = lower(?)",
                    (gid, old_name.strip()),
                )
                row = await cur.fetchone()
                if not row:
                    await interaction.response.send_message(f"❌ ไม่พบรายการ `{old_name}`", ephemeral=True)
                    return
                await conn.execute(
                    "UPDATE share_items SET name = ?, slots = ?, price = ? WHERE id = ? AND guild_id = ?",
                    (new_name.strip(), max(2, slots), str(price).strip(), row["id"], gid),
                )
                await conn.commit()
            finally:
                await conn.close()
            ok, info = await bot.refresh_share_panel(gid)
            await interaction.response.send_message(f"✅ แก้ไข `{old_name}` -> **{new_name}** (หาร {max(2, slots)} คน · ฿{price}/คน) แล้ว" + (" และอัปเดตแผงบน Discord เรียบร้อย!" if ok else f" ({info})"), ephemeral=True)

        @bot.tree.command(name="share_del", description="ลบรายการหารและอัปเดตแผงทันที")
        @app_commands.checks.has_permissions(administrator=True)
        async def cmd_share_del(interaction: discord.Interaction, name: str) -> None:
            if not interaction.guild:
                return
            gid = str(interaction.guild_id)
            conn = await db.get_db()
            try:
                await conn.execute(
                    "DELETE FROM share_items WHERE guild_id = ? AND lower(name) = lower(?)",
                    (gid, name.strip()),
                )
                await conn.commit()
            finally:
                await conn.close()
            ok, info = await bot.refresh_share_panel(gid)
            await interaction.response.send_message(f"🗑️ ลบรายการ **{name}** แล้ว" + (" และอัปเดตแผงบน Discord เรียบร้อย!" if ok else f" ({info})"), ephemeral=True)

        @bot.tree.command(name="share_text", description="แก้ไขหัวข้อ/ข้อความ/แบนเนอร์/Footer ของแผงหาหารบน Discord")
        @app_commands.checks.has_permissions(administrator=True)
        async def cmd_share_text(
            interaction: discord.Interaction,
            title: str = "",
            desc: str = "",
            banner_url: str = "",
            footer: str = "",
        ) -> None:
            if not interaction.guild:
                return
            gid = str(interaction.guild_id)
            conn = await db.get_db()
            try:
                cur = await conn.execute("SELECT * FROM share_settings WHERE guild_id = ?", (gid,))
                s_row = await cur.fetchone()
                cur_s = dict(s_row) if s_row else {}
                await conn.execute(
                    """INSERT INTO share_settings (guild_id, panel_title, panel_desc, banner_url, footer_text)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(guild_id) DO UPDATE SET
                         panel_title=excluded.panel_title,
                         panel_desc=excluded.panel_desc,
                         banner_url=excluded.banner_url,
                         footer_text=excluded.footer_text""",
                    (
                        gid,
                        title if title else (cur_s.get("panel_title") or "↷﹕หาหารเซ็ตติ้ง ₊˚⊹"),
                        desc.replace("\\n", "\n") if desc else (cur_s.get("panel_desc") or "┆ กดปุ่มด้านล่างเพื่อเปิดหรือเข้าร่วมหาร"),
                        banner_url if banner_url else (cur_s.get("banner_url") or ""),
                        footer if footer else (cur_s.get("footer_text") or "Powered by 2002store"),
                    ),
                )
                await conn.commit()
            finally:
                await conn.close()
            ok, info = await bot.refresh_share_panel(gid)
            await interaction.response.send_message("✅ อัปเดตข้อความแผงหาหารแล้ว" + (" และแก้ไขบน Discord เรียบร้อย!" if ok else f" ({info})"), ephemeral=True)
