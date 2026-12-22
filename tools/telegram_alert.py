# Pika — Telegram Alert Tool
# Backup messaging alongside Slack
import os
import asyncio
from pathlib import Path
from telegram import Bot
from telegram.error import TelegramError
from dotenv import load_dotenv
load_dotenv()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID")

# NOTE: a Bot object is intentionally created fresh inside
# _send_async() on every call, NOT reused at module level.
# This was tried (module-level singleton + threading.Lock) and
# it broke: asyncio.run() creates a brand new event loop every
# call, and Bot's internal HTTP client binds to whichever loop
# first used it. The first send through a shared Bot works; every
# send after that fails with "Event loop is closed", because the
# client is still bound to the now-closed first loop — locking
# only prevents concurrent collisions, it does nothing about this
# sequential reuse problem. Constructing Bot() is cheap (no network
# call happens until send_message() runs), so a fresh instance per
# call is both correct and safe under concurrent threads, since
# each call gets its own object, own loop, own client — nothing
# shared to break.


async def _send_async(text):
    """Internal async sender with chunking"""
    async with Bot(token=TELEGRAM_TOKEN) as bot:

        # Telegram max message length = 4096 chars
        max_length = 4000

        # NOTE: parse_mode intentionally left out (plain text).
        # Scraped repo names/descriptions/links can contain *, _, `
        # characters that Telegram's legacy Markdown parser treats as
        # unclosed formatting entities, which makes it reject the whole
        # message. Plain text avoids this entire class of crash.
        if len(text.encode('utf-16-le')) // 2 <= max_length:
            await bot.send_message(
                chat_id=CHANNEL_ID,
                text=text
            )
        else:
            chunks = split_message(text, max_length)
            for index, chunk in enumerate(chunks):
                await bot.send_message(chat_id=CHANNEL_ID, text=chunk)
                if index + 1 < len(chunks):
                    await asyncio.sleep(0.5)


def split_message(text, limit=4000):
    """Bound Telegram UTF-16 units, including long lines and emoji, preserving text."""
    chunks, start, units, last_break = [], 0, 0, None
    for index, char in enumerate(text):
        size = 2 if ord(char) > 0xFFFF else 1
        if units + size > limit:
            end = last_break if last_break is not None and last_break > start else index
            chunks.append(text[start:end])
            start = end
            units = len(text[start:index].encode('utf-16-le')) // 2
            last_break = None
        units += size
        if char == '\n':
            last_break = index + 1
    if start < len(text):
        chunks.append(text[start:])
    return chunks


def send_to_telegram(message):
    """
    Send message to Telegram channel.
    This is the backup channel alongside Slack.
    If Telegram fails, Pika continues normally.
    """
    try:
        if not TELEGRAM_TOKEN:
            print("⚠️ TELEGRAM_BOT_TOKEN not set — skipping")
            return False

        if not CHANNEL_ID:
            print("⚠️ TELEGRAM_CHANNEL_ID not set — skipping")
            return False

        asyncio.run(_send_async(message))
        print("✅ Pika sent message to Telegram")
        return True

    except TelegramError as e:
        print(f"⚠️ Telegram error: {e}")
        return False
    except Exception as e:
        print(f"⚠️ Telegram unexpected error: {e}")
        return False


async def _send_document_async(path, caption):
    # Fresh, closed client per event loop; the same generated file is used for fallback.
    async with Bot(token=TELEGRAM_TOKEN) as bot:
        with Path(path).open('rb') as document:
            message = await bot.send_document(
                chat_id=CHANNEL_ID, document=document, filename=Path(path).name,
                caption=caption, parse_mode=None,
                read_timeout=60, write_timeout=60, connect_timeout=20, pool_timeout=20,
            )
    return bool(message and message.document and message.document.file_id)


def send_document_to_telegram(path, introduction):
    """Confirm an actual Telegram document, never a text-only introduction."""
    if not TELEGRAM_TOKEN or not CHANNEL_ID:
        print('⚠️ Telegram file fallback is not configured')
        return False
    if len(introduction.encode('utf-16-le')) // 2 > 1024:
        print('⚠️ Telegram file introduction exceeds the caption limit')
        return False
    try:
        confirmed = asyncio.run(_send_document_async(path, introduction))
        print('✅ Word guide delivered through Telegram fallback' if confirmed else
              '⚠️ Telegram did not confirm a document')
        return confirmed
    except Exception:
        print('⚠️ Telegram document delivery failed')
        return False


# Test when run directly
if __name__ == "__main__":
    print("🔍 Testing Telegram connection...")
    print(f"Token loaded: {'✅' if TELEGRAM_TOKEN else '❌'}")
    print(f"Channel ID loaded: {'✅' if CHANNEL_ID else '❌'}")

    result = send_to_telegram(
        "⚡ Pika Telegram Test 🎉\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "✅ Telegram backup is working!\n\n"
        "Pika now sends to:\n"
        "→ Slack (primary)\n"
        "→ Telegram (backup)\n\n"
        "You'll never miss an alert! 🚀\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "— Pika ⚡"
    )

    if result:
        print("✅ Test successful! Check your Telegram channel!")
    else:
        print("❌ Test failed! Check your token and channel ID")
