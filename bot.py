import random
import asyncio, os, re, tempfile, shutil, logging
from pathlib import Path
from imageio_ffmpeg import get_ffmpeg_exe

FF=get_ffmpeg_exe()
HELP='🎧 Send audio, voice or video. Then type 00:10 - 00:40 or send start and end separately. Optional: /rename My Song before processing. /original resets the name. /cancel stops your job.'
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
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler, Application, MessageHandler, filters
from telegram.error import TelegramError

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
    r=draw(j,'reaction',REACTIONS)
    f=draw(j,'first',FRAMES,r)
    await asyncio.gather(react(j['original'],r),edit_frame(j,f))

async def edit_frame(j,f):
    try: await j['emoji'].edit_text(f + j.get('label',''))
    except RetryAfter as e:
        delay=e.retry_after
        await asyncio.sleep(delay.total_seconds() if hasattr(delay,'total_seconds') else delay)
    except TelegramError: pass

async def animate(j):
    while True:
        await asyncio.sleep(2)
        await cycle(j)

async def remove(j):
    try: await j['emoji'].delete()
    except (TelegramError,KeyError): pass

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
                    # file_path from Telegram is a relative path (e.g.
                    # 'music/file_1.mp3'), not a URL — let PTB build the
                    # real download URL (and handle auth) for us.
                    await remote.download_to_drive(str(src))
                await cut(src,out,a,b)
                if not LOCAL: src.unlink()
                with out.open('rb') as f:
                    r=await client.post(m.get_bot().base_url+'/sendAudio',data={'chat_id':str(uid),'title':Path(j.get('name') or output_name(j['file'])).stem},files={'audio':(j.get('name') or output_name(j['file']),f,'audio/mpeg')})
                    r.raise_for_status()
                sent=True
    except Exception as exc:
        logging.exception('Job failed')
        await react(j['original'],'😢')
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
        await react(j['original'],random.choice([x for x in ('🎉','🏆','💯','🔥','👏') if x!=j['reaction']]))

LOCAL=os.getenv('LOCAL_BOT_API','').rstrip('/')
PROMPT='Send START time in seconds or mm:ss, or both times together (10 - 40).\nOptional: /rename My Song before submitting the range.'
async def choose(update,context):
    q=update.callback_query; j=jobs.get(q.from_user.id)
    if not j or not j.get('choice') or j['choice']!=q.message.message_id:
        return await q.answer('Expired. Send the video again.')
    await q.answer(); j.pop('choice')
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
        jobs[uid]=dict(cleanup=[],file=file,original=m,size=file.file_size or 0,duration=duration,timer=asyncio.get_running_loop().call_later(900,clear,uid))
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
    print('AudioTrim online',flush=True)

if __name__=='__main__':
    builder=Application.builder().token(os.environ['BOT_TOKEN']).post_init(init)
    if LOCAL: builder.base_url(LOCAL+'/bot').base_file_url(LOCAL+'/file/bot').local_mode(True)
    app=builder.build()
    app.add_handler(CallbackQueryHandler(choose,pattern='^(full|trim)$'))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE,incoming))
    app.run_polling(allowed_updates=['message','callback_query'])
