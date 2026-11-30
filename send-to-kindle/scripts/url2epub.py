#!/usr/bin/env python3
"""Fetch article URLs as clean content and build Kindle-ready EPUB files.

Usage:
  python3 -I url2epub.py <input_file_or_url> [--bundle] [--no-images] [--no-cover] [--out DIR]

Fetch order per URL (first one that returns real content wins):
  1. Substack JSON API   (only for Substack posts; fastest, cleanest, has metadata)
  2. defuddle.md         (https://defuddle.md/<url>  -> markdown + YAML frontmatter)
  3. r.jina.ai           (https://r.jina.ai/<url>    -> markdown, renders JS)
  4. markdown.new        (https://markdown.new/<url> -> markdown, may contain noise)

EPUB is built locally with pandoc. Prints:
  OUTPUT_DIR <dir>
  OK <file> | <title> | via <source>
  FAIL <url> | <reason>
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime
from urllib.parse import urlparse, urlunparse

UA = "Mozilla/5.0 (compatible; send-to-kindle/1.0)"
MIN_WORDS = 150  # below this the fetch is treated as failed (paywall, JS shell, error page)


def curl(url, timeout=45):
    r = subprocess.run(
        ["curl", "-sS", "-L", "--max-time", str(timeout), "-A", UA, "-w", "\n%{http_code}", url],
        capture_output=True,
    )
    out = r.stdout.decode("utf-8", "replace")
    body, _, code = out.rpartition("\n")
    return (int(code) if code.isdigit() else 0), body


def clean_url(u):
    """Drop tracking query (?r=..&utm_..) and fragment."""
    p = urlparse(u)
    return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))


def words(text):
    return len(re.findall(r"\w+", re.sub(r"!?\[[^\]]*\]\([^)]*\)", " ", text)))


# ---------- fetchers: each returns dict(title, author, date, fmt, body) or None ----------

def fetch_substack(url):
    m = re.match(r"https?://([^/]+)/p/([^/?#]+)", url)
    if not m:
        return None
    code, body = curl(f"https://{m.group(1)}/api/v1/posts/{m.group(2)}", 30)
    if code != 200:
        return None
    try:
        d = json.loads(body)
    except ValueError:
        return None
    html = d.get("body_html") or ""
    if d.get("audience") not in (None, "everyone") and words(re.sub("<[^>]+>", " ", html)) < 400:
        return None  # paid post, only a teaser is available
    if not html:
        return None
    # Drop Substack chrome: subscribe/share widgets, buttons, inline SVG icons
    html = re.sub(r"<svg\b.*?</svg>", "", html, flags=re.S)
    html = re.sub(r'<div class="(?:subscription-widget-wrap|captioned-button-wrap)[^"]*".*?</form>\s*</div>\s*</div>',
                  "", html, flags=re.S)
    html = re.sub(r'<p class="button-wrapper".*?</p>', "", html, flags=re.S)
    html = re.sub(r"<form\b.*?</form>", "", html, flags=re.S)
    sub =d.get("subtitle") or ""
    if sub:
        html = f"<p><em>{sub}</em></p>\n" + html
    return {
        "title": d.get("title") or "",
        "author": ", ".join(b.get("name", "") for b in d.get("publishedBylines") or []),
        "date": (d.get("post_date") or "")[:10],
        "fmt": "html",
        "body": html,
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
    code, md = curl("https://defuddle.md/" + url, 60)
    if code != 200:
        return None
    meta, body = split_frontmatter(md)
    return {"title": meta.get("title", ""), "author": meta.get("author", ""),
            "date": meta.get("published", "")[:10], "fmt": "markdown", "body": body}


def parse_jina_style(md):
    """r.jina.ai / markdown.new header: 'Title: ...', 'URL Source: ...', 'Markdown Content:'."""
    title = (re.search(r"^Title:\s*(.+)$", md, re.M) or [None, ""])[1]
    date = (re.search(r"^Published Time:\s*(\S+)", md, re.M) or [None, ""])[1][:10]
    _, sep, body = md.partition("Markdown Content:")
    body = body if sep else md
    _, body = split_frontmatter(body.lstrip())
    # markdown.new appends raw JSON-LD / code blocks of page metadata; drop them
    body = re.sub(r"```(?:json)?\s*\{\"@context\".*?```", "", body, flags=re.S)
    return title, date, body


def fetch_jina(url):
    code, md = curl("https://r.jina.ai/" + url, 60)
    if code != 200:
        return None
    t, d, b = parse_jina_style(md)
    return {"title": t, "author": "", "date": d, "fmt": "markdown", "body": b}


def fetch_markdown_new(url):
    code, md = curl("https://markdown.new/" + url, 60)
    if code != 200:
        return None
    t, d, b = parse_jina_style(md)
    return {"title": t, "author": "", "date": d, "fmt": "markdown", "body": b}


FETCHERS = [("substack-api", fetch_substack), ("defuddle.md", fetch_defuddle),
            ("r.jina.ai", fetch_jina), ("markdown.new", fetch_markdown_new)]


def fetch(url):
    reasons = []
    for name, fn in FETCHERS:
        try:
            art = fn(url)
        except Exception as e:  # noqa: BLE001
            reasons.append(f"{name}: {e}")
            continue
        if not art:
            continue
        text = re.sub("<[^>]+>", " ", art["body"]) if art["fmt"] == "html" else art["body"]
        if words(text) < MIN_WORDS:
            reasons.append(f"{name}: too short")
            continue
        art["source"] = name
        art["title"] = art["title"] or url
        return art, None
    return None, "; ".join(reasons) or "all fetchers failed (paywall / login / blocked?)"


# ---------- normalize to clean markdown ----------

HERE = os.path.dirname(os.path.abspath(__file__))
CSS = os.path.join(HERE, "kindle.css")
MD_OUT = "markdown-raw_html-native_divs-native_spans-link_attributes-bracketed_spans-fenced_divs-header_attributes"


def kindle_images(text):
    # Kindle rejects WebP inside EPUB; ask Substack's CDN for JPEG instead.
    return re.sub(r"(substackcdn\.com/image/fetch/[^/\s)\"']*?)f_(?:webp|auto)", r"\1f_jpg", text)


def md_escape(s):
    return re.sub(r"([\\`*_\[\]#<>])", r"\\\1", s)


def to_markdown(art):
    """Return clean markdown body for an article (no site chrome, no raw HTML, no attributes)."""
    body = art["body"]
    if art["fmt"] == "html":
        body = re.sub(r'\s(?:srcset|sizes|data-[\w-]+)="[^"]*"', "", body)
        r = subprocess.run(["pandoc", "-f", "html", "-t", MD_OUT, "--wrap=none"],
                           input=body.encode(), capture_output=True, check=True)
        body = r.stdout.decode()
    body = kindle_images(body)
    body = re.sub(r"\[(!\[[^\]]*\]\([^)]*\))\]\([^)]*\)", r"\1", body)  # unwrap linked images
    body = re.sub(r"(?<!!)\[\s*\]\([^)]*\)", "", body)                  # empty links
    # in-page links (footnotes like [1](#f1n)) point to anchors lost in conversion -> plain text
    body = re.sub(r"(?<!!)\[([^\]]*)\]\(#[^)]*\)", r"\1", body)
    body = re.sub(r"\{[#.][^}\n]*\}", "", body)                          # leftover {.class} attrs
    # drop a leading H1 that repeats the title (defuddle/jina often include it)
    lines = body.lstrip().splitlines()
    if lines and lines[0].startswith("# ") and lines[0][2:].strip().lower() == art["title"].strip().lower():
        lines = lines[1:]
    # demote headings so only the article title is H1 (one chapter per article)
    out, fence = [], False
    for ln in lines:
        if ln.startswith("```"):
            fence = not fence
        out.append("#" + ln if not fence and re.match(r"#{1,5} ", ln) else ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def first_image(md):
    m = re.search(r"!\[[^\]]*\]\(([^)\s]+)", md)
    return m.group(1) if m else ""


def strip_images(md):
    return re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)


def chapter_md(art, url, md):
    meta = " · ".join(x for x in (art.get("author"), art.get("date")) if x)
    link = f'<a href="{url}">{urlparse(url).netloc}</a>'
    return f"# {md_escape(art['title'])}\n\n<p class=\"meta\">{meta + ' · ' if meta else ''}{link}</p>\n\n{md}\n"


# ---------- EPUB ----------

def build_epub(chapters, title, author, out_file, cover_img="", cover_sub="", lang="vi"):
    """chapters: list of markdown strings (each starting with '# title')."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "book.md")
        with open(src, "w", encoding="utf-8") as f:
            f.write("\n\n".join(chapters))
        cmd = ["pandoc", src, "-f", "markdown", "-o", out_file, "--css", CSS,
               "--epub-title-page=false", "--split-level=1",
               "--metadata", f"title={title}", "--metadata", f"lang={lang}"]
        if author:
            cmd += ["--metadata", f"author={author}"]
        try:
            sys.path.insert(0, HERE)
            from make_cover import make_cover
            cover = make_cover(title, cover_sub, cover_img, os.path.join(tmp, "cover.jpg"))
            cmd += ["--epub-cover-image", cover]
        except Exception as e:  # noqa: BLE001  (Pillow missing etc. -> no cover, still build)
            print(f"WARN cover skipped: {e}", file=sys.stderr)
        r = subprocess.run(cmd, capture_output=True, timeout=300)
        ok = r.returncode == 0 and os.path.exists(out_file) and os.path.getsize(out_file) > 0
        return ok, r.stderr.decode()[-500:]


