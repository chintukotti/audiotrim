import random
import asyncio, os, re, tempfile, shutil, logging, sys, time, json, subprocess
from urllib.parse import urlparse, urljoin
from pathlib import Path
from imageio_ffmpeg import get_ffmpeg_exe

FF=get_ffmpeg_exe()
HELP='🎧 Send audio/video to trim, or paste a YouTube link and choose video or audio. Then type 00:10 - 00:40. /rename changes the output name; /cancel stops your job.'
jobs={}
worker=asyncio.Semaphore(1)

def parse(t):
    if t.isdecimal(): return int(t)
    if not re.fullmatch(r'\d+:(?:[0-5]\d:)?[0-5]\d',t): raise ValueError
    n=0
    for x in t.split(':'): n=n*60+int(x)
    return n

async def cut(src,out,a,b):
    p=await asyncio.create_subprocess_exec(FF,'-nostdin','-v','error','-xerror','-protocol_whitelist','file','-format_whitelist','mp3,wav,ogg,mov,flac,aac,matroska,webm','-threads','1','-filter_threads','1','-ss',str(a),'-i',str(src),*(['-t',str(b-a)] if b is not None else []),'-map','0:a:0','-map_metadata','-1','-threads','1','-ac','2','-ar','44100','-c:a','libmp3lame','-b:a','192k',str(out),stderr=asyncio.subprocess.DEVNULL)
    try: code=await p.wait()
    finally:
        if p.returncode is None:
            try: p.kill()
            except ProcessLookupError: pass
            await p.wait()
    if code or not out.exists() or out.stat().st_size<1000: raise ValueError

import httpx
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, InputFile, InputMediaPhoto
from telegram.request import HTTPXRequest
from telegram.ext import CallbackQueryHandler, Application, MessageHandler, filters
from telegram.error import TelegramError, TimedOut

async def react(m,emoji):
    try: await m.set_reaction(emoji)
    except RetryAfter as e:
        delay=e.retry_after
        await asyncio.sleep(delay.total_seconds() if hasattr(delay,"total_seconds") else delay)
    except TelegramError: pass

from telegram.error import RetryAfter

FRAMES='🔥 ❤ 🎉 💯 👏 👍 💖 🚀 ⚡ 💥 💫 🎁 🎈 💎 💣 🎵'.split()
REACTIONS='🔥 👍 ❤ 👏 💯 ⚡ 👀 🏆 🎉 🤝 🆒 💘 🫡 🍓 🐳 💋'.split()

def draw(j,key,pool,avoid=None):
    bag=j.setdefault(key+'_bag',[])
    blocked={j.get(key),avoid}
    if not bag or all(x in blocked for x in bag):
        bag[:]=pool
        random.shuffle(bag)
    i=next(i for i,x in enumerate(bag) if x not in blocked)
    j[key]=bag.pop(i)
    return j[key]

async def cycle(j):
    # The uploaded file gets exactly one random reaction; only the status emoji rotates.
    f=draw(j,'first',FRAMES,j.get('reaction'))
    await edit_frame(j,f)

async def edit_frame(j,f):
    lock=j.setdefault('_edit_lock',asyncio.Lock())
    try:
        async with lock: await j['emoji'].edit_text(f + j.get('label',''))
    except RetryAfter as e:
        delay=e.retry_after
        await asyncio.sleep(delay.total_seconds() if hasattr(delay,'total_seconds') else delay)
    except TelegramError: pass

async def animate(j):
    tick=0
    while True:
        await asyncio.sleep(1)
        tick+=1
        if j.get('progress_active'):
            if tick%2==0:
                await cycle(j)  # choose a new random emoji every 2 seconds
            else:
                await edit_frame(j,j['first'])  # refresh percentage on the intervening second
        elif tick%2==0:
            await cycle(j)

async def remove(j):
    try: await j['emoji'].delete()
    except (TelegramError,KeyError): pass

async def expire_session(uid,j):
    if jobs.get(uid) is not j:
        return
    clear(uid)
    try:
        await j['original'].reply_text('⏰ Session expired after 2 minutes of inactivity. Please send your audio or video again to start over.')
    except TelegramError:
        pass

def refresh_session(uid,j):
    timer=j.get('timer')
    if timer: timer.cancel()
    loop=asyncio.get_running_loop()
    j['timer']=loop.call_later(120,lambda: asyncio.create_task(expire_session(uid,j)))

def clear(uid):
    j=jobs.pop(uid,None)
    if j:
        if j.get("animation"): j["animation"].cancel()
        asyncio.create_task(remove(j))
        j['timer'].cancel()
        if j.get('task'): j['task'].cancel()

def output_name(file):
    name=Path((getattr(file,'file_name',None) or 'audio').replace('\\','/')).name
    return name if name.lower().endswith('.mp3') else (Path(name).stem or 'audio')+'.mp3'

