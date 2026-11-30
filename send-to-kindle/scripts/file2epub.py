#!/usr/bin/env python3
"""Convert uploaded documents (PDF, DOCX, MD, TXT, HTML, EPUB) into Kindle-ready files.

Usage:
  python3 -I file2epub.py <file1> [file2 ...] [--reflow] [--title "..."] [--author "..."] [--no-cover] [--out DIR] [--max-mb 20]

Behavior by format:
  - .epub: validated and copied as-is (passthrough).
  - .pdf : copied as-is by default (preserves layout, tables, diagrams). Pass --reflow
           to extract text into a reflowable Kindle EPUB with resizable fonts.
           If a PDF exceeds --max-mb (default 20 MB for Gmail), splits it into parts.
  - .docx, .md, .markdown, .txt, .html, .htm: converted into a clean Kindle EPUB with
           kindle.css and a generated 1600x2560 cover. Uses pandoc if it is installed
           (2.x or 3.x), otherwise pure Python (ebooklib, markdown, python-docx).

Prints:
  OUTPUT_DIR <dir>
  OK <file> | <title> | via <method>
  FAIL <input> | <reason>
"""
import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
CSS = os.path.join(HERE, "kindle.css")
SUPPORTED = {".epub", ".pdf", ".docx", ".md", ".markdown", ".txt", ".html", ".htm"}


def safe_filename(title, out_dir, ext=".epub", max_bytes=180):
    name = unicodedata.normalize("NFC", title)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ") or "document"
    while len(name.encode("utf-8")) > max_bytes:
        name = name[:-1]
    name = name.rstrip(". ")
    path, k = os.path.join(out_dir, name + ext), 2
    while os.path.exists(path):
        path, k = os.path.join(out_dir, f"{name} ({k}){ext}"), k + 1
    return path


def build_cover(title, subtitle, tmp_dir, no_cover=False):
    if no_cover:
        return ""
    try:
        sys.path.insert(0, HERE)
        from make_cover import make_cover
        return make_cover(title, subtitle, "", os.path.join(tmp_dir, "cover.jpg"))
    except Exception as e:  # noqa: BLE001
        print(f"WARN cover skipped: {e}", file=sys.stderr)
        return ""


def md_or_text_to_html(text, is_markdown=False, join_lines=False):
    """Clean HTML conversion without pandoc. Markdown uses the `markdown` package when
    installed. join_lines=True re-flows hard-wrapped text (PDF): lines inside a paragraph
    are joined, words split by end-of-line hyphens are rejoined."""
    if is_markdown:
        try:
            import markdown as md_lib
            return md_lib.markdown(text, extensions=["extra", "sane_lists"])
        except ImportError:
            pass
    text = text.replace("\r\n", "\n").replace("\f", "\n\n")
    blocks = re.split(r"\n\s*\n", text.strip())
    out = []
    for b in blocks:
        b = b.strip()
        if not b:
            continue
        if is_markdown:
            m = re.match(r"^(#{1,6})\s+(.+)$", b)
            if m and "\n" not in b:
                lvl = len(m.group(1))
                out.append(f"<h{lvl}>{html.escape(m.group(2).strip())}</h{lvl}>")
                continue
            if all(ln.lstrip().startswith(("- ", "* ", "+ ")) for ln in b.splitlines()):
                items = "".join(
                    f"<li>{html.escape(ln.lstrip()[2:].strip())}</li>"
                    for ln in b.splitlines()
                )
                out.append(f"<ul>{items}</ul>")
                continue
        if join_lines:
            joined = re.sub(r"(\w)-\n(\w)", r"\1\2", b)
            joined = re.sub(r"\s*\n\s*", " ", joined)
            out.append(f"<p>{html.escape(joined)}</p>")
        else:
            lines = "<br/>".join(html.escape(ln) for ln in b.splitlines())
            out.append(f"<p>{lines}</p>")
    return "\n".join(out)


def build_epub_ebooklib(title, author, body_html, out_file, cover_path="", lang="vi"):
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier(f"send-to-kindle-{datetime.now().strftime('%Y%m%d%H%M%S')}")
    book.set_title(title)
    book.set_language(lang)
    if author:
        book.add_author(author)

    css_text = open(CSS, encoding="utf-8").read() if os.path.exists(CSS) else ""
    nav_css = epub.EpubItem(uid="style_nav", file_name="style/kindle.css",
                            media_type="text/css", content=css_text.encode("utf-8"))
    book.add_item(nav_css)

    if cover_path and os.path.exists(cover_path):
        book.set_cover("cover.jpg", open(cover_path, "rb").read())

    ch = epub.EpubHtml(title=title, file_name="content.xhtml", lang=lang)
    ch.content = (
        f"<h1>{html.escape(title)}</h1>\n"
        f"{body_html}"
    )
    ch.add_item(nav_css)
    book.add_item(ch)

    book.toc = (epub.Link("content.xhtml", title, "content"),)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch]
    epub.write_epub(out_file, book, {})
    return os.path.exists(out_file) and os.path.getsize(out_file) > 0