def safe_filename(title, out_dir, max_bytes=180):
    """Keep the title as-is (Vietnamese, spaces, punctuation); drop only characters
    that are invalid in filenames on Windows/macOS/Linux; add ' (2)' if it already exists."""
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
    if not shutil.which("pandoc"):
        print("ERROR pandoc not installed (apt-get install pandoc / brew install pandoc)", file=sys.stderr)
        sys.exit(1)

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

    items = []  # (url, art, markdown)
    for u in urls:
        art, err = fetch(u)
        if not art:
            print(f"FAIL {u} | {err}", flush=True)
            continue
        md = to_markdown(art)
        items.append((u, art, strip_images(md) if no_images else md))

    def make(group, title, author, path, cover_sub):
        img = "" if no_cover else first_image(group[0][2])
        chapters = [chapter_md(a, u, md) for u, a, md in group]
        ok, err = build_epub(chapters, title, author, path, img, cover_sub)
        if not ok and not no_images:  # a broken image download usually breaks pandoc; retry text-only
            chapters = [chapter_md(a, u, strip_images(md)) for u, a, md in group]
            ok, err = build_epub(chapters, title, author, path, img, cover_sub)
        return ok, err

    if bundle and items:
        day = datetime.now().strftime("%Y-%m-%d")
        path = safe_filename(f"Kindle digest {day}", out)
        ok, err = make(items, f"Kindle digest {day}", "", path, f"{len(items)} bài · {day}")
        for u, a, _ in items:
            print(f"OK {path} | {a['title']} | via {a['source']}" if ok else f"FAIL {u} | pandoc: {err}")
        return

    for i, (u, a, md) in enumerate(items, 1):
        path = safe_filename(a["title"], out)
        sub = " · ".join(x for x in (a.get("author"), urlparse(u).netloc) if x)
        ok, err = make([(u, a, md)], a["title"], a["author"], path, sub)
        print(f"OK {path} | {a['title']} | via {a['source']}" if ok else f"FAIL {u} | pandoc: {err}",
              flush=True)


if __name__ == "__main__":
    main()
