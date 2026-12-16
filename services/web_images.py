"""Pictures from web pages, for the chat (tool `web_page_images`).

The model asks for a page's pictures; code lists them (`list_images`: the
page's own `<img>`, `<picture>` and `og:image`, with alt text and caption —
through headless Chromium when crawl4ai is installed, since many pages only
fill their images in with JavaScript, else from the plain HTML). To show one,
the model writes `![description](url)` with a listed URL; before the answer is
stored, `link_images` turns every such URL a tool listed this turn into the
app's own route (`/api/web-image`, signed for the user), and any other external
picture into its description — a URL the model made up is never loaded or linked.

The route (`fetch`) loads the picture server-side, so the user's browser never
talks to the site: http(s) only, no private, loopback or link-local address
(a page may point an <img> at the LAN), an image content type (never SVG,
which can carry script), at most `MAX_BYTES`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import socket
import urllib.parse

log = logging.getLogger(__name__)

MAX_IMAGES = 20
MAX_BYTES = 10 * 1024 * 1024
#: Declared sizes below this are icons, buttons, tracking pixels.
MIN_SIDE = 80
_SKIP_RE = re.compile(r"(?:^|[/_.-])(?:sprite|pixel|spacer|blank|1x1|tracking|badge|icon|favicon)(?:[/_.-]|$)",
                      re.IGNORECASE)
_IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "image/bmp")
_MD_IMG_RE = re.compile(r"!\[([^\]\n]*)\]\((https?://[^\s)]+)\)")
TOOL = "web_page_images"


# ── listing ──────────────────────────────────────────────────────────────────


def _int(v) -> int | None:
    try:
        return int(str(v).strip().removesuffix("px"))
    except (TypeError, ValueError):
        return None


def _best_src(el) -> str:
    """An element's picture URL: the largest srcset entry, else src or a lazy
    loader's data-src."""
    srcset = el.get("srcset") or el.get("data-srcset") or ""
    best, best_w = "", -1
    for part in srcset.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        w = _int(bits[1].rstrip("wx")) if len(bits) > 1 else 0
        if (w or 0) > best_w:
            best, best_w = bits[0], w or 0
    return best or el.get("data-src") or el.get("data-lazy-src") or el.get("data-original") or el.get("src") or ""


def extract_images(html: str, base_url: str) -> list[dict]:
    """`[{url, alt, caption, width, height}]` of a page's pictures, page order,
    the og:image first. Icons, pixels and data: URIs are left out."""
    from lxml import html as lhtml

    try:
        doc = lhtml.fromstring(html)
    except Exception:  # noqa: BLE001 — not HTML
        return []
    out: list[dict] = []
    seen: set[str] = set()

    def add(src: str, alt: str = "", caption: str = "", w=None, h=None) -> None:
        src = (src or "").strip()
        if not src or src.startswith("data:"):
            return
        url = urllib.parse.urljoin(base_url, src)
        if not url.startswith(("http://", "https://")) or url in seen:
            return
        path = urllib.parse.urlsplit(url).path.lower()
        if path.endswith(".svg") or _SKIP_RE.search(path):
            return
        if (w is not None and w < MIN_SIDE) or (h is not None and h < MIN_SIDE):
            return
        seen.add(url)
        out.append({"url": url, "alt": " ".join((alt or "").split())[:200],
                    "caption": " ".join((caption or "").split())[:300], "width": w, "height": h})

    for meta in doc.xpath("//meta[@property='og:image' or @name='og:image' or @name='twitter:image']"):
        add(meta.get("content") or "", alt="og:image")
    for el in doc.xpath("//img | //picture/source"):
        img = el if el.tag == "img" else None
        fig = next((a for a in el.iterancestors() if a.tag == "figure"), None)
        caption = ""
        if fig is not None:
            cap = fig.find(".//figcaption")
            caption = cap.text_content() if cap is not None else ""
        add(_best_src(el), alt=(img.get("alt") if img is not None else "") or "",
            caption=caption, w=_int(el.get("width")), h=_int(el.get("height")))
        if len(out) >= MAX_IMAGES * 2:
            break
    return out[:MAX_IMAGES]


