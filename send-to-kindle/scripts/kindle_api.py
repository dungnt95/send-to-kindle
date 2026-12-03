#!/usr/bin/env python3
"""Send files to Kindle through Amazon's Send-to-Kindle service directly (no email).

This talks to the same service as Amazon's official "Send to Kindle" desktop app.
The API is undocumented: it may change without notice. The protocol follows the MIT
licensed `stkclient` project (github.com/maxdjohnson/stkclient). Pure Python stdlib,
no extra packages.

Usage:
  python3 -I kindle_api.py status                       # is this agent logged in?
  python3 -I kindle_api.py login                        # step 1: prints LOGIN_URL
  python3 -I kindle_api.py login --redirect "<url>"     # step 2: URL the browser ended on
  python3 -I kindle_api.py devices                      # list Kindles on the account
  python3 -I kindle_api.py send <file> [file ...] [--device <serial or name> ...]
                                [--title "..."] [--author "..."] [--pdf-convert]
  python3 -I kindle_api.py logout                       # unregister and delete credentials

Output lines (one per item):
  LOGIN_URL <url>
  LOGGED_IN <name> | <n> devices          / NOT_LOGGED_IN <reason>
  DEVICE <serial> | <name>
  OK <file> | <title> | sku <sku> | <seconds>s
  FAIL <file> | <reason>

Credentials (a device private key + token for the user's Amazon account) are looked up in:
  1. the STK_AUTH_JSON environment variable (the whole JSON),
  2. $STK_AUTH (a file path),
  3. stk_auth.json in the skill folder (next to SKILL.md; default place login writes to),
  4. ~/.config/send-to-kindle/stk_auth.json (used when the skill folder is read-only).
Files are written with mode 600 and are git-ignored.
Max file size: 200 MB (the email route is limited to ~25 MB).
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

CLIENT_ID = "658490dfb190e494030082836775981fa23be0c2425441860352ba0f55915b43002d"
DEVICE_TYPE = "A1K6D1WRW0MALS"
DEVICE_SERIAL = "ZYSQ37GQ5JQDAIKDZ3WYH6I74MJCVEGG"
CLIENT_INFO = {"appName": "ShellExtension", "appVersion": "1.1.1.253",
               "os": "MacOSX_10.14.6_x64", "osArchitecture": "x64"}
KD = "https://kd.amazon.com"
FIRS = "https://firs-ta-g7g.amazon.com"
RETURN_TO = "https://www.amazon.com/gp/sendtokindle"
MAX_BYTES = 200 * 1024 * 1024
FORMATS = {".epub": "epub", ".pdf": "pdf", ".docx": "docx", ".doc": "doc", ".txt": "txt",
           ".rtf": "rtf", ".htm": "html", ".html": "html", ".png": "png", ".jpg": "jpg",
           ".jpeg": "jpg", ".gif": "gif", ".bmp": "bmp"}
UA = "Mozilla/5.0"
TIMEOUT = 60


class ApiError(Exception):
    pass


# ---------------------------------------------------------------- credentials

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL_AUTH = os.path.join(SKILL_DIR, "stk_auth.json")
HOME_AUTH = os.path.expanduser("~/.config/send-to-kindle/stk_auth.json")


def auth_path():
    """Where credentials are read from / written to."""
    if os.environ.get("STK_AUTH"):
        return os.path.expanduser(os.environ["STK_AUTH"])
    if os.path.exists(SKILL_AUTH) or (os.access(SKILL_DIR, os.W_OK) and not os.path.exists(HOME_AUTH)):
        return SKILL_AUTH
    return HOME_AUTH


def pending_path():
    return auth_path() + ".pending"


def load_auth():
    raw = os.environ.get("STK_AUTH_JSON", "").strip()
    if not raw:
        try:
            with open(auth_path(), encoding="utf-8") as f:
                raw = f.read()
        except FileNotFoundError:
            return None
    data = json.loads(raw)
    info = data.get("device_info", data)
    if not info.get("device_private_key") or not info.get("adp_token"):
        raise ApiError("credential file is missing device_private_key/adp_token")
    return info


def write_private(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.chmod(path, 0o600)


# ---------------------------------------------------------------- RSA signing (stdlib only)

def _der(buf, i):
    """Read one DER TLV at buf[i]; returns (tag, value_start, value_end)."""
    tag = buf[i]
    ln = buf[i + 1]
    i += 2
    if ln & 0x80:
        n = ln & 0x7F
        ln = int.from_bytes(buf[i:i + n], "big")
        i += n
    return tag, i, i + ln


def _der_children(buf, start, end):
    out = []
    while start < end:
        tag, s, e = _der(buf, start)
        out.append((tag, s, e))
        start = e
    return out


def parse_rsa_private_key(pem):
    """Return (n, d) from a PKCS#1 or PKCS#8 PEM RSA private key."""
    body = re.sub(r"-----[^-]+-----|\s", "", pem)
    der = base64.b64decode(body)
    tag, s, e = _der(der, 0)
    kids = _der_children(der, s, e)
    if len(kids) >= 3 and kids[1][0] == 0x30 and kids[2][0] == 0x04:  # PKCS#8 wrapper
        _, s, e = kids[2]
        tag, s, e = _der(der, s)
        kids = _der_children(der, s, e)
    ints = [int.from_bytes(der[s:e], "big") for t, s, e in kids if t == 0x02]
    if len(ints) < 4:
        raise ApiError("unsupported private key format")
    return ints[1], ints[3]  # version, n, e, d, ...


