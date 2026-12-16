"""Pictures from web pages (services/web_images.py)."""

import asyncio

from services import web_images as wi

PAGE = """<html><head><meta property="og:image" content="/og.jpg"></head><body>
<img src="/logo-icon.png" width="32" height="32" alt="logo">
<figure><img src="a.jpg" srcset="a-small.jpg 320w, a-large.jpg 1280w" alt="Bridge at night" width="800" height="600">
<figcaption>The bridge, 2024</figcaption></figure>
<img data-src="https://cdn.example.org/lazy.webp" alt="lazy">
<img src="data:image/png;base64,xxx"><img src="/diagram.svg" alt="svg">
<img src="/pixel.gif" width="1" height="1">
</body></html>"""


def test_a_pages_pictures_are_listed_without_icons_pixels_or_svg():
    imgs = wi.extract_images(PAGE, "https://example.org/news/item")
    urls = [i["url"] for i in imgs]
    assert urls == ["https://example.org/og.jpg", "https://example.org/news/a-large.jpg",
                    "https://cdn.example.org/lazy.webp"]
    assert imgs[1]["alt"] == "Bridge at night" and imgs[1]["caption"] == "The bridge, 2024"
    text = wi.tool_text("https://example.org/news/item", imgs)
    assert "URL: https://example.org/news/a-large.jpg" in text and "800×600" in text


def test_only_a_listed_picture_is_shown_and_through_the_app(monkeypatch):
    monkeypatch.setattr(wi, "_secret", lambda: b"k")
    trace = [{"name": "web_page_images", "output": wi.tool_text("https://example.org/x", [
        {"url": "https://example.org/a.jpg", "alt": "A", "caption": "", "width": None, "height": None}])}]
    answer = "Here: ![The bridge](https://example.org/a.jpg) and ![made up](https://evil.example/x.jpg)"
    out = wi.link_images(answer, "alice", trace)
    assert "![The bridge](/api/web-image?u=https%3A%2F%2Fexample.org%2Fa.jpg&s=" in out
    assert "evil.example" not in out and "(made up)" in out
    assert wi.sign("alice", "https://example.org/a.jpg") != wi.sign("bob", "https://example.org/a.jpg")


def test_the_route_refuses_a_bad_signature_and_private_addresses(monkeypatch):
    monkeypatch.setattr(wi, "_secret", lambda: b"k")
    url = "http://127.0.0.1/secret.png"
    assert asyncio.run(wi.fetch("alice", url, "wrong")) is None
    assert asyncio.run(wi.fetch("alice", url, wi.sign("alice", url))) is None   # loopback
    assert not wi._public_http("http://192.168.1.10/x.jpg")
    assert not wi._public_http("file:///etc/passwd")
