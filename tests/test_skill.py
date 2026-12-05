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


NO_PANDOC_ENV = dict(os.environ, PATH=os.pathsep.join(
    d for d in os.environ.get("PATH", "").split(os.pathsep)
    if not os.path.exists(os.path.join(d, "pandoc"))))


def run(script, *args, env=None):
    r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, script), *args],
                       capture_output=True, text=True, timeout=600, env=env)
    ok = [l[3:].split(" | ")[0] for l in r.stdout.splitlines() if l.startswith("OK ")]
    fail = [l for l in r.stdout.splitlines() if l.startswith("FAIL ")]
    return r, ok, fail


def epub_files(path):
    with zipfile.ZipFile(path) as z:
        return z.namelist(), z


def body_text(path):
    """All chapter XHTML of an EPUB (skips nav and cover pages)."""
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                       if n.endswith(".xhtml") and not re.search(r"nav|cover", n))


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
        self.assertIn("f_jpg", u.kindle_image_url("https://substackcdn.com/image/fetch/w_1,f_webp,q_auto/x"))
        self.assertEqual(os.path.basename(u.safe_filename('A/B: c? "d"', self.tmp)), "A B c d.epub")
        name = "Bạn đang mắc kẹt vì bạn từ chối trưởng thành. (bài rất nặng)"
        self.assertEqual(os.path.basename(u.safe_filename(name, self.tmp)), name + ".epub")
        self.assertNotIn("Google", u.UA)  # honest User-Agent, no crawler impersonation

    def test_substack_html_is_cleaned(self):
        import url2epub as u
        html = ('<div class="captioned-image-container"><figure><a class="image-link" href="x"><picture>'
                '<source type="image/webp" srcset="https://substackcdn.com/a 1w">'
                '<img src="https://substackcdn.com/image/fetch/f_webp/x.png" srcset="a 1w" data-attrs="{}">'
                '</picture></a></figure></div><h3>Heading</h3><p>Hello <strong>world</strong>'
                '<a href="#footnote-1">1</a></p><svg><path d="M0"/></svg><form>x</form>')
        out, imgs = u.article_to_html({"fmt": "html", "body": html, "title": "T"}, "https://a.substack.com/p/x")
        self.assertEqual(imgs, ["https://substackcdn.com/image/fetch/f_jpg/x.png"])
        for bad in ("<svg", "<form", "<source", "<picture", "srcset", 'href="#'):
            self.assertNotIn(bad, out)
        self.assertIn("<strong>world</strong>", out)

    def test_markdown_title_and_footnotes(self):
        import url2epub as u
        art = {"fmt": "markdown", "title": "My Title",
               "body": "# My Title\n\n## Part\n\nText[1](#f1n) and [site](https://x.com/#a)"}
        out, _ = u.article_to_html(art, "https://x.com/p")
        self.assertNotIn("My Title", out)          # duplicate title removed
        self.assertIn("<h3>Part</h3>", out)        # headings demoted below the article H1
        self.assertNotIn('href="#f1n"', out)       # in-page footnote link unwrapped
        self.assertIn('href="https://x.com/#a"', out)

    def test_image_optimization(self):
        import url2epub as u
        big = io.BytesIO()
        Image.new("RGBA", (3000, 1500), (255, 0, 0, 128)).save(big, "PNG")
        tiny = io.BytesIO()
        Image.new("RGB", (1, 1)).save(tiny, "PNG")
        fake = {"big": big.getvalue(), "tiny": tiny.getvalue(), "html": b"<html>not an image</html>" * 10}
        orig = u.curl_bytes
        u.curl_bytes = lambda url, timeout=15: fake[url]
        try:
            out = u.download_and_optimize_image("big")
            with Image.open(io.BytesIO(out)) as im:
                self.assertEqual((im.format, im.width), ("JPEG", 1200))
            self.assertIsNone(u.download_and_optimize_image("tiny"))  # tracking pixel
            self.assertIsNone(u.download_and_optimize_image("html"))  # not an image
        finally:
            u.curl_bytes = orig

    def test_build_epub_offline(self):
        import url2epub as u
        out = os.path.join(self.tmp, "x.epub")
        art = {"title": "Tiêu đề thử", "author": "Tác giả A", "date": "2025-01-01", "fmt": "markdown",
               "body": "Đoạn văn. " * 200}
        html, imgs = u.article_to_html(art, "https://e.com/p")
        self.assertTrue(u.build_epub([("https://e.com/p", art, html, imgs)], art["title"], "Tác giả A", out))
        self.assertValidEpub(out)
        self.assertKindleClean(out)
        self.assertIn("cover", " ".join(epub_files(out)[0]))
        body = body_text(out)
        self.assertEqual(body.count("<h1"), 0)  # title & author already on cover
        self.assertNotIn("Tác giả A", body)
        self.assertIn('href="https://e.com/p"', body)
        opf = read_member(out, r"\.opf$")
        first = re.search(r'<itemref idref="([^"]+)"', opf).group(1)
        self.assertNotEqual(first, "nav")  # book opens on the article, not the TOC

        # Without cover or in a bundle, chapter keeps title and author
        out_nc = os.path.join(self.tmp, "nocover.epub")
        self.assertTrue(u.build_epub([("https://e.com/p", art, html, imgs)], art["title"], "Tác giả A", out_nc, no_cover=True))
        self.assertEqual(body_text(out_nc).count("<h1"), 1)
        self.assertIn("Tác giả A", body_text(out_nc))

        out_bundle = os.path.join(self.tmp, "bundle.epub")
        self.assertTrue(u.build_epub([("https://e.com/p", art, html, imgs), ("https://e.com/p2", art, html, imgs)],
                                     "Digest", "", out_bundle))
        self.assertEqual(body_text(out_bundle).count("<h1"), 2)
        self.assertIn("Tác giả A", body_text(out_bundle))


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

    def test_image_heavy_article_is_small_and_valid(self):
        r, ok, fail = run("url2epub.py", "https://theconversation.com/yes-websites-really-are-starting-to-look-more-similar-136484",
                          "--out", self.out)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertValidEpub(ok[0])
        self.assertLess(os.path.getsize(ok[0]), 5 * 1024 * 1024)
        names, _ = epub_files(ok[0])
        media = [n for n in names if re.search(r"\.(png|gif|webp|svg|shtml)$|/file\d+$", n)]
        self.assertEqual(media, [], "only JPEG images should be embedded")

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
        self.assertIn("Nội dung tiếng Việt", body_text(ok[0]))

    def test_epub_passthrough(self):
        src = self.file("in.md", "# A\n\ntext " * 50)
        r, built, _ = run("file2epub.py", src, "--out", self.tmp + "/pre")
        src = built[0]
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
        body = body_text(ok[0])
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


