#!/usr/bin/env python3
"""Preflight check: can this agent environment run the send-to-kindle skill?

Usage:
  python3 -I check_env.py [--offline]

Prints one line per check:
  PASS <check> | <detail>
  WARN <check> | <detail>   (optional feature unavailable)
  FAIL <check> | <detail>   (core feature unavailable)
and a final line: READY, READY_PARTIAL or NOT_READY.

What it cannot check (the agent must check these itself, see SKILL.md):
  - whether the agent has an email tool that can send attachments (email route)
  - whether the sender address is on Amazon's Approved Personal Document E-mail List
"""
import importlib
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
results = []


def add(level, name, detail):
    results.append(level)
    print(f"{level} {name} | {detail}", flush=True)


def has_module(name):
    try:
        importlib.import_module(name)
        return True
    except Exception:  # noqa: BLE001
        return False


def http_ok(url):
    if not shutil.which("curl"):
        return False, "curl not installed"
    r = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "15", url],
                       capture_output=True, text=True)
    code = r.stdout.strip()
    return code.startswith(("2", "3")), (f"HTTP {code}" if code and code != "000" else r.stderr.strip()[:120])


def main():
    offline = "--offline" in sys.argv

    v = sys.version_info
    add("PASS" if v >= (3, 8) else "FAIL", "python", f"{v.major}.{v.minor}.{v.micro}")

    core = [("PIL", "pillow"), ("ebooklib", "ebooklib"), ("markdown", "markdown"),
            ("bs4", "beautifulsoup4"), ("lxml", "lxml")]
    missing = [pkg for mod, pkg in core if not has_module(mod)]
    add("FAIL" if missing else "PASS", "python-libs",
        f"missing: pip install {' '.join(missing)}" if missing else "pillow ebooklib markdown beautifulsoup4 lxml")
    for mod, pkg, use in [("pypdf", "pypdf", "split big PDFs / PDF text"),
                          ("docx", "python-docx", "DOCX without pandoc")]:
        add("PASS" if has_module(mod) else "WARN", pkg, "ok" if has_module(mod) else f"missing: {use} (pip install {pkg})")
    if shutil.which("pandoc"):
        out = subprocess.run(["pandoc", "--version"], capture_output=True, text=True).stdout
        add("PASS", "pandoc", out.splitlines()[0] + " (optional: better DOCX/HTML conversion)")
    else:
        add("PASS", "pandoc", "not installed (optional; not needed)")
    rar = next((t for t in ("unrar", "7z", "bsdtar") if shutil.which(t)), None)
    add("PASS" if rar else "WARN", "cbr-extractor", rar or "missing: .cbr manga needs unrar, 7z or bsdtar")

    if offline:
        add("WARN", "internet", "skipped (--offline)")
    else:
        for name, url in [("internet", "https://example.com"),
                          ("defuddle.md", "https://defuddle.md/"),
                          ("r.jina.ai", "https://r.jina.ai/"),
                          ("substack", "https://substack.com/")]:
            ok, detail = http_ok(url)
            level = "PASS" if ok else ("FAIL" if name == "internet" else "WARN")
            add(level, name, detail if not ok else "reachable")

    # Direct Send-to-Kindle API route (preferred: no email tool needed).
    r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "kindle_api.py"), "status", "--offline"],
                       capture_output=True, text=True)
    out = (r.stdout.strip().splitlines() or ["NOT_LOGGED_IN ?"])[0]
    if out.startswith("LOGGED_IN"):
        add("PASS", "kindle-api", "logged in: send with kindle_api.py (no email needed)")
    else:
        add("WARN", "kindle-api", "not logged in: run kindle_api.py login, or use the email route")

    cfg = os.path.join(os.path.dirname(HERE), "config")
    email = os.environ.get("KINDLE_EMAIL", "")
    if not email and os.path.exists(cfg):
        m = re.search(r"^KINDLE_EMAIL=(\S+)", open(cfg, encoding="utf-8").read(), re.M)
        email = m.group(1) if m else ""
    if re.fullmatch(r"[^@\s]+@(free\.)?kindle\.com", email or ""):
        add("PASS", "kindle-email", "configured")
    else:
        add("WARN", "kindle-email", "not set: needed only for the email route")

    if "FAIL" in results:
        print("NOT_READY")
    elif "WARN" in results:
        print("READY_PARTIAL")
    else:
        print("READY")


if __name__ == "__main__":
    main()
