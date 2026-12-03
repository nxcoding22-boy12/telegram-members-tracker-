import io
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from db import (
    export_members_csv,
    get_chat,
    get_invite_link_days,
    get_stats,
    init_db,
    list_chats,
    mark_member_left,
    register_chat,
    save_invite_link,
    update_chat_default_days,
    upsert_member_join,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ROBOT_IMAGE_PATH = Path(os.getenv("ROBOT_IMAGE_PATH", "assets/robot.png"))


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health server listening on port %s", port)


async def safe_render_view(query, text: str, reply_markup=None):
    msg = query.message
    if not msg:
        return
    try:
        if msg.photo:
            if ROBOT_IMAGE_PATH.exists():
                img_bytes = ROBOT_IMAGE_PATH.read_bytes()
                media = InputMediaPhoto(media=img_bytes, caption=text, parse_mode="HTML")
                await query.edit_message_media(media=media, reply_markup=reply_markup)
            else:
                await query.edit_message_caption(
                    caption=text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )
        else:
            await query.edit_message_text(
                text=text,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
    except BadRequest as exc:
        err = str(exc)
        if "Message is not modified" in err:
            return
        if "Message can't be edited" in err or "There is no media in the message to edit" in err:
            await msg.reply_text(text=text, parse_mode="HTML", reply_markup=reply_markup)
            return
        raise


async def send_or_edit_card(update: Update, text: str, reply_markup=None):
    if update.callback_query:
        await safe_render_view(update.callback_query, text, reply_markup)
        return

    if not update.message:
        return

    if ROBOT_IMAGE_PATH.exists():
        with open(ROBOT_IMAGE_PATH, "rb") as img:
            await update.message.reply_photo(
                photo=img,
                caption=text,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
    else:
        await update.message.reply_text(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )


def home_keyboard() -> InlineKeyboardMarkup:
    chats = list_chats()
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"📂 My Chats · {len(chats)}", callback_data="nav:chats")],
            [InlineKeyboardButton("➕ Register Current Chat", callback_data="action:reg_here")],
        ]
    )


def chat_dashboard_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("👥 Members", callback_data=f"chat:members:{chat_id}"),
                InlineKeyboardButton("⏰ Expiring · 7d", callback_data=f"chat:expiring:{chat_id}"),
            ],
            [
                InlineKeyboardButton("🔔 Pending", callback_data=f"chat:pending:{chat_id}"),
                InlineKeyboardButton("🔗 Invite Links", callback_data=f"chat:links:{chat_id}"),
            ],
            [
                InlineKeyboardButton("📊 Overview", callback_data=f"chat:overview:{chat_id}"),
                InlineKeyboardButton("🛠️ Tools", callback_data=f"chat:tools:{chat_id}"),
            ],
            [
                InlineKeyboardButton("⚙️ Settings", callback_data=f"chat:settings:{chat_id}"),
                InlineKeyboardButton("📤 Export CSV", callback_data=f"chat:csv:{chat_id}"),
            ],
            [InlineKeyboardButton("🏠 Home", callback_data="nav:home")],
        ]
    )


def invite_duration_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("1 week", callback_data=f"link:create:{chat_id}:7"),
                InlineKeyboardButton("2 weeks", callback_data=f"link:create:{chat_id}:14"),
                InlineKeyboardButton("1 month", callback_data=f"link:create:{chat_id}:30"),
                InlineKeyboardButton("2 months", callback_data=f"link:create:{chat_id}:60"),
            ],
            [
                InlineKeyboardButton("3 months", callback_data=f"link:create:{chat_id}:90"),
                InlineKeyboardButton("6 months", callback_data=f"link:create:{chat_id}:180"),
                InlineKeyboardButton("1 year", callback_data=f"link:create:{chat_id}:365"),
                InlineKeyboardButton("∞ Lifetime", callback_data=f"link:create:{chat_id}:0"),
            ],
            [
                InlineKeyboardButton("✏️ Custom Duration + Label", callback_data=f"link:custom:{chat_id}"),
            ],
            [
                InlineKeyboardButton("◀ Back", callback_data=f"chat:open:{chat_id}"),
            ],
        ]
    )


def settings_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("7d", callback_data=f"set:days:{chat_id}:7"),
                InlineKeyboardButton("14d", callback_data=f"set:days:{chat_id}:14"),
                InlineKeyboardButton("30d", callback_data=f"set:days:{chat_id}:30"),
                InlineKeyboardButton("60d", callback_data=f"set:days:{chat_id}:60"),
            ],
            [
                InlineKeyboardButton("90d", callback_data=f"set:days:{chat_id}:90"),
                InlineKeyboardButton("∞ Lifetime", callback_data=f"set:days:{chat_id}:0"),
            ],
            [
                InlineKeyboardButton("◀ Back", callback_data=f"chat:open:{chat_id}"),
            ],
        ]
    )


