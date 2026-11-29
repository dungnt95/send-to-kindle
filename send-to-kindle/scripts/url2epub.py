#!/usr/bin/env python3
"""Fetch article URLs as clean content and build Kindle-ready EPUB files.

Usage:
  python3 -I url2epub.py <input_file_or_url> [--bundle] [--no-images] [--out DIR]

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


# ---------- EPUB ----------

def kindle_images(text):
    # Kindle rejects WebP inside EPUB; ask Substack's CDN for JPEG instead.
    return re.sub(r"(substackcdn\.com/image/fetch/[^/\s)\"']*?)f_(?:webp|auto)", r"\1f_jpg", text)


def strip_images(art):
    if art["fmt"] == "html":
        art["body"] = re.sub(r"<img[^>]*>", "", art["body"])
    else:
        art["body"] = re.sub(r"\[?!\[[^\]]*\]\([^)]*\)(\]\([^)]*\))?", "", art["body"])


def to_html_fragment(art, url):
    body = kindle_images(art["body"])
    if art["fmt"] == "markdown":
        r = subprocess.run(["pandoc", "-f", "markdown", "-t", "html"], input=body.encode(),
                           capture_output=True, check=True)
        body = r.stdout.decode()
    head = f'<p><small>{art["author"]} · {art["date"]} · <a href="{url}">nguồn</a></small></p>'
    return head + "\n" + body


def build_epub(parts, title, author, out_file, lang="vi"):
    """parts: list of (chapter_title, html_fragment)."""
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for i, (ct, frag) in enumerate(parts):
            p = os.path.join(tmp, f"{i:02d}.html")
            with open(p, "w", encoding="utf-8") as f:
                safe = ct.replace("<", "&lt;")
                f.write(f"<html><head><title>{safe}</title></head><body>"
                        f"<h1>{safe}</h1>\n{frag}</body></html>")
            files.append(p)
        cmd = ["pandoc", *files, "-f", "html", "-o", out_file, "--resource-path", tmp,
               "--metadata", f"title={title}", "--metadata", f"lang={lang}",
               "--split-level=1"]
        if author:
            cmd += ["--metadata", f"author={author}"]
        r = subprocess.run(cmd, capture_output=True, timeout=300)
        return r.returncode == 0 and os.path.getsize(out_file) > 0, r.stderr.decode()[-500:]


def slugify(s, n=60):
    s = re.sub(r"[^A-Za-z0-9]+", "-", s.split("//", 1)[-1]).strip("-")
    return s[:n].rstrip("-") or "article"


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__, file=sys.stderr)
        sys.exit(1)
    bundle = "--bundle" in args
    no_images = "--no-images" in args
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

    fetched = []
    for u in urls:
        art, err = fetch(u)
        if not art:
            print(f"FAIL {u} | {err}", flush=True)
            continue
        if no_images:
            strip_images(art)
        fetched.append((u, art))

    def make(parts, title, author, path, label):
        ok, err = build_epub(parts, title, author, path)
        if not ok and not no_images:  # an image download probably broke pandoc; retry text-only
            for _, a in label:
                strip_images(a)
            parts = [(a["title"], to_html_fragment(a, uu)) for uu, a in label]
            ok, err = build_epub(parts, title, author, path)
        return ok, err

    if bundle and fetched:
        day = datetime.now().strftime("%Y-%m-%d")
        path = os.path.join(out, f"Kindle-digest-{day}.epub")
        parts = [(a["title"], to_html_fragment(a, u)) for u, a in fetched]
        ok, err = make(parts, f"Kindle digest {day}", "", path, fetched)
        for u, a in fetched:
            print(f"OK {path} | {a['title']} | via {a['source']}" if ok else f"FAIL {u} | pandoc: {err}")
        return

    for i, (u, a) in enumerate(fetched, 1):
        path = os.path.join(out, f"{i:02d}-{slugify(u)}.epub")
        ok, err = make([(a["title"], to_html_fragment(a, u))], a["title"], a["author"], path, [(u, a)])
        print(f"OK {path} | {a['title']} | via {a['source']}" if ok else f"FAIL {u} | pandoc: {err}",
              flush=True)


if __name__ == "__main__":
    main()
