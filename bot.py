import io
import logging
import os
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
)

from db import (
    export_members_csv,
    get_chat,
    get_stats,
    init_db,
    list_chats,
    mark_member_left,
    register_chat,
    upsert_member_join,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")


async def safe_edit_message(query, text: str, reply_markup=None):
    try:
        await query.edit_message_text(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
    except BadRequest as exc:
        if "Message is not modified" not in str(exc):
            raise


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
                InlineKeyboardButton("⏰ Expiring (7d)", callback_data=f"chat:expiring:{chat_id}"),
            ],
            [
                InlineKeyboardButton("📤 Export CSV", callback_data=f"chat:csv:{chat_id}"),
                InlineKeyboardButton("🏠 Home", callback_data="nav:home"),
            ],
        ]
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        register_chat(update.effective_chat.id, update.effective_chat.title or "Group/Channel")
    chats = list_chats()
    total_expiring = sum(len(get_stats(c["chat_id"])["expiring_7d"]) for c in chats)
    text = (
        f"👋 <b>Members Tracker</b>\n\n"
        f"📂 Chats: <b>{len(chats)}</b> · ⏰ Expiring (7d): <b>{total_expiring}</b>\n\n"
        f"Tip: Make the bot an <b>Admin</b> in your group or channel and send <code>/register</code> there."
    )
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=home_keyboard())


async def register_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type == "private":
        await update.message.reply_text("⚠️ Send this command inside a group or channel, or use /start to view My Chats.")
        return
    days = 30
    if context.args and context.args[0].isdigit():
        days = int(context.args[0])
    register_chat(chat.id, chat.title or str(chat.id), default_days=days)
    await update.message.reply_text(f"✅ Registered <b>{chat.title}</b> (Default validity: <b>{days} days</b>).", parse_mode="HTML")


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

    if old_status in ("left", "kicked") and new_status in ("member", "administrator", "restricted"):
        full_name = user.full_name or str(user.id)
        username = f"@{user.username}" if user.username else ""
        upsert_member_join(chat_id, user.id, full_name, username)
        logger.info("Member joined chat=%s user=%s", chat_id, user.id)
    elif new_status in ("left", "kicked") and old_status != new_status:
        mark_member_left(chat_id, user.id)
        logger.info("Member left chat=%s user=%s", chat_id, user.id)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "nav:home":
        chats = list_chats()
        total_expiring = sum(len(get_stats(c["chat_id"])["expiring_7d"]) for c in chats)
        await safe_edit_message(
            query,
            f"👋 <b>Members Tracker</b>\n\n📂 Chats: <b>{len(chats)}</b> · ⏰ Expiring (7d): <b>{total_expiring}</b>",
            home_keyboard(),
        )
    elif data == "action:reg_here":
        chat = query.message.chat
        if chat.type == "private":
            await safe_edit_message(
                query,
                "ℹ️ Make the bot an admin in your group or channel and send <code>/register 30</code> there.",
                home_keyboard(),
            )
        else:
            register_chat(chat.id, chat.title or str(chat.id))
            await safe_edit_message(query, f"✅ Registered <b>{chat.title}</b>!", home_keyboard())
    elif data == "nav:chats":
        chats = list_chats()
        if not chats:
            await safe_edit_message(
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
        await safe_edit_message(query, "📂 <b>My Chats</b> — Select a chat to open its dashboard:", InlineKeyboardMarkup(buttons))
    elif data.startswith("chat:open:"):
        chat_id = int(data.split(":")[2])
        chat = get_chat(chat_id)
        stats = get_stats(chat_id)
        title = chat["title"] if chat else str(chat_id)
        days = chat["default_days"] if chat else 30
        text = (
            f"My Chats › Dashboard\n"
            f"👥 <b>{title}</b>\n\n"
            f"🟢 Active: <b>{stats['active']}</b> · ♾️ Lifetime: <b>{stats['lifetime']}</b>\n"
            f"⏳ Default: <b>{days} days</b>\n"
            f"⏰ Expiring within 7 days: <b>{len(stats['expiring_7d'])}</b>"
        )
        await safe_edit_message(query, text, chat_dashboard_keyboard(chat_id))
    elif data.startswith("chat:members:"):
        chat_id = int(data.split(":")[2])
        stats = get_stats(chat_id)
        lines = [f"👥 <b>Active Members ({len(stats['all_active'])})</b>\n"]
        for m in stats["all_active"][:25]:
            exp = m["expires_at"][:10] if m["expires_at"] else "Lifetime"
            lines.append(f"• {m['full_name']} {m['username']} — Exp: <code>{exp}</code>")
        if not stats["all_active"]:
            lines.append("No tracked active members yet.")
        await safe_edit_message(query, "\n".join(lines), chat_dashboard_keyboard(chat_id))
    elif data.startswith("chat:expiring:"):
        chat_id = int(data.split(":")[2])
        stats = get_stats(chat_id)
        lines = [f"⏰ <b>Expiring in 7 Days ({len(stats['expiring_7d'])})</b>\n"]
        for m in stats["expiring_7d"][:25]:
            lines.append(f"• {m['full_name']} {m['username']} — <code>{m['expires_at'][:10]}</code>")
        if not stats["expiring_7d"]:
            lines.append("No members expiring in the next 7 days.")
        await safe_edit_message(query, "\n".join(lines), chat_dashboard_keyboard(chat_id))
    elif data.startswith("chat:csv:"):
        chat_id = int(data.split(":")[2])
        csv_bytes = export_members_csv(chat_id)
        bio = io.BytesIO(csv_bytes)
        bio.name = f"members_{chat_id}.csv"
        await query.message.reply_document(document=bio, caption="📤 Members CSV export")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Unhandled error while processing update", exc_info=context.error)


def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("register", register_cmd))
    app.add_handler(ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
            
