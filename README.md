# Send to Kindle

A skill for AI agents. You paste a link (or upload a file) and say "send this to my Kindle". The agent turns it into a clean e-book and emails it to your Kindle.

It handles:

- **Web articles**: Substack, blogs, news sites, essays. One book per link, or several links bundled into one.
- **Documents**: PDF, Word (.docx), Markdown, plain text, HTML, EPUB.
- **Manga and comics**: CBZ, CBR, ZIP files or a folder of images. Pages are trimmed, turned grayscale for e-ink and read right-to-left by default.

Every book gets a simple cover (title plus the article's first picture). Big files are split so each email stays under Gmail's size limit. Vietnamese titles and text work fine.

---

## Before you start: will this work with my AI?

This skill doesn't run inside a normal chat. Your AI agent needs four things. If any one is missing, it won't work. Here's how to tell, and what to do.

| Your agent... | What happens | What to do |
|---|---|---|
| **is chat-only** (it can talk but can't run programs or commands) | It can't build the e-book. It may try to paste the article into an email instead, and that's not what you want. | Use an agent that can run commands, such as Claude Code, or a chat app with "code execution" turned on. |
| **can run commands but has no internet** (common in sandboxes) | Links fail: the agent can't download the article. Files you upload still work. | Turn on network access for the agent in its settings, or download the article yourself and upload it as a file. |
| **can't access your email** | It builds the e-book but can't send it. | Connect Gmail to the agent (in Claude: Settings → Connectors → Gmail). Or take the file it made and send it yourself. |
| **sends from an address Amazon doesn't know** | Gmail says "sent", but nothing shows up on your Kindle. Amazon quietly drops it. | Add that Gmail address to Amazon's approved list (Step 2 below). |

The skill checks the first three by itself (`scripts/check_env.py`) and tells you what's missing. It can't check the fourth, so it reminds you about it the first time.

---

## Setup (about 5 minutes, one time)

### Step 1. Find your Kindle's email address

Every Kindle has its own email address, something like `yourname_abc123@kindle.com`.

1. Go to [amazon.com/myk](https://www.amazon.com/myk) (Manage Your Content and Devices).
2. Click **Preferences**, then **Personal Document Settings**.
3. Under **Send-to-Kindle E-Mail Settings**, copy the address of your Kindle.

### Step 2. Let your Gmail send to your Kindle

On the same page, under **Approved Personal Document E-mail List**, click **Add a new approved e-mail address** and type the Gmail address your agent will send from.

Skip this and your Kindle will never receive anything.

### Step 3. Give the skill to your agent

Pick the one that matches what you use.

- **Claude Code** (terminal or desktop app): ask it
  `Install the skill from https://github.com/dungnt95/send-to-kindle`
  or copy the `send-to-kindle` folder into `~/.claude/skills/` yourself.
- **Claude.ai or the Claude app**: download this repository as a ZIP (green **Code** button → **Download ZIP**). Then zip only the `send-to-kindle` folder inside it and upload it under Settings → Capabilities → Skills. Code execution has to be on. Web links also need network access to be allowed there.
- **Another agent**: give it this GitHub link and ask it to follow `send-to-kindle/SKILL.md`. It works if the agent can run Python and send email with attachments.

### Step 4. Tell it your Kindle address

The first time, the agent asks for your Kindle email and can save it. To save it yourself, copy `send-to-kindle/config.example` to `send-to-kindle/config` and put your address in it.

---

## How to use it

Just ask, in any language:

- "Send this to my Kindle: https://example.substack.com/p/some-post"
- "Gửi mấy bài này lên Kindle, gộp thành 1 cuốn: (paste links)"
- "Send this PDF to my Kindle" (with the file attached)
- "Send this manga to Kindle" (with a .cbz attached)

The agent tells you what it sent and what failed. Books usually show up on your Kindle within 1 to 5 minutes.

---

## When something goes wrong

- **Nothing shows up on the Kindle.** Check Step 2 first. Also look in your Gmail inbox: Amazon sometimes sends a "please verify this request" email, and the book won't be delivered until you click the link.
- **"too short" or "failed" for a link.** The page is probably behind a paywall or login, or the site blocks automated readers. Save the page as PDF and send the file instead.
- **A PDF looks tiny on the Kindle.** That's normal for PDFs. Ask the agent to "reflow" it, which turns the text into a normal e-book where you can change the font size. It doesn't work on scanned PDFs, since those are just pictures of pages.
- **The file is too big.** The agent splits it into parts automatically. For one huge file you don't want split, upload it at [amazon.com/sendtokindle](https://www.amazon.com/sendtokindle) (up to 200 MB).

---

## Privacy

- To read a web article, the link is sent to free reader services ([defuddle.md](https://defuddle.md), [r.jina.ai](https://jina.ai/reader), [markdown.new](https://markdown.new)). Substack links skip them and go straight to Substack. Don't use this for private or company-internal links.
- Files and manga are converted on the agent's own machine. They're only sent to your Kindle address.
- The agent sends email only to your Kindle address. It doesn't read your other email.

---

## For developers

```
send-to-kindle/
  SKILL.md              instructions the agent follows
  config.example        KINDLE_EMAIL=...
  scripts/
    check_env.py        preflight: tools, internet, Kindle address
    url2epub.py         links → EPUB (Substack API → defuddle.md → r.jina.ai → markdown.new, then pandoc)
    file2epub.py        PDF/DOCX/MD/TXT/HTML/EPUB → Kindle-ready file
    manga2epub.py       CBZ/CBR/ZIP/folder → fixed-layout EPUB
    make_cover.py       1600×2560 cover from title + first image
    kindle.css          stylesheet with no background colors (avoids highlight blocks on Kindle)
tests/test_skill.py     end-to-end tests
```

Requirements: Python 3.8+, `pandoc` 3+, `Pillow`. Optional: `pypdf` (split or reflow PDFs), `python-docx` and `ebooklib` (fallbacks when pandoc is missing), `unrar`/`7z`/`bsdtar` (CBR).

Run the tests:

```bash
pip install pillow pypdf python-docx ebooklib
python3 -m unittest discover -s tests -v            # OFFLINE=1 skips the internet tests
EPUBCHECK_JAR=/path/to/epubcheck.jar python3 -m unittest discover -s tests   # also validate every EPUB
```