def _signing_date():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def adp_digest(info, method, path, body, date=None):
    """X-ADP-Request-Digest: RSA PKCS#1 v1.5 over the raw SHA-256 (no DigestInfo)."""
    date = date or _signing_date()
    data = "\n".join([method, path, date, body, info["adp_token"]]).encode("utf-8")
    digest = hashlib.sha256(data).digest()
    n, d = parse_rsa_private_key(info["device_private_key"])
    k = (n.bit_length() + 7) // 8
    em = b"\x00\x01" + b"\xff" * (k - 3 - len(digest)) + b"\x00" + digest
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return base64.b64encode(sig).decode() + ":" + date


# ---------------------------------------------------------------- HTTP

def _open(req):
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310
            return r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace").strip()
        raise ApiError(f"HTTP {e.code} from {urllib.parse.urlparse(req.full_url).hostname}: {detail}") from None
    except urllib.error.URLError as e:
        raise ApiError(f"cannot reach {urllib.parse.urlparse(req.full_url).hostname}: {e.reason}") from None


def kd_request(info, path, body):
    data = json.dumps({"clientInfo": CLIENT_INFO, **body}, indent=4)
    req = urllib.request.Request(KD + path, data=data.encode("utf-8"), method="POST", headers={
        "Accept": "application/json", "Content-Type": "application/json",
        "X-ADP-Request-Digest": adp_digest(info, "POST", path, data),
        "X-ADP-Authentication-Token": info["adp_token"],
        "Accept-Language": "en-US,*", "User-Agent": UA})
    res = json.loads(_open(req) or b"{}")
    if res.get("statusCode", 0) != 0:
        raise ApiError(f"{path} returned {json.dumps(res)[:300]}")
    return res


# ---------------------------------------------------------------- login

def b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def signin_url(verifier):
    q = {
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.ns.oa2": "http://www.amazon.com/ap/ext/oauth/2",
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.oa2.client_id": "device:" + CLIENT_ID,
        "openid.mode": "checkid_setup",
        "openid.oa2.scope": "device_auth_access",
        "openid.oa2.response_type": "code",
        "openid.oa2.code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
        "openid.oa2.code_challenge_method": "S256",
        "openid.return_to": RETURN_TO,
        "openid.ns.pape": "http://specs.openid.net/extensions/pape/1.0",
        "openid.pape.max_auth_age": "0",
        "accountStatusPolicy": "P1",
        "openid.assoc_handle": "amzn_device_na",
        "pageId": "amzn_device_common_dark",
        "disableLoginPrepopulate": "1",
    }
    return "https://www.amazon.com/ap/signin?" + urllib.parse.urlencode(q)


def parse_code(redirect_url):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(redirect_url.strip()).query)
    code = q.get("openid.oa2.authorization_code", [""])[0]
    if not code:
        raise ApiError("no openid.oa2.authorization_code in that URL: copy the full address "
                       "of the page Amazon showed after signing in")
    return code


