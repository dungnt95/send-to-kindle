#!/usr/bin/env python3
"""End-to-end tests for the send-to-kindle scripts.

Run:   python3 -m unittest discover -s tests -v
Env:   OFFLINE=1          skip tests that need internet
       EPUBCHECK_JAR=...  validate every EPUB with W3C epubcheck (needs java)
"""
import glob
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "send-to-kindle", "scripts")
sys.path.insert(0, SCRIPTS)

from PIL import Image, ImageDraw  # noqa: E402

OFFLINE = os.environ.get("OFFLINE") == "1"
EPUBCHECK = os.environ.get("EPUBCHECK_JAR", "")


def run(script, *args):
    r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script), *args],
                       capture_output=True, text=True, timeout=600)
    ok = [l[3:].split(" | ")[0] for l in r.stdout.splitlines() if l.startswith("OK ")]
    fail = [l for l in r.stdout.splitlines() if l.startswith("FAIL ")]
    return r, ok, fail


def epub_files(path):
    with zipfile.ZipFile(path) as z:
        return z.namelist(), z


def read_member(path, pattern):
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if re.search(pattern, n):
                return z.read(n).decode("utf-8", "replace")
    return ""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="s2k-test-")
        self.out = os.path.join(self.tmp, "out")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def assertValidEpub(self, path):
        self.assertTrue(os.path.getsize(path) > 0)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            self.assertEqual(names[0], "mimetype")
            self.assertEqual(z.read("mimetype"), b"application/epub+zip")
            self.assertIsNone(z.testzip())
        if EPUBCHECK and shutil.which("java"):
            r = subprocess.run(["java", "-jar", EPUBCHECK, path], capture_output=True, text=True)
            fatal = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith(("ERROR", "FATAL"))]
            self.assertEqual(fatal, [], f"epubcheck errors in {os.path.basename(path)}")

    def assertKindleClean(self, path):
        """No highlight blocks (no backgrounds in CSS) and no duplicate pandoc title page."""
        names, _ = epub_files(path)
        self.assertFalse(any("title_page" in n for n in names), "pandoc title page present")
        css = "".join(read_member(path, n) for n in [r"\.css$"])
        self.assertNotRegex(re.sub(r"/\*.*?\*/", "", css, flags=re.S), r"background")

    def file(self, name, data):
        p = os.path.join(self.tmp, name)
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(p, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as f:
            f.write(data)
        return p


# ---------------------------------------------------------------- helpers to build fixtures

def text_pdf(lines):
    """Tiny valid PDF with real (selectable) text, one page per 40 lines."""
    pages = [lines[i:i + 40] for i in range(0, len(lines), 40)] or [[]]
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for pl in pages:
        stream = "BT /F1 11 Tf 14 TL 50 800 Td " + " ".join(
            "(" + l.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '" for l in pl) + " ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offs = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, o in enumerate(objs, 1):
        offs.append(out.tell())
        out.write(f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1"))
    x = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for o in offs:
        out.write(f"{o:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode())
    return out.getvalue()


def noise_image(w=900, h=1200, seed=0):
    rnd = random.Random(seed)
    return Image.frombytes("RGB", (w, h), bytes(rnd.getrandbits(8) for _ in range(w * h * 3)))


def manga_page(n, w=1000, h=1500):
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([150, 150, w - 150, h - 150], outline="black", width=12, fill=(200, 60, 60))
    d.text((w // 2, h // 2), str(n), fill="black")
    return im


# ---------------------------------------------------------------- tests

class TestCover(Base):
    def test_cover_with_and_without_image(self):
        from make_cover import make_cover
        img = os.path.join(self.tmp, "wide.jpg")
        noise_image(1600, 600).save(img)
        for src in (img, ""):
            out = make_cover("Bạn đang mắc kẹt vì bạn từ chối trưởng thành. (bài rất nặng)",
                             "Laam · substack", src, os.path.join(self.tmp, "c.jpg"))
            with Image.open(out) as im:
                self.assertEqual(im.size, (1600, 2560))

    def test_very_long_title_is_truncated_not_crashing(self):
        from make_cover import make_cover
        make_cover("Rất dài " * 120, "", "", os.path.join(self.tmp, "c.jpg"))


class TestUrlOffline(Base):
    def test_helpers(self):
        import url2epub as u
        self.assertEqual(u.clean_url("https://a.substack.com/p/x?r=1&utm_medium=ios#c"), "https://a.substack.com/p/x")
        self.assertIn("f_jpg", u.kindle_images("https://substackcdn.com/image/fetch/w_1,f_webp,q_auto/x"))
        self.assertEqual(os.path.basename(u.safe_filename('A/B: c? "d"', self.tmp)), "A B c d.epub")
        name = "Bạn đang mắc kẹt vì bạn từ chối trưởng thành. (bài rất nặng)"
        self.assertEqual(os.path.basename(u.safe_filename(name, self.tmp)), name + ".epub")

    def test_substack_html_is_normalized(self):
        import url2epub as u
        html = ('<div class="captioned-image-container"><figure><a class="image-link" href="x">'
                '<img src="https://substackcdn.com/image/fetch/f_webp/x.png" srcset="a 1w" data-attrs="{}"></a>'
                '</figure></div><h3>Heading</h3><p>Hello <strong>world</strong></p>'
                '<svg><path d="M0"/></svg>')
        md = u.to_markdown({"fmt": "html", "body": html, "title": "T"})
        self.assertNotIn("<", md)
        self.assertNotIn("srcset", md)
        self.assertIn("![](https://substackcdn.com/image/fetch/f_jpg/x.png)", md)
        self.assertIn("#### Heading", md)  # demoted below the article H1
        self.assertIn("**world**", md)

    def test_inpage_footnote_links_unwrapped(self):
        import url2epub as u
        md = u.to_markdown({"fmt": "markdown", "body": "Text[1](#f1n) and [site](https://x.com/#a)", "title": "T"})
        self.assertEqual(md, "Text1 and [site](https://x.com/#a)")

    def test_duplicate_title_heading_removed(self):
        import url2epub as u
        md = u.to_markdown({"fmt": "markdown", "body": "# My Title\n\nBody text", "title": "My Title"})
        self.assertEqual(md, "Body text")

    def test_build_epub_offline(self):
        import url2epub as u
        out = os.path.join(self.tmp, "x.epub")
        art = {"title": "Tiêu đề thử", "author": "A", "date": "2025-01-01"}
        ok, err = u.build_epub([u.chapter_md(art, "https://e.com/p", "Đoạn văn. " * 200)],
                               art["title"], "A", out)
        self.assertTrue(ok, err)
        self.assertValidEpub(out)
        self.assertKindleClean(out)
        self.assertIn("media/cover.jpg", " ".join(epub_files(out)[0]))
        self.assertEqual(read_member(out, r"ch001\.xhtml").count("<h1"), 1)


@unittest.skipIf(OFFLINE, "OFFLINE=1")
class TestUrlOnline(Base):
    def test_substack_and_generic(self):
        r, ok, fail = run("url2epub.py",
                          "https://selflearnernbt.substack.com/p/ban-ang-mac-ket-vi-ban-tu-choi-truong?r=eda8m "
                          "https://paulgraham.com/greatwork.html", "--out", self.out)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertEqual(len(ok), 2)
        self.assertIn("via substack-api", r.stdout)
        self.assertTrue(ok[0].endswith("Bạn đang mắc kẹt vì bạn từ chối trưởng thành. (bài rất nặng).epub"))
        for p in ok:
            self.assertValidEpub(p)
            self.assertKindleClean(p)

    def test_bundle(self):
        r, ok, fail = run("url2epub.py", "https://paulgraham.com/greatwork.html https://paulgraham.com/hwh.html",
                          "--bundle", "--out", self.out)
        self.assertEqual(fail, [], r.stdout)
        self.assertEqual(len(set(ok)), 1)
        self.assertValidEpub(ok[0])

    def test_empty_page_fails_cleanly(self):
        r, ok, fail = run("url2epub.py", "https://example.com", "--out", self.out)
        self.assertEqual(ok, [])
        self.assertEqual(len(fail), 1)


class TestFiles(Base):
    def test_markdown_txt_html(self):
        md = self.file("Ghi chú.md", "# Phần 1\n\nXin chào **Kindle**.\n\n- a\n- b\n")
        txt = self.file("notes.txt", "Dòng một\nDòng hai\n\nĐoạn hai")
        htm = self.file("page.html", "<html><body style='background:#eee'><h1>H</h1><p>Text</p></body></html>")
        r, ok, fail = run("file2epub.py", md, txt, htm, "--out", self.out)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertEqual(len(ok), 3)
        self.assertTrue(ok[0].endswith("Ghi chú.epub"))
        for p in ok:
            self.assertValidEpub(p)
            self.assertKindleClean(p)

    def test_docx(self):
        from docx import Document
        d = Document()
        d.add_heading("Chương 1", 1)
        d.add_paragraph("Nội dung tiếng Việt có dấu.")
        p = os.path.join(self.tmp, "Báo cáo.docx")
        d.save(p)
        r, ok, fail = run("file2epub.py", p, "--author", "Tôi", "--out", self.out)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertValidEpub(ok[0])
        self.assertIn("Nội dung tiếng Việt", read_member(ok[0], r"ch001\.xhtml"))

    def test_epub_passthrough(self):
        import url2epub as u
        src = os.path.join(self.tmp, "book.epub")
        u.build_epub(["# A\n\ntext"], "A", "", src)
        r, ok, fail = run("file2epub.py", src, "--out", self.out)
        self.assertIn("via epub-direct", r.stdout)
        with open(src, "rb") as a, open(ok[0], "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_pdf_direct_and_reflow(self):
        lines = [f"This is line {i} of a hard-wrapped para-" if i % 5 == 0 else f"graph text number {i}."
                 for i in range(60)]
        pdf = self.file("Sách.pdf", text_pdf(lines))
        r, ok, fail = run("file2epub.py", pdf, "--out", self.out)
        self.assertIn("via pdf-direct", r.stdout)
        self.assertTrue(ok[0].endswith("Sách.pdf"))
        r, ok, fail = run("file2epub.py", pdf, "--reflow", "--out", self.out + "2")
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertValidEpub(ok[0])
        body = read_member(ok[0], r"ch001\.xhtml")
        self.assertNotIn("<br", body)  # text re-flowed, not one line per <br/>
        self.assertIn("paragraph", body)  # "para-\ngraph" rejoined

    def test_scanned_pdf_reflow_fails_with_reason(self):
        pdf = os.path.join(self.tmp, "scan.pdf")
        noise_image(400, 500).save(pdf)
        r, ok, fail = run("file2epub.py", pdf, "--reflow", "--out", self.out)
        self.assertEqual(ok, [])
        self.assertIn("scanned", fail[0])

    def test_big_pdf_is_split_under_limit(self):
        pdf = os.path.join(self.tmp, "big.pdf")
        imgs = [noise_image(700, 900, s) for s in range(8)]
        imgs[0].save(pdf, save_all=True, append_images=imgs[1:], quality=95)
        self.assertGreater(os.path.getsize(pdf), 1024 * 1024)
        r, ok, fail = run("file2epub.py", pdf, "--max-mb", "1", "--out", self.out)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertGreater(len(ok), 1)
        for p in ok:
            self.assertLessEqual(os.path.getsize(p), 1024 * 1024)

    def test_unsupported_and_missing(self):
        bad = self.file("x.xyz", "data")
        r, ok, fail = run("file2epub.py", bad, os.path.join(self.tmp, "nope.md"), "--out", self.out)
        self.assertEqual(len(fail), 2)


class TestManga(Base):
    def make_cbz(self, n=6, name="Tập 1.cbz"):
        p = os.path.join(self.tmp, name)
        with zipfile.ZipFile(p, "w") as z:
            for i in range(1, n + 1):
                buf = io.BytesIO()
                manga_page(i).save(buf, "PNG")
                z.writestr(f"Chap {1 if i <= n // 2 else 2}/page_{i}.png", buf.getvalue())
            z.writestr("__MACOSX/._junk.png", b"junk")
        return p

    def test_cbz_rtl_grayscale(self):
        r, ok, fail = run("manga2epub.py", self.make_cbz(), "--out", self.out)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertTrue(ok[0].endswith("Tập 1.epub"))
        self.assertValidEpub(ok[0])
        opf = read_member(ok[0], r"content\.opf")
        self.assertIn('page-progression-direction="rtl"', opf)
        self.assertIn("pre-paginated", opf)
        self.assertEqual(opf.count("<itemref"), 6)
        with zipfile.ZipFile(ok[0]) as z:
            im = Image.open(io.BytesIO(z.read("OEBPS/images/p0001.jpg")))
            self.assertEqual(im.mode, "L")
            self.assertLess(im.width, 1000)  # white margins trimmed
        self.assertIn("Chap 2", read_member(ok[0], r"nav\.xhtml"))

    def test_ltr_color_folder(self):
        folder = os.path.join(self.tmp, "comic")
        os.makedirs(folder)
        for i in (10, 2, 1):
            manga_page(i).save(os.path.join(folder, f"{i}.png"))
        r, ok, fail = run("manga2epub.py", folder, "--ltr", "--color", "--out", self.out)
        self.assertValidEpub(ok[0])
        self.assertIn('page-progression-direction="ltr"', read_member(ok[0], r"content\.opf"))
        with zipfile.ZipFile(ok[0]) as z:
            self.assertEqual(Image.open(io.BytesIO(z.read("OEBPS/images/p0001.jpg"))).mode, "RGB")

    def test_split_into_parts(self):
        p = os.path.join(self.tmp, "big.cbz")
        with zipfile.ZipFile(p, "w") as z:
            for i in range(6):
                buf = io.BytesIO()
                noise_image(1200, 1600, i).save(buf, "JPEG", quality=95)
                z.writestr(f"{i}.jpg", buf.getvalue())
        r, ok, fail = run("manga2epub.py", p, "--color", "--max-mb", "1", "--out", self.out)
        self.assertGreater(len(ok), 1)
        self.assertIn("Part 2", r.stdout)
        for f in ok:
            self.assertValidEpub(f)

    def test_empty_archive_fails(self):
        p = os.path.join(self.tmp, "empty.cbz")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("readme.txt", "no images")
        r, ok, fail = run("manga2epub.py", p, "--out", self.out)
        self.assertEqual(ok, [])
        self.assertIn("no supported images", fail[0])


class TestCheckEnv(Base):
    def test_runs(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "check_env.py")]
                           + (["--offline"] if OFFLINE else []), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertRegex(r.stdout.strip().splitlines()[-1], r"^(READY|READY_PARTIAL|NOT_READY)$")
        self.assertIn("pandoc", r.stdout)


if __name__ == "__main__":
    unittest.main()