def format_home_text() -> str:
    chats = list_chats()
    total_expiring = sum(len(get_stats(c["chat_id"])["expiring_7d"]) for c in chats)
    return (
        f"👋 <b>Welcome to Members Tracker</b>\n\n"
        f"📂 Chats: <b>{len(chats)}</b> · ⏰ Expiring (7d): <b>{total_expiring}</b>\n\n"
        f"Make the bot an <b>Admin</b> in your group or channel and send <code>/register</code> there."
    )


def format_chat_dashboard(chat_id: int) -> str:
    chat = get_chat(chat_id)
    stats = get_stats(chat_id)
    title = chat["title"] if chat else str(chat_id)
    days = chat["default_days"] if chat else 30
    default_label = "Lifetime (never expires)" if days <= 0 else f"{days} days"
    return (
        f"<i>My Chats › Dashboard</i>\n"
        f"👥 <b>{title}</b>\n\n"
        f"🟢 Active: <b>{stats['active']}</b> · ♾️ Lifetime: <b>{stats['lifetime']}</b>\n"
        f"⏳ Default: <b>{default_label}</b>\n"
        f"⏰ <b>{len(stats['expiring_7d'])} expiring within 7 days</b>"
    )


def format_pending_text(chat_id: int) -> str:
    chat = get_chat(chat_id)
    stats = get_stats(chat_id)
    title = chat["title"] if chat else str(chat_id)
    pending = stats["pending"]
    lines = [
        f"<i>My Chats › Dashboard › Pending</i>\n"
        f"👥 <b>{title}</b>\n\n"
        f"🔔 Total Pending / Expired / Left: <b>{len(pending)}</b>\n"
    ]
    for m in pending[:20]:
        uname = f" {m['username']}" if m.get("username") else ""
        lines.append(f"• {m['full_name']}{uname} — <code>{m['reason']}</code>")
    if not pending:
        lines.append("No expired or left members right now.")
    return "\n".join(lines)


def format_overview_text(chat_id: int) -> str:
    chat = get_chat(chat_id)
    stats = get_stats(chat_id)
    title = chat["title"] if chat else str(chat_id)
    days = chat["default_days"] if chat else 30
    default_label = "Lifetime (never expires)" if days <= 0 else f"{days} days"
    return (
        f"<i>My Chats › Dashboard › Overview</i>\n"
        f"👥 <b>{title}</b>\n\n"
        f"📋 Total Tracked: <b>{stats['total']}</b>\n"
        f"🟢 Active (Paid/Timed): <b>{stats['active']}</b>\n"
        f"♾️ Lifetime Active: <b>{stats['lifetime']}</b>\n"
        f"⏰ Expiring (7d): <b>{len(stats['expiring_7d'])}</b>\n"
        f"⌛ Expired: <b>{stats['expired']}</b> · 🚪 Left: <b>{stats['left']}</b>\n"
        f"⏳ Default Validity: <b>{default_label}</b>"
    )


def format_settings_text(chat_id: int) -> str:
    chat = get_chat(chat_id)
    title = chat["title"] if chat else str(chat_id)
    days = chat["default_days"] if chat else 30
    default_label = "Lifetime (never expires)" if days <= 0 else f"{days} days"
    return (
        f"<i>My Chats › Dashboard › Settings</i>\n"
        f"👥 <b>{title}</b>\n\n"
        f"Current Default Validity: <b>{default_label}</b>\n"
        f"Select default duration for new members:"
    )


def format_invite_selector_text(chat_id: int) -> str:
    chat = get_chat(chat_id)
    title = chat["title"] if chat else str(chat_id)
    return (
        f"➕ <b>New invite link — {title}</b>\n\n"
        f"How long should members joining through this link stay?"
    )