def token_exchange(code, verifier):
    body = {"app_name": "Unknown", "client_domain": "DeviceLegacy", "client_id": CLIENT_ID,
            "code_algorithm": "SHA-256", "code_verifier": verifier,
            "requested_token_type": "access_token", "source_token": code,
            "source_token_type": "authorization_code"}
    req = urllib.request.Request("https://api.amazon.com/auth/token", method="POST",
                                 data=json.dumps(body).encode(), headers={
                                     "Content-Type": "application/json", "Accept-Language": "en-US",
                                     "x-amzn-identity-auth-domain": "api.amazon.com", "User-Agent": UA})
    return json.loads(_open(req))["access_token"]


def xml_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def register_device(access_token):
    p = {"deviceType": DEVICE_TYPE, "deviceSerialNumber": DEVICE_SERIAL, "pid": "D21NN3GG",
         "authToken": access_token, "authTokenType": "AccessToken", "softwareVersion": "253",
         "os_version": "MacOSX_10.14.6_x64", "device_model": "send-to-kindle skill"}
    inner = "".join(f"<{k}>{xml_escape(v)}</{k}>" for k, v in p.items())
    body = f"<?xml version='1.0' encoding='UTF-8'?>\n<request><parameters>{inner}</parameters></request>"
    req = urllib.request.Request(FIRS + "/FirsProxy/registerDeviceWithToken", method="POST",
                                 data=body.encode(), headers={
                                     "Content-Type": "text/xml", "Accept-Language": "en-US,*", "User-Agent": UA})
    root = ET.fromstring(_open(req))
    info = {el.tag: el.text or "" for el in root}
    if not info.get("device_private_key") or not info.get("adp_token"):
        raise ApiError("device registration returned no credentials")
    return info


def cmd_login(args):
    if not args.redirect:
        verifier = b64url(os.urandom(32))
        write_private(pending_path(), {"verifier": verifier, "created": int(time.time())})
        print(f"LOGIN_URL {signin_url(verifier)}")
        return 0
    try:
        with open(pending_path(), encoding="utf-8") as f:
            verifier = json.load(f)["verifier"]
    except (FileNotFoundError, KeyError, ValueError):
        print("FAIL login | run 'login' without --redirect first to get a fresh sign-in URL")
        return 1
    info = register_device(token_exchange(parse_code(args.redirect), verifier))
    write_private(auth_path(), {"version": 1, "device_info": info})
    os.remove(pending_path())
    devs = get_devices(info)
    print(f"LOGGED_IN {info.get('name') or info.get('given_name') or 'Amazon user'} | {len(devs)} devices")
    for d in devs:
        print(f"DEVICE {d['deviceSerialNumber']} | {d.get('deviceName', '')}")
    return 0


# ---------------------------------------------------------------- devices / send

def get_devices(info):
    return kd_request(info, "/import/kindle-doc/get-device-list", {}).get("ownedDevices", [])


def pick_devices(devs, wanted):
    if not wanted or wanted == ["all"]:
        return [d["deviceSerialNumber"] for d in devs]
    out = []
    for w in wanted:
        hit = [d for d in devs if w == d["deviceSerialNumber"] or w.lower() == d.get("deviceName", "").lower()]
        if not hit:
            raise ApiError(f"no device '{w}'. Known: " + ", ".join(
                f"{d.get('deviceName', '')} ({d['deviceSerialNumber']})" for d in devs))
        out += [d["deviceSerialNumber"] for d in hit]
    return out


def epub_meta(path):
    """(title, author) from an EPUB's OPF, or ('', '')."""
    try:
        with zipfile.ZipFile(path) as z:
            opf = next((n for n in z.namelist() if n.endswith(".opf")), None)
            if not opf:
                return "", ""
            root = ET.fromstring(z.read(opf))
    except Exception:  # noqa: BLE001
        return "", ""
    dc = "{http://purl.org/dc/elements/1.1/}"
    t = root.find(f".//{dc}title")
    a = root.find(f".//{dc}creator")
    return (t.text or "").strip() if t is not None else "", (a.text or "").strip() if a is not None else ""


