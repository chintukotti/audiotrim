# 🎵 AudioTrim Bot

AudioTrim is a Telegram bot that trims audio files right inside Telegram.
You send a song or voice note, tell it a start time and end time, and it sends
back just that portion as an MP3.

## Why it is useful

- Cut ringtones, highlights, or clips out of long audio without any editor app.
- Works fully in Telegram chat — no downloads, no software to learn.
- Handles songs, voice notes, and audio documents.
- Keeps original quality by exporting the trimmed part as MP3.

## How it works

1. Send any audio file to the bot.
2. Bot asks for a **START time** — reply like `00:10`.
3. Bot asks for an **END time** — reply like `00:30`.
4. Bot downloads, trims with `ffmpeg`, and replies with the trimmed audio.
5. Send another file to trim again. Use `/start` anytime to restart.

All times use `mm:ss` format, and end time must be after start time.

## How to run

**You need:** Python 3.11+, `ffmpeg` installed, and a bot token from
[@BotFather](https://t.me/BotFather) (`/newbot`).

```bash
git clone https://github.com/chintukotti/audiotrim.git
cd audiotrim
pip install -r requirements.txt
```

Windows (PowerShell):
```powershell
$env:BOT_TOKEN="123456:ABC..."
python bot.py
```

Linux/macOS:
```bash
export BOT_TOKEN="123456:ABC..."
python bot.py
```

Then open your bot in Telegram → `/start` → send an audio file.

## Run online 24/7 (free)

1. Push this repo to GitHub.
2. Go to [FadeHost](https://laplace.fadehost.com/register?intent=bot) → sign up → **Apps → Host something → Telegram bot**.
3. Select your repo and set variables:
```
BOT_TOKEN=123456:ABC...
MODE=polling
```
4. **Deploy**, then send `/start` to your bot in Telegram.

## Files

```
audiotrim/
├── bot.py            # the bot
├── requirements.txt  # dependencies
├── README.md         # this file
└── .gitignore
```