async def generate_and_render_link(query, context, chat_id: int, days: int, label: str = ""):
    chat = get_chat(chat_id)
    title = chat["title"] if chat else str(chat_id)
    link_name = (label or (f"{days}d" if days > 0 else "Lifetime"))[:32]
    try:
        invite = await context.bot.create_chat_invite_link(
            chat_id=chat_id,
            name=link_name,
        )
        save_invite_link(chat_id, invite.invite_link, days, label=label)
        duration_text = "Lifetime (never expires)" if days <= 0 else f"{days} days"
        label_line = f"🏷️ Label: <b>{label}</b>\n" if label else ""
        text = (
            f"✅ <b>Invite Link Created — {title}</b>\n\n"
            f"{label_line}"
            f"⏳ Stay duration: <b>{duration_text}</b>\n"
            f"🔗 Link:\n<code>{invite.invite_link}</code>"
        )
    except Exception as exc:
        text = (
            f"⚠️ Invite link create nahi ho saka: <code>{exc}</code>\n"
            f"Make sure bot is Admin in <b>{title}</b> with invite link permission."
        )
    await safe_render_view(query, text, invite_duration_keyboard(chat_id))


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("awaiting_custom_link_chat_id", None)
    if update.effective_chat and update.effective_chat.type != "private":
        register_chat(update.effective_chat.id, update.effective_chat.title or "Group/Channel")
    await send_or_edit_card(update, format_home_text(), home_keyboard())


async def register_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if not chat or not update.message:
        return
    if chat.type == "private":
        await update.message.reply_text(
            "⚠️ Send this command inside a group or channel, or use /start to open My Chats."
        )
        return
    days = 30
    if context.args and context.args[0].isdigit():
        days = int(context.args[0])
    register_chat(chat.id, chat.title or str(chat.id), default_days=days)
    await update.message.reply_text(
        f"✅ Registered <b>{chat.title}</b> (Default validity: <b>{days} days</b>).",
        parse_mode="HTML",
    )


async def track_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cm = update.chat_member
    if not cm:
        return
    chat_id = cm.chat.id
    if not get_chat(chat_id) and cm.chat.type != "private":
        register_chat(chat_id, cm.chat.title or str(chat_id))

    old_status = cm.old_chat_member.status
    new_status = cm.new_chat_member.status
    user = cm.new_chat_member.user
    invite_url = cm.invite_link.invite_link if cm.invite_link else None

    if old_status in ("left", "kicked") and new_status in ("member", "administrator", "restricted"):
        full_name = user.full_name or str(user.id)
        username = f"@{user.username}" if user.username else ""
        custom_days = get_invite_link_days(invite_url) if invite_url else None
        upsert_member_join(chat_id, user.id, full_name, username, custom_days=custom_days)
        logger.info("Member joined chat=%s user=%s custom_days=%s", chat_id, user.id, custom_days)
    elif new_status in ("left", "kicked") and old_status != new_status:
        mark_member_left(chat_id, user.id)
        logger.info("Member left chat=%s user=%s", chat_id, user.id)


