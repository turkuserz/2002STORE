import html
import json
from datetime import datetime, timezone, timedelta
from typing import Any

TZ_BANGKOK = timezone(timedelta(hours=7))


def _fmt_ts(ts: int) -> str:
    if not ts:
        return "-"
    dt = datetime.fromtimestamp(ts, tz=TZ_BANGKOK)
    return dt.strftime("%Y-%m-%d %H:%M:%S (UTC+7)")


def render_html_transcript(
    ticket: dict[str, Any],
    guild_name: str,
    category_name: str,
    messages: list[dict[str, Any]],
) -> str:
    form_answers = []
    try:
        form_answers = json.loads(ticket.get("form_answers_json") or "[]")
    except Exception:
        form_answers = []

    form_html = ""
    if form_answers:
        items = "".join(
            f'<div class="meta-item"><span class="meta-label">{html.escape(str(a.get("question", "")))}</span>'
            f'<span class="meta-val">{html.escape(str(a.get("answer", "-")))}</span></div>'
            for a in form_answers
        )
        form_html = f'<div class="form-box"><h3>Form Answers</h3><div class="meta-grid">{items}</div></div>'

    msg_rows = []
    for m in messages:
        avatar = html.escape(m.get("author_avatar") or "https://cdn.discordapp.com/embed/avatars/0.png")
        author = html.escape(m.get("author_name") or "Unknown")
        badge = ""
        if m.get("is_bot"):
            badge = '<span class="badge bot">BOT</span>'
        elif m.get("is_staff"):
            badge = '<span class="badge staff">STAFF</span>'
        ts_str = _fmt_ts(int(m.get("created_at") or 0))
        content = html.escape(m.get("content") or "").replace("\n", "<br>")

        atts_html = ""
        try:
            atts = json.loads(m.get("attachments_json") or "[]")
        except Exception:
            atts = []
        for att in atts:
            url = html.escape(str(att.get("url", "")))
            fname = html.escape(str(att.get("filename", "attachment")))
            if any(fname.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")):
                atts_html += f'<div class="att"><a href="{url}" target="_blank"><img src="{url}" alt="{fname}"></a></div>'
            else:
                atts_html += f'<div class="att"><a class="att-link" href="{url}" target="_blank">📎 {fname}</a></div>'

        msg_rows.append(
            f"""
            <div class="msg">
                <img class="avatar" src="{avatar}" alt="avatar">
                <div class="msg-body">
                    <div class="msg-head">
                        <span class="author">{author}</span>
                        {badge}
                        <span class="time">{ts_str}</span>
                    </div>
                    <div class="content">{content}</div>
                    {atts_html}
                </div>
            </div>
            """
        )

    messages_html = "\n".join(msg_rows) if msg_rows else '<div class="empty">No messages recorded in this ticket.</div>'
    rating_str = f"{'★' * int(ticket.get('rating') or 0)} ({ticket.get('rating')}/5)" if ticket.get("rating") else "Not rated"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Ticket #{ticket.get('ticket_number')} - {html.escape(guild_name)} | 2002store</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #09090b; color: #f4f4f5; }}
  .wrap {{ max-width: 920px; margin: 0 auto; padding: 24px 16px 48px; }}
  .header {{ background: linear-gradient(135deg, #18181b, #1f1215); border: 1px solid #27272a; border-radius: 14px; padding: 20px 24px; margin-bottom: 20px; }}
  .brand {{ color: #e11d48; font-weight: 700; font-size: 13px; letter-spacing: 0.08em; text-transform: uppercase; }}
  h1 {{ margin: 6px 0 14px; font-size: 22px; }}
  .meta-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }}
  .meta-item {{ background: #111114; border: 1px solid #27272a; border-radius: 10px; padding: 10px 12px; }}
  .meta-label {{ display: block; font-size: 11px; color: #a1a1aa; margin-bottom: 4px; text-transform: uppercase; }}
  .meta-val {{ font-size: 14px; font-weight: 600; color: #f4f4f5; word-break: break-word; }}
  .form-box {{ background: #111114; border: 1px solid #27272a; border-radius: 14px; padding: 16px 20px; margin-bottom: 20px; }}
  .form-box h3 {{ margin: 0 0 12px; font-size: 14px; color: #e11d48; text-transform: uppercase; }}
  .chat {{ background: #111114; border: 1px solid #27272a; border-radius: 14px; padding: 12px 0; }}
  .msg {{ display: flex; gap: 14px; padding: 12px 20px; border-bottom: 1px solid #18181b; }}
  .msg:last-child {{ border-bottom: none; }}
  .avatar {{ width: 40px; height: 40px; border-radius: 50%; object-fit: cover; flex-shrink: 0; background: #27272a; }}
  .msg-body {{ flex: 1; min-width: 0; }}
  .msg-head {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }}
  .author {{ font-weight: 600; font-size: 14px; }}
  .badge {{ font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 4px; }}
  .badge.bot {{ background: #5865f2; color: #fff; }}
  .badge.staff {{ background: #e11d48; color: #fff; }}
  .time {{ font-size: 12px; color: #71717a; }}
  .content {{ font-size: 14px; line-height: 1.5; color: #e4e4e7; word-wrap: break-word; }}
  .att {{ margin-top: 8px; }}
  .att img {{ max-width: 380px; max-height: 300px; border-radius: 8px; border: 1px solid #27272a; }}
  .att-link {{ color: #fb7185; text-decoration: none; font-size: 13px; }}
  .empty {{ padding: 32px; text-align: center; color: #71717a; }}
  .footer {{ text-align: center; margin-top: 20px; font-size: 12px; color: #71717a; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div class="brand">2002store Ticket Tool · Transcript</div>
    <h1>#{ticket.get('ticket_number')} · {html.escape(category_name)} ({html.escape(guild_name)})</h1>
    <div class="meta-grid">
      <div class="meta-item"><span class="meta-label">Opened By</span><span class="meta-val">{html.escape(ticket.get('opener_name') or '-')}</span></div>
      <div class="meta-item"><span class="meta-label">Claimed By</span><span class="meta-val">{html.escape(ticket.get('claimer_name') or 'Unclaimed')}</span></div>
      <div class="meta-item"><span class="meta-label">Closed By</span><span class="meta-val">{html.escape(ticket.get('closer_name') or '-')}</span></div>
      <div class="meta-item"><span class="meta-label">Status</span><span class="meta-val">{html.escape(str(ticket.get('status', '')).upper())}</span></div>
      <div class="meta-item"><span class="meta-label">Created At</span><span class="meta-val">{_fmt_ts(int(ticket.get('created_at') or 0))}</span></div>
      <div class="meta-item"><span class="meta-label">Rating</span><span class="meta-val">{html.escape(rating_str)}</span></div>
    </div>
  </div>
  {form_html}
  <div class="chat">
    {messages_html}
  </div>
  <div class="footer">Generated by 2002store Ticket Tool</div>
</div>
</body>
</html>"""
