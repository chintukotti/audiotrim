import os
import asyncio
import logging
import uuid

from telegram import Update
from telegram.error import TelegramError, RetryAfter
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)
from pydub import AudioSegment

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# FadeHost sets BOT_TOKEN (also aliased as TOKEN), Railway/Render use TOKEN.
# Accept all common names so the same code deploys everywhere.
TOKEN = (
    os.environ.get("BOT_TOKEN")
    or os.environ.get("TELEGRAM_BOT_TOKEN")
    or os.environ.get("TELEGRAM_TOKEN")
    or os.environ.get("TOKEN")
)
# MODE: polling (default — local dev + FadeHost free tier) or
# webhook (paid hosts / Cloudflare Tunnel)
MODE = os.environ.get("MODE", os.environ.get("TELEGRAM_MODE", "polling")).strip().lower()
PORT = int(os.environ.get("PORT", "8000"))
# Full public HTTPS URL Telegram will POST to, e.g. https://xxx.trycloudflare.com/webhook
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip()
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH", "webhook").strip().strip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip() or None

START_TIME, END_TIME = range(2)

SPINNER = ["⏳", "🔄", "🔃", "⌛"]

# Telegram Bot API cannot download files larger than 20 MB via getFile.
MAX_FILE_SIZE = 20 * 1024 * 1024

ALLOWED_AUDIO_EXTS = {
    ".mp3", ".wav", ".ogg", ".opus", ".m4a", ".flac", ".aac", ".webm",
}
# Documents with these extensions may contain an audio track ffmpeg can read.
ALLOWED_DOC_EXTS = ALLOWED_AUDIO_EXTS | {".mp4", ".mkv", ".m4v"}

MIME_EXT = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
}

# Only one ffmpeg trim at a time: keeps the bot responsive and avoids
# running out of memory on small free hosts when several users upload.
TRIM_LOCK = asyncio.Lock()

# ------------------ HELPERS ------------------

def mmss_to_milliseconds(time_str: str) -> int:
    """Accept mm:ss (minutes may be >59) or h:mm:ss."""
    if not time_str:
        raise ValueError
    parts = time_str.strip().split(":")
    if len(parts) not in (2, 3):
        raise ValueError
    numbers = []
    for part in parts:
        if part.strip() == "":
            raise ValueError
        value = int(part)
        if value < 0:
            raise ValueError
        numbers.append(value)
    if len(numbers) == 2:
        minutes, seconds = numbers
        if seconds >= 60:
            raise ValueError
        total_seconds = minutes * 60 + seconds
    else:
        hours, minutes, seconds = numbers
        if minutes >= 60 or seconds >= 60:
            raise ValueError
        total_seconds = hours * 3600 + minutes * 60 + seconds
    return total_seconds * 1000


