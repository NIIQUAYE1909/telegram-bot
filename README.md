# Personal Telegram File, Document & Media Bot

A clean, modular Python (`aiogram` v3 + `aiohttp` + SQLite FTS5) Telegram bot for managing local files, indexing and retrieving documents quickly, and running background HTTP(S) media downloads.

---

## Architecture Highlights

- **Owner-Only Security (`bot/security.py`):**
  - `OwnerOnlyMiddleware` locks every command and inline button to `ALLOWED_USER_IDS`.
  - `resolve_safe_path()` enforces `STORAGE_ROOT` sandboxing to block `../` path traversal.
  - `validate_download_url()` enforces `http://` / `https://` and blocks loopback/link-local targets.
- **SQLite + FTS5 Search (`bot/database.py`):**
  - Indexes filenames, relative paths, MIME types, tags, and Telegram `file_id`s.
  - Caches `telegram_file_id` after sending a file so repeat retrievals cost zero upload bandwidth.
- **Async Download Worker Pool (`bot/downloader.py`):**
  - Uses `asyncio.Queue` + `aiohttp` streaming in 64 KB chunks to `.part` files, then atomically renames on completion.
  - Emits throttled progress updates (~2.5s intervals) so Telegram rate limits aren't hit.

---

## Quick Start (Windows PowerShell)

1. **Create a bot token** via [@BotFather](https://t.me/BotFather) (`/newbot`).
2. **Set up Python virtual environment & install dependencies:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. **Create `.env` from `.env.example`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Put your `BOT_TOKEN` in `.env` (leave `ALLOWED_USER_IDS` blank on first run).
4. **Run the bot:**
   ```powershell
   python main.py
   ```
5. **Lock it to your account (or share with friends/groups):**
   - Send `/whoami` to your bot in Telegram.
   - Copy your numeric User ID into `ALLOWED_USER_IDS=123456789` in `.env` (or comma-separated IDs for friends, or `*` to allow everyone).
   - To let everyone in a Telegram group use the bot, run `/whoami` inside that group, copy the negative **Current Chat ID** into `ALLOWED_CHAT_IDS=-1001234567890`, and restart `python main.py`.
   - *(Tip: In `@BotFather` → `/setprivacy` → Disable, or make the bot a group Admin if you want it to auto-save files sent without replying to the bot.)*

---

## Commands

| Command | Description |
| --- | --- |
| `/files`, `/ls [folder]` | Interactive paginated file browser |
| `/mkdir <folder>` | Create folder inside `storage/` |
| `/mv <src> <dst>` | Move or rename a file/folder |
| `/rm <path>` | Delete a file |
| `/sync` | Re-index files copied directly into `storage/` |
| `/docs` | List recent documents with one-tap retrieval |
| `/search <query>` | Instant FTS5 search by name, path, or tags |
| `/tag <id> <tags...>` | Add searchable tags to an indexed file |
| `/download <url> [name]` | Queue direct media URL download into `storage/movies/` |
| `/download_to <dir> <url> [name]` | Queue download into a chosen folder |
| `/jobs` | View active and recent download jobs |
| `/cancel <job_id>` | Cancel a queued or active download |

---

## Handling Large Files (> 50 MB)

Telegram's public Bot API caps bot **uploads at 50 MB** and **chat downloads at 20 MB**.
To send movies or large archives up to **2,000 MB (2 GB)** directly through Telegram:
1. Run Telegram's open-source [Local Bot API Server](https://github.com/tdlib/telegram-bot-api).
2. Set `LOCAL_BOT_API_URL=http://localhost:8081` in `.env` and restart the bot.

---

## 24/7 Free Hosting on an Ubuntu VPS (Oracle Cloud Always Free / GCP `e2-micro`)

Free PaaS containers (Render/Koyeb free web tiers) sleep when idle and wipe local files on restart. An **Always Free Linux VM** (such as Oracle Cloud Always Free Ubuntu or Google Cloud `e2-micro` with Standard Persistent Disk) keeps your SQLite index and downloaded files intact 24/7:

```bash
# 1. On your Ubuntu VM:
sudo apt update && sudo apt install -y git python3-venv
git clone https://github.com/NIIQUAYE1909/telegram-bot.git
cd telegram-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Configure secrets (.env)
cp .env.example .env
nano .env   # Set BOT_TOKEN and ALLOWED_USER_IDS

# 3. Install & start systemd service (auto-restarts on crash/reboot)
sudo cp deploy/tg-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tg-bot
sudo systemctl status tg-bot
```
