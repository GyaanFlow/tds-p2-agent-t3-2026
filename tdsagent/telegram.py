"""Minimal Telegram Bot API client over httpx (no heavy framework, easy to fake in tests)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import httpx

log = logging.getLogger("tg")
MAX_LEN = 4000


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str, client: Optional[httpx.AsyncClient] = None):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"
        self.file_base = f"https://api.telegram.org/file/bot{token}"
        self.http = client or httpx.AsyncClient(timeout=httpx.Timeout(70, connect=10))

    async def call(self, method: str, **params: Any) -> Any:
        for attempt in range(4):
            try:
                r = await self.http.post(f"{self.base}/{method}", json=params)
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise TelegramError(f"{method}: network error {type(e).__name__}") from None
                await asyncio.sleep(0.5 * 2 ** attempt)
                continue
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code == 429:
                await asyncio.sleep(min(30, data.get("parameters", {}).get("retry_after", 2)))
                continue
            if not data.get("ok"):
                raise TelegramError(f"{method}: {data.get('description', r.status_code)}")
            return data["result"]
        raise TelegramError(f"{method}: gave up")

    async def send(self, chat_id: int, text: str, **kw: Any) -> Optional[dict]:
        """Send text, splitting on paragraph/line boundaries. Returns last message."""
        last = None
        for chunk in split_text(text):
            try:
                last = await self.call("sendMessage", chat_id=chat_id, text=chunk,
                                       disable_web_page_preview=True, **kw)
            except TelegramError as e:
                log.warning("send failed: %s", e)
        return last

    async def edit(self, chat_id: int, message_id: int, text: str, **kw: Any) -> None:
        try:
            await self.call("editMessageText", chat_id=chat_id, message_id=message_id,
                            text=text[:MAX_LEN], **kw)
        except TelegramError as e:
            if "not modified" not in str(e):
                log.debug("edit failed: %s", e)

    async def delete(self, chat_id: int, message_id: int) -> None:
        try:
            await self.call("deleteMessage", chat_id=chat_id, message_id=message_id)
        except TelegramError:
            pass

    async def answer_cb(self, cb_id: str, text: str = "") -> None:
        try:
            await self.call("answerCallbackQuery", callback_query_id=cb_id, text=text[:200])
        except TelegramError:
            pass

    async def typing(self, chat_id: int) -> None:
        try:
            await self.call("sendChatAction", chat_id=chat_id, action="typing")
        except TelegramError:
            pass

    async def download(self, file_id: str, max_bytes: int) -> bytes:
        info = await self.call("getFile", file_id=file_id)
        if info.get("file_size", 0) > max_bytes:
            raise TelegramError("file too large")
        r = await self.http.get(f"{self.file_base}/{info['file_path']}")
        if r.status_code != 200 or len(r.content) > max_bytes:
            raise TelegramError("download failed or too large")
        return r.content

    async def get_updates(self, offset: int, timeout: int = 50) -> list[dict]:
        return await self.call("getUpdates", offset=offset, timeout=timeout,
                               allowed_updates=["message", "callback_query"])

    async def set_webhook(self, url: str, secret: str) -> None:
        await self.call("setWebhook", url=url, secret_token=secret, drop_pending_updates=False,
                        allowed_updates=["message", "callback_query"])

    async def delete_webhook(self) -> None:
        await self.call("deleteWebhook", drop_pending_updates=False)

    async def aclose(self) -> None:
        await self.http.aclose()


def split_text(text: str, limit: int = MAX_LEN) -> list[str]:
    text = text or "(empty)"
    out = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out
