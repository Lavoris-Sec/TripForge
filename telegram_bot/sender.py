"""Send a message from the web process through the Bot API, without waiting for the bot loop.

The bot process still delivers anything this misses, so a failed call only delays the code.
"""

import logging
import threading

import httpx
from django.conf import settings
from django.db import close_old_connections, transaction

from . import codes

logger = logging.getLogger(__name__)
TIMEOUT = httpx.Timeout(8.0, connect=4.0)


def send_message(chat_id, text, copy=None):
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        return False
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if copy:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": "Скопировать код", "copy_text": {"text": copy}}]]}
    try:
        response = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=TIMEOUT)
        return response.status_code == 200 and response.json().get("ok") is True
    except (httpx.HTTPError, ValueError):
        # Never log the URL: it contains the bot token.
        logger.warning("Telegram Bot API call failed.")
        return False


def deliver_code(record_id):
    close_old_connections()
    try:
        claimed = codes.claim_delivery(record_id)
        if claimed is None:
            return
        chat_id, text, code = claimed
        if send_message(chat_id, text, copy=code):
            codes.mark_sent(record_id)
    finally:
        close_old_connections()


def _background(target, *args):
    # The response must not wait for Telegram, and must take the same time whether or not a code was sent.
    threading.Thread(target=target, args=args, daemon=True).start()


def deliver_code_soon(record):
    transaction.on_commit(lambda: _background(deliver_code, record.pk))


def notify_soon(chat_id, text):
    transaction.on_commit(lambda: _background(send_message, chat_id, text))
