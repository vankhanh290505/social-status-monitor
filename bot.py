import asyncio
import contextlib
import html
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urljoin, parse_qs

import aiohttp
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv('BOT_TOKEN', '').strip()
OWNER = os.getenv('OWNER_ID', '').strip()
DB = os.getenv('DB_PATH', 'monitor.db')
DEFAULT_INTERVAL = max(60, int(os.getenv('CHECK_INTERVAL', '60')))
MAX_LINKS = 30
TZ = timezone(timedelta(hours=7))
LOG = logging.getLogger('monitor')
HOSTS = {'facebook.com':'Facebook','www.facebook.com':'Facebook','m.facebook.com':'Facebook',
         'instagram.com':'Instagram','www.instagram.com':'Instagram',
         'threads.net':'Threads','www.threads.net':'Threads','threads.com':'Threads','www.threads.com':'Threads'}
CANON = {'Facebook':'www.facebook.com','Instagram':'www.instagram.com','Threads':'www.threads.com'}
RESERVED = {'p','reel','reels','stories','explore','accounts','login','checkpoint','challenge','share','watch','groups','pages','events','marketplace','help','privacy','settings','search','about','home','feed','notifications','direct','oauth','intent','t','post','photo','photos','video','videos','plugins','l.php','login.php','recover','recover.php','dialog','policies'}
LABELS = {'LIVE':'🟢 LIVE','PRIVATE':'🔒 PRIVATE','UNAVAILABLE':'🔴 DIE / LINK KHÔNG KHẢ DỤNG','UNKNOWN':'⚪ CHƯA XÁC ĐỊNH'}

def stamp(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t,TZ).strftime('%H:%M:%S %d/%m/%Y')

def normalize(raw):
    raw=raw.strip().rstrip('.,;)]>')
    if not raw.startswith(('https://','http://')): raw='https://'+raw
    try:
        p=urlsplit(raw)
        host=p.hostname or ''
        if p.scheme not in ('http','https') or p.username or p.password or p.port not in (None,443,80): return None
    except ValueError: return None
    platform=HOSTS.get(host.lower())
    if not platform: return None
    path=p.path.strip('/')
    if platform=='Facebook' and path.lower()=='profile.php':
        ids=parse_qs(p.query).get('id',[])
        if len(ids)!=1 or not re.fullmatch(r'\d{1,30}',ids[0]): return None
        return platform,'https://'+CANON[platform]+'/profile.php?id='+ids[0],ids[0]
    if '/' in path or not path: return None
    user=path.lstrip('@') if platform=='Threads' else path
    if user.lower() in RESERVED or not re.fullmatch(r'[A-Za-z0-9._]{1,100}',user): return None
    if platform=='Threads' and not path.startswith('@'): return None
    user=user.lower()
    return platform,'https://'+CANON[platform]+'/'+('@' if platform=='Threads' else '')+user+'/',user

def same_profile(url, expected):
    n=normalize(url)
    return bool(n and n[1]==expected)