def pandoc_major_version():
    try:
        out = subprocess.run(["pandoc", "--version"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r"pandoc\S*\s+(\d+)\.", out)
        return int(m.group(1)) if m else 0
    except Exception:  # noqa: BLE001
        return 0


def build_epub_pandoc(src_path, src_fmt, title, author, out_file, cover_path="", lang="vi"):
    cmd = [
        "pandoc", src_path, "-f", src_fmt, "-o", out_file, "--css", CSS,
        "--metadata", f"title={title}", "--metadata", f"lang={lang}",
    ]
    if pandoc_major_version() >= 3:
        cmd += ["--epub-title-page=false", "--split-level=1"]
    else:  # pandoc 2.x (e.g. Debian 12 apt package)
        cmd += ["--epub-chapter-level=1"]
    if author:
        cmd += ["--metadata", f"author={author}"]
    if cover_path and os.path.exists(cover_path):
        cmd += ["--epub-cover-image", cover_path]
    r = subprocess.run(cmd, capture_output=True, timeout=300)
    ok = r.returncode == 0 and os.path.exists(out_file) and os.path.getsize(out_file) > 0
    return ok, r.stderr.decode("utf-8", "replace")[-500:]


def build_from_html(title, author, body_html, out_file, cover_path=""):
    """Build an EPUB from an HTML fragment. Prefers pandoc (installed with url2epub),
    falls back to ebooklib. Returns (ok, method)."""
    if shutil.which("pandoc"):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "body.html")
            with open(src, "w", encoding="utf-8") as f:
                f.write(f"<html><body>{body_html}</body></html>")
            ok, err = build_epub_pandoc(src, "html", title, author, out_file, cover_path)
            if ok:
                return True, "pandoc"
            print(f"WARN pandoc failed ({err}), trying ebooklib", file=sys.stderr)
    try:
        return build_epub_ebooklib(title, author, body_html, out_file, cover_path), "ebooklib"
    except ImportError:
        print("WARN neither pandoc nor ebooklib available", file=sys.stderr)
        return False, "none"


def extract_pdf_text(pdf_path):
    if shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", "-enc", "UTF-8", pdf_path, "-"], capture_output=True, timeout=120)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.decode("utf-8", "replace")
    from pypdf import PdfReader
    reader = PdfReader(pdf_path)
    pages = [(p.extract_text() or "").strip() for p in reader.pages]
    return "\n\n".join(p for p in pages if p)


def extract_docx_html(docx_path):
    from docx import Document
    doc = Document(docx_path)
    out = []
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t:
            continue
        style = (para.style.name or "").lower()
        if style.startswith("heading 1"):
            out.append(f"<h1>{html.escape(t)}</h1>")
        elif style.startswith("heading 2"):
            out.append(f"<h2>{html.escape(t)}</h2>")
        elif style.startswith("heading 3"):
            out.append(f"<h3>{html.escape(t)}</h3>")
        else:
            out.append(f"<p>{html.escape(t)}</p>")
    return "\n".join(out)