async def run(m,j,a,b):
    uid=m.chat_id
    animation=j.get("animation")
    sent=False
    try:
        if animation:
            animation.cancel()
            await asyncio.gather(animation,return_exceptions=True)
        await remove(j)
        queued=worker.locked()
        j['label']=' Queued…' if queued else ' Processing…'
        frame=draw(j,'first',FRAMES,j['reaction'])
        j['emoji']=await m.reply_text(frame+j['label'])
        animation=j['animation']=asyncio.create_task(animate(j))
        async with worker, httpx.AsyncClient(timeout=120) as client:
            if queued:
                j['label']=' Processing…'
                await edit_frame(j,j['first'])
            with tempfile.TemporaryDirectory() as folder:
                src=Path(folder)/'source.bin'; out=Path(folder)/'AudioTrim.mp3'
                if shutil.disk_usage(folder).free < (0 if LOCAL else j['size'])+((b-a) if b is not None else (j['duration'] or 0))*24000+32*1024**2:
                    await m.reply_text('Not enough free storage. Try a shorter clip.'); return
                try: remote=await j['file'].get_file()
                except TelegramError:
                    await m.reply_text('Telegram could not provide this file. For files over 20 MB, send a smaller or compressed copy.'); return
                if LOCAL:
                    src=Path(remote.file_path)
                    if not src.is_absolute() or not src.is_file(): raise ValueError
                else:
                    async with client.stream('GET',remote.file_path) as r:
                        r.raise_for_status()
                        with src.open('wb') as stream:
                            async for chunk in r.aiter_bytes(65536): stream.write(chunk)
                await cut(src,out,a,b)
                if not LOCAL: src.unlink()
                with out.open('rb') as f:
                    r=await client.post(m.get_bot().base_url+'/sendAudio',data={'chat_id':str(uid),'title':Path(j.get('name') or output_name(j['file'])).stem},files={'audio':(j.get('name') or output_name(j['file']),f,'audio/mpeg')})
                    r.raise_for_status()
                sent=True
    except Exception as exc:
        logging.warning('Job failed: %s',type(exc).__name__)
        await m.reply_text('Could not process or send the clip. Try a shorter range or another audio file.')
    finally:
        if animation:
            animation.cancel()
            await asyncio.gather(animation,return_exceptions=True)
        if jobs.get(uid) is j:
            jobs.pop(uid)
            await remove(j)
    if sent:
        if j['cleanup']:
            try: await m.get_bot().delete_messages(chat_id=uid,message_ids=j['cleanup'])
            except TelegramError: pass
        try: await m.reply_text('✅ Done!')
        except TelegramError: pass

LOCAL=os.getenv('LOCAL_BOT_API','').rstrip('/')
YT_HOSTS={'youtube.com','www.youtube.com','m.youtube.com','music.youtube.com','youtu.be','www.youtu.be'}
IG_HOSTS={'instagram.com','www.instagram.com','m.instagram.com'}
YT_MAX_OUTPUT=48_000_000

# --- yt-dlp JavaScript runtime -------------------------------------------------
# Since yt-dlp 2025.11, YouTube extraction needs an external JS runtime to solve
# YouTube's JS challenges (EJS). Deno is enabled by default, Node >= 22 only
# works if passed explicitly. Without one, formats go missing / downloads fail
# with HTTP 403 (reproduced locally: "JS runtimes: none" -> 403 on 720p).
# Detect Deno even when it is not on PATH (typical for systemd services, where
# ~/.deno/bin/deno exists but PATH does not include it).
def _find_js_runtime():
    deno=shutil.which('deno')
    if not deno:
        candidate=Path.home()/'.deno'/'bin'/'deno'
        if candidate.is_file(): deno=str(candidate)
    if deno: return 'deno',deno
    node=shutil.which('node')
    if node:
        try:
            major=int(subprocess.check_output([node,'--version'],text=True,timeout=5).strip().lstrip('v').split('.')[0])
        except Exception:
            major=0
        if major>=22: return 'node',node
    return None,None

_JS_NAME,_JS_PATH=_find_js_runtime()
_YTDLP_JS_ARGS=['--js-runtimes',f'{_JS_NAME}:{_JS_PATH}'] if _JS_NAME else []

def _ytdlp_common_args(platform='youtube'):
    # NOTE: no --quiet here. --quiet plus stderr=DEVNULL (old code) hid every
    # real yt-dlp error behind one generic message.
    # Options only — callers prepend [sys.executable,'-m','yt_dlp'].
    args=['--no-playlist','--no-warnings','--progress','--newline','--progress-template','download:__YTDLP_PROGRESS__%(progress._percent_str)s','--progress-delta','0.2','--restrict-filenames','--socket-timeout','20','--retries','2','--fragment-retries','2','--max-filesize','50M','--ffmpeg-location',FF]
    args+=_YTDLP_JS_ARGS
    if platform=='youtube':
        # Optional: point YT_COOKIES (or COOKIES_FILE) at a Netscape cookies.txt
        # exported from a signed-in YouTube session. Needed on flagged/datacenter
        # IPs ("Sign in to confirm you're not a bot"). Never commit that file.
        cookies=os.getenv('YT_COOKIES') or os.getenv('COOKIES_FILE') or ''
        if cookies and Path(cookies).is_file():
            args+=['--cookies',cookies]
        elif Path('cookies.txt').is_file():
            args+=['--cookies','cookies.txt']
    return args

