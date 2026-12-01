#!/usr/bin/env python3
"""
Mirrors Google DeepMind's official RSS feed (https://deepmind.google/blog/rss.xml),
enriches recent articles with clean full-text HTML for RSS readers such as Read You,
and outputs static files ready for GitHub Pages deployment.
"""

from __future__ import annotations

import concurrent.futures
import gzip
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, Tag

UPSTREAM_FEED_URL = "https://deepmind.google/blog/rss.xml"
UPSTREAM_SITE_URL = "https://deepmind.google"
SITE_BASE_URL = os.environ.get("SITE_BASE_URL", "https://1molchuan.github.io/deepmind-rss").rstrip("/")
FULL_TEXT_LIMIT = int(os.environ.get("FULL_TEXT_LIMIT", "30"))
DIST_DIR = Path(os.environ.get("DIST_DIR", "dist"))
USER_AGENT = "Mozilla/5.0 (compatible; DeepMindRSSMirror/1.0; +https://github.com/1molchuan/deepmind-rss)"

NS_ATOM = "http://www.w3.org/2005/Atom"
NS_MEDIA = "http://search.yahoo.com/mrss/"
NS_CONTENT = "http://purl.org/rss/1.0/modules/content/"
NS_DC = "http://purl.org/dc/elements/1.1/"

SKIP_IMAGE_CLASSES = {
    "dark-mode-alternative",
    "dark-mode-mobile",
    "light-mode-mobile",
}


