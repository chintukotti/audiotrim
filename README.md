# 🎵 AudioTrim Bot

AudioTrim is a Telegram bot that trims audio, extracts audio from video,
and downloads media from YouTube and Instagram — all inside Telegram.

Send a song, voice note, video, or a public link, and the bot does the
rest. No editor app or website needed.

## What it can do

- **Trim audio** — send an audio file, give a start and end time, get
  back just that clip as an MP3.
- **Trim video / get full audio** — send a video and choose **Full
  audio** (whole track as MP3) or **Trim** (a selected range as MP3).
- **YouTube** — paste a link, then choose **🎬 Video** or **🎵 Audio**.
  For video you pick a maximum quality: 360p, 480p, or 720p. Audio is
  downloaded as MP3.
- **Instagram** — paste a public Reel, post, or photo link:
  - Photo posts are sent back as photos (up to 10 images).
  - Video posts let you choose **🎬 Video** or **🎵 Audio**, like YouTube.
  - Mixed posts: images are sent and any video slides are skipped.
  - Private posts and posts that need a login can't be downloaded.

## How it works

### Audio files

1. Send an audio file (song, voice note, or audio document).
2. Reply with the range — either both times together, like `00:10 - 00:40`,
   or send the start time first (e.g. `10` or `00:10`) and the end time
   in your next message.
3. The bot trims it and replies with the MP3.

### Videos

1. Send a video.
2. Choose **Full audio** or **Trim**.
3. If you choose Trim, give the start and end times as above.

### YouTube / Instagram links

1. Paste the link.
2. Choose **🎬 Video** or **🎵 Audio** (for YouTube video, also pick a quality).
3. The bot downloads it and sends it back. Photo posts from Instagram
   are sent directly, with no choice needed.

Times can be plain seconds (`40`), `mm:ss` (`00:40`), or `hh:mm:ss`. The
end time must be after the start time and within the track.

Before submitting times (or choosing for a video), you can set the output
name with `/rename My Song`. Use `/original` to go back to the original
file name.

If you go quiet for 2 minutes, the session expires — just send your file
or link again.

## Commands

| Command | What it does |
| --- | --- |
| `/start` | Show help and restart |
| `/help` | Show help |
| `/rename <name>` (alias: `/name`) | Name the output MP3; send your file first |
| `/original` | Restore the original output name |
| `/cancel` | Stop the current job |

## Limits & notes

- Files over **20 MB** are rejected, unless the bot runs against a
  **local Bot API server** (see below).
- Downloads from YouTube/Instagram are capped at **48 MB** — if a video
  is too big, try a lower quality or choose Audio.
- Only one job runs at a time; extra jobs wait in a queue. Send
  `/cancel` to stop yours.
- Trimmed/extracted audio is always MP3 (192 kbps, stereo).
- Private chats only — the bot doesn't respond in groups.

## How to run

**You need:** Python 3.11+ and a bot token from
[@BotFather](https://t.me/BotFather) (`/newbot`). `ffmpeg` comes bundled
via `imageio-ffmpeg`, so no system install is needed.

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

### Optional: local Bot API server

To accept files over 20 MB, run a
[Telegram local Bot API server](https://core.telegram.org/bots/api#using-a-local-bot-api-server)
and point the bot at it with `LOCAL_BOT_API`:

```powershell
$env:LOCAL_BOT_API="http://localhost:8081"
```

## Run online 24/7 (free)

1. Push this repo to GitHub.
2. Go to [FadeHost](https://laplace.fadehost.com/register?intent=bot) → sign up → **Apps → Host something → Telegram bot**.
3. Select your repo and set variables:
```
BOT_TOKEN=123456:ABC...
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