async def _page_html(url: str) -> str:
    """The rendered page through headless Chromium when crawl4ai is there, else
    the plain HTML."""
    try:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

        browser = BrowserConfig(headless=True, java_script_enabled=True, user_agent_mode="random")
        run = CrawlerRunConfig(cache_mode=CacheMode.BYPASS, wait_until="domcontentloaded",
                               page_timeout=45_000, delay_before_return_html=2.0, magic=True,
                               scan_full_page=True)

        async def _run() -> str:
            async with AsyncWebCrawler(config=browser) as crawler:
                result = await crawler.arun(url=url, config=run)
            return getattr(result, "html", "") or ""

        html = await asyncio.wait_for(_run(), timeout=90)
        if html:
            return html
    except Exception as exc:  # noqa: BLE001 — no crawl4ai, or the browser failed: plain HTML
        log.debug("crawl4ai images failed for %s: %s", url, exc)
    import httpx

    async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"}) as c:
        r = await c.get(url)
        r.raise_for_status()
        return r.text


async def list_images(url: str) -> list[dict]:
    if not _public_http(url):
        raise ValueError("not a public http(s) address")
    return extract_images(await _page_html(url), url)


def tool_text(url: str, images: list[dict]) -> str:
    if not images:
        return f"No pictures found on {url}."
    lines = [f"Pictures on {url} ({len(images)}). To show one, write ![short description](URL) "
             "with the URL exactly as listed:"]
    for i, im in enumerate(images, 1):
        size = f" {im['width']}×{im['height']}" if im.get("width") and im.get("height") else ""
        text = " — ".join(x for x in (im.get("alt"), im.get("caption")) if x and x != "og:image")
        tag = " (the page's preview picture)" if im.get("alt") == "og:image" else ""
        lines.append(f"[{i}]{tag}{size} {text or 'no description'}\n    URL: {im['url']}")
    return "\n".join(lines)


# ── showing ──────────────────────────────────────────────────────────────────


def listed_urls(trace: list[dict]) -> set[str]:
    """Every picture URL `web_page_images` listed this turn."""
    out: set[str] = set()
    for t in trace or []:
        if t.get("name") != TOOL:
            continue
        text = str(t.get("output_full") or t.get("output") or "")
        out.update(re.findall(r"^\s*URL: (\S+)$", text, re.MULTILINE))
    return out


def _secret() -> bytes:
    from config.settings import settings

    return hashlib.sha256(("web-image:" + settings.storage_secret).encode()).digest()


def sign(user: str, url: str) -> str:
    return hmac.new(_secret(), json.dumps([user, url]).encode(), hashlib.sha256).hexdigest()[:32]


def route(user: str, url: str) -> str:
    return "/api/web-image?" + urllib.parse.urlencode({"u": url, "s": sign(user, url)})


def link_images(text: str, user: str, trace: list[dict]) -> str:
    """Before an answer is stored: a picture a tool listed this turn is shown
    through the app's route; any other external picture becomes its link
    text — never loaded."""
    allowed = listed_urls(trace)

    def sub(m: re.Match) -> str:
        alt, url = m.group(1), m.group(2)
        if url in allowed:
            return f"![{alt}]({route(user, url)})"
        return f"({alt})" if alt.strip() else ""  # never load or link a made-up URL

    return _MD_IMG_RE.sub(sub, text)


def _public_http(url: str) -> bool:
    """http(s) to a host that resolves only to public addresses."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return False
    return True


async def fetch(user: str, url: str, signature: str) -> tuple[bytes, str] | None:
    """The picture for the route, or None (bad signature, not public, not an
    image, too large)."""
    if not user or not hmac.compare_digest(sign(user, url), signature or ""):
        return None
    if not await asyncio.to_thread(_public_http, url):
        return None
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False,
                                     headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*"}) as c:
            current = url
            for _hop in range(4):  # redirects one at a time: each target is checked again
                async with c.stream("GET", current) as r:
                    if r.is_redirect:
                        nxt = urllib.parse.urljoin(current, r.headers.get("location", ""))
                        if not await asyncio.to_thread(_public_http, nxt):
                            return None
                        current = nxt
                        continue
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    if r.status_code != 200 or ctype not in _IMAGE_TYPES:
                        return None
                    data = b""
                    async for chunk in r.aiter_bytes():
                        data += chunk
                        if len(data) > MAX_BYTES:
                            return None
                    return data, ctype
    except Exception as exc:  # noqa: BLE001
        log.debug("web image %s failed: %s", url, exc)
    return None