def youtube_url(text):
    match=re.search(r'https?://[^\s<>]+',text or '')
    if not match: return None
    url=match.group(0).rstrip('.,!?)]}')
    try:
        parsed=urlparse(url)
        if parsed.scheme not in ('http','https') or (parsed.hostname or '').lower() not in YT_HOSTS:
            return None
        if parsed.hostname.lower().endswith('youtu.be') and len(parsed.path.strip('/'))<5: return None
        if 'youtube.com' in parsed.hostname and not any(parsed.path.startswith(x) for x in ('/watch','/shorts/','/live/','/embed/','/playlist')):
            return None
    except ValueError:
        return None
    return url

def instagram_url(text):
    match=re.search(r'https?://[^\s<>]+',text or '')
    if not match: return None
    url=match.group(0).rstrip('.,!?)]}')
    try:
        parsed=urlparse(url)
        if parsed.scheme not in ('http','https') or (parsed.hostname or '').lower() not in IG_HOSTS:
            return None
        if not (re.match(r'^/(?:reel|reels|p|tv)/[A-Za-z0-9_-]+/?$',parsed.path)
                or re.match(r'^/share/[A-Za-z0-9_-]+/?$',parsed.path)):
            return None
    except ValueError:
        return None
    return url

def is_instagram_share(url):
    try: return bool(re.match(r'^/share/[A-Za-z0-9_-]+/?$',urlparse(url).path))
    except ValueError: return False

async def resolve_instagram_share(url):
    current=url
    headers={'User-Agent':'Mozilla/5.0 (compatible; AudioTrimBot/1.0)'}
    async with httpx.AsyncClient(timeout=httpx.Timeout(15),headers=headers,follow_redirects=False) as client:
        for _ in range(6):
            async with client.stream('GET',current) as response:
                if response.status_code in (301,302,303,307,308):
                    location=response.headers.get('location')
                    if not location: break
                    next_url=urljoin(current,location)
                    parsed=urlparse(next_url)
                    if parsed.scheme!='https' or (parsed.hostname or '').lower() not in IG_HOSTS:
                        raise ValueError('Instagram shared link redirected outside Instagram.')
                    current=next_url
                    continue
                if response.status_code != 200:
                    raise ValueError('Instagram could not resolve this shared link.')
                html=(await response.aread())[:1_000_000].decode('utf-8','ignore')
                # A canonical link is often present even if Instagram serves a share landing page.
                for tag in re.findall(r'<link\b[^>]*>',html,re.I):
                    if re.search(r'\brel=["\']canonical["\']',tag,re.I):
                        href=re.search(r'\bhref=["\']([^"\']+)',tag,re.I)
                        if href:
                            canonical=urljoin(current,href.group(1))
                            if instagram_url(canonical) and not is_instagram_share(canonical): return canonical
                for tag in re.findall(r'<meta\b[^>]*>',html,re.I):
                    if re.search(r'\bproperty=["\']og:url["\']',tag,re.I):
                        content=re.search(r'\bcontent=["\']([^"\']+)',tag,re.I)
                        if content:
                            canonical=urljoin(current,content.group(1))
                            if instagram_url(canonical) and not is_instagram_share(canonical): return canonical
                break
    if instagram_url(current) and not is_instagram_share(current): return current
    raise ValueError('Could not resolve this Instagram share link. Open the Reel and copy its direct /reel/ link instead.')

async def read_ytdlp_progress(stream,j,buf=None):
    while True:
        line=await stream.readline()
        if not line: return
        match=re.search(rb'__YTDLP_PROGRESS__\s*([0-9]+(?:\.[0-9]+)?)%',line)
        if match:
            percent=max(0,min(100,round(float(match.group(1)))))
            j['label']=f' Downloading {percent}%'
        elif buf is not None and line.strip():
            # Keep non-progress stdout too: "[download] File is larger than
            # max-filesize ... Aborting." goes to stdout, not stderr.
            buf.append(line.decode('utf-8','ignore'))
            while sum(len(x) for x in buf)>16000: buf.pop(0)

async def _drain_ytdlp_stderr(stream,buf):
    while True:
        line=await stream.readline()
        if not line: return
        buf.append(line.decode('utf-8','ignore'))
        while sum(len(x) for x in buf)>16000: buf.pop(0)