def classify(platform, expected, user, final_url, code, body):
    if code in (401,403,429) or code>=500: return 'UNKNOWN',f'HTTP {code}: lỗi truy cập/giới hạn'
    if code not in (200,404,410): return 'UNKNOWN',f'HTTP {code}'
    soup=BeautifulSoup(body,'html.parser')
    title=soup.title.get_text(' ',strip=True) if soup.title else ''
    def meta(key):
        el=soup.find('meta',attrs={'property':key}) or soup.find('meta',attrs={'name':key})
        return str(el.get('content','')) if el else ''
    ogtitle=meta('og:title'); desc=meta('og:description') or meta('description')
    canonical=soup.find('link',rel='canonical')
    canon=(canonical.get('href','') if canonical else '') or meta('og:url')
    for tag in soup(['script','style','noscript','template']): tag.decompose()
    visible=soup.get_text(' ',strip=True)[:120000]
    txt=' '.join((title,ogtitle,desc,visible)).casefold()
    head=' '.join((title,ogtitle,desc)).casefold()
    login_path=any(x in urlsplit(final_url).path.lower() for x in ('/login','/accounts/login','/checkpoint','/challenge','/consent'))
    if login_path or any(x in txt for x in ('captcha','verify you are human','confirm you are human','too many requests','please try again later','temporarily blocked','security check required','challenge required','checking your browser','xác minh bạn là người','thử lại sau')):
        return 'UNKNOWN','Yêu cầu xác minh hoặc giới hạn truy cập'
    if not same_profile(final_url,expected): return 'UNKNOWN','Chuyển hướng sang địa chỉ khác'
    missing=('this page isn\'t available','this page isn’t available','this content isn\'t available','this content isn’t available','sorry, this page isn\'t available','sorry, this page isn’t available','profile not found','user not found','page not found','this profile is unavailable','trang này không khả dụng','nội dung này hiện không có','không tìm thấy trang','không tìm thấy người dùng')
    if any(x in txt for x in missing) or code in (404,410):
        return 'UNAVAILABLE',f'Link không khả dụng (HTTP {code}); không khẳng định tài khoản bị xóa'
    identity=('@'+user).casefold() in head
    canonical_ok=bool(canon and same_profile(urljoin(final_url,canon),expected))
    generic={'facebook','instagram','threads','log in','login','đăng nhập','facebook – log in or sign up','facebook - log in or sign up'}
    profile_title=bool(ogtitle.strip() and ogtitle.casefold().strip() not in generic and not any(x in ogtitle.casefold() for x in ('log in','sign up','đăng nhập','not available','không khả dụng','not found')))
    if code==200 and platform in ('Instagram','Threads') and (identity or (canonical_ok and profile_title and ('follower' in desc.casefold() or 'người theo dõi' in desc.casefold()))):
        if any(x in txt for x in ('this account is private','this profile is private','tài khoản này ở chế độ riêng tư','trang cá nhân này ở chế độ riêng tư')):
            return 'PRIVATE','Trang cá nhân tồn tại, có dấu hiệu riêng tư'
        return 'LIVE','Có dấu hiệu nhận dạng trang cá nhân'
    if code==200 and platform=='Facebook' and canonical_ok and profile_title and (meta('og:type').casefold()=='profile' or bool(desc.strip() and 'log in' not in desc.casefold() and 'đăng nhập' not in desc.casefold())):
        return 'LIVE','Có metadata nhận dạng trang cá nhân'
    return 'UNKNOWN','Không đủ dấu hiệu nhận dạng; có thể cần đăng nhập'