async def custom_link_input_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target_chat_id = context.user_data.get("awaiting_custom_link_chat_id")
    if not target_chat_id or not update.message or not update.message.text:
        return

    raw = update.message.text.strip()
    parts = raw.split(maxsplit=1)
    if not parts or not parts[0].lstrip("-").isdigit():
        await update.message.reply_text(
            "⚠️ Format galat hai. Example bhejein: <code>45 VIP Member</code> (0 = Lifetime)",
            parse_mode="HTML",
        )
        return

    days = int(parts[0])
    label = parts[1].strip() if len(parts) > 1 else ""
    context.user_data.pop("awaiting_custom_link_chat_id", None)

    chat = get_chat(target_chat_id)
    title = chat["title"] if chat else str(target_chat_id)
    link_name = (label or (f"{days}d" if days > 0 else "Lifetime"))[:32]
    try:
        invite = await context.bot.create_chat_invite_link(
            chat_id=target_chat_id,
            name=link_name,
        )
        save_invite_link(target_chat_id, invite.invite_link, days, label=label)
        duration_text = "Lifetime (never expires)" if days <= 0 else f"{days} days"
        label_line = f"🏷️ Label: <b>{label}</b>\n" if label else ""
        await update.message.reply_text(
            f"✅ <b>Invite Link Created — {title}</b>\n\n"
            f"{label_line}"
            f"⏳ Stay duration: <b>{duration_text}</b>\n"
            f"🔗 Link:\n<code>{invite.invite_link}</code>",
            parse_mode="HTML",
            reply_markup=invite_duration_keyboard(target_chat_id),
        )
    except Exception as exc:
        await update.message.reply_text(
            f"⚠️ Invite link create nahi ho saka: <code>{exc}</code>",
            parse_mode="HTML",
            reply_markup=invite_duration_keyboard(target_chat_id),
        )


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    await query.answer()
    data = query.data or ""
    msg = query.message

    if data == "nav:home":
        context.user_data.pop("awaiting_custom_link_chat_id", None)
        await safe_render_view(query, format_home_text(), home_keyboard())

    elif data == "action:reg_here":
        chat = msg.chat if msg else update.effective_chat
        if not chat or chat.type == "private":
            await safe_render_view(
                query,
                "ℹ️ Make the bot an admin in your group or channel and send <code>/register 30</code> there.",
                home_keyboard(),
            )
        else:
            register_chat(chat.id, chat.title or str(chat.id))
            await safe_render_view(query, f"✅ Registered <b>{chat.title}</b>!", home_keyboard())

    elif data == "nav:chats":
        chats = list_chats()
        if not chats:
            await safe_render_view(
                query,
                "📂 No chats registered yet. Make the bot an admin in a group or channel and send <code>/register</code>.",
                home_keyboard(),
            )
            return
        buttons = [
            [InlineKeyboardButton(f"👥 {c['title']}", callback_data=f"chat:open:{c['chat_id']}")]
            for c in chats
        ]
        buttons.append([InlineKeyboardButton("🏠 Home", callback_data="nav:home")])
        await safe_render_view(
            query,
            "📂 <b>My Chats</b>\n\nSelect a group or channel to open its dashboard:",
            InlineKeyboardMarkup(buttons),
        )

    elif data.startswith("chat:open:"):
        chat_id = int(data.split(":")[2])
        context.user_data.pop("awaiting_custom_link_chat_id", None)
        await safe_render_view(query, format_chat_dashboard(chat_id), chat_dashboard_keyboard(chat_id))

    elif data.startswith("chat:members:"):
        chat_id = int(data.split(":")[2])
        stats = get_stats(chat_id)
        lines = [f"👥 <b>Active Members ({len(stats['all_active'])})</b>\n"]
        for m in stats["all_active"][:25]:
            exp = m["expires_at"][:10] if m.get("expires_at") else "Lifetime"
            lines.append(f"• {m['full_name']} {m['username']} — Exp: <code>{exp}</code>")
        if not stats["all_active"]:
            lines.append("No tracked active members yet.")
        await safe_render_view(query, "\n".join(lines), chat_dashboard_keyboard(chat_id))

    elif data.startswith("chat:expiring:"):
        chat_id = int(data.split(":")[2])
        stats = get_stats(chat_id)
        lines = [f"⏰ <b>Expiring in 7 Days ({len(stats['expiring_7d'])})</b>\n"]
        for m in stats["expiring_7d"][:25]:
            exp = m["expires_at"][:10] if m.get("expires_at") else "N/A"
            lines.append(f"• {m['full_name']} {m['username']} — <code>{exp}</code>")
        if not stats["expiring_7d"]:
            lines.append("No members expiring in the next 7 days.")
        await safe_render_view(query, "\n".join(lines), chat_dashboard_keyboard(chat_id))

    elif data.startswith("chat:pending:"):
        chat_id = int(data.split(":")[2])
        await safe_render_view(query, format_pending_text(chat_id), chat_dashboard_keyboard(chat_id))

    elif data.startswith("chat:overview:"):
        chat_id = int(data.split(":")[2])
        await safe_render_view(query, format_overview_text(chat_id), chat_dashboard_keyboard(chat_id))

    elif data.startswith("chat:settings:"):
        chat_id = int(data.split(":")[2])
        await safe_render_view(query, format_settings_text(chat_id), settings_keyboard(chat_id))

    elif data.startswith("set:days:"):
        _, _, raw_chat_id, raw_days = data.split(":", 3)
        chat_id = int(raw_chat_id)
        days = int(raw_days)
        update_chat_default_days(chat_id, days)
        await safe_render_view(query, format_settings_text(chat_id), settings_keyboard(chat_id))

    elif data.startswith("chat:links:"):
        chat_id = int(data.split(":")[2])
        context.user_data.pop("awaiting_custom_link_chat_id", None)
        await safe_render_view(
            query,
            format_invite_selector_text(chat_id),
            invite_duration_keyboard(chat_id),
        )

    elif data.startswith("link:create:"):
        _, _, raw_chat_id, raw_days = data.split(":", 3)
        chat_id = int(raw_chat_id)
        days = int(raw_days)
        await generate_and_render_link(query, context, chat_id, days)

    elif data.startswith("link:custom:"):
        chat_id = int(data.split(":")[2])
        context.user_data["awaiting_custom_link_chat_id"] = chat_id
        chat = get_chat(chat_id)
        title = chat["title"] if chat else str(chat_id)
        text = (
            f"✏️ <b>Custom Duration + Label — {title}</b>\n\n"
            f"Send days and optional label in one message:\n"
            f"Example: <code>45
