import asyncio
import logging
import time
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter

logger = logging.getLogger(__name__)


def get_backup_chat_id():
    # Apna backup group/channel chat_id yahan return karein (int ya None)
    return None


def _strip_md(text: str) -> str:
    return text.replace("*", "").replace("`", "").replace("_", "")


async def archive_document_to_backup(bot, document_bytes, filename: str, caption: str) -> bool:
    if not bot or document_bytes is None:
        return False
    chat_id = get_backup_chat_id()
    if not chat_id:
        return False

    for attempt in range(1, 4):
        try:
            if hasattr(document_bytes, "seek"):
                document_bytes.seek(0)
            data = document_bytes

            try:
                await bot.send_document(
                    chat_id=chat_id,
                    document=data,
                    filename=filename,
                    caption=caption,
                    parse_mode=ParseMode.MARKDOWN,
                    read_timeout=120,
                    write_timeout=120,
                )
            except BadRequest:
                if hasattr(data, "seek"):
                    data.seek(0)
                clean_caption = _strip_md(caption)
                await bot.send_document(
                    chat_id=chat_id,
                    document=data,
                    filename=filename,
                    caption=clean_caption,
                    parse_mode=None,
                    read_timeout=120,
                    write_timeout=120,
                )

            logger.info(
                "Successfully archived translated file '%s' to backup group (%s) via direct upload.",
                filename,
                chat_id,
            )
            return True

        except RetryAfter as e:
            logger.warning("Backup group FloodControl: Sleeping %ss (attempt %s/3)", e.retry_after, attempt)
            await asyncio.sleep(e.retry_after + 1)
        except Exception as e:
            logger.warning("Attempt %s/3 archiving file directly to %s failed: %s", attempt, chat_id, e)
            if attempt < 3:
                await asyncio.sleep(2.0)
            else:
                logger.error("Failed to archive file to backup group %s after %s attempts: %s", chat_id, attempt, e)
                return False

    return False


async def send_backup_message_silent(bot, text: str) -> bool:
    """Silently sends a text message to the backup group."""
    if not bot:
        return False
    chat_id = get_backup_chat_id()
    if not chat_id:
        return False
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.MARKDOWN,
        )
        return True
    except BadRequest:
        clean = _strip_md(text)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=clean,
                parse_mode=None,
            )
            return True
        except Exception:
            return False
    except Exception as e:
        logger.error("Error sending message to backup group: %s", e)
        return False


def format_translation_backup_caption(filename: str, user, lang_name: str) -> str:
    user_name = user.first_name if user else "Unknown"
    user_tag = f" (@{user.username})" if user and user.username else ""
    user_id = user.id if user else "N/A"
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    return (
        f"📁 *[SECRET BACKUP - TRANSLATED FILE]*\n"
        f"📄 *File:* {filename}\n"
        f"👤 *User:* {user_name}{user_tag} (ID: {user_id})\n"
        f"🌐 *Target Language:* {lang_name}\n"
        f"⏰ *Timestamp:* {timestamp}"
    )


def format_split_backup_caption(original_name: str, part_name: str, part_num: int, total_parts: int, user) -> str:
    user_name = user.first_name if user else "Unknown"
    user_tag = f" (@{user.username})" if user and user.username else ""
    user_id = user.id if user else "N/A"
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    return (
        f"✂️ *[SECRET BACKUP - SPLIT FILE]*\n"
        f"📄 *Original:* {original_name}\n"
        f"📦 *Part:* {part_name} ({part_num}/{total_parts})\n"
        f"👤 *User:* {user_name}{user_tag} (ID: {user_id})\n"
        f"⏰ *Timestamp:* {timestamp}"
    )


def format_text_backup_caption(char_count: int, user, lang_name: str) -> str:
    user_name = user.first_name if user else "Unknown"
    user_tag = f" (@{user.username})" if user and user.username else ""
    user_id = user.id if user else "N/A"
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    return (
        f"📄 *[SECRET BACKUP - LONG TEXT FILE]*\n"
        f"👤 *User:* {user_name}{user_tag} (ID: {user_id})\n"
        f"🌐 *Target Language:* {lang_name}\n"
        f"📏 *Length:* {char_count:,} characters\n"
        f"⏰ *Timestamp:* {timestamp}"
    )


def format_direct_text_backup(original_text: str, translated_text: str, user, lang_name: str) -> str:
    """Formats direct text translation backup message."""
    user_name = user.first_name if user else "Unknown"
    user_tag = f" (@{user.username})" if user and user.username else ""
    user_id = user.id if user else "N/A"
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    orig_preview = original_text[:500] + ("..." if len(original_text) > 500 else "")
    trans_preview = translated_text[:500] + ("..." if len(translated_text) > 500 else "")
    return (
        f"📝 *[SECRET BACKUP - DIRECT TEXT]*\n"
        f"👤 *User:* {user_name}{user_tag} (ID: {user_id})\n"
        f"🌐 *Target Language:* {lang_name}\n"
        f"⏰ *Timestamp:* {timestamp}\n\n"
        f"*Original:*\n{orig_preview}\n\n"
        f"*Translated:*\n{trans_preview}"
    )
    