def split_pdf_if_needed(pdf_path, title, out_dir, max_bytes):
    if os.path.getsize(pdf_path) <= max_bytes:
        dst = safe_filename(title, out_dir, ext=".pdf")
        shutil.copy2(pdf_path, dst)
        return [(dst, title, "pdf-direct")]

    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(pdf_path)
    total = len(reader.pages)
    if total == 0:
        raise ValueError("PDF has 0 pages")

    avg = max(1, os.path.getsize(pdf_path) // total)
    chunk_pages = max(1, int((max_bytes * 0.85) // avg))
    while True:
        results, too_big = [], False
        for part, start in enumerate(range(0, total, chunk_pages), 1):
            writer = PdfWriter()
            for idx in range(start, min(start + chunk_pages, total)):
                writer.add_page(reader.pages[idx])
            part_title = f"{title} - Part {part}"
            dst = safe_filename(part_title, out_dir, ext=".pdf")
            with open(dst, "wb") as f:
                writer.write(f)
            results.append((dst, part_title, "pdf-split"))
            if os.path.getsize(dst) > max_bytes and chunk_pages > 1:
                too_big = True
        if not too_big:
            return results
        for dst, _, _ in results:  # shared fonts/images got duplicated per part; retry smaller
            os.remove(dst)
        chunk_pages = max(1, chunk_pages // 2)


def process_file(path, out_dir, title_override="", author="", reflow=False, no_cover=False, max_mb=20):
    if not os.path.isfile(path):
        return [], f"file not found: {path}"
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED:
        return [], f"unsupported extension '{ext}' (supported: {', '.join(sorted(SUPPORTED))})"

    base_title = title_override or os.path.splitext(os.path.basename(path))[0]
    max_bytes = int(max_mb * 1024 * 1024)

    if ext == ".epub":
        dst = safe_filename(base_title, out_dir, ext=".epub")
        shutil.copy2(path, dst)
        return [(dst, base_title, "epub-direct")], None

    if ext == ".pdf" and not reflow:
        try:
            return split_pdf_if_needed(path, base_title, out_dir, max_bytes), None
        except Exception as e:  # noqa: BLE001
            return [], f"pdf handling failed: {e}"

    with tempfile.TemporaryDirectory() as tmp:
        subtitle = author or ext.lstrip(".").upper()
        cover = build_cover(base_title, subtitle, tmp, no_cover=no_cover)
        out_file = safe_filename(base_title, out_dir, ext=".epub")
        has_pandoc = bool(shutil.which("pandoc"))

        if ext == ".pdf" and reflow:
            text = extract_pdf_text(path)
            if len(text.strip()) < 30:
                return [], "PDF contains little or no selectable text (likely scanned; send without --reflow)"
            body_html = md_or_text_to_html(text, join_lines=True)
            ok, how = build_from_html(base_title, author, body_html, out_file, cover)
            return ([(out_file, base_title, f"pdf-reflow-{how}")] if ok else []), (None if ok else "failed to build EPUB")

        if has_pandoc and ext in {".docx", ".md", ".markdown", ".html", ".htm"}:
            fmt_map = {".docx": "docx", ".md": "markdown", ".markdown": "markdown",
                       ".html": "html", ".htm": "html"}
            ok, err = build_epub_pandoc(path, fmt_map[ext], base_title, author, out_file, cover)
            if ok:
                return [(out_file, base_title, f"pandoc-{fmt_map[ext]}")], None
            print(f"WARN pandoc failed ({err}), trying Python fallback", file=sys.stderr)

        try:
            if ext == ".docx":
                body_html = extract_docx_html(path)
            elif ext in {".html", ".htm"}:
                raw = open(path, encoding="utf-8", errors="replace").read()
                m = re.search(r"<body[^>]*>(.*?)</body>", raw, flags=re.I | re.S)
                body_html = m.group(1) if m else raw
            else:
                raw = open(path, encoding="utf-8", errors="replace").read()
                body_html = md_or_text_to_html(raw, is_markdown=(ext in {".md", ".markdown"}))
            ok, how = build_from_html(base_title, author, body_html, out_file, cover)
            if ok:
                return [(out_file, base_title, f"{how}-{ext.lstrip('.')}")], None
            return [], "failed to write EPUB (install pandoc or: pip install ebooklib)"
        except Exception as e:  # noqa: BLE001
            return [], f"conversion failed: {e}"


def main():
    ap = argparse.ArgumentParser(description="Convert uploaded files to Kindle-ready EPUB/PDF.")
    ap.add_argument("files", nargs="+", help="Input file paths (PDF, DOCX, MD, TXT, HTML, EPUB)")
    ap.add_argument("--reflow", action="store_true", help="Extract PDF text into reflowable EPUB")
    ap.add_argument("--title", default="", help="Override book title (single file)")
    ap.add_argument("--author", default="", help="Optional author metadata")
    ap.add_argument("--no-cover", action="store_true", help="Skip generated cover")
    ap.add_argument("--max-mb", type=float, default=20.0, help="Max size per output file in MB (default: 20)")
    ap.add_argument("--out", default="", help="Base output directory")
    args = ap.parse_args()

    out_base = args.out or os.environ.get("KINDLE_OUT_DIR", os.path.expanduser("~/kindle-out"))
    out = os.path.join(out_base, datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    print("OUTPUT_DIR", out, flush=True)

    for fpath in args.files:
        title_ov = args.title if len(args.files) == 1 else ""
        outputs, err = process_file(
            fpath, out, title_override=title_ov, author=args.author,
            reflow=args.reflow, no_cover=args.no_cover, max_mb=args.max_mb,
        )
        if err:
            print(f"FAIL {fpath} | {err}", flush=True)
        else:
            for dst, title, method in outputs:
                print(f"OK {dst} | {title} | via {method}", flush=True)


if __name__ == "__main__":
    main()