def http_get(
    url: str,
    timeout: int = 20,
    accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
) -> tuple[bytes, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Encoding": "gzip, identity",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return data, resp.geturl()


def load_previous_cache() -> dict[str, dict[str, str]]:
    cache_path = DIST_DIR / "articles-cache.json"
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    remote_cache_url = f"{SITE_BASE_URL}/articles-cache.json"
    try:
        raw, _ = http_get(remote_cache_url, timeout=10)
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            print(f"Loaded {len(data)} cached articles from {remote_cache_url}")
            return data
    except Exception:
        pass
    return {}


def absolutize_url(url: str | None, base_url: str = UPSTREAM_SITE_URL) -> str:
    if not url:
        return ""
    return urllib.parse.urljoin(base_url, url.strip())


def clean_inline_html(tag: Tag, base_url: str = UPSTREAM_SITE_URL) -> str:
    """Renders clean semantic inline/block HTML preserving links, formatting, and code."""
    clone = BeautifulSoup(str(tag), "html.parser")
    for unwanted in clone.find_all(["script", "style", "noscript", "svg", "button", "input", "form"]):
        unwanted.decompose()
    for a in clone.find_all("a"):
        href = a.get("href")
        if href:
            a["href"] = absolutize_url(href, base_url)
        for attr in list(a.attrs.keys()):
            if attr != "href":
                del a[attr]
    for el in clone.find_all(True):
        if el.name == "a":
            continue
        if el.name == "img":
            src = absolutize_url(el.get("src"), base_url)
            alt = el.get("alt", "")
            el.attrs = {"src": src}
            if alt:
                el["alt"] = alt
            continue
        el.attrs = {}
    return str(clone).strip()


def extract_article_content(
    article_html: str,
    base_url: str = UPSTREAM_SITE_URL,
    cover_thumb: str = "",
) -> tuple[str, str]:
    """Extracts (authors, clean_full_html) from deepmind.google or blog.google article pages."""
    soup = BeautifulSoup(article_html, "html.parser")

    parts: list[str] = []
    if cover_thumb:
        hi_res = re.sub(r"=w\d+-h\d+[^\s]*$", "=w1440-rw", cover_thumb)
        parts.append(f'<p><img src="{html.escape(hi_res, quote=True)}" alt="" /></p>')

    seen_img_srcs: set[str] = set()

    def append_content_from_root(container: Tag) -> None:
        for node in container.find_all(
            lambda t: isinstance(t, Tag)
            and (
                (t.name == "div" and "rich-text" in (t.get("class") or []))
                or (t.name == "blockquote")
                or (t.name in {"h2", "h3", "h4"} and not t.find_parent("div", class_="rich-text"))
                or (t.name == "img")
                or (t.name == "figcaption")
                or (t.name == "div" and "caption__text" in (t.get("class") or []))
            )
        ):
            if node.find_parent(
                lambda p: isinstance(p, Tag)
                and any(
                    k in " ".join(p.get("class") or []).lower()
                    for k in ("related", "share", "newsletter", "footer", "nav", "cookie", "ai-box")
                )
            ):
                continue

            if node.name == "div" and "rich-text" in (node.get("class") or []):
                for child in node.find_all(recursive=False):
                    if child.name in {"p", "h2", "h3", "h4", "ul", "ol", "pre", "table", "blockquote"}:
                        cleaned = clean_inline_html(child, base_url)
                        if cleaned and BeautifulSoup(cleaned, "html.parser").get_text(strip=True):
                            parts.append(cleaned)
            elif node.name == "blockquote":
                if node.find_parent("div", class_="rich-text"):
                    continue
                cleaned = clean_inline_html(node, base_url)
                if cleaned and BeautifulSoup(cleaned, "html.parser").get_text(strip=True):
                    parts.append(cleaned)
            elif node.name in {"h2", "h3", "h4"}:
                text = node.get_text(" ", strip=True)
                if text and text.lower() not in {
                    "related posts",
                    "related articles",
                    "related stories",
                    "share",
                    "posted in:",
                }:
                    parts.append(f"<{node.name}>{html.escape(text)}</{node.name}>")
            elif node.name == "img":
                img_classes = set(node.get("class") or [])
                if img_classes & SKIP_IMAGE_CLASSES:
                    continue
                src = absolutize_url(node.get("src"), base_url)
                if not src or src.startswith("data:") or src in seen_img_srcs:
                    continue
                seen_img_srcs.add(src)
                alt = html.escape(node.get("alt") or "", quote=True)
                parts.append(f'<p><img src="{html.escape(src, quote=True)}" alt="{alt}" /></p>')
            elif node.name == "figcaption" or (
                node.name == "div" and "caption__text" in (node.get("class") or [])
            ):
                cap_text = node.get_text(" ", strip=True)
                if cap_text:
                    parts.append(f"<figcaption>{html.escape(cap_text)}</figcaption>")

    # Layout A: blog.google (many deepmind.google/blog/* posts redirect here)
    blog_google_body = soup.find("div", class_=lambda c: c and "article-container__content" in c)
    if blog_google_body is not None:
        author_names = [
            re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            for el in soup.select(".uni-article-hero__author-info")
            if el.get_text(strip=True)
        ]
        authors = ", ".join(dict.fromkeys(author_names))
        append_content_from_root(blog_google_body)
        if len(parts) > (1 if cover_thumb else 0):
            return authors, "\n".join(parts).strip()

    # Layout B: deepmind.google native blog layout
    main = soup.find("main", id="page-content") or soup.find("main") or soup.find("article") or soup.body
    if not main:
        return "", ""

    authors = ""
    cover_sec = main.find("section", class_=lambda c: c and "section-cover" in c)
    if cover_sec:
        cover_text = cover_sec.find("div", class_="cover__text")
        if cover_text:
            author_p = cover_text.find("p")
            if author_p:
                authors = re.sub(r"\s+", " ", author_p.get_text(" ", strip=True)).strip()

    sections = main.find_all("section", recursive=False)
    if sections:
        for sec in sections:
            sec_classes = set(sec.get("class") or [])
            if "section-cover" in sec_classes or "section--grey" in sec_classes:
                continue
            heading = sec.find(["h2", "h3"])
            if heading and heading.get_text(strip=True).lower() in {
                "related posts",
                "related articles",
                "more from google deepmind",
                "latest stories",
            }:
                continue
            append_content_from_root(sec)
    else:
        append_content_from_root(main)

    # Ensure we actually extracted prose, not just the cover thumbnail
    if len(parts) <= (1 if cover_thumb else 0):
        return authors, ""

    return authors, "\n".join(parts).strip()


def fetch_and_extract_one(link: str, thumb: str) -> tuple[str, str, str]:
    try:
        raw_bytes, final_url = http_get(link, timeout=20)
        raw_html = raw_bytes.decode("utf-8", errors="replace")
        authors, body_html = extract_article_content(
            raw_html, base_url=final_url, cover_thumb=thumb
        )
        return link, authors, body_html
    except Exception as exc:
        print(f"Warn: failed to fetch {link}: {exc}", file=sys.stderr)
        return link, "", ""


def build_rss_xml(
    channel_meta: dict[str, str],
    items: list[dict[str, Any]],
    self_url: str,
    include_full_content: bool,
) -> str:
    now_rfc = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<rss version="2.0" '
            f'xmlns:atom="{NS_ATOM}" '
            f'xmlns:media="{NS_MEDIA}" '
            f'xmlns:content="{NS_CONTENT}" '
            f'xmlns:dc="{NS_DC}">'
        ),
        "  <channel>",
        f"    <title>{html.escape(channel_meta['title'])}</title>",
        f"    <link>{html.escape(channel_meta['link'])}</link>",
        f"    <description>{html.escape(channel_meta['description'])}</description>",
        f'    <atom:link href="{html.escape(self_url, quote=True)}" rel="self" type="application/rss+xml" />',
        f"    <language>{html.escape(channel_meta.get('language', 'en'))}</language>",
        f"    <lastBuildDate>{html.escape(channel_meta.get('lastBuildDate') or now_rfc)}</lastBuildDate>",
        "    <generator>DeepMind RSS Mirror (GitHub Actions + GitHub Pages)</generator>",
    ]

    for item in items:
        lines.append("    <item>")
        lines.append(f"      <title>{html.escape(item['title'])}</title>")
        lines.append(f"      <link>{html.escape(item['link'])}</link>")
        lines.append(f"      <guid isPermaLink=\"true\">{html.escape(item['guid'])}</guid>")
        if item.get("pubDate"):
            lines.append(f"      <pubDate>{html.escape(item['pubDate'])}</pubDate>")
        if include_full_content and item.get("author"):
            lines.append(f"      <dc:creator>{html.escape(item['author'])}</dc:creator>")
        desc = item.get("description", "")
        lines.append(f"      <description>{html.escape(desc)}</description>")
        if include_full_content and item.get("fullHtml"):
            safe_cdata = item["fullHtml"].replace("]]>", "]]]]><![CDATA[>")
            lines.append(f"      <content:encoded><![CDATA[{safe_cdata}]]></content:encoded>")
        thumb = item.get("thumbnail", "")
        if thumb:
            escaped_thumb = html.escape(thumb, quote=True)
            lines.append(f'      <media:thumbnail url="{escaped_thumb}" />')
            lines.append(f'      <media:content medium="image" url="{escaped_thumb}" />')
        lines.append("    </item>")

    lines.append("  </channel>")
    lines.append("</rss>")
    return "\n".join(lines) + "\n"


