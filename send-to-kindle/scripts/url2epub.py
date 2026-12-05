#!/usr/bin/env python3
"""Fetch article URLs as clean content and build Kindle-ready EPUB files (pure Python, no pandoc needed).

Usage:
  python3 -I url2epub.py <input_file_or_url> [--bundle] [--no-images] [--no-cover] [--out DIR]

Fetch strategy per URL (first valid result with >=150 words wins):
  1. Substack JSON API   (Substack posts; fastest, cleanest metadata)
  2. defuddle.md         (~1.5 s, markdown + metadata)
  3. r.jina.ai           (~5-7 s, renders JavaScript)
  4. markdown.new        (fallback)
Several URLs are fetched in parallel (up to 4 at a time).

EPUB is built directly in Python using markdown + ebooklib + Pillow (pre-installed; no pandoc required).
Images are fetched in parallel, resized to <=1200px wide, and converted to Kindle-safe JPEG.

Prints:
  OUTPUT_DIR <dir>
  OK <file> | <title> | via <source>
  FAIL <url> | <reason>
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import hashlib
import html as html_lib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from ebooklib import epub
import markdown as md_lib
from PIL import Image

UA = "Mozilla/5.0 (compatible; send-to-kindle/1.0; +https://github.com/dungnt95/send-to-kindle)"
MIN_WORDS = 150
HERE = os.path.dirname(os.path.abspath(__file__))
CSS = os.path.join(HERE, "kindle.css")


def curl(url, timeout=25):
    r = subprocess.run(
        ["curl", "-sS", "-L", "--max-time", str(timeout), "-A", UA, "-w", "\n%{http_code}", url],
        capture_output=True,
    )
    out = r.stdout.decode("utf-8", "replace")
    body, _, code = out.rpartition("\n")
    return (int(code) if code.isdigit() else 0), body


def curl_bytes(url, timeout=15):
    r = subprocess.run(
        ["curl", "-sS", "-L", "--max-time", str(timeout), "-A", UA, url],
        capture_output=True,
    )
    return r.stdout if r.returncode == 0 else b""


def clean_url(u):
    p = urlparse(u)
    return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))


def words(text):
    return len(re.findall(r"\w+", re.sub(r"!?\[[^\]]*\]\([^)]*\)", " ", text)))


# ---------- fetchers ----------

def fetch_substack(url):
    m = re.match(r"https?://([^/]+)/p/([^/?#]+)", url)
    if not m:
        return None
    code, body = curl(f"https://{m.group(1)}/api/v1/posts/{m.group(2)}", 20)
    if code != 200:
        return None
    try:
        d = json.loads(body)
    except ValueError:
        return None
    body_html = d.get("body_html") or ""
    if d.get("audience") not in (None, "everyone") and words(re.sub("<[^>]+>", " ", body_html)) < 400:
        return None
    if not body_html:
        return None
    body_html = re.sub(r"<svg\b.*?</svg>", "", body_html, flags=re.S)
    body_html = re.sub(
        r'<div class="(?:subscription-widget-wrap|captioned-button-wrap)[^"]*".*?</form>\s*</div>\s*</div>',
        "", body_html, flags=re.S,
    )
    body_html = re.sub(r'<p class="button-wrapper".*?</p>', "", body_html, flags=re.S)
    body_html = re.sub(r"<form\b.*?</form>", "", body_html, flags=re.S)
    sub = d.get("subtitle") or ""
    if sub:
        body_html = f"<p><em>{html_lib.escape(sub)}</em></p>\n" + body_html
    return {
        "title": d.get("title") or "",
        "author": ", ".join(b.get("name", "") for b in d.get("publishedBylines") or []),
        "date": (d.get("post_date") or "")[:10],
        "fmt": "html",
        "body": body_html,
    }


def split_frontmatter(md):
    meta = {}
    if md.startswith("---\n"):
        end = md.find("\n---", 4)
        if end != -1:
            for line in md[4:end].splitlines():
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip().strip('"')
            md = md[end + 4:].lstrip("\n")
    return meta, md


def fetch_defuddle(url):
    code, md = curl("https://defuddle.md/" + url, 25)
    if code != 200:
        return None
    meta, body = split_frontmatter(md)
    return {
        "title": meta.get("title", ""),
        "author": meta.get("author", ""),
        "date": meta.get("published", "")[:10],
        "fmt": "markdown",
        "body": body,
    }


def parse_jina_style(md):
    title = (re.search(r"^Title:\s*(.+)$", md, re.M) or [None, ""])[1].strip()
    date = (re.search(r"^Published Time:\s*(\S+)", md, re.M) or [None, ""])[1][:10]
    _, sep, body = md.partition("Markdown Content:")
    body = body if sep else md
    _, body = split_frontmatter(body.lstrip())
    body = re.sub(r'```(?:json)?\s*\{"@context".*?```', "", body, flags=re.S)
    return title, date, body


def fetch_jina(url):
    code, md = curl("https://r.jina.ai/" + url, 25)
    if code != 200:
        return None
    t, d, b = parse_jina_style(md)
    return {"title": t, "author": "", "date": d, "fmt": "markdown", "body": b}


def fetch_markdown_new(url):
    code, md = curl("https://markdown.new/" + url, 25)
    if code != 200:
        return None
    t, d, b = parse_jina_style(md)
    return {"title": t, "author": "", "date": d, "fmt": "markdown", "body": b}


def valid_article(art):
    if not art or not art.get("body"):
        return False
    text = re.sub("<[^>]+>", " ", art["body"]) if art["fmt"] == "html" else art["body"]
    return words(text) >= MIN_WORDS


def fetch(url):
    reasons = []
    # 1. Fast path for Substack
    if "/p/" in url:
        try:
            art = fetch_substack(url)
            if valid_article(art):
                art["source"] = "substack-api"
                art["title"] = art["title"] or url
                return art, None
        except Exception as e:  # noqa: BLE001
            reasons.append(f"substack-api: {e}")

    # 2-4. Fallback chain. Sequential on purpose: defuddle.md usually answers in ~1.5 s,
    # so racing it against r.jina.ai (~6 s) would only add load and waiting.
    for name, fn in (("defuddle.md", fetch_defuddle), ("r.jina.ai", fetch_jina),
                     ("markdown.new", fetch_markdown_new)):
        try:
            art = fn(url)
        except Exception as e:  # noqa: BLE001
            reasons.append(f"{name}: {e}")
            continue
        if valid_article(art):
            art["source"] = name
            art["title"] = art["title"] or url
            return art, None
        reasons.append(f"{name}: too short or failed")

    return None, "; ".join(reasons) or "all fetchers failed (paywall / login / blocked?)"


# ---------- normalize & render to clean XHTML ----------

def kindle_image_url(u):
    return re.sub(r"(substackcdn\.com/image/fetch/[^/\s)\"']*?)f_(?:webp|auto)", r"\1f_jpg", u)


def clean_markdown(body, title):
    body = re.sub(r"\[(!\[[^\]]*\]\([^)]*\))\]\([^)]*\)", r"\1", body)
    body = re.sub(r"(?<!!)\[\s*\]\([^)]*\)", "", body)
    body = re.sub(r"\{[#.][^}\n]*\}", "", body)
    lines = body.lstrip().splitlines()
    if lines and lines[0].startswith("# ") and lines[0][2:].strip().lower() == title.strip().lower():
        lines = lines[1:]
    out, fence = [], False
    for ln in lines:
        if ln.startswith("```"):
            fence = not fence
        out.append("#" + ln if not fence and re.match(r"#{1,5} ", ln) else ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def article_to_html(art, base_url, no_images=False):
    if art["fmt"] == "html":
        raw_html = art["body"]
    else:
        md = clean_markdown(art["body"], art["title"])
        raw_html = md_lib.markdown(
            md,
            extensions=["extra", "fenced_code", "tables", "sane_lists"],
        )

    soup = BeautifulSoup(raw_html, "lxml")
    # Strip scripts, styles, forms, iframes, svgs
    for tag in soup(["script", "style", "form", "iframe", "svg", "noscript", "button"]):
        tag.decompose()

    # In-page links (footnotes like #f1n) point to anchors lost in extraction -> plain text
    for a in soup.find_all("a", href=True):
        if a["href"].startswith("#"):
            a.unwrap()
    # <picture>/<source> point at remote WebP files; keep only the <img> inside.
    # unwrap(), not decompose(): lxml may nest the <img> inside <source>.
    for tag in soup.find_all(["source", "picture"]):
        tag.unwrap()

    img_urls = []
    for img in soup.find_all("img"):
        if no_images:
            img.decompose()
            continue
        src = (img.get("src") or img.get("data-src") or "").strip()
        if not src or src.startswith("data:image/svg"):
            img.decompose()
            continue
        abs_url = kindle_image_url(urljoin(base_url, src))
        img["src"] = abs_url
        for attr in ("srcset", "sizes", "loading", "decoding", "width", "height", "style", "class"):
            img.attrs.pop(attr, None)
        img_urls.append(abs_url)

    body_tag = soup.body
    inner = body_tag.decode_contents() if body_tag else str(soup)
    return inner, img_urls


def download_and_optimize_image(url, max_w=1200, quality=82):
    """Download image and convert to Kindle-compatible JPEG."""
    raw = curl_bytes(url, timeout=15)
    if not raw or len(raw) < 100:
        return None
    try:
        im = Image.open(io.BytesIO(raw))
        if im.width < 20 or im.height < 20:
            return None  # skip 1x1 tracking pixels / tiny icons
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, "white")
            if im.mode == "P":
                im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1] if "A" in im.mode else None)
            im = bg
        else:
            im = im.convert("RGB")
        if im.width > max_w:
            im.thumbnail((max_w, max_w * 4), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def fetch_images_parallel(urls):
    unique = list(dict.fromkeys(urls))
    if not unique:
        return {}
    results = {}
    with ThreadPoolExecutor(max_workers=min(8, len(unique))) as pool:
        futs = {pool.submit(download_and_optimize_image, u): u for u in unique}
        for fut in as_completed(futs):
            u = futs[fut]
            data = fut.result()
            if data:
                results[u] = data
    return results


# ---------- EPUB builder (pure Python via ebooklib) ----------

def build_epub(chapters_data, title, author, out_file, cover_img_bytes=None, cover_sub="", no_cover=False, lang="vi"):
    """chapters_data: list of (url, art, inner_html, img_urls)."""
    book = epub.EpubBook()
    book.set_identifier(f"send-to-kindle-{hashlib.sha1(title.encode()).hexdigest()[:12]}-{datetime.now().strftime('%Y%m%d%H%M%S')}")
    book.set_title(title)
    book.set_language(lang)
    if author:
        book.add_author(author)

    css_text = open(CSS, encoding="utf-8").read() if os.path.exists(CSS) else ""
    nav_css = epub.EpubItem(
        uid="style_nav", file_name="style/kindle.css",
        media_type="text/css", content=css_text.encode("utf-8"),
    )
    book.add_item(nav_css)

    # Fetch all images across chapters in one parallel batch
    all_img_urls = [u for _, _, _, urls in chapters_data for u in urls]
    img_map = fetch_images_parallel(all_img_urls)

    # Embed images into EPUB
    url_to_epub_path = {}
    for idx, (u, data) in enumerate(img_map.items(), 1):
        fname = f"images/img_{idx:04d}.jpg"
        book.add_item(epub.EpubItem(
            uid=f"img_{idx:04d}", file_name=fname,
            media_type="image/jpeg", content=data,
        ))
        url_to_epub_path[u] = fname

    # Generate cover
    has_cover = False
    if not no_cover:
        try:
            sys.path.insert(0, HERE)
            from make_cover import make_cover
            with tempfile.TemporaryDirectory() as tmp:
                cover_src = ""
                if cover_img_bytes is None and all_img_urls:
                    for u in all_img_urls:
                        if u in img_map:
                            cover_img_bytes = img_map[u]
                            break
                if cover_img_bytes:
                    cover_src = os.path.join(tmp, "hero.jpg")
                    with open(cover_src, "wb") as f:
                        f.write(cover_img_bytes)
                cover_path = make_cover(title, cover_sub, cover_src, os.path.join(tmp, "cover.jpg"))
                with open(cover_path, "rb") as f:
                    book.set_cover("cover.jpg", f.read())
                has_cover = True
        except Exception as e:  # noqa: BLE001
            print(f"WARN cover skipped: {e}", file=sys.stderr)

    # Build chapters
    epub_chapters = []
    toc_links = []
    show_header = len(chapters_data) > 1 or not has_cover
    for idx, (url, art, inner_html, _) in enumerate(chapters_data, 1):
        soup = BeautifulSoup(inner_html, "lxml")
        for img in soup.find_all("img"):
            src = img.get("src", "")
            if src in url_to_epub_path:
                img["src"] = url_to_epub_path[src]
            else:
                img.decompose()
        cleaned_body = soup.body.decode_contents() if soup.body else str(soup)

        link = f'<a href="{html_lib.escape(url)}">{html_lib.escape(urlparse(url).netloc)}</a>'
        if show_header:
            meta = " · ".join(x for x in (art.get("author"), art.get("date")) if x)
            meta_html = f'<p class="meta">{html_lib.escape(meta) + " · " if meta else ""}{link}</p>'
            header_html = f"<h1>{html_lib.escape(art['title'])}</h1>\n{meta_html}"
        else:
            header_html = f'<p class="meta">{link}</p>'

        ch_file = f"ch_{idx:03d}.xhtml"
        ch = epub.EpubHtml(title=art["title"], file_name=ch_file, lang=lang)
        ch.content = f"{header_html}\n{cleaned_body}"
        ch.add_item(nav_css)
        book.add_item(ch)
        epub_chapters.append(ch)
        toc_links.append(epub.Link(ch_file, art["title"], f"ch_{idx:03d}"))

    book.toc = tuple(toc_links)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = epub_chapters  # nav stays in the manifest; the book opens on the article
    epub.write_epub(out_file, book, {})
    return os.path.exists(out_file) and os.path.getsize(out_file) > 0


def safe_filename(title, out_dir, max_bytes=180):
    name = unicodedata.normalize("NFC", title)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ") or "article"
    while len(name.encode("utf-8")) > max_bytes:
        name = name[:-1]
    name = name.rstrip(". ")
    path, k = os.path.join(out_dir, name + ".epub"), 2
    while os.path.exists(path):
        path, k = os.path.join(out_dir, f"{name} ({k}).epub"), k + 1
    return path


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__, file=sys.stderr)
        sys.exit(1)
    bundle = "--bundle" in args
    no_images = "--no-images" in args
    no_cover = "--no-cover" in args
    out_base = os.environ.get("KINDLE_OUT_DIR", os.path.expanduser("~/kindle-out"))
    if "--out" in args:
        out_base = args[args.index("--out") + 1]
    src = args[0]
    text = open(src, encoding="utf-8").read() if os.path.isfile(src) else src

    urls = []
    for u in re.findall(r"https?://[^\s<>\"]+", text):
        u = clean_url(re.sub(r"[\].,;:!?)]+$", "", u))
        if u not in urls:
            urls.append(u)
    if not urls:
        print("ERROR no URLs found in input", file=sys.stderr)
        sys.exit(1)

    out = os.path.join(out_base, datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    print("OUTPUT_DIR", out, flush=True)

    # Fetch URLs in parallel while preserving original order
    fetched = {}
    with ThreadPoolExecutor(max_workers=min(4, len(urls))) as pool:
        futs = {pool.submit(fetch, u): u for u in urls}
        for fut in as_completed(futs):
            u = futs[fut]
            fetched[u] = fut.result()

    items = []
    for u in urls:
        art, err = fetched[u]
        if not art:
            print(f"FAIL {u} | {err}", flush=True)
            continue
        inner_html, img_urls = article_to_html(art, u, no_images=no_images)
        items.append((u, art, inner_html, img_urls))

    if bundle and items:
        day = datetime.now().strftime("%Y-%m-%d")
        title = f"Kindle digest {day}"
        path = safe_filename(title, out)
        ok = build_epub(items, title, "", path, cover_sub=f"{len(items)} bài · {day}", no_cover=no_cover)
        for u, a, _, _ in items:
            print(f"OK {path} | {a['title']} | via {a['source']}" if ok else f"FAIL {u} | epub build failed", flush=True)
        return

    for u, a, inner_html, img_urls in items:
        path = safe_filename(a["title"], out)
        sub = " · ".join(x for x in (a.get("author"), urlparse(u).netloc) if x)
        ok = build_epub([(u, a, inner_html, img_urls)], a["title"], a["author"], path, cover_sub=sub, no_cover=no_cover)
        print(f"OK {path} | {a['title']} | via {a['source']}" if ok else f"FAIL {u} | epub build failed", flush=True)


if __name__ == "__main__":
    main()
