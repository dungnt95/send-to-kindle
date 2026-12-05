# Send to Kindle

A skill for AI agents. You paste a link (or upload a file) and say "send this to my Kindle". The agent turns it into a clean e-book and sends it to your Kindle, either straight through Amazon's Send to Kindle service (after you sign in once) or by email.

It handles:

- Web articles from Substack, blogs, news sites and essays. You get one book per link, or several links bundled into one.
- Documents: PDF, Word (.docx), Markdown, plain text, HTML and EPUB.
- Manga and comics as CBZ, CBR or ZIP files, or a folder of images. Pages are trimmed, turned grayscale for e-ink and read right-to-left by default.

Every book gets a simple cover (title plus the article's first picture). Big files are split into parts (under 200 MB each when sent directly, under 20 MB by email). Vietnamese titles and text work fine.

## Before you start: will this work with my AI?

This skill doesn't run inside a normal chat. Your AI agent needs to run commands, and a way to deliver: either you sign in to Amazon once (no email needed), or it can send email for you.

| Your agent... | What happens | What to do |
|---|---|---|
| is chat-only (it can talk but can't run programs or commands) | It can't build the e-book. It may try to paste the article into an email instead, and that's not what you want. | Use an agent that can run commands, such as Claude Code, or a chat app with "code execution" turned on. |
| can run commands but has no internet (common in sandboxes) | Links fail: the agent can't download the article. Files you upload still work. | Turn on internet access for the agent ([how, for each app](#turn-on-internet-access-for-your-agent)), or download the article yourself and upload it as a file. |
| has no Amazon sign-in and can't access your email | It builds the e-book but can't send it. | Sign in to Amazon once (Step 1, option A), or connect your email (Gmail, Outlook…) to the agent through its connectors, plugins or MCP (in Claude: Settings → Connectors). Or take the file it made and send it yourself. |
| sends by email from an address Amazon doesn't know | Your email says "sent", but nothing shows up on your Kindle. Amazon quietly drops it. | Add that email address to Amazon's approved list (option B below). The direct route doesn't need this. |

The skill checks most of this by itself (`scripts/check_env.py`) and tells you what's missing. It can't check Amazon's approved list, so on the email route it reminds you about it the first time.

### Turn on internet access for your agent

Most AI apps that can run code do it on a separate computer in the cloud, and that computer is often cut off from the internet until you switch it on. Without internet, links won't work. Files and manga still do.

You only need this for web links. Your email connection is a separate setting, and these switches don't affect it.

#### Claude app or claude.ai

1. Open **Settings → Capabilities**.
2. Turn on **Code execution and file creation** (in newer versions it's called **Create and edit files**).
3. Turn on **Allow network egress**.
4. Under **Domain allowlist**, pick **All domains**. "Package managers only" lets Claude install tools but blocks news sites and blogs, so links will still fail.

On a Team or Enterprise plan only the organization Owner can change this, under **Organization settings → Capabilities**. On Enterprise it starts switched off. If you can't see the switch, ask your Owner.

#### Claude Code on your own computer

This covers the terminal, the desktop app, VS Code and JetBrains. It uses your computer's internet, so there's nothing to change. If you turned on the sandbox with `/sandbox`, Claude asks the first time it wants a new site. Say yes.

#### Claude Code on the web (claude.ai/code)

Each session runs in an "environment", and new environments start on **Limited** access, which only reaches package registries and GitHub. To change it:

1. Click the environment name, then its settings (gear) icon.
2. Set **Network access** to **Full**.
3. Click **Save changes**.

If you'd rather keep **Limited**, add these to **Allowed domains**, one per line: `defuddle.md`, `r.jina.ai`, `markdown.new`, `*.substack.com`. Links from other sites may still fail.

#### ChatGPT (ChatGPT Work)

1. Open **Settings → Data controls → Work network access**.
2. Turn on **Allow public internet access**.
3. Start a new task. The change applies after the current one finishes.

In a company workspace, an admin setting can block this, and your switch won't override it. Some Windows users have reported commands staying offline even with it on. If that happens, upload the article as a file.

#### Codex

Codex is OpenAI's coding agent (CLI, IDE extension and desktop app). Its internet access is off by default. Add this to `~/.codex/config.toml`, then restart Codex:

```toml
[sandbox_workspace_write]
network_access = true
```

#### Gemini (Tasks)

1. Go to [gemini.google.com](https://gemini.google.com) or open the Gemini mobile app.
2. Open **Settings → Task settings**.
3. Turn on **Network access for remote computer**.

It's off by default and covers all your tasks at once. Turning it off again wipes the files and tools saved on Gemini's remote computer. Google is still rolling this out, so you might not see it yet.

#### Other agents

Look for a setting called "network access", "internet access" or "egress" near the code-execution or sandbox settings. If you can't find one, ask the agent to run `python3 scripts/check_env.py`, which tells you whether it can reach the internet.

*These steps were checked against each company's help pages in November 2026. Menus move around, so if something doesn't match, search the app's help for "network access".*

## Setup (about 5 minutes, one time)

### Step 1. Choose how books get to your Kindle

**Option A (recommended): sign in to Amazon once.** The agent sends files straight to Amazon's Send to Kindle service, the same one Amazon's desktop "Send to Kindle" app uses. It's faster, needs no email connection and no approved-sender list, and takes files up to 200 MB.

You don't need to prepare anything. The first time you send something, the agent gives you an Amazon sign-in link. Sign in in your browser (the agent never sees your password). You end up on an amazon.com page that may look empty or show an error; copy the whole address from the address bar and paste it back to the agent. That's it.

Good to know:

- This uses an undocumented Amazon service. It works today, but Amazon could change it. If it stops working, the agent falls back to email (option B).
- The sign-in appears in Amazon → Manage Your Content and Devices as a "Send to Kindle" app. Remove it there, or ask the agent to "log out of Kindle", to revoke it.
- The agent stores a login key in `stk_auth.json` inside the skill folder (or `~/.config/send-to-kindle/` if that folder is read-only), so it only asks you to sign in once. Anyone with that file can send documents to your Kindle, so keep it private (it's git-ignored). Cloud sandboxes that are wiped between sessions lose it: to keep it, put the file's contents in an environment variable `STK_AUTH_JSON` in your agent's environment settings.
- **Using across multiple machines or agents:** Sign in once and reuse the same `stk_auth.json` (or set `STK_AUTH_JSON`). Because the script uses a fixed virtual device serial (following `stkclient`), running `login` again on another machine with the same Amazon account can invalidate the previous token (`HTTP 403`). Different users cloning this repo don't affect each other.
- The agent needs to reach `amazon.com` hosts (`kd.amazon.com`, `api.amazon.com`, `firs-ta-g7g.amazon.com`). On "All domains" / "Full" network access this just works.

**Option B: email.** Every Kindle has its own email address, something like `yourname_abc123@kindle.com`.

1. Go to [amazon.com/myk](https://www.amazon.com/myk) (Manage Your Content and Devices).
2. Click **Preferences**, then **Personal Document Settings**.
3. Under **Send-to-Kindle E-Mail Settings**, copy the address of your Kindle.
4. On the same page, under **Approved Personal Document E-mail List**, click **Add a new approved e-mail address** and type the email address your agent will send from. Skip this and your Kindle will never receive anything.

### Step 2. Give the skill to your agent

Pick the one that matches what you use.

- In Claude Code (terminal or desktop app), ask it
  `Install the skill from https://github.com/dungnt95/send-to-kindle`
  or copy the `send-to-kindle` folder into `~/.claude/skills/` yourself.
- In claude.ai or the Claude app, download this repository as a ZIP (green **Code** button → **Download ZIP**). Then zip only the `send-to-kindle` folder inside it and upload it under Settings → Capabilities → Skills. Code execution has to be on. Web links also need network access to be allowed there.
- For another agent, give it this GitHub link and ask it to follow `send-to-kindle/SKILL.md`. It works if the agent can run Python and send email with attachments.

### Step 3. First send

With option A, the agent gives you the sign-in link the first time. With option B, the agent asks for your Kindle email and can save it. To save it yourself, copy `send-to-kindle/config.example` to `send-to-kindle/config` and put your address in it.

## How to use it

Just ask, in any language:

- "Send this to my Kindle: https://example.substack.com/p/some-post"
- "Gửi mấy bài này lên Kindle, gộp thành 1 cuốn: (paste links)"
- "Send this PDF to my Kindle" (with the file attached)
- "Send this manga to Kindle" (with a .cbz attached)

The agent tells you what it sent and what failed. Books usually show up on your Kindle within 1 to 5 minutes.

## When something goes wrong

- **"HTTP 401/403" on the direct route.** The Amazon sign-in expired or was removed. Ask the agent to log out of Kindle and sign in again.
- **Nothing shows up on the Kindle (email).** Check the approved list in option B first. Also look in your email inbox: Amazon sometimes sends a "please verify this request" email, and the book won't be delivered until you click the link.
- **"too short" or "failed" for a link.** The page is probably behind a paywall or login, or the site blocks automated readers. Save the page as PDF and send the file instead.
- **A PDF looks tiny on the Kindle.** That's normal for PDFs. Ask the agent to "reflow" it, which turns the text into a normal e-book where you can change the font size. It doesn't work on scanned PDFs, since those are just pictures of pages.
- **The file is too big.** The agent splits it into parts automatically. The direct route takes up to 200 MB per file, email about 20 MB.

## Privacy

- To read a web article, the link is sent to free reader services ([defuddle.md](https://defuddle.md), [r.jina.ai](https://jina.ai/reader), [markdown.new](https://markdown.new)). Substack links skip them and go straight to Substack. Don't use this for private or company-internal links.
- Files and manga are converted on the agent's own machine. They're only sent to your Kindle (through Amazon's Send to Kindle service, or your Kindle address).
- The agent sends email only to your Kindle address. It doesn't read your other email.
- The direct route's login key stays on the agent's machine and is only sent to Amazon.

## For developers

```
send-to-kindle/
  SKILL.md              instructions the agent follows
  config.example        KINDLE_EMAIL=...
  scripts/
    check_env.py        preflight: tools, internet, delivery route
    kindle_api.py       direct Send-to-Kindle API: login, devices, send (stdlib only; protocol from MIT-licensed stkclient)
    url2epub.py         links → EPUB (Substack API → defuddle.md → r.jina.ai → markdown.new; images resized to JPEG in parallel)
    file2epub.py        PDF/DOCX/MD/TXT/HTML/EPUB → Kindle-ready file
    manga2epub.py       CBZ/CBR/ZIP/folder → fixed-layout EPUB
    make_cover.py       1600×2560 cover from title + first image
    kindle.css          stylesheet with no background colors (avoids highlight blocks on Kindle)
tests/test_skill.py     end-to-end tests
```

Requirements: Python 3.8+ with `pillow ebooklib markdown beautifulsoup4 lxml`. Optional: `pypdf` (split or reflow PDFs), `python-docx` (DOCX), `pandoc` 2 or 3 (better DOCX/HTML conversion), `unrar`/`7z`/`bsdtar` (CBR).

Run the tests:

```bash
pip install pillow ebooklib markdown beautifulsoup4 lxml pypdf python-docx
python3 -m unittest discover -s tests -v            # OFFLINE=1 skips the internet tests
EPUBCHECK_JAR=/path/to/epubcheck.jar python3 -m unittest discover -s tests   # also validate every EPUB
```

## License

MIT. See [LICENSE](LICENSE).