class TestWithoutPandoc(Base):
    """Same features with pandoc hidden from PATH (like a fresh Debian/Gemini VM)."""

    def test_files_without_pandoc(self):
        from docx import Document
        d = Document()
        d.add_heading("Chương 1", 1)
        d.add_paragraph("Nội dung có dấu.")
        docx = os.path.join(self.tmp, "Báo cáo.docx")
        d.save(docx)
        md = self.file("notes.md", "# Phần 1\n\nXin chào **Kindle**.\n\n- a\n- b\n")
        r, ok, fail = run("file2epub.py", md, docx, "--out", self.out, env=NO_PANDOC_ENV)
        self.assertEqual(fail, [], r.stdout + r.stderr)
        self.assertIn("ebooklib", r.stdout)
        for p in ok:
            self.assertValidEpub(p)
            self.assertKindleClean(p)
        self.assertIn("<strong>Kindle</strong>", body_text(ok[0]))

    def test_check_env_without_pandoc(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "check_env.py"), "--offline"],
                           capture_output=True, text=True, env=NO_PANDOC_ENV)
        self.assertNotIn("FAIL", r.stdout)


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


class TestKindleApi(Base):
    """Offline tests of the direct Send-to-Kindle API route (no Amazon calls)."""

    def setUp(self):
        super().setUp()
        import kindle_api
        self.api = kindle_api
        self.env = dict(os.environ, STK_AUTH=os.path.join(self.tmp, "auth", "stk.json"))
        self.env.pop("STK_AUTH_JSON", None)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "kindle_api.py"), *args],
                              capture_output=True, text=True, env=self.env, timeout=60)

    def fake_info(self, fmt="PKCS8"):
        try:
            from cryptography.hazmat.primitives import serialization as S
            from cryptography.hazmat.primitives.asymmetric import rsa
        except ImportError:
            self.skipTest("cryptography not installed")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        f = S.PrivateFormat.PKCS8 if fmt == "PKCS8" else S.PrivateFormat.TraditionalOpenSSL
        pem = key.private_bytes(S.Encoding.PEM, f, S.NoEncryption()).decode()
        return key, {"device_private_key": pem, "adp_token": "{enc:tok}{key:k}", "name": "Test"}

    def test_signature_verifies_with_cryptography(self):
        import base64
        import hashlib
        from cryptography.hazmat.primitives.asymmetric import padding
        for fmt in ("PKCS8", "PKCS1"):
            key, info = self.fake_info(fmt)
            date = "2026-12-03T01:02:03Z"
            hdr = self.api.adp_digest(info, "POST", "/import/upload-url", '{"a": 1}', date)
            sig_b64, got_date = hdr.split(":", 1)
            self.assertEqual(got_date, date)
            expected = hashlib.sha256("\n".join(
                ["POST", "/import/upload-url", date, '{"a": 1}', info["adp_token"]]).encode()).digest()
            recovered = key.public_key().recover_data_from_signature(
                base64.b64decode(sig_b64), padding.PKCS1v15(), None)
            self.assertEqual(recovered, expected, fmt)

    def test_signin_url_and_code(self):
        url = self.api.signin_url("verifier123")
        self.assertTrue(url.startswith("https://www.amazon.com/ap/signin?"))
        self.assertIn("code_challenge_method=S256", url)
        self.assertEqual(self.api.parse_code(
            "https://www.amazon.com/gp/sendtokindle?openid.assoc_handle=amzn_device_na"
            "&openid.oa2.authorization_code=ANTMabc&"), "ANTMabc")
        with self.assertRaises(self.api.ApiError):
            self.api.parse_code("https://www.amazon.com/gp/sendtokindle?foo=1")

    def test_cli_status_and_login_step1(self):
        r = self.cli("status")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stdout.startswith("NOT_LOGGED_IN"), r.stdout)
        r = self.cli("login")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("LOGIN_URL https://www.amazon.com/ap/signin?"))
        pending = self.env["STK_AUTH"] + ".pending"
        self.assertEqual(os.stat(pending).st_mode & 0o777, 0o600)
        r = self.cli("login", "--redirect", "https://www.amazon.com/gp/sendtokindle?x=1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("authorization_code", r.stdout)
        r = self.cli("send", __file__)
        self.assertIn("FAIL send | not logged in", r.stdout)

    def test_send_flow_with_mocked_http(self):
        import json as _json
        _, info = self.fake_info()
        epub = os.path.join(self.tmp, "x.epub")
        with zipfile.ZipFile(epub, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr("OEBPS/content.opf",
                       '<package xmlns="http://www.idpf.org/2007/opf"><metadata '
                       'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Bài viết</dc:title>'
                       '<dc:creator>Tác giả</dc:creator></metadata></package>')
        calls = []

        def fake_open(req):
            calls.append(req)
            path = req.full_url
            if path.endswith("/get-device-list"):
                return _json.dumps({"statusCode": 0, "ownedDevices": [
                    {"deviceSerialNumber": "S1", "deviceName": "Paperwhite", "deviceCapabilities": {}},
                    {"deviceSerialNumber": "S2", "deviceName": "Phone", "deviceCapabilities": {}}]}).encode()
            if path.endswith("/upload-url"):
                return b'{"statusCode":0,"stkToken":"TOK","uploadUrl":"https://up.example/put","expiryTime":1}'
            if path == "https://up.example/put":
                self.assertEqual(req.get_method(), "PUT")
                self.assertEqual(req.headers["Content-length"], str(os.path.getsize(epub)))
                return b""
            if path.endswith("/send-to-kindle"):
                return b'{"statusCode":0,"sku":"SKU1"}'
            raise AssertionError(path)

        orig = self.api._open
        self.api._open = fake_open
        self.addCleanup(setattr, self.api, "_open", orig)
        devs = self.api.get_devices(info)
        self.assertEqual(self.api.pick_devices(devs, []), ["S1", "S2"])
        self.assertEqual(self.api.pick_devices(devs, ["paperwhite"]), ["S1"])
        with self.assertRaises(self.api.ApiError):
            self.api.pick_devices(devs, ["Oasis"])
        title, sku = self.api.send_one(info, epub, ["S1"], "", "", False)
        self.assertEqual((title, sku), ("Bài viết", "SKU1"))
        body = _json.loads(calls[-1].data)
        self.assertEqual(body["stkToken"], "TOK")
        self.assertEqual(body["targetDevices"], ["S1"])
        self.assertEqual(body["documentMetadata"]["inputFormat"], "epub")
        self.assertEqual(body["documentMetadata"]["author"], "Tác giả")
        self.assertIn("X-adp-request-digest", calls[-1].headers)
        with self.assertRaises(self.api.ApiError):
            self.api.send_one(info, __file__, ["S1"], "", "", False)  # .py not accepted


if __name__ == "__main__":
    unittest.main()
