#!/usr/bin/env python3
"""Convert manga/comic archives (CBZ, CBR, ZIP) or image folders into Kindle fixed-layout EPUBs.

Usage:
  python3 -I manga2epub.py <input.cbz|.cbr|.zip|folder> [--title "..."] [--author "..."]
                           [--ltr] [--color] [--no-trim] [--width 1264] [--height 1680]
                           [--quality 80] [--max-mb 20] [--out DIR]

Features:
  - Supports CBZ/ZIP natively via zipfile, and CBR via unrar / 7z / bsdtar.
  - Natural-sorts chapters and pages (page_2.jpg before page_10.jpg).
  - Pages are processed in parallel. Auto-trims white margins, converts to e-ink grayscale (unless --color), and resizes
    to Kindle screen resolution (default 1264x1680 for Paperwhite 11/12).
  - Builds valid EPUB 3 Fixed-Layout (RTL by default for manga; pass --ltr for comics).
  - Auto-splits into multiple volumes under --max-mb (default 20 MB) to fit Gmail's 25 MB limit.

Prints:
  OUTPUT_DIR <dir>
  OK <file> | <title> | via manga-epub (<N> pages, <MB> MB)
  FAIL <input> | <reason>
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import html
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import uuid
import zipfile
from datetime import datetime, timezone

from PIL import Image, ImageChops, ImageOps

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def safe_filename(title, out_dir, max_bytes=180):
    name = unicodedata.normalize("NFC", title)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ") or "manga"
    while len(name.encode("utf-8")) > max_bytes:
        name = name[:-1]
    name = name.rstrip(". ")
    path, k = os.path.join(out_dir, name + ".epub"), 2
    while os.path.exists(path):
        path, k = os.path.join(out_dir, f"{name} ({k}).epub"), k + 1
    return path


def extract_archive(src, dst_dir):
    if os.path.isdir(src):
        return src
    ext = os.path.splitext(src)[1].lower()
    if ext in {".cbz", ".zip"} or zipfile.is_zipfile(src):
        with zipfile.ZipFile(src, "r") as zf:
            zf.extractall(dst_dir)
        return dst_dir
    if ext in {".cbr", ".rar"}:
        if shutil.which("unrar"):
            r = subprocess.run(["unrar", "x", "-o+", "-inul", src, dst_dir], capture_output=True)
            if r.returncode == 0:
                return dst_dir
        if shutil.which("7z"):
            r = subprocess.run(["7z", "x", "-y", f"-o{dst_dir}", src], capture_output=True)
            if r.returncode == 0:
                return dst_dir
        if shutil.which("bsdtar"):
            r = subprocess.run(["bsdtar", "-xf", src, "-C", dst_dir], capture_output=True)
            if r.returncode == 0:
                return dst_dir
        raise RuntimeError("CBR/RAR extraction requires unrar, 7z (p7zip-full), or bsdtar")
    raise RuntimeError(f"Unsupported manga archive format: {ext}")


def collect_images(root_dir):
    found = []
    for cur, dirs, files in os.walk(root_dir):
        dirs[:] = sorted([d for d in dirs if not d.startswith(".") and d != "__MACOSX"], key=natural_key)
        for fn in sorted(files, key=natural_key):
            if fn.startswith("."):
                continue
            if os.path.splitext(fn)[1].lower() in IMG_EXTS:
                full = os.path.join(cur, fn)
                rel = os.path.relpath(full, root_dir)
                found.append((rel, full))
    found.sort(key=lambda item: natural_key(item[0]))
    return found


def trim_margins(img, threshold=245):
    """Trim uniform white or near-white outer borders."""
    gray = img.convert("L")
    mask = gray.point(lambda p: 255 if p < threshold else 0)
    bbox = mask.getbbox()
    if not bbox:
        return img
    # Keep a tiny 4px breathing margin if cropped
    l, t, r, b = bbox
    l = max(0, l - 4)
    t = max(0, t - 4)
    r = min(img.width, r + 4)
    b = min(img.height, b + 4)
    # Ignore accidental tiny crop (e.g. blank page with a speck)
    if (r - l) < img.width * 0.25 or (b - t) < img.height * 0.25:
        return img
    return img.crop((l, t, r, b))


def optimize_page(img_path, max_w, max_h, grayscale=True, trim=True, quality=80):
    with Image.open(img_path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, "white")
            if im.mode == "P":
                im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1] if "A" in im.mode else None)
            im = bg
        else:
            im = im.convert("RGB")

        if trim:
            im = trim_margins(im)

        im.thumbnail((max_w, max_h), Image.LANCZOS)
        if grayscale:
            im = im.convert("L")
            im = ImageOps.autocontrast(im, cutoff=1)

        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), im.width, im.height


def write_fixed_epub(pages, title, author, out_file, rtl=True, view_w=1264, view_h=1680):
    """Write a valid EPUB 3 Fixed-Layout archive directly with zipfile."""
    book_id = f"urn:uuid:{uuid.uuid4()}"
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    direction = "rtl" if rtl else "ltr"

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles>\n'
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        '  </rootfiles>\n'
        '</container>\n'
    )

    style_css = (
        "@page { margin: 0; padding: 0; }\n"
        "html, body { margin: 0; padding: 0; width: 100%; height: 100%; background: #ffffff; }\n"
        "svg { display: block; width: 100%; height: 100%; }\n"
    )

    manifest_items = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
    ]
    spine_items = []
    nav_links = []
    seen_chapters = set()

    with zipfile.ZipFile(out_file, "w") as zf:
        # mimetype MUST be first and uncompressed per EPUB spec
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", style_css, compress_type=zipfile.ZIP_DEFLATED)

        for idx, (chapter, jpg_bytes, w, h) in enumerate(pages, 1):
            img_name = f"images/p{idx:04d}.jpg"
            xhtml_name = f"text/p{idx:04d}.xhtml"
            props = ' properties="cover-image"' if idx == 1 else ""
            manifest_items.append(f'<item id="img{idx:04d}" href="{img_name}" media-type="image/jpeg"{props}/>')
            manifest_items.append(
                f'<item id="page{idx:04d}" href="{xhtml_name}" media-type="application/xhtml+xml" properties="svg"/>'
            )
            spine_items.append(f'<itemref idref="page{idx:04d}"/>')

            if chapter and chapter not in seen_chapters:
                seen_chapters.add(chapter)
                nav_links.append(f'<li><a href="{xhtml_name}">{html.escape(chapter)}</a></li>')

            page_xhtml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE html>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">\n'
                '<head>\n'
                f'  <title>{html.escape(title)} - {idx}</title>\n'
                f'  <meta name="viewport" content="width={w}, height={h}"/>\n'
                '  <link rel="stylesheet" type="text/css" href="../style.css"/>\n'
                '</head>\n'
                '<body>\n'
                f'  <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                f'version="1.1" width="100%" height="100%" viewBox="0 0 {w} {h}">\n'
                f'    <image width="{w}" height="{h}" xlink:href="../{img_name}"/>\n'
                '  </svg>\n'
                '</body>\n'
                '</html>\n'
            )
            zf.writestr(f"OEBPS/{img_name}", jpg_bytes, compress_type=zipfile.ZIP_STORED)
            zf.writestr(f"OEBPS/{xhtml_name}", page_xhtml, compress_type=zipfile.ZIP_DEFLATED)

        if not nav_links:
            nav_links.append(f'<li><a href="text/p0001.xhtml">{html.escape(title)}</a></li>')

        nav_xhtml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">\n'
            '<head><title>Table of Contents</title></head>\n'
            '<body>\n'
            '  <nav epub:type="toc" id="toc">\n'
            f'    <h1>{html.escape(title)}</h1>\n'
            '    <ol>\n      ' + "\n      ".join(nav_links) + '\n    </ol>\n'
            '  </nav>\n'
            '</body>\n'
            '</html>\n'
        )
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)

        author_tag = f"    <dc:creator>{html.escape(author)}</dc:creator>\n" if author else ""
        content_opf = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" '
            'prefix="rendition: http://www.idpf.org/vocab/rendition/#">\n'
            '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            f'    <dc:identifier id="bookid">{book_id}</dc:identifier>\n'
            f'    <dc:title>{html.escape(title)}</dc:title>\n'
            f'{author_tag}'
            '    <dc:language>vi</dc:language>\n'
            f'    <meta property="dcterms:modified">{modified}</meta>\n'
            '    <meta property="rendition:layout">pre-paginated</meta>\n'
            '    <meta property="rendition:orientation">portrait</meta>\n'
            '    <meta property="rendition:spread">none</meta>\n'
            '    <meta name="fixed-layout" content="true"/>\n'
            f'    <meta name="original-resolution" content="{view_w}x{view_h}"/>\n'
            '    <meta name="book-type" content="comic"/>\n'
            '    <meta name="cover" content="img0001"/>\n'
            '  </metadata>\n'
            '  <manifest>\n    ' + "\n    ".join(manifest_items) + '\n  </manifest>\n'
            f'  <spine page-progression-direction="{direction}">\n    ' + "\n    ".join(spine_items) + '\n  </spine>\n'
            '</package>\n'
        )
        zf.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)


def main():
    ap = argparse.ArgumentParser(description="Convert CBZ/CBR/ZIP manga into Kindle fixed-layout EPUB.")
    ap.add_argument("source", help="Path to .cbz, .cbr, .zip file or directory of images")
    ap.add_argument("--title", default="", help="Book title (defaults to filename)")
    ap.add_argument("--author", default="", help="Optional author metadata")
    ap.add_argument("--ltr", action="store_true", help="Left-to-right reading direction (default: RTL for manga)")
    ap.add_argument("--color", action="store_true", help="Keep RGB color instead of grayscale")
    ap.add_argument("--no-trim", action="store_true", help="Disable automatic white margin trimming")
    ap.add_argument("--width", type=int, default=1264, help="Max page width in px (default: 1264)")
    ap.add_argument("--height", type=int, default=1680, help="Max page height in px (default: 1680)")
    ap.add_argument("--quality", type=int, default=80, help="JPEG quality 1-95 (default: 80)")
    ap.add_argument("--max-mb", type=float, default=20.0, help="Split into parts if volume exceeds this MB (default: 20)")
    ap.add_argument("--out", default="", help="Base output directory")
    args = ap.parse_args()

    if not os.path.exists(args.source):
        print(f"FAIL {args.source} | file or directory not found", flush=True)
        sys.exit(1)

    base_title = args.title or os.path.splitext(os.path.basename(args.source.rstrip("/")))[0]
    out_base = args.out or os.environ.get("KINDLE_OUT_DIR", os.path.expanduser("~/kindle-out"))
    out = os.path.join(out_base, datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    print("OUTPUT_DIR", out, flush=True)

    with tempfile.TemporaryDirectory() as tmp:
        try:
            img_root = extract_archive(args.source, tmp)
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {args.source} | {e}", flush=True)
            sys.exit(1)

        img_list = collect_images(img_root)
        if not img_list:
            print(f"FAIL {args.source} | no supported images found inside archive", flush=True)
            sys.exit(1)

        def process(item):
            rel, full = item
            try:
                jpg_bytes, w, h = optimize_page(
                    full, args.width, args.height,
                    grayscale=not args.color, trim=not args.no_trim, quality=args.quality,
                )
            except Exception as e:  # noqa: BLE001
                print(f"WARN skipped unreadable image {rel}: {e}", file=sys.stderr)
                return None
            return os.path.dirname(rel).replace("\\", "/"), jpg_bytes, w, h

        with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
            processed = [p for p in pool.map(process, img_list) if p]  # map keeps page order

        max_bytes = int(args.max_mb * 1024 * 1024)
        volumes, cur_pages, cur_size = [], [], 0
        for page in processed:
            if cur_pages and (cur_size + len(page[1]) > max_bytes):
                volumes.append(cur_pages)
                cur_pages, cur_size = [], 0
            cur_pages.append(page)
            cur_size += len(page[1])

        if cur_pages:
            volumes.append(cur_pages)

        if not volumes:
            print(f"FAIL {args.source} | could not decode any images", flush=True)
            sys.exit(1)

        for v_idx, v_pages in enumerate(volumes, 1):
            v_title = f"{base_title} - Part {v_idx}" if len(volumes) > 1 else base_title
            out_file = safe_filename(v_title, out)
            write_fixed_epub(
                v_pages, v_title, args.author, out_file,
                rtl=not args.ltr, view_w=args.width, view_h=args.height,
            )
            mb = os.path.getsize(out_file) / (1024 * 1024)
            print(f"OK {out_file} | {v_title} | via manga-epub ({len(v_pages)} pages, {mb:.1f} MB)", flush=True)


if __name__ == "__main__":
    main()