def send_one(info, path, serials, title, author, pdf_convert):
    ext = os.path.splitext(path)[1].lower()
    fmt = FORMATS.get(ext)
    if not fmt:
        raise ApiError(f"format {ext or '?'} is not accepted by Send to Kindle")
    size = os.path.getsize(path)
    if size > MAX_BYTES:
        raise ApiError(f"{size / 1048576:.0f} MB is over the 200 MB limit")
    t, a = epub_meta(path) if fmt == "epub" else ("", "")
    title = title or t or os.path.splitext(os.path.basename(path))[0]
    author = author or a or "Unknown"
    up = kd_request(info, "/import/upload-url", {"fileSize": size})
    with open(path, "rb") as f:
        req = urllib.request.Request(up["uploadUrl"], data=f, method="PUT", headers={
            "Content-Length": str(size), "Accept-Language": "en-US,*", "User-Agent": UA})
        _open(req)
    res = kd_request(info, "/import/kindle-doc/send-to-kindle", {
        "documentMetadata": {"author": author, "crc32": 0, "inputFormat": fmt, "title": title},
        "archive": True, "fileSize": size, "forceConvert": bool(pdf_convert),
        "sendTimeMillis": int(time.time() * 1000), "shouldExtractWebContent": False,
        "stkToken": up["stkToken"], "targetDevices": serials})
    return title, res.get("sku", "?")


def need_auth():
    info = load_auth()
    if not info:
        raise ApiError("not logged in: run 'kindle_api.py login'")
    return info


def cmd_status(args):
    try:
        info = load_auth()
    except (ApiError, ValueError) as e:
        print(f"NOT_LOGGED_IN {e}")
        return 1
    if not info:
        print("NOT_LOGGED_IN no credentials")
        return 1
    if args.offline:
        print(f"LOGGED_IN {info.get('name') or 'Amazon user'} | devices not checked")
        return 0
    devs = get_devices(info)
    print(f"LOGGED_IN {info.get('name') or info.get('given_name') or 'Amazon user'} | {len(devs)} devices")
    for d in devs:
        print(f"DEVICE {d['deviceSerialNumber']} | {d.get('deviceName', '')}")
    return 0


def cmd_devices(args):
    for d in get_devices(need_auth()):
        print(f"DEVICE {d['deviceSerialNumber']} | {d.get('deviceName', '')}")
    return 0


def cmd_send(args):
    info = need_auth()
    devs = get_devices(info)
    if not devs:
        raise ApiError("this Amazon account has no Kindle devices/apps that accept documents")
    serials = pick_devices(devs, args.device)
    fails = 0
    for path in args.files:
        t0 = time.time()
        try:
            title, sku = send_one(info, path, serials, args.title, args.author, args.pdf_convert)
            print(f"OK {path} | {title} | sku {sku} | {time.time() - t0:.1f}s", flush=True)
        except (ApiError, OSError) as e:
            fails += 1
            print(f"FAIL {path} | {e}", flush=True)
    return 1 if fails else 0


def cmd_logout(args):
    info = load_auth()
    if info:
        path = "/FirsProxy/disownFiona?contentDeleted=false"
        req = urllib.request.Request(FIRS + path, method="GET", headers={
            "Content-Type": "text/xml", "X-ADP-Request-Digest": adp_digest(info, "GET", path, ""),
            "X-ADP-Authentication-Token": info["adp_token"], "Accept-Language": "en-US,*", "User-Agent": UA})
        try:
            _open(req)
        except ApiError as e:
            print(f"WARN logout | {e}")
    for p in (auth_path(), pending_path()):
        if os.path.exists(p):
            os.remove(p)
    print("OK logout")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send files to Kindle via Amazon's Send-to-Kindle API (no email)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status")
    p.add_argument("--offline", action="store_true", help="only check that credentials exist")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("login")
    p.add_argument("--redirect", default="", help="full URL the browser ended on after signing in")
    p.set_defaults(func=cmd_login)
    sub.add_parser("devices").set_defaults(func=cmd_devices)
    p = sub.add_parser("send")
    p.add_argument("files", nargs="+")
    p.add_argument("--device", action="append", default=[], help="serial or name; repeatable; default all")
    p.add_argument("--title", default="")
    p.add_argument("--author", default="")
    p.add_argument("--pdf-convert", action="store_true", help="convert PDF to reflowable Kindle text")
    p.set_defaults(func=cmd_send)
    sub.add_parser("logout").set_defaults(func=cmd_logout)
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (ApiError, ValueError) as e:
        print(f"FAIL {args.cmd} | {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