def build_opml(full_rss_url: str, raw_rss_url: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<opml version="2.0">
  <head>
    <title>Google DeepMind RSS Mirror</title>
  </head>
  <body>
    <outline text="Google DeepMind" title="Google DeepMind">
      <outline type="rss" text="Google DeepMind Blog (Full Text)" title="Google DeepMind Blog (Full Text)" xmlUrl="{html.escape(full_rss_url, quote=True)}" htmlUrl="https://deepmind.google/blog/" />
      <outline type="rss" text="Google DeepMind Blog (Summary Mirror)" title="Google DeepMind Blog (Summary Mirror)" xmlUrl="{html.escape(raw_rss_url, quote=True)}" htmlUrl="https://deepmind.google/blog/" />
    </outline>
  </body>
</opml>
"""


def build_index_html(items: list[dict[str, Any]], full_rss_url: str, raw_rss_url: str, opml_url: str) -> str:
    updated_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cards = []
    for item in items[:25]:
        title = html.escape(item["title"])
        link = html.escape(item["link"], quote=True)
        desc = html.escape(item.get("description", ""))
        date_str = html.escape(item.get("pubDate", ""))
        badge = '<span class="badge">Full Text</span>' if item.get("fullHtml") else ""
        cards.append(
            f"""      <article class="card">
        <div class="meta">{date_str} {badge}</div>
        <h2><a href="{link}" target="_blank" rel="noopener">{title}</a></h2>
        <p>{desc}</p>
      </article>"""
        )
    cards_html = "\n".join(cards)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Google DeepMind RSS Mirror</title>
  <link rel="alternate" type="application/rss+xml" title="Google DeepMind Blog (Full Text)" href="{html.escape(full_rss_url, quote=True)}" />
  <style>
    :root {{ color-scheme: light dark; --bg: #f8f9fa; --card: #ffffff; --text: #1a1c1e; --muted: #5f6368; --accent: #1a73e8; --border: #e0e3e7; }}
    @media (prefers-color-scheme: dark) {{ :root {{ --bg: #111318; --card: #1a1d24; --text: #e3e2e6; --muted: #9aa0a6; --accent: #8ab4f8; --border: #2c303a; }} }}
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.6; }}
    .wrap {{ max-width: 780px; margin: 0 auto; padding: 32px 20px 64px; }}
    h1 {{ margin: 0 0 8px; font-size: 1.8rem; }}
    .sub {{ color: var(--muted); margin: 0 0 24px; font-size: 0.95rem; }}
    .feeds {{ display: grid; gap: 12px; margin-bottom: 28px; }}
    .feed-box {{ background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 14px 16px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }}
    .feed-box code {{ font-size: 0.85rem; word-break: break-all; color: var(--accent); }}
    .btn {{ background: var(--accent); color: #fff; border: none; border-radius: 10px; padding: 7px 14px; font-size: 0.85rem; cursor: pointer; text-decoration: none; font-weight: 600; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 16px 18px; margin-bottom: 12px; }}
    .card h2 {{ margin: 4px 0 8px; font-size: 1.08rem; }}
    .card h2 a {{ color: var(--text); text-decoration: none; }}
    .card h2 a:hover {{ color: var(--accent); }}
    .card p {{ margin: 0; color: var(--muted); font-size: 0.92rem; }}
    .meta {{ font-size: 0.8rem; color: var(--muted); display: flex; align-items: center; gap: 8px; }}
    .badge {{ background: color-mix(in srgb, var(--accent) 16%, transparent); color: var(--accent); padding: 1px 8px; border-radius: 999px; font-weight: 600; font-size: 0.72rem; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Google DeepMind RSS Mirror</h1>
    <p class="sub">Auto-synced every 2 hours via GitHub Actions for Read You &amp; RSS readers · Last updated: {updated_utc}</p>
    <div class="feeds">
      <div class="feed-box">
        <div>
          <strong>Full-Text RSS (Recommended for Read You)</strong><br />
          <code>{html.escape(full_rss_url)}</code>
        </div>
        <button class="btn" onclick="navigator.clipboard.writeText('{html.escape(full_rss_url, quote=True)}');this.textContent='Copied!'">Copy URL</button>
      </div>
      <div class="feed-box">
        <div>
          <strong>Summary Mirror RSS</strong><br />
          <code>{html.escape(raw_rss_url)}</code>
        </div>
        <button class="btn" onclick="navigator.clipboard.writeText('{html.escape(raw_rss_url, quote=True)}');this.textContent='Copied!'">Copy URL</button>
      </div>
      <div class="feed-box">
        <div>
          <strong>OPML Import File</strong><br />
          <code>{html.escape(opml_url)}</code>
        </div>
        <a class="btn" href="{html.escape(opml_url, quote=True)}">Download OPML</a>
      </div>
    </div>
{cards_html}
  </div>
</body>
</html>
"""


def main() -> None:
    print(f"Fetching upstream feed: {UPSTREAM_FEED_URL}")
    raw_xml, _ = http_get(
        UPSTREAM_FEED_URL,
        timeout=25,
        accept="application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    )
    raw_xml = raw_xml.lstrip()
    root = ET.fromstring(raw_xml)
    channel = root.find("channel")
    if channel is None:
        raise RuntimeError("Upstream RSS missing <channel> element")

    channel_meta = {
        "title": (channel.findtext("title") or "Google DeepMind News").strip(),
        "link": (channel.findtext("link") or "https://deepmind.google/blog/").strip(),
        "description": (channel.findtext("description") or "").strip(),
        "language": (channel.findtext("language") or "en").strip(),
        "lastBuildDate": (channel.findtext("lastBuildDate") or "").strip(),
    }

    items: list[dict[str, Any]] = []
    for item_el in channel.findall("item"):
        title = (item_el.findtext("title") or "").strip()
        link = (item_el.findtext("link") or "").strip()
        guid = (item_el.findtext("guid") or link).strip()
        desc = (item_el.findtext("description") or "").strip()
        pub_date = (item_el.findtext("pubDate") or "").strip()
        thumb_el = item_el.find(f"{{{NS_MEDIA}}}thumbnail")
        content_el = item_el.find(f"{{{NS_MEDIA}}}content")
        thumb = ""
        if thumb_el is not None and thumb_el.get("url"):
            thumb = thumb_el.get("url", "").strip()
        elif content_el is not None and content_el.get("url"):
            thumb = content_el.get("url", "").strip()
        if title and link:
            items.append(
                {
                    "title": title,
                    "link": link,
                    "guid": guid,
                    "description": desc,
                    "pubDate": pub_date,
                    "thumbnail": thumb,
                    "author": "",
                    "fullHtml": "",
                }
            )

    print(f"Parsed {len(items)} items from upstream feed")

    cache = load_previous_cache()
    to_fetch: list[dict[str, Any]] = []
    for item in items[:FULL_TEXT_LIMIT]:
        cached = cache.get(item["link"])
        if cached and cached.get("fullHtml"):
            item["author"] = cached.get("author", "")
            item["fullHtml"] = cached["fullHtml"]
        else:
            to_fetch.append(item)

    if to_fetch:
        print(f"Fetching full text for {len(to_fetch)} new article(s)...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = {
                pool.submit(fetch_and_extract_one, item["link"], item["thumbnail"]): item
                for item in to_fetch
            }
            for fut in concurrent.futures.as_completed(futures):
                item = futures[fut]
                _, author, body_html = fut.result()
                if body_html:
                    item["author"] = author
                    item["fullHtml"] = body_html
                    cache[item["link"]] = {"author": author, "fullHtml": body_html}

    # Prune cache to current feed links to prevent unbounded growth
    active_links = {item["link"] for item in items}
    pruned_cache = {k: v for k, v in cache.items() if k in active_links}

    full_rss_url = f"{SITE_BASE_URL}/rss.xml"
    raw_rss_url = f"{SITE_BASE_URL}/raw.xml"
    opml_url = f"{SITE_BASE_URL}/deepmind.opml"

    full_xml = build_rss_xml(channel_meta, items, self_url=full_rss_url, include_full_content=True)
    summary_xml = build_rss_xml(channel_meta, items, self_url=raw_rss_url, include_full_content=False)

    # Validate generated XML strictly before publishing
    ET.fromstring(full_xml.encode("utf-8"))
    ET.fromstring(summary_xml.encode("utf-8"))

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    (DIST_DIR / "rss.xml").write_text(full_xml, encoding="utf-8")
    (DIST_DIR / "feed.xml").write_text(full_xml, encoding="utf-8")
    (DIST_DIR / "raw.xml").write_text(summary_xml, encoding="utf-8")
    (DIST_DIR / "deepmind.opml").write_text(build_opml(full_rss_url, raw_rss_url), encoding="utf-8")
    (DIST_DIR / "index.html").write_text(
        build_index_html(items, full_rss_url, raw_rss_url, opml_url), encoding="utf-8"
    )
    (DIST_DIR / "articles-cache.json").write_text(
        json.dumps(pruned_cache, ensure_ascii=False), encoding="utf-8"
    )
    (DIST_DIR / ".nojekyll").write_text("", encoding="utf-8")

    enriched_count = sum(1 for it in items if it.get("fullHtml"))
    print(f"Done! Wrote {len(items)} items ({enriched_count} full-text) to {DIST_DIR}/")


if __name__ == "__main__":
    main()
