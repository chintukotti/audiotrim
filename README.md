# 🎵 AudioTrim Bot

A Telegram bot that trims audio files. Send an audio file, enter start/end time in `mm:ss`, get the trimmed MP3 back.

Built with [`python-telegram-bot`](https://github.com/python-telegram-bot/python-telegram-bot) + [`pydub`](https://github.com/jiaaro/pydub) (needs `ffmpeg`).

## ✨ Features

- Trims MP3, voice notes and audio documents
- `mm:ss` time input with validation
- Animated progress bar while downloading / trimming / uploading
- Polling mode (local + free hosts) and webhook mode (Tunnel / paid hosts)
- Runs on Python 3.11 and 3.13

## 📁 Files

```
audiotrim/
├── bot.py            # entire bot
├── requirements.txt  # pinned deps
├── README.md         # this file
└── .gitignore
```

## 🚀 Run locally

**1. Get a token:** [@BotFather](https://t.me/BotFather) → `/newbot` → copy token.

**2. Clone and install:**
```bash
git clone https://github.com/chintukotti/audiotrim.git
cd audiotrim
pip install -r requirements.txt
```
`ffmpeg` must be installed (`ffmpeg -version` should work).

**3. Run (polling):**

Windows (PowerShell):
```powershell
$env:BOT_TOKEN="123456:ABC..."
$env:MODE="polling"
python bot.py
```

Linux/macOS:
```bash
export BOT_TOKEN="123456:ABC..."
export MODE="polling"
python bot.py
```

**4. Test:** open your bot → `/start` → send audio → `00:10` → `00:30`.

## ☁️ Deploy free 24/7 (FadeHost, no credit card)

1. Push these files to a GitHub repo (or fork this one).
2. Go to [FadeHost](https://laplace.fadehost.com/register?intent=bot) → sign up → **Apps → Host something → Telegram bot**.
3. Select your repo (branch: default, start command: blank).
4. Environment variables:
```
BOT_TOKEN=123456:ABC...
MODE=polling
```
5. **Deploy.** Watch live console for `Starting in POLLING mode`, then `/start` in Telegram.

`ffmpeg` is pre-installed on FadeHost. Free plan = polling only, which is the default.

## ⚙️ Environment variables

| Name | Required | Default | What |
|---|---|---|---|
| `BOT_TOKEN` (or `TOKEN`, `TELEGRAM_BOT_TOKEN`) | ✅ | — | Bot token from BotFather |
| `MODE` | No | `polling` | `polling` or `webhook` |
| `PORT` | No | `8000` | Webhook listen port |
| `WEBHOOK_URL` | webhook only | — | Full public URL, e.g. `https://xxx.trycloudflare.com/webhook` |
| `WEBHOOK_PATH` | No | `webhook` | Webhook path |
| `WEBHOOK_SECRET` | No | — | Optional Telegram `secret_token` |

Webhook mode (Cloudflare Tunnel / paid hosts):

Windows (PowerShell):
```powershell
$env:BOT_TOKEN="123456:ABC..."
$env:MODE="webhook"
$env:WEBHOOK_URL="https://xxx.trycloudflare.com/webhook"
python bot.py
```

Linux/macOS:
```bash
export BOT_TOKEN="123456:ABC..."
export MODE="webhook"
export WEBHOOK_URL="https://xxx.trycloudflare.com/webhook"
python bot.py
```

## ⚠️ Notes

- Never commit your real token — set it as an env var.
- Telegram allows webhook **or** polling, not both. Switching modes auto-handles it.
- Temp files (`*_input`, `trimmed_*`) are deleted after each trim.
