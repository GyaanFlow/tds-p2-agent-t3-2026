"""SSRF-safe fetch: every redirect hop is re-validated, size and time capped."""
from __future__ import annotations

import asyncio

import httpx

from .security import UnsafeURL, check_url


async def fetch_text(url: str, *, max_bytes: int = 400_000, hops: int = 3, client: httpx.AsyncClient | None = None,
                     checker=check_url) -> str:
    own = client is None
    c = client or httpx.AsyncClient(timeout=httpx.Timeout(15, connect=8), follow_redirects=False,
                                    headers={"User-Agent": "tds-agent/1.0"})
    try:
        cur = url
        for _ in range(hops + 1):
            try:
                cur = checker(cur)
            except UnsafeURL as e:
                return f"[fetch blocked: {e}]"
            async with c.stream("GET", cur) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    cur = str(httpx.URL(cur).join(r.headers["location"]))
                    continue
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > max_bytes:
                        break
                body = bytes(buf[:max_bytes]).decode("utf-8", "replace")
                return f"[HTTP {r.status_code}]\n{body}"
        return "[fetch blocked: too many redirects]"
    except httpx.HTTPError as e:
        return f"[fetch error: {type(e).__name__}]"
    finally:
        if own:
            await c.aclose()


def _write(path: str, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)


async def download_file(url: str, dest: str, *, max_bytes: int = 25_000_000, hops: int = 3,
                        client: httpx.AsyncClient | None = None, checker=check_url) -> str:
    """Save a public URL into the job workdir so offline sandboxed code can read it."""
    own = client is None
    c = client or httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), follow_redirects=False,
                                    headers={"User-Agent": "tds-agent/1.0"})
    try:
        cur = url
        for _ in range(hops + 1):
            try:
                cur = checker(cur)
            except UnsafeURL as e:
                return f"[download blocked: {e}]"
            async with c.stream("GET", cur) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    cur = str(httpx.URL(cur).join(r.headers["location"]))
                    continue
                if r.status_code != 200:
                    return f"[download failed: HTTP {r.status_code}]"
                n, buf = 0, bytearray()
                async for chunk in r.aiter_bytes():
                    n += len(chunk)
                    if n > max_bytes:
                        return f"[download aborted: larger than {max_bytes // 1_000_000} MB]"
                    buf += chunk
                await asyncio.to_thread(_write, dest, bytes(buf))
                return f"[saved {n} bytes to {dest.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}]"
        return "[download blocked: too many redirects]"
    except httpx.HTTPError as e:
        return f"[download error: {type(e).__name__}]"
    finally:
        if own:
            await c.aclose()