def _friendly_ytdlp_error(stderr,kind,quality=None,platform='youtube'):
    text=(stderr or '').lower()
    if 'larger than max-filesize' in text:
        if platform=='instagram' and quality is None:
            return 'The best-quality Instagram video is above the 48 MB Telegram safety limit. Try Audio or a shorter Reel.'
        return 'Result is above the 48 MB Telegram safety limit. Try a lower video quality or a shorter video.'
    if 'not a bot' in text:  # "Sign in to confirm you're not a bot" (not the age-check message)
        if platform=='instagram':
            return 'Instagram is blocking automated access to this post right now (bot check). Wait a few minutes and try again.'
        return "YouTube is blocking the server as a bot (“Sign in to confirm you're not a bot”). Update yt-dlp, install Deno (JS runtime), or add a cookies.txt for the bot — see SETUP_YTDLP.md — then try again later."
    if 'login required' in text or 'private video' in text or 'this video is private' in text:
        return 'This video is private or needs a signed-in account. The bot can only download public videos.'
    if 'confirm your age' in text or 'age-restricted' in text:
        return 'This video is age-restricted and needs a signed-in account with age verification.'
    if 'video unavailable' in text or 'this video is unavailable' in text or 'video is unavailable' in text or 'not available' in text or 'has been removed' in text or 'video is no longer available' in text:
        return 'This video is unavailable (deleted, private, or blocked in the server\u2019s region). Try another link.'
    if '429' in text or 'too many requests' in text:
        return 'YouTube/Instagram rate-limited the server (HTTP 429). Wait a few minutes and try again.'
    if 'http error 403' in text or '403: forbidden' in text:
        return 'The source refused the media download (HTTP 403) — usually a bot/PO-token block or a missing JavaScript runtime (Deno) on the server. The bot already retried with fallback formats; try again later or lower quality. The real yt-dlp error is now in the server log.'
    if 'requested format is not available' in text or 'format is not available' in text:
        return 'No downloadable format was found for this video at that quality. Try another quality.'
    if 'no supported JavaScript runtime' in text or 'js runtimes: none' in text:
        return 'Server setup issue: no JavaScript runtime (Deno) is installed for yt-dlp, so YouTube extraction fails. See SETUP_YTDLP.md. The real error is in the server log.'
    return 'yt-dlp could not download this video. It may be unavailable, too large, or unsupported. The real yt-dlp error is now in the server log (previously hidden).'