def milliseconds_to_mmss(ms: int) -> str:
    total_seconds = max(0, ms // 1000)
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def progress_bar(percent: int) -> str:
    blocks = percent // 10
    return f"[{'█' * blocks}{'░' * (10 - blocks)}] {percent}%"


async def safe_edit(message, text):
    """Edit a message without ever crashing the handler (deleted msg, flood limit...)."""
    if message is None:
        return
    try:
        await message.edit_text(text)
    except Exception:
        pass


async def animate(message, text, start_percent, end_percent):
    # Fewer, slower edits than before: rapid edit_text calls can hit
    # Telegram's flood limit (RetryAfter) and kill the whole handler.
    for percent in range(start_percent, end_percent + 1, 5):
        emoji = SPINNER[(percent // 5) % len(SPINNER)]
        try:
            await message.edit_text(
                f"{text} {emoji}\n{progress_bar(percent)}"
            )
        except RetryAfter:
            break
        except TelegramError:
            break
        except Exception:
            break
        await asyncio.sleep(0.2)


def cleanup_file(path):
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def cleanup_user(context):
    """Remove the user's temp file and clear their in-progress trim session."""
    input_path = context.user_data.pop("input_path", None)
    cleanup_file(input_path)
    for key in ("filename", "start_ms", "duration_ms"):
        context.user_data.pop(key, None)


def file_extension(filename, mime_type=None, default=".mp3"):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in ALLOWED_DOC_EXTS:
        return ext
    if mime_type and mime_type in MIME_EXT:
        return MIME_EXT[mime_type]
    return default

# ------------------ COMMANDS ------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Works both outside a trim (global handler) and inside one (fallback):
    # returning END resets any stuck/in-progress conversation.
    cleanup_user(context)
    msg = update.effective_message
    if msg:
        await msg.reply_text(
            "🎵 *Audio Trim Bot*\n\n"
            "Send any audio file.\n"
            "Use time format `mm:ss`\n\n"
            "Example: `01:30`\n\n"
            "Commands: /help • /cancel",
            parse_mode="Markdown",
        )
    return ConversationHandler.END


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if msg:
        await msg.reply_text(
            "🎵 *How to use*\n\n"
            "1. Send an audio file, voice note or audio document.\n"
            "2. Reply with the *START time* like `00:10`.\n"
            "3. Reply with the *END time* like `00:30`.\n"
            "4. Get your trimmed MP3 back.\n\n"
            "/start — start again\n"
            "/cancel — cancel the current trim",
            parse_mode="Markdown",
        )
    # Returning None keeps the current conversation state untouched.


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cleanup_user(context)
    msg = update.effective_message
    if msg:
        await msg.reply_text("❌ Cancelled. Send a new audio file whenever you're ready.")
    return ConversationHandler.END


async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if msg:
        await msg.reply_text("❓ Unknown command. Use /start, /help or /cancel — or just send an audio file.")


async def normal_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Any normal message outside a trim (text, photo, sticker, video...)."""
    msg = update.effective_message
    if msg is None:
        return
    await msg.reply_text(
        "👋 Send me an *audio file* and I'll trim it for you.\n"
        "Use /start to begin or /help for instructions.",
        parse_mode="Markdown",
    )


async def invalid_start_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if msg:
        await msg.reply_text(
            "⏱️ Please send the *START time* as text in `mm:ss` (example: `01:30`), "
            "send a new audio file to replace this one, or /cancel.",
            parse_mode="Markdown",
        )
    return START_TIME


async def invalid_end_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if msg:
        await msg.reply_text(
            "⏱️ Please send the *END time* as text in `mm:ss` (example: `01:30`), "
            "send a new audio file to restart, or /cancel.",
            parse_mode="Markdown",
        )
    return END_TIME

# ------------------ AUDIO HANDLER ------------------

async def audio_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    if msg is None or user is None:
        return ConversationHandler.END

    duration_seconds = None
    if msg.audio:
        file_obj = msg.audio
        filename = msg.audio.file_name or "audio.mp3"
        duration_seconds = getattr(msg.audio, "duration", None)
        mime_type = getattr(msg.audio, "mime_type", None)
        default_ext = ".mp3"
    elif msg.voice:
        file_obj = msg.voice
        filename = "voice_note.mp3"
        duration_seconds = getattr(msg.voice, "duration", None)
        mime_type = getattr(msg.voice, "mime_type", None)
        default_ext = ".ogg"
    elif msg.document:
        doc = msg.document
        filename = doc.file_name or "audio.mp3"
        mime_type = getattr(doc, "mime_type", None)
        ext = os.path.splitext(filename)[1].lower()
        looks_like_audio = (
            (mime_type and (mime_type.startswith("audio/") or mime_type.startswith("video/")))
            or ext in ALLOWED_DOC_EXTS
        )
        if not looks_like_audio:
            await msg.reply_text(
                "❌ That document doesn't look like an audio file.\n"
                "Please send an MP3, WAV, OGG, M4A, FLAC or AAC file."
            )
            return ConversationHandler.END
        file_obj = doc
        default_ext = ".mp3"
    else:
        await msg.reply_text("❌ Unsupported file type. Please send an audio file, voice note or audio document.")
        return ConversationHandler.END

    file_size = getattr(file_obj, "file_size", None)
    if file_size and file_size > MAX_FILE_SIZE:
        await msg.reply_text(
            f"❌ File is too large ({file_size / (1024 * 1024):.1f} MB).\n"
            "Telegram bots can only download files up to 20 MB. "
            "Please send a smaller file."
        )
        return ConversationHandler.END

    # A new upload replaces any previous unfinished trim for this user.
    cleanup_user(context)

    progress_msg = await msg.reply_text(
        "📥 Downloading audio...\n" + progress_bar(5)
    )

    ext = file_extension(filename, mime_type, default=default_ext)
    input_path = f"{user.id}_{uuid.uuid4().hex}_input{ext}"

    try:
        tg_file = await file_obj.get_file()
        await tg_file.download_to_drive(input_path)
    except Exception as e:
        logger.exception("Download failed for user %s", user.id)
        cleanup_file(input_path)
        await safe_edit(
            progress_msg,
            "❌ Download failed. The file may be too large or Telegram timed out.\n"
            "Please try sending it again.",
        )
        return ConversationHandler.END

    context.user_data["input_path"] = input_path
    context.user_data["filename"] = filename
    if duration_seconds:
        context.user_data["duration_ms"] = int(duration_seconds) * 1000

    await animate(progress_msg, "📥 Audio received", 20, 30)

    duration_hint = ""
    if duration_seconds:
        duration_hint = f"\n🎧 Audio length: `{milliseconds_to_mmss(int(duration_seconds) * 1000)}`"

    await msg.reply_text(
        "⏱️ Enter *START time* in `mm:ss`\nExample: `01:30`" + duration_hint + "\n\nSend /cancel to stop.",
        parse_mode="Markdown",
    )
    return START_TIME

# ------------------ START TIME ------------------

async def get_start_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if msg is None:
        return ConversationHandler.END

    input_path = context.user_data.get("input_path")
    if not input_path or not os.path.exists(input_path):
        await msg.reply_text("⚠️ Session expired. Please send the audio file again.")
        return ConversationHandler.END

    try:
        start_ms = mmss_to_milliseconds(msg.text or "")
    except Exception:
        await msg.reply_text(
            "❌ Invalid format. Use `mm:ss` — example: `01:30`",
            parse_mode="Markdown",
        )
        return START_TIME

    duration_ms = context.user_data.get("duration_ms")
    if duration_ms and start_ms >= duration_ms:
        await msg.reply_text(
            f"❌ Start time is beyond the audio length (`{milliseconds_to_mmss(duration_ms)}`).\n"
            "Enter a smaller *START time*.",
            parse_mode="Markdown",
        )
        return START_TIME

    context.user_data["start_ms"] = start_ms

    await msg.reply_text(
        "⏱️ Enter *END time* in `mm:ss`",
        parse_mode="Markdown",
    )
    return END_TIME

# ------------------ END TIME & TRIM ------------------

async def get_end_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    if msg is None or user is None:
        return ConversationHandler.END

    input_path = context.user_data.get("input_path")
    if not input_path or not os.path.exists(input_path):
        await msg.reply_text("⚠️ Session expired. Please send the audio file again.")
        return ConversationHandler.END

    if "start_ms" not in context.user_data:
        await msg.reply_text("⚠️ Session expired. Please send the audio file again.")
        return ConversationHandler.END

    try:
        end_ms = mmss_to_milliseconds(msg.text or "")
    except Exception:
        await msg.reply_text(
            "❌ Invalid format. Use `mm:ss` — example: `01:30`",
            parse_mode="Markdown",
        )
        return END_TIME

    start_ms = context.user_data["start_ms"]
    if end_ms <= start_ms:
        await msg.reply_text("❌ End time must be greater than start time. Enter a larger *END time*.", parse_mode="Markdown")
        return END_TIME

    progress_msg = await msg.reply_text(
        "✂️ Processing audio...\n" + progress_bar(40)
    )

    original_name = context.user_data.get("filename", "audio.mp3")
    output_file = f"{user.id}_{uuid.uuid4().hex}_trimmed.mp3"
    reply_name = f"{os.path.splitext(os.path.basename(original_name))[0]}_trimmed.mp3"

    try:
        # ffmpeg load + decode + export are blocking CPU work. Running them
        # with to_thread keeps the event loop free, so the bot keeps
        # answering other users / normal messages instead of freezing.
        async with TRIM_LOCK:
            await animate(progress_msg, "✂️ Trimming audio", 40, 55)
            try:
                audio = await asyncio.to_thread(AudioSegment.from_file, input_path)
            except Exception:
                logger.exception("Could not decode audio for user %s", user.id)
                await safe_edit(
                    progress_msg,
                    "❌ Couldn't read that audio file. It may be corrupt or an unsupported format.\n"
                    "Please send a different MP3/audio file.",
                )
                cleanup_user(context)
                return ConversationHandler.END

            duration_ms = len(audio)
            context.user_data["duration_ms"] = duration_ms

            if start_ms >= duration_ms:
                await safe_edit(
                    progress_msg,
                    f"❌ Start time `{milliseconds_to_mmss(start_ms)}` is beyond the audio "
                    f"length (`{milliseconds_to_mmss(duration_ms)}`).",
                )
                await msg.reply_text("⏱️ Enter a new *START time* in `mm:ss`", parse_mode="Markdown")
                return START_TIME

            if end_ms > duration_ms:
                await safe_edit(
                    progress_msg,
                    f"❌ End time `{milliseconds_to_mmss(end_ms)}` is beyond the audio "
                    f"length (`{milliseconds_to_mmss(duration_ms)}`).",
                )
                await msg.reply_text("⏱️ Enter a new *END time* in `mm:ss`", parse_mode="Markdown")
                return END_TIME

            trimmed_audio = audio[start_ms:end_ms]

            await animate(progress_msg, "💾 Exporting audio", 60, 75)
            await asyncio.to_thread(trimmed_audio.export, output_file, format="mp3")

        await animate(progress_msg, "📤 Uploading audio", 80, 90)

        with open(output_file, "rb") as f:
            await msg.reply_audio(
                audio=f,
                filename=reply_name,
                caption="✅ Trimmed audio ready\nSend another audio file to trim again, or /start.",
            )

        await safe_edit(progress_msg, "🎉 Done!\n" + progress_bar(100))

    except Exception:
        logger.exception("Trim failed for user %s", user.id)
        await safe_edit(progress_msg, "❌ Error while processing audio. Please try again with /start.")
        cleanup_file(output_file)
        cleanup_user(context)
        return ConversationHandler.END

    cleanup_file(output_file)
    cleanup_user(context)
    return ConversationHandler.END

# ------------------ ERROR HANDLER ------------------

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Unhandled error while handling update", exc_info=context.error)
    if isinstance(update, Update):
        msg = update.effective_message
        if msg is not None:
            try:
                await msg.reply_text("⚠️ Something went wrong. Send /start to try again.")
            except Exception:
                pass

# ------------------ MAIN ------------------

def main():
    if not TOKEN:
        raise RuntimeError(
            "Missing bot token. Set BOT_TOKEN (or TOKEN) env var.\n"
            'FadeHost panel: BOT_TOKEN=123456:ABC...\n'
            'PowerShell: $env:BOT_TOKEN="123456:ABC..."\n'
            'Linux: export BOT_TOKEN="123456:ABC..."'
        )

    app = ApplicationBuilder().token(TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            MessageHandler(
                filters.AUDIO | filters.VOICE | filters.Document.ALL,
                audio_handler
            )
        ],
        states={
            START_TIME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, get_start_time),
                MessageHandler(filters.AUDIO | filters.VOICE | filters.Document.ALL, audio_handler),
                MessageHandler(filters.ALL & ~filters.COMMAND, invalid_start_input),
            ],
            END_TIME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, get_end_time),
                MessageHandler(filters.AUDIO | filters.VOICE | filters.Document.ALL, audio_handler),
                MessageHandler(filters.ALL & ~filters.COMMAND, invalid_end_input),
            ],
        },
        fallbacks=[
            CommandHandler("start", start),
            CommandHandler("cancel", cancel),
            CommandHandler("help", help_command),
        ],
    )

    # Conversation first: its fallbacks (/start, /cancel inside a trim)
    # must win over the global handlers below.
    app.add_handler(conv)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(MessageHandler(filters.COMMAND, unknown_command))
    # Normal messages outside a trim: text, photos, stickers, videos, etc.
    app.add_handler(MessageHandler(filters.ALL, normal_message))

    app.add_error_handler(error_handler)

    if MODE == "webhook":
        # Cloudflare Tunnel / hosting mode.
        # WEBHOOK_URL must be the public https URL, e.g.
        # https://xxx.trycloudflare.com/webhook
        if not WEBHOOK_URL:
            raise RuntimeError(
                'MODE=webhook but WEBHOOK_URL is empty. '
                'Set WEBHOOK_URL to your public https URL.'
            )
        # If user gave only base URL, append path automatically
        webhook_full_url = WEBHOOK_URL
        if not webhook_full_url.rstrip("/").endswith(f"/{WEBHOOK_PATH}"):
            webhook_full_url = webhook_full_url.rstrip("/") + f"/{WEBHOOK_PATH}"

        print(f"Starting in WEBHOOK mode on 0.0.0.0:{PORT}/{WEBHOOK_PATH}")
        print(f"Webhook URL: {webhook_full_url}")
        app.run_webhook(
            listen="0.0.0.0",
            port=PORT,
            url_path=WEBHOOK_PATH,
            webhook_url=webhook_full_url,
            secret_token=WEBHOOK_SECRET,
            drop_pending_updates=True,
            allowed_updates=Update.ALL_TYPES,
        )
    else:
        print("Starting in POLLING mode")
        app.run_polling(
            drop_pending_updates=True,
            allowed_updates=Update.ALL_TYPES,
        )

if __name__ == "__main__":
    main()