class Monitor:
    def __init__(self):
        self.db=sqlite3.connect(DB)
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS links(url TEXT PRIMARY KEY, platform TEXT, username TEXT, status TEXT DEFAULT 'UNKNOWN', observed TEXT DEFAULT 'UNKNOWN', reason TEXT DEFAULT '', candidate TEXT DEFAULT '', streak INTEGER DEFAULT 0, checked REAL DEFAULT 0, due REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,url TEXT,old TEXT,new TEXT,reason TEXT,at REAL,sent INTEGER DEFAULT 0);
        ''')
        self.db.commit(); self.cooldown={}; self.next_request=0.; self.check_lock=asyncio.Lock(); self.wake=asyncio.Event()
    def setting(self,k,default):
        row=self.db.execute('SELECT value FROM settings WHERE key=?',(k,)).fetchone(); return row[0] if row else default
    def put(self,k,v):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(k,str(v))); self.db.commit()
    def interval(self): return int(self.setting('interval',DEFAULT_INTERVAL))
    async def tg(self,method,**data):
        async with self.http.post('https://api.telegram.org/bot'+TOKEN+'/'+method,json=data,timeout=aiohttp.ClientTimeout(total=40)) as r:
            obj=await r.json(content_type=None)
            if not obj.get('ok'): raise RuntimeError('Telegram '+method+' HTTP '+str(r.status))
            return obj['result']
    async def send(self,chat,msg):
        # Split by line to stay under Telegram's message length limit.
        while msg:
            i=len(msg) if len(msg)<=3800 else msg.rfind('\n',0,3800)
            if i<=0: i=3800
            await self.tg('sendMessage',chat_id=int(chat),text=msg[:i],link_preview_options={'is_disabled':True})
            msg=msg[i:].lstrip('\n')
    async def fetch(self,row):
        platform,url,user=row['platform'],row['url'],row['username']
        if self.cooldown.get(platform,0)>time.monotonic(): return 'UNKNOWN','Đang chờ hết giới hạn truy cập'
        now=time.monotonic(); slot=max(now,self.next_request); self.next_request=slot+1.5
        await asyncio.sleep(max(0,slot-now))
        if self.cooldown.get(platform,0)>time.monotonic(): return 'UNKNOWN','Đang chờ hết giới hạn truy cập'
        current=url
        try:
            for _ in range(5):
                p=urlsplit(current)
                if p.scheme!='https' or p.username or p.password or p.port not in (None,443) or HOSTS.get(p.hostname)!=platform:
                    return 'UNKNOWN','Chuyển hướng ngoài nền tảng'
                async with self.http.get(current,allow_redirects=False,headers={'User-Agent':'SocialStatusMonitor/1.0','Accept':'text/html,application/xhtml+xml','Accept-Language':'en-US,en;q=0.8'},timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status in (301,302,303,307,308):
                        loc=r.headers.get('Location')
                        if not loc: return 'UNKNOWN','Chuyển hướng thiếu địa chỉ'
                        current=urljoin(current,loc); continue
                    if r.status in (403,429):
                        retry=r.headers.get('Retry-After',''); delay=max(300,int(retry)) if retry.isdigit() else 300
                        self.cooldown[platform]=time.monotonic()+delay
                        return 'UNKNOWN',f'HTTP {r.status}: tạm ngừng kiểm tra nền tảng'
                    chunks=[]; size=0
                    async for chunk in r.content.iter_chunked(32768):
                        chunks.append(chunk); size+=len(chunk)
                        if size>=2_000_000: break
                    body=b''.join(chunks)[:2_000_000]
                    return classify(platform,url,user,str(r.url),r.status,body.decode('utf-8','replace'))
            return 'UNKNOWN','Quá nhiều chuyển hướng'
        except (aiohttp.ClientError,asyncio.TimeoutError,ValueError): return 'UNKNOWN','Lỗi mạng hoặc hết thời gian chờ'
    def record(self,url,result,reason):
        row=self.db.execute('SELECT * FROM links WHERE url=?',(url,)).fetchone()
        if not row: return
        now=time.time(); old=row['status']; candidate=row['candidate']; streak=row['streak']; new=old
        if result=='UNKNOWN': candidate=''; streak=0
        elif result==old: candidate=''; streak=0
        else:
            streak=streak+1 if candidate==result else 1; candidate=result
            if streak>=2:
                new=result; candidate=''; streak=0
                if old!='UNKNOWN': self.db.execute('INSERT INTO events(url,old,new,reason,at) VALUES (?,?,?,?,?)',(url,old,new,reason,now))
        delay= self.interval() if not candidate else max(30,min(self.interval(),60))
        self.db.execute('UPDATE links SET status=?,observed=?,reason=?,candidate=?,streak=?,checked=?,due=? WHERE url=?',(new,result,reason,candidate,streak,now,now+delay,url)); self.db.commit()
    async def cycle(self,force=False):
        async with self.check_lock:
            rows=self.db.execute('SELECT * FROM links '+('' if force else 'WHERE due<=? ')+'ORDER BY due',() if force else (time.time(),)).fetchall()
            for i in range(0,len(rows),3):
                batch=rows[i:i+3]
                results=await asyncio.gather(*(self.fetch(r) for r in batch),return_exceptions=True)
                for r,result in zip(batch,results):
                    if isinstance(result,Exception): result=('UNKNOWN','Lỗi kiểm tra nội bộ')
                    self.record(r['url'],*result)
            return len(rows)
    async def monitor_loop(self):
        while True:
            try:
                if OWNER and self.setting('paused','0')!='1': await self.cycle()
            except Exception as exc: LOG.warning('Monitor: %s',type(exc).__name__)
            try: await asyncio.wait_for(self.wake.wait(),timeout=5)
            except asyncio.TimeoutError: pass
            self.wake.clear()
    async def outbox(self):
        while True:
            try:
                if OWNER:
                    for r in self.db.execute('SELECT * FROM events WHERE sent=0 ORDER BY id LIMIT 20').fetchall():
                        await self.send(OWNER,f'🔔 LINK ĐỔI TRẠNG THÁI\n{r["url"]}\n{LABELS[r["old"]]} → {LABELS[r["new"]]}\nPhát hiện: {stamp(r["at"])}\n{r["reason"]}')
                        self.db.execute('UPDATE events SET sent=1 WHERE id=?',(r['id'],)); self.db.commit()
            except Exception as exc: LOG.warning('Outbox: %s',type(exc).__name__)
            await asyncio.sleep(3)
    def listing(self):
        rows=self.db.execute('SELECT * FROM links ORDER BY platform,url').fetchall()
        if not rows: return 'Chưa có link. Gửi link trang cá nhân để thêm.'
        return '\n\n'.join(f'{i}. {LABELS[r["status"]]} — {r["platform"]}\n{r["url"]}\nLần gần nhất: {stamp(r["checked"]) if r["checked"] else "Chưa kiểm tra"}\nQuan sát: {LABELS[r["observed"]]} — {r["reason"]}' + (' (đang xác minh)' if r['candidate'] else '') for i,r in enumerate(rows,1))
    def extract(self,s):
        raw=re.findall(r'(?:(?:https?://)?(?:www\.|m\.)?(?:facebook\.com|instagram\.com|threads\.(?:net|com))/[^\s<>]+)',s,re.I)
        return list(dict.fromkeys(n for x in raw if (n:=normalize(x))))
    async def handle(self,msg):
        chat=msg.get('chat',{}); cid=str(chat.get('id','')); s=msg.get('text','').strip()
        if chat.get('type')!='private' or not s: return
        cmd=s.split(maxsplit=1)[0].split('@')[0].lower(); arg=s.split(maxsplit=1)[1] if len(s.split(maxsplit=1))>1 else ''
        if not OWNER:
            if cmd=='/start': await self.send(cid,'ID Telegram của bạn: '+cid+'\nNhập ID này vào OWNER_ID trên Instabox rồi khởi động lại. Chưa bật giám sát.')
            return
        if cid!=OWNER: return
        if cmd in ('/start','/help'):
            return await self.send(cid,'SOCIAL STATUS MONITOR\nGửi link trang cá nhân hoặc /add + link để thêm.\n/list — danh sách\n/check — kiểm tra ngay\n/remove + link — xóa\n/interval 60 — đặt chu kỳ (60–3600 giây)\n/history — lịch sử\n/pause — dừng\n/resume — tiếp tục\n/stats — thống kê\nChỉ báo thay đổi sau 2 lần xác minh. DIE nghĩa là link không khả dụng, không khẳng định tài khoản bị xóa.')
        if cmd=='/list': return await self.send(cid,self.listing())
        if cmd=='/stats':
            counts={r[0]:r[1] for r in self.db.execute('SELECT status,count(*) FROM links GROUP BY status')}
            return await self.send(cid,'Tổng: '+str(sum(counts.values()))+'\n'+'\n'.join(f'{v}: {counts.get(k,0)}' for k,v in LABELS.items())+f'\nChu kỳ: {self.interval()} giây\n'+('Tạm dừng' if self.setting('paused','0')=='1' else 'Đang theo dõi'))
        if cmd=='/history':
            rows=self.db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 20').fetchall()
            return await self.send(cid,'\n\n'.join(f'{stamp(r["at"])}\n{r["url"]}\n{LABELS[r["old"]]} → {LABELS[r["new"]]}' for r in rows) or 'Chưa có thay đổi.')
        if cmd=='/interval':
            if not arg.isdigit() or not 60<=int(arg)<=3600: return await self.send(cid,'Ví dụ: /interval 120 (60–3600 giây).')
            self.put('interval',int(arg)); self.db.execute('UPDATE links SET due=? WHERE candidate=""',(time.time()+int(arg),)); self.db.commit(); self.wake.set()
            return await self.send(cid,'Đã đặt chu kỳ '+arg+' giây.')
        if cmd in ('/pause','/resume'):
            self.put('paused','1' if cmd=='/pause' else '0'); self.wake.set()
            return await self.send(cid,'Đã tạm dừng. Lượt đang chạy có thể hoàn tất.' if cmd=='/pause' else 'Đã tiếp tục theo dõi.')
        if cmd=='/check':
            if self.check_lock.locked(): return await self.send(cid,'Một lượt kiểm tra đang chạy. Xem /list sau khi hoàn tất.')
            if getattr(self,'manual_at',0)+30>time.monotonic(): return await self.send(cid,'Vui lòng cách các lượt kiểm tra thủ công ít nhất 30 giây.')
            self.manual_at=time.monotonic(); await self.send(cid,'Bắt đầu kiểm tra danh sách.')
            async def manual():
                try:
                    await self.cycle(force=True); await self.send(cid,self.listing())
                except Exception as exc: LOG.warning('Manual: %s',type(exc).__name__)
            self.manual_task=asyncio.create_task(manual()); return
        if cmd=='/remove':
            n=0
            for _,url,_ in self.extract(arg): n+=self.db.execute('DELETE FROM links WHERE url=?',(url,)).rowcount
            self.db.commit(); return await self.send(cid,f'Đã xóa {n} link. Cú pháp: /remove https://...')
        links=self.extract(arg if cmd=='/add' else s)
        if not links: return await self.send(cid,'Gửi link trang cá nhân Facebook, Instagram hoặc Threads. Không hỗ trợ link bài viết/link share.')
        n=0; total=self.db.execute('SELECT count(*) FROM links').fetchone()[0]
        for platform,url,user in links:
            if total+n>=MAX_LINKS: break
            n+=self.db.execute('INSERT OR IGNORE INTO links(url,platform,username) VALUES (?,?,?)',(url,platform,user)).rowcount
        self.db.commit(); self.wake.set(); await self.send(cid,f'Đã thêm {n} link mới. Tổng {total+n}/{MAX_LINKS}. Dùng /list để xem trạng thái.')
    async def polling(self):
        offset=0
        while True:
            try:
                updates=await self.tg('getUpdates',offset=offset,timeout=25,allowed_updates=['message'])
                for upd in updates:
                    offset=upd['update_id']+1
                    try: await self.handle(upd.get('message',{}))
                    except Exception as exc: LOG.warning('Command: %s',type(exc).__name__)
            except Exception as exc:
                LOG.warning('Telegram polling: %s',type(exc).__name__); await asyncio.sleep(5)
    async def run(self):
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as self.http:
            await self.tg('getMe')
            LOG.info('Bot connected. %s','Monitoring enabled' if OWNER else 'Setup mode: send /start to obtain OWNER_ID')
            await asyncio.gather(self.polling(),self.monitor_loop(),self.outbox())

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+',TOKEN): raise SystemExit('Set BOT_TOKEN in environment or .env first.')
    if OWNER and not OWNER.isdigit(): raise SystemExit('OWNER_ID must be your numeric Telegram private chat ID.')
    asyncio.run(Monitor().run())