async def _run_ytdlp_once(args,j,timeout=900):
    """Run yt-dlp once, capturing (not discarding) stderr and key stdout lines.
    Returns (returncode, combined_error_text)."""
    buf=[]
    j['progress_active']=True
    proc=await asyncio.create_subprocess_exec(*args,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
    progress_task=asyncio.create_task(read_ytdlp_progress(proc.stdout,j,buf))
    stderr_task=asyncio.create_task(_drain_ytdlp_stderr(proc.stderr,buf))
    try:
        try:
            await asyncio.wait_for(proc.wait(),timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill(); await proc.wait()
            raise RuntimeError('Download timed out after 15 minutes.')
        await asyncio.gather(progress_task,stderr_task,return_exceptions=True)
        return proc.returncode,''.join(buf)
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
            try: await proc.wait()
            except Exception: pass
        progress_task.cancel(); stderr_task.cancel()
        await asyncio.gather(progress_task,stderr_task,return_exceptions=True)
        raise
    finally:
        j['progress_active']=False

async def download_with_ytdlp(folder,j,kind,quality=None):
    """Download via yt-dlp with fallbacks. Returns the finished media Path.

    Old code did a single attempt, discarded stderr, and trusted exit code 0.
    That broke three ways (all reproduced): (1) HTTP 403 without a JS runtime,
    (2) strict [ext=mp4]+[ext=m4a] selectors matching nothing, (3) a
    --max-filesize abort exiting 0 with only the audio part left, which was
    then sent as a 'video'. This version cleans up between attempts, verifies
    a complete file of the right kind exists, logs the real error, and retries
    with a single-file format and then an alternate player client."""
    platform=j.get('platform','youtube')
    folder=Path(folder)
    template=str(folder/'%(title).80s [%(id)s].%(ext)s')
    if kind=='audio':
        primary='bestaudio[ext=m4a]/bestaudio/best'
        fallback='best'
    elif quality is None:
        primary='bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/best[ext=mp4]/best'
        fallback='best[ext=mp4]/best'
    else:
        primary=f'bv*[height<={quality}][ext=mp4]+ba[ext=m4a]/bv*[height<={quality}]+ba[ext=m4a]/bv*[height<={quality}][ext=mp4]+ba/bv*[height<={quality}]+ba'
        fallback=f'b[height<={quality}][ext=mp4]/b[height<={quality}]/best'
    attempts=[{'name':'primary','fmt':primary,'alt':False},{'name':'fallback','fmt':fallback,'alt':False}]
    last_stderr=''
    idx=0
    while idx<len(attempts):
        attempt=attempts[idx]; idx+=1
        for old in list(folder.iterdir()):
            if old.is_file(): old.unlink()
        j['label']=' Downloading 0%' if idx==1 else ' Retrying…'
        args=[sys.executable,'-m','yt_dlp',*_ytdlp_common_args(platform),'-o',template]
        if kind=='audio':
            args+=['-f',attempt['fmt'],'-x','--audio-format','mp3','--audio-quality','192K']
        else:
            args+=['-f',attempt['fmt'],'--merge-output-format','mp4']
        if attempt['alt']:
            args+=['--extractor-args','youtube:player_client=tv,ios,web']
        args.append(j['url'])
        code,stderr=await _run_ytdlp_once(args,j)
        last_stderr=stderr
        low=stderr.lower()
        if 'larger than max-filesize' in low:
            raise RuntimeError(_friendly_ytdlp_error(stderr,kind,quality,platform))
        outputs=[x for x in folder.iterdir() if x.is_file() and not x.name.endswith(('.part','.ytdl'))]
        leftovers=[x for x in folder.iterdir() if x.name.endswith(('.part','.ytdl'))]
        if code==0 and outputs and not leftovers:
            if kind=='video':
                videos=[x for x in outputs if x.suffix.lower() in ('.mp4','.mkv','.webm','.mov','.m4v')]
                if videos: return max(videos,key=lambda x:x.stat().st_size)
                # Exit 0 but only an audio part survived (max-filesize abort).
                logging.warning('yt-dlp %s attempt produced no video file (files: %s)\nstderr tail:\n%s',attempt['name'],[x.name for x in outputs],stderr[-2000:])
            else:
                mp3s=[x for x in outputs if x.suffix.lower()=='.mp3']
                return max(mp3s or outputs,key=lambda x:x.stat().st_size)
        else:
            logging.warning('yt-dlp %s attempt failed (exit=%s, outputs=%s, leftovers=%s)\nstderr tail:\n%s',attempt['name'],code,[x.name for x in outputs],[x.name for x in leftovers],stderr[-2000:])
        # Bot/PO-token blocks often hit only the separate audio/video formats;
        # queue one retry of the primary format with alternate player clients.
        if platform=='youtube' and not attempt['alt'] and not any(a['alt'] for a in attempts) and any(x in low for x in ('403','not a bot','sign in to confirm','po token','gvs')):
            attempts.insert(idx,{'name':'alt-client','fmt':primary,'alt':True})
    raise RuntimeError(_friendly_ytdlp_error(last_stderr,kind,quality,platform))

def instagram_post_media(info):
    entries=info.get('entries') if isinstance(info,dict) else None
    if entries is None: entries=[info]
    entries=[x for x in entries if isinstance(x,dict)]
    images=[]; videos=0
    for item in entries:
        if item.get('formats'):
            videos+=1
            continue
        thumbs=item.get('thumbnails') or []
        usable=[x for x in thumbs if isinstance(x,dict) and x.get('url')]
        if usable:
            best=max(usable,key=lambda x:(x.get('width') or 0)*(x.get('height') or 0))
            images.append(best['url'])
    return images,videos

def instagram_inspection_error(stderr):
    text=(stderr or b'').decode('utf-8','ignore').lower()
    if '429' in text or 'too many requests' in text:
        return 'Instagram temporarily rate-limited automated access (HTTP 429). The link may be public, but Instagram is not allowing the bot to inspect it right now. Wait and try again later.'
    if any(word in text for word in ('login required','restricted video','private','login page')):
        return 'Instagram says this post requires login or is private. The bot can only inspect posts accessible publicly without signing in.'
    return 'Instagram could not inspect this post. It may be temporarily unavailable or inaccessible to the bot; try again later or send its direct post link.'

async def inspect_instagram(m,j,context):
    uid=m.chat_id; proc=None
    try:
        j['label']=' Checking post…'
        args=[sys.executable,'-m','yt_dlp','--no-warnings','--quiet','--skip-download','--dump-single-json','--socket-timeout','15',*_YTDLP_JS_ARGS,j['url']]
        proc=await asyncio.create_subprocess_exec(*args,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        try: raw,stderr=await asyncio.wait_for(proc.communicate(),timeout=60)
        except asyncio.TimeoutError:
            proc.kill(); await proc.wait()
            raise RuntimeError('Instagram post inspection timed out.')
        if proc.returncode: raise RuntimeError(instagram_inspection_error(stderr))
        info=json.loads(raw.decode('utf-8','replace'))
        images,videos=instagram_post_media(info)
        if images and not videos:
            j['timer'].cancel()
            j['task']=context.application.create_task(run_instagram_images(m,j,images))
            return
        if images and videos:
            j['skipped_video_count']=videos
            j['timer'].cancel()
            j['task']=context.application.create_task(run_instagram_images(m,j,images))
            return
        if videos:
            j['task']=None
            j['label']=' Choose download type'
            refresh_session(uid,j)
            panel=await m.reply_text('Instagram video detected. Download as:',reply_markup=InlineKeyboardMarkup([[Button('🎬 Video',callback_data='yt_video'),Button('🎵 Audio',callback_data='yt_audio')]]))
            j['choice']=panel.message_id
            return
        raise RuntimeError('No downloadable image or video was found in this Instagram post.')
    except asyncio.CancelledError:
        if proc and proc.returncode is None:
            proc.kill(); await proc.wait()
        raise
    except Exception as exc:
        logging.warning('Instagram inspection failed: %s',type(exc).__name__)
        if jobs.get(uid) is j:
            jobs.pop(uid,None)
            if j.get('animation'): j['animation'].cancel()
            j['timer'].cancel()
            await remove(j)
        try: await m.reply_text(str(exc) if isinstance(exc,RuntimeError) else 'Could not inspect this Instagram post. Send a public Reel or post link.')
        except TelegramError: pass

async def run_instagram_images(m,j,urls):
    uid=m.chat_id; animation=j.get('animation'); sent=False
    try:
        if animation:
            animation.cancel(); await asyncio.gather(animation,return_exceptions=True)
        await remove(j)
        queued=worker.locked()
        j['label']=' Queued…' if queued else f' Downloading images 0/{len(urls)}'
        j['first']=draw(j,'first',FRAMES,j['reaction'])
        j['emoji']=await m.reply_text(j['first']+j['label'])
        animation=j['animation']=asyncio.create_task(animate(j))
        async with worker:
            j['label']=f' Downloading images 0/{len(urls)}'
            await edit_frame(j,j['first'])
            with tempfile.TemporaryDirectory(prefix='audiotrim-images-') as folder:
                paths=[]; total=0
                async with httpx.AsyncClient(timeout=httpx.Timeout(120),headers={'Referer':'https://www.instagram.com/','User-Agent':'Mozilla/5.0'}) as client:
                    for i,url in enumerate(urls[:10],1):
                        parsed=urlparse(url)
                        host=(parsed.hostname or '').lower()
                        if parsed.scheme!='https' or not (host.endswith('.cdninstagram.com') or host.endswith('.fbcdn.net')):
                            raise RuntimeError('Instagram returned an unsupported image link.')
                        j['label']=f' Downloading image {i}/{min(len(urls),10)}'
                        path=Path(folder)/f'image_{i:02d}.jpg'
                        async with client.stream('GET',url) as response:
                            response.raise_for_status()
                            ctype=response.headers.get('content-type','').split(';')[0].lower()
                            if not ctype.startswith('image/'): raise RuntimeError('Instagram did not return an image file.')
                            with path.open('wb') as out:
                                async for chunk in response.aiter_bytes(65536):
                                    total+=len(chunk)
                                    if total>48_000_000: raise RuntimeError('This image post is over the 48 MB safe download limit.')
                                    out.write(chunk)
                        path=path.with_suffix({ 'image/jpeg':'.jpg', 'image/png':'.png', 'image/webp':'.webp', 'image/avif':'.avif' }.get(ctype,'.img'))
                        old=Path(folder)/f'image_{i:02d}.jpg'
                        if old!=path: old.rename(path)
                        paths.append((path,ctype,path.stat().st_size))
                if not paths: raise RuntimeError('No images were available to download.')
                j['label']=' Sending images…'
                if all(size<=9_500_000 and ctype in ('image/jpeg','image/png') for _,ctype,size in paths):
                    for start in range(0,len(paths),10):
                        batch=paths[start:start+10]
                        if len(batch)==1:
                            path,_,_=batch[0]
                            with path.open('rb') as f: await m.get_bot().send_photo(chat_id=uid,photo=InputFile(f,filename=path.name))
                        else:
                            with __import__('contextlib').ExitStack() as stack:
                                media=[InputMediaPhoto(media=InputFile(stack.enter_context(path.open('rb')),filename=path.name)) for path,_,_ in batch]
                                await m.get_bot().send_media_group(chat_id=uid,media=media)
                else:
                    for path,ctype,size in paths:
                        with path.open('rb') as f:
                            if size<=9_500_000 and ctype in ('image/jpeg','image/png'):
                                await m.get_bot().send_photo(chat_id=uid,photo=InputFile(f,filename=path.name))
                            else:
                                await m.get_bot().send_document(chat_id=uid,document=InputFile(f,filename=path.name))
                sent=True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logging.warning('Instagram image job failed: %s',type(exc).__name__)
        try: await m.reply_text(str(exc) if isinstance(exc,RuntimeError) else 'Could not download these Instagram images. Try the direct public post link again.')
        except TelegramError: pass
    finally:
        if animation:
            animation.cancel(); await asyncio.gather(animation,return_exceptions=True)
        if jobs.get(uid) is j:
            jobs.pop(uid,None); await remove(j)
    if sent:
        note=' The video slides were skipped.' if j.get('skipped_video_count') else ''
        try: await m.reply_text(f'✅ Done! Downloaded {min(len(urls),10)} image(s).{note}')
        except TelegramError: pass

async def run_youtube(m,j,kind,quality=None):
    uid=m.chat_id; animation=j.get('animation'); sent=False; stage='download'
    try:
        if animation:
            animation.cancel()
            await asyncio.gather(animation,return_exceptions=True)
        await remove(j)
        queued=worker.locked()
        j['label']=' Queued…' if queued else ' Processing…'
        j['first']=draw(j,'first',FRAMES,j['reaction'])
        j['emoji']=await m.reply_text(j['first']+j['label'])
        animation=j['animation']=asyncio.create_task(animate(j))
        async with worker:
            j['label']=' Downloading 0%'
            await edit_frame(j,j['first'])
            with tempfile.TemporaryDirectory(prefix='audiotrim-ytdl-') as folder:
                output=await download_with_ytdlp(folder,j,kind,quality)
                j['label']=' Downloading 100%'
                await edit_frame(j,j['first'])
                size=output.stat().st_size
                if size>YT_MAX_OUTPUT:
                    if j.get('platform')=='instagram' and quality is None:
                        raise RuntimeError(f'The best-quality Instagram video is {size/1_000_000:.1f} MB, above the 48 MB Telegram safety limit. Try Audio or a shorter Reel.')
                    raise RuntimeError(f'Result is {size/1_000_000:.1f} MB; Telegram upload safety limit is 48 MB. Try a lower video quality.')
                stage='upload'; j['label']=' Uploading…'
                with output.open('rb') as stream:
                    media=InputFile(stream,filename=output.name)
                    if kind=='audio':
                        await m.get_bot().send_audio(chat_id=uid,audio=media,title=output.stem[:64])
                    else:
                        await m.get_bot().send_video(chat_id=uid,video=media,supports_streaming=True)
                sent=True
    except asyncio.CancelledError:
        raise
    except TimedOut:
        logging.warning('Media job timed out during %s',stage)
        if stage=='upload':
            await m.reply_text('The download finished, but Telegram timed out while uploading it. Try a lower quality or shorter video.')
        else:
            await m.reply_text('The media source timed out. Try again later or use another public link.')
    except Exception as exc:
        logging.warning('Media job failed during %s: %s',stage,exc)
        await m.reply_text(str(exc) if isinstance(exc,RuntimeError) else 'Could not download this media link. Try another public video or a lower quality.')
    finally:
        j['progress_active']=False
        if animation:
            animation.cancel()
            await asyncio.gather(animation,return_exceptions=True)
        if jobs.get(uid) is j:
            jobs.pop(uid)
            await remove(j)
    if sent:
        try: await m.reply_text('✅ Done!')
        except TelegramError: pass

async def choose_youtube(update,context):
    q=update.callback_query; j=jobs.get(q.from_user.id)
    if not j or not j.get('youtube') or j.get('choice')!=q.message.message_id:
        return await q.answer('Expired. Send the YouTube link again.')
    await q.answer()
    if q.data=='yt_video':
        if j.get('platform')=='instagram':
            j.pop('choice',None); j['timer'].cancel()
            try: await q.message.delete()
            except TelegramError: pass
            j['task']=context.application.create_task(run_youtube(j['original'],j,'video'))
            return
        refresh_session(q.from_user.id,j)
        return await q.edit_message_text('Choose maximum video quality. Higher quality may exceed Telegram’s 48 MB safe upload size.',reply_markup=InlineKeyboardMarkup([[Button('360p',callback_data='yt_q360'),Button('480p',callback_data='yt_q480'),Button('720p',callback_data='yt_q720')]]))
    j.pop('choice',None); j['timer'].cancel()
    try: await q.message.delete()
    except TelegramError: pass
    if q.data=='yt_audio':
        j['task']=context.application.create_task(run_youtube(j['original'],j,'audio'))
    else:
        quality=int(q.data.replace('yt_q',''))
        j['task']=context.application.create_task(run_youtube(j['original'],j,'video',quality))

PROMPT='Send START time in seconds or mm:ss, or both times together (10 - 40).\nOptional: /rename My Song before submitting the range.'
async def choose(update,context):
    q=update.callback_query; j=jobs.get(q.from_user.id)
    if not j or not j.get('choice') or j['choice']!=q.message.message_id:
        return await q.answer('Expired. Send the video again.')
    await q.answer(); j.pop('choice')
    refresh_session(q.from_user.id,j)
    if q.data=='trim':
        j['cleanup'].append(q.message.message_id)
        return await q.edit_message_text(PROMPT)
    j['timer'].cancel()
    try: await q.message.delete()
    except TelegramError: pass
    j['task']=context.application.create_task(run(j['original'],j,0,None))

def custom_name(text):
    name=re.sub(r'(?i)\.mp3$', '', text.strip()).strip(' .')
    if not name or len(name.encode())>180 or re.search(r'[\x00-\x1f/\\:*?"<>|]',name): raise ValueError
    return name+'.mp3'

async def incoming(update,context):
    m=update.message; uid=m.chat_id; t=(m.text or '').strip(); j=jobs.get(uid)
    if t in ('/start','/cancel'):
        clear(uid); return await m.reply_text(HELP if t=='/start' else 'Cancelled.')
    if j and not j.get('task'):
        refresh_session(uid,j)
    if t=='/help': return await m.reply_text(HELP)
    if j and j.get('task'): return await m.reply_text('Already queued or processing. Send /cancel to stop.')
    if t.split()[:1] in (['/rename'],['/name']):
        if not j: return await m.reply_text('Send your audio or video first, then use /rename New Title.')
        if len(t.split(None,1))<2: return await m.reply_text('Example: /rename My Song • Use /original to reset.')
        try: j['name']=custom_name(t.split(None,1)[1])
        except ValueError: return await m.reply_text('Choose a shorter, valid filename without slashes or special file characters.')
        return await m.reply_text('Saved: '+j['name']+'\nContinue with your timestamps or video choice.')
    if t=='/original' and j:
        j.pop('name',None)
        return await m.reply_text('Original name restored.')
    file=m.audio or m.voice or m.video or m.video_note or m.document
    if file:
        clear(uid)
        duration=getattr(file,'duration',None)
        if hasattr(duration,'total_seconds'): duration=duration.total_seconds()
        jobs[uid]=dict(cleanup=[],file=file,original=m,size=file.file_size or 0,duration=duration,timer=None)
        refresh_session(uid,jobs[uid])
        if not LOCAL and (file.file_size or 0)>20*1024**2:
            size=file.file_size / 1024**2
            clear(uid)
            return await m.reply_text(f'⚠️ File too large: {size:.2f} MB\nTelegram download limit: 20 MB\nOver the limit by {size-20:.2f} MB.\nPlease compress or split the file and resend.')
        j=jobs[uid]
        draw(j,'reaction',REACTIONS,context.user_data.get('last_upload'))
        context.user_data['last_upload']=j['reaction']
        await react(m,j['reaction'])
        j['first']=context.user_data.get('last_frame')
        context.user_data['last_frame']=draw(j,'first',FRAMES,j['reaction'])
        j['emoji']=await m.reply_text(j['first'])
        j["animation"]=asyncio.create_task(animate(j))
        if m.video or m.video_note or (getattr(file,'mime_type',None) or '').startswith('video/') or Path(getattr(file,'file_name',None) or '').suffix.lower() in {'.mp4','.mkv','.mov','.webm','.m4v'}:
            panel=await m.reply_text('What would you like from this video?\nOptional: /rename My Song before choosing.',reply_markup=InlineKeyboardMarkup([[Button('Full audio',callback_data='full'),Button('Trim',callback_data='trim')]]))
            jobs[uid]['choice']=panel.message_id
        else: jobs[uid]['cleanup'].append((await m.reply_text(PROMPT)).message_id)
        return
    url=youtube_url(t); platform='youtube'
    if not url:
        url=instagram_url(t); platform='instagram'
    if url and platform=='instagram' and is_instagram_share(url):
        try:
            url=await resolve_instagram_share(url)
        except Exception:
            return await m.reply_text('I could not resolve that Instagram share link. Open the Reel and send its direct link, usually instagram.com/reel/…')
    if url:
        clear(uid)
        j=dict(cleanup=[],original=m,url=url,youtube=True,platform=platform,timer=None)
        jobs[uid]=j; refresh_session(uid,j)
        draw(j,'reaction',REACTIONS,context.user_data.get('last_upload'))
        context.user_data['last_upload']=j['reaction']; await react(m,j['reaction'])
        j['first']=draw(j,'first',FRAMES,j['reaction'])
        j['label']=' Checking post…' if platform=='instagram' else ''
        j['emoji']=await m.reply_text(j['first']+j['label'])
        j['animation']=asyncio.create_task(animate(j))
        if platform=='instagram':
            j['label']=' Checking post…'
            j['task']=context.application.create_task(inspect_instagram(m,j,context))
            return
        panel=await m.reply_text('Download from YouTube as:',reply_markup=InlineKeyboardMarkup([[Button('🎬 Video',callback_data='yt_video'),Button('🎵 Audio',callback_data='yt_audio')]]))
        j['choice']=panel.message_id
        return
    if not j: return await m.reply_text(HELP)
    if j.get("choice"): return await m.reply_text("Choose Full audio or Trim above.")
    try:
        parts=[parse(x) for x in re.split(r'\s*[-–]\s*|\s+',t)]
        if len(parts)==1 and 'a' not in j:
            if j['duration'] and parts[0]>=j['duration']: raise ValueError
            j['a']=parts[0]
            prompt=await m.reply_text('Send END time in seconds or mm:ss.')
            j['cleanup'].extend([m.message_id,prompt.message_id])
            return
        if len(parts)==1: parts.insert(0,j['a'])
        a,b=parts
        if b<=a or (j['duration'] and b>j['duration']+1): raise ValueError
    except ValueError: return await m.reply_text('Send a valid range within the track, like 00:10 - 00:40.')
    j['cleanup'].append(m.message_id)
    j['timer'].cancel(); j['task']=context.application.create_task(run(m,j,a,b)); await react(m,'👍')

async def init(app):
    await app.bot.delete_my_commands()
    try:
        p=await asyncio.create_subprocess_exec(sys.executable,'-m','yt_dlp','--version',stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        out,_=await asyncio.wait_for(p.communicate(),timeout=15)
        version=out.decode('utf-8','ignore').strip() or 'unknown'
    except Exception as exc:
        version=f'UNAVAILABLE ({type(exc).__name__}) — run: pip install -U "yt-dlp[default]"'
    runtime=f'{_JS_NAME} ({_JS_PATH})' if _JS_NAME else 'NONE — install Deno: curl -fsSL https://deno.land/install.sh | sh'
    cookies=os.getenv('YT_COOKIES') or os.getenv('COOKIES_FILE') or ('cookies.txt' if Path('cookies.txt').is_file() else '')
    print(f'AudioTrim online | yt-dlp {version} | JS runtime: {runtime} | YouTube cookies: {cookies or "not configured"}',flush=True)
    if not _JS_NAME:
        logging.warning('No JavaScript runtime for yt-dlp: YouTube downloads may fail with HTTP 403. Install Deno (see SETUP_YTDLP.md).')

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    # Polling makes an httpx request every few seconds; at INFO level httpx
    # logs each one (including the bot token in the URL). Keep our own logs
    # at INFO, but silence httpx/httpcore to WARNING.
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    bot_request=HTTPXRequest(connection_pool_size=8,connect_timeout=15,read_timeout=120,write_timeout=120,pool_timeout=30,media_write_timeout=300)
    builder=Application.builder().token(os.environ['BOT_TOKEN']).post_init(init).request(bot_request)
    if LOCAL: builder.base_url(LOCAL+'/bot').base_file_url(LOCAL+'/file/bot').local_mode(True)
    app=builder.build()
    app.add_handler(CallbackQueryHandler(choose_youtube,pattern='^yt_(audio|video|q360|q480|q720)$'))
    app.add_handler(CallbackQueryHandler(choose,pattern='^(full|trim)$'))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE,incoming))
    app.run_polling(allowed_updates=['message','callback_query'])
