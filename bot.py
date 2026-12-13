import asyncio
import contextlib
import html
import json
import logging
import os
import re
import sqlite3
import shutil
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
DEFAULT_INTERVAL = max(15, min(3600, int(os.getenv('CHECK_INTERVAL', '15'))))
MAX_LINKS = 30
BROWSER_CHECK = os.getenv('BROWSER_CHECK', '0') == '1'
TZ = timezone(timedelta(hours=7))
LOG = logging.getLogger('monitor')
HOSTS = {'facebook.com':'Facebook','www.facebook.com':'Facebook','m.facebook.com':'Facebook','fb.watch':'Facebook','web.facebook.com':'Facebook',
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
        if p.scheme not in ('http','https') or p.username or p.password or p.port not in (None,443,80): return None
    except ValueError: return None
    platform=HOSTS.get(p.hostname or '')
    if not platform: return None
    path=p.path.strip('/')
    parts=path.split('/')
    q=parse_qs(p.query)
    base='https://'+CANON[platform]
    def token(v): return bool(re.fullmatch(r'[A-Za-z0-9_-]{1,160}',v))
    if platform=='Instagram':
        if len(parts)==2 and parts[0] in ('p','reel','reels','tv') and token(parts[1]):
            kind='reel' if parts[0]=='reels' else parts[0]
            return platform,base+'/'+kind+'/'+parts[1]+'/',parts[1]
        return None
    if platform=='Threads':
        if len(parts)==3 and parts[0].startswith('@') and re.fullmatch(r'@[A-Za-z0-9._]{1,100}',parts[0]) and parts[1]=='post' and token(parts[2]):
            return platform,base+'/'+parts[0].lower()+'/post/'+parts[2],parts[2]
        if len(parts)==2 and parts[0]=='t' and token(parts[1]):
            return platform,base+'/t/'+parts[1],parts[1]
        return None
    if p.hostname=='fb.watch' and len(parts)==1 and token(parts[0]):
        return platform,'https://fb.watch/'+parts[0]+'/', 'share:'+parts[0]
    if parts[0]=='share' and len(parts) in (2,3) and (len(parts)==2 or parts[1] in ('p','r','v')) and token(parts[-1]):
        return platform,base+'/'+path+'/', 'share:'+parts[-1]
    if len(parts)==2 and parts[0]=='reel' and token(parts[1]):
        return platform,base+'/reel/'+parts[1],parts[1]
    if len(parts)>=2 and parts[-2] in ('posts','videos','permalink','photos') and token(parts[-1]) and all(re.fullmatch(r'[A-Za-z0-9._-]+',x) for x in parts):
        return platform,base+'/'+path,parts[-1]
    if len(parts)>=3 and parts[-3]=='photos' and token(parts[-1]) and all(re.fullmatch(r'[A-Za-z0-9._-]+',x) for x in parts):
        return platform,base+'/'+path,parts[-1]
    if path in ('story.php','permalink.php','photo.php','photo','watch','video.php'):
        from urllib.parse import urlencode
        key='v' if path in ('watch','video.php') else 'fbid' if path in ('photo.php','photo') else 'story_fbid'
        values=q.get(key,[])
        if len(values)!=1 or not token(values[0]): return None
        params={key:values[0]}
        if len(q.get('id',[]))==1 and token(q['id'][0]): params['id']=q['id'][0]
        return platform,base+'/'+path+'?'+urlencode(params),values[0]
    return None

def same_post(url, expected):
    a,b=normalize(url),normalize(expected)
    return bool(a and b and a[0]==b[0] and (a[1]==b[1] or (not a[2].startswith('share:') and a[2]==b[2])))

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
    canon_urls=[canonical.get('href','') if canonical else '',meta('og:url')]
    structured=[]
    for script in soup.find_all('script',attrs={'type':'application/ld+json'},limit=30):
        try: structured.append(json.loads(script.string or script.get_text()))
        except (ValueError,TypeError): pass
    public_articles=[]
    for article in soup.find_all(['article','div'],attrs={'role':'article'},limit=20)+soup.find_all('article',limit=20):
        for link in article.find_all('a',href=True,limit=100):
            if same_post(urljoin(final_url,link['href']),final_url) and len(article.get_text(' ',strip=True))>=20:
                public_articles.append(True); break
    for tag in soup(['script','style','noscript','template']): tag.decompose()
    visible=soup.get_text(' ',strip=True)[:120000]
    head=' '.join((title,ogtitle)).casefold()
    short_page=(head+' '+visible.casefold()) if len(visible)<2500 else head
    login_path=any(x in urlsplit(final_url).path.lower() for x in ('/login','/accounts/login','/checkpoint','/challenge','/consent'))
    blocked=('captcha','verify you are human','confirm you are human','too many requests','please try again later','temporarily blocked','security check required','challenge required','checking your browser','xác minh bạn là người','thử lại sau')
    if login_path or any(x in short_page for x in blocked):
        return 'UNKNOWN','Yêu cầu xác minh hoặc giới hạn truy cập'
    original=normalize(expected); final=normalize(final_url)
    share=bool(original and original[2].startswith('share:'))
    exact=same_post(final_url,expected)
    resolved=bool(share and final and final[0]==platform and not final[2].startswith('share:'))
    if not exact and not resolved: return 'UNKNOWN','Chuyển hướng không xác định được bài viết'
    generic={'facebook','instagram','threads','log in','login','đăng nhập','facebook – log in or sign up','facebook - log in or sign up','instagram photos and videos','threads • instagram'}
    login_title=any(x in head for x in ('log in to','login to','đăng nhập để','log in or sign up','sign in to'))
    if login_title and not public_articles:
        return 'UNKNOWN','Trang phản hồi có tiêu đề yêu cầu đăng nhập; chưa xác minh bài viết'
    missing=("this page isn't available","this page isn’t available","this content isn't available","this content isn’t available","sorry, this page isn't available","sorry, this page isn’t available","post not found","page not found","this post is unavailable","this post was deleted","this content is no longer available","trang này không khả dụng","nội dung này hiện không có","không tìm thấy bài viết","bài viết không khả dụng")
    if code in (404,410) or any(x in short_page for x in missing):
        return 'UNAVAILABLE',f'Link bài viết không khả dụng (HTTP {code}); không khẳng định đã bị xóa'
    private=('this account is private','this profile is private','this post is private','tài khoản này ở chế độ riêng tư','bài viết này ở chế độ riêng tư')
    if any(x in short_page for x in private):
        return 'PRIVATE','Có thông báo giới hạn quyền xem'
    canonical_ok=any(u and same_post(urljoin(final_url,u),final_url) for u in canon_urls)
    title_ok=bool(ogtitle.strip() and ogtitle.casefold().strip() not in generic and not any(x in ogtitle.casefold() for x in ('log in','sign up','đăng nhập','not available','không khả dụng','not found')))
    media=bool(meta('og:image') or meta('og:video') or meta('og:video:url'))
    content_ok=bool(desc.strip() and not any(x in desc.casefold() for x in ('log in or sign up','đăng nhập để','create an account')))
    def public_object(obj,depth=0):
        if depth>12: return False
        if isinstance(obj,list): return any(public_object(x,depth+1) for x in obj[:100])
        if not isinstance(obj,dict): return False
        typ=obj.get('@type',[])
        if isinstance(typ,str): typ=[typ]
        post_types={'SocialMediaPosting','BlogPosting','Article','VideoObject','ImageObject','DiscussionForumPosting'}
        def urls(v):
            if isinstance(v,str): return [v]
            if isinstance(v,dict): return [x for x in (v.get('@id'),v.get('url')) if isinstance(x,str)]
            return []
        refs=urls(obj.get('url'))+urls(obj.get('mainEntityOfPage'))+urls(obj.get('@id'))
        matched=any(same_post(urljoin(final_url,u),final_url) for u in refs)
        content=any(isinstance(obj.get(k),str) and obj[k].strip() for k in ('articleBody','text','description','headline','name','contentUrl'))
        if isinstance(typ,list) and any(isinstance(t,str) and t.rsplit('/',1)[-1] in post_types for t in typ) and matched and content: return True
        return any(public_object(obj[k],depth+1) for k in ('@graph','mainEntity','subjectOf','hasPart') if k in obj)
    if code==200 and final and not final[2].startswith('share:'):
        if public_articles:
            return 'LIVE','Tìm thấy nội dung article và permalink bài viết khớp'
        if any(public_object(obj) for obj in structured):
            return 'LIVE','Tìm thấy dữ liệu công khai JSON-LD khớp bài viết'
        if canonical_ok and title_ok and (media or content_ok):
            return 'LIVE','Có metadata nhận dạng bài viết công khai'
    return 'UNKNOWN',f'HTTP {code}; metadata khớp={int(canonical_ok)}, tiêu đề bài={int(title_ok)}, nội dung/media={int(content_ok or media)}. Chưa đủ dữ liệu công khai'

class Monitor:
    def __init__(self):
        self.db=sqlite3.connect(DB)
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS post_links(url TEXT PRIMARY KEY, platform TEXT, username TEXT, status TEXT DEFAULT 'UNKNOWN', observed TEXT DEFAULT 'UNKNOWN', reason TEXT DEFAULT '', candidate TEXT DEFAULT '', streak INTEGER DEFAULT 0, checked REAL DEFAULT 0, due REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS post_events(id INTEGER PRIMARY KEY AUTOINCREMENT,url TEXT,old TEXT,new TEXT,reason TEXT,at REAL,sent INTEGER DEFAULT 0);
        ''')
        self.db.commit(); self.cooldown={}; self.next_request=0.; self.check_lock=asyncio.Lock(); self.wake=asyncio.Event(); self.browser=None; self.browser_lock=asyncio.Lock()
    def setting(self,k,default):
        row=self.db.execute('SELECT value FROM settings WHERE key=?',(k,)).fetchone(); return row[0] if row else default
    def put(self,k,v):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(k,str(v))); self.db.commit()
    def interval(self): return max(15, min(3600, int(self.setting('interval',DEFAULT_INTERVAL))))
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
    async def browser_fetch(self,row):
        platform,url=row['platform'],row['url']
        if not self.browser:
            return 'UNKNOWN','Chưa khởi động được Chromium; xem bot.log'
        async with self.browser_lock:
            if self.cooldown.get(platform,0)>time.monotonic():
                return 'UNKNOWN','Đang chờ hết giới hạn truy cập'
            ctx=None
            try:
                ctx=await self.browser.new_context(locale='en-US')
                page=await ctx.new_page()
                throttled=False
                def on_response(response):
                    nonlocal throttled
                    if response.status==429 and HOSTS.get(urlsplit(response.url).hostname)==platform:
                        throttled=True
                page.on('response',on_response)
                response=await page.goto(url,wait_until='domcontentloaded',timeout=20000)
                code=response.status if response else 0
                if code in (403,429) or throttled:
                    retry=await response.header_value('retry-after') if response else None
                    delay=max(300,int(retry)) if retry and retry.isdigit() else 300
                    self.cooldown[platform]=time.monotonic()+delay
                    return 'UNKNOWN',f'HTTP {code}: tạm ngừng kiểm tra nền tảng'
                for attempt in range(5):
                    if throttled:
                        self.cooldown[platform]=time.monotonic()+300
                        return 'UNKNOWN','HTTP 429: tạm ngừng kiểm tra nền tảng'
                    final_url=page.url
                    original=normalize(url); final=normalize(final_url)
                    if HOSTS.get(urlsplit(final_url).hostname)!=platform:
                        return 'UNKNOWN','Chuyển hướng ngoài nền tảng'
                    if any(x in urlsplit(final_url).path.lower() for x in ('/login','/checkpoint','/challenge','/consent')):
                        return 'UNKNOWN','Trang đăng nhập hoặc xác minh bắt buộc'
                    if code not in (200,404,410):
                        return 'UNKNOWN',f'HTTP {code}'
                    data=await page.evaluate("""() => ({
                        title: document.title,
                        text: document.body?.innerText?.slice(0,80000) || '',
                        articles: Array.from(document.querySelectorAll('article,[role="article"]')).filter(e=>e.getClientRects().length).slice(0,20).map(e=>e.innerText.slice(0,10000))
                    })""")
                    visible=data['text']; lower=visible.casefold(); title=data['title'].strip()
                    lines={x.strip().casefold() for x in visible.splitlines() if x.strip()}
                    if any(x in lower for x in ('confirm you are human','verify you are human','security check required','checking your browser','too many requests','temporarily blocked','captcha')):
                        self.cooldown[platform]=time.monotonic()+300
                        return 'UNKNOWN','Trang yêu cầu xác minh; tạm ngừng kiểm tra'
                    matched=same_post(final_url,url) or bool(original and original[2].startswith('share:') and final and final[0]==platform and not final[2].startswith('share:'))
                    if matched:
                        missing={"this content isn't available right now","this content isn’t available right now","this content isn't available","this content isn’t available","this page isn't available","this page isn’t available","bài viết không khả dụng","nội dung này hiện không có","nội dung này hiện không khả dụng"}
                        error_nav=bool(lines & {'go to feed','go back','visit help center','quay lại','đi tới bảng feed','truy cập trung tâm trợ giúp'})
                        if (lines & missing and (error_nav or title.casefold()=='facebook')) or code in (404,410):
                            return 'UNAVAILABLE','Trình duyệt: Facebook báo nội dung không khả dụng'
                        def post_controls(text):
                            ls={x.strip().casefold() for x in text.splitlines() if x.strip()}
                            actions=bool(ls & {'like','thích'}) and bool(ls & {'comment','bình luận'})
                            timestamp=any(re.fullmatch(r'\d+\s*(?:s|m|h|d|w|y|phút|giờ|ngày|tuần)(?:\s+ago)?',x) or x in ('just now','vừa xong') for x in ls)
                            return actions and timestamp
                        named_title=bool(re.search(r'.+\s[-–]\s.+\|\s*Facebook
        platform,url,user=row['platform'],row['url'],row['username']
        if self.cooldown.get(platform,0)>time.monotonic(): return 'UNKNOWN','Đang chờ hết giới hạn truy cập'
        now=time.monotonic(); slot=max(now,self.next_request); self.next_request=slot+1.5
        await asyncio.sleep(max(0,slot-now))
        if self.cooldown.get(platform,0)>time.monotonic(): return 'UNKNOWN','Đang chờ hết giới hạn truy cập'
        if BROWSER_CHECK and platform=='Facebook': return await self.browser_fetch(row)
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
        row=self.db.execute('SELECT * FROM post_links WHERE url=?',(url,)).fetchone()
        if not row: return
        now=time.time(); old=row['status']; candidate=row['candidate']; streak=row['streak']; new=old
        if result=='UNKNOWN': candidate=''; streak=0
        elif result==old: candidate=''; streak=0
        else:
            streak=streak+1 if candidate==result else 1; candidate=result
            if streak>=2:
                new=result; candidate=''; streak=0
                if old!='UNKNOWN': self.db.execute('INSERT INTO post_events(url,old,new,reason,at) VALUES (?,?,?,?,?)',(url,old,new,reason,now))
        delay= self.interval() if not candidate else max(15,min(self.interval(),60))
        self.db.execute('UPDATE post_links SET status=?,observed=?,reason=?,candidate=?,streak=?,checked=?,due=? WHERE url=?',(new,result,reason,candidate,streak,now,now+delay,url)); self.db.commit()
    async def cycle(self,force=False):
        async with self.check_lock:
            rows=self.db.execute('SELECT * FROM post_links '+('' if force else 'WHERE due<=? ')+'ORDER BY due',() if force else (time.time(),)).fetchall()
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
            try: await asyncio.wait_for(self.wake.wait(),timeout=1)
            except asyncio.TimeoutError: pass
            self.wake.clear()
    async def outbox(self):
        while True:
            try:
                if OWNER:
                    for r in self.db.execute('SELECT * FROM post_events WHERE sent=0 ORDER BY id LIMIT 20').fetchall():
                        await self.send(OWNER,f'🔔 BÀI VIẾT ĐỔI TRẠNG THÁI\n{r["url"]}\n{LABELS[r["old"]]} → {LABELS[r["new"]]}\nPhát hiện: {stamp(r["at"])}\n{r["reason"]}')
                        self.db.execute('UPDATE post_events SET sent=1 WHERE id=?',(r['id'],)); self.db.commit()
            except Exception as exc: LOG.warning('Outbox: %s',type(exc).__name__)
            await asyncio.sleep(3)
    def listing(self):
        rows=self.db.execute('SELECT * FROM post_links ORDER BY platform,url').fetchall()
        if not rows: return 'Chưa có link. Gửi link bài viết để thêm.'
        return '\n\n'.join(f'{i}. {LABELS[r["status"]]} — {r["platform"]}\n{r["url"]}\nLần gần nhất: {stamp(r["checked"]) if r["checked"] else "Chưa kiểm tra"}\nQuan sát: {LABELS[r["observed"]]} — {r["reason"]}' + (' (đang xác minh)' if r['candidate'] else '') for i,r in enumerate(rows,1))
    def extract(self,s):
        raw=re.findall(r'(?<![\w.@/-])(?:(?:https?://)?(?:www\.|m\.|web\.)?(?:facebook\.com|instagram\.com|threads\.(?:net|com)|fb\.watch)/[^\s<>]+)',s,re.I)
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
            return await self.send(cid,'SOCIAL POST MONITOR\nGửi link bài viết hoặc /add + link để thêm.\n/list — danh sách\n/check — kiểm tra ngay\n/remove + link — xóa\n/interval 15 — đặt chu kỳ (15–3600 giây)\n/history — lịch sử\n/pause — dừng\n/resume — tiếp tục\n/stats — thống kê\nChỉ báo thay đổi sau 2 lần xác minh. DIE nghĩa là link không khả dụng, không khẳng định bài viết bị xóa.')
        if cmd=='/list': return await self.send(cid,self.listing())
        if cmd=='/stats':
            counts={r[0]:r[1] for r in self.db.execute('SELECT status,count(*) FROM post_links GROUP BY status')}
            return await self.send(cid,'Tổng: '+str(sum(counts.values()))+'\n'+'\n'.join(f'{v}: {counts.get(k,0)}' for k,v in LABELS.items())+f'\nChu kỳ: {self.interval()} giây\n'+('Tạm dừng' if self.setting('paused','0')=='1' else 'Đang theo dõi'))
        if cmd=='/history':
            rows=self.db.execute('SELECT * FROM post_events ORDER BY id DESC LIMIT 20').fetchall()
            return await self.send(cid,'\n\n'.join(f'{stamp(r["at"])}\n{r["url"]}\n{LABELS[r["old"]]} → {LABELS[r["new"]]}' for r in rows) or 'Chưa có thay đổi.')
        if cmd=='/interval':
            if not arg.isdigit() or not 15<=int(arg)<=3600: return await self.send(cid,'Ví dụ: /interval 15 (15–3600 giây).')
            self.put('interval',int(arg)); self.db.execute('UPDATE post_links SET due=? WHERE candidate=""',(time.time()+int(arg),)); self.db.commit(); self.wake.set()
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
            for _,url,_ in self.extract(arg): n+=self.db.execute('DELETE FROM post_links WHERE url=?',(url,)).rowcount
            self.db.commit(); return await self.send(cid,f'Đã xóa {n} link. Cú pháp: /remove https://...')
        links=self.extract(arg if cmd=='/add' else s)
        if not links: return await self.send(cid,'Gửi link bài viết Facebook, Instagram hoặc Threads. Hỗ trợ post, reel, video và link share Facebook.')
        n=0; total=self.db.execute('SELECT count(*) FROM post_links').fetchone()[0]
        for platform,url,user in links:
            if total+n>=MAX_LINKS: break
            n+=self.db.execute('INSERT OR IGNORE INTO post_links(url,platform,username) VALUES (?,?,?)',(url,platform,user)).rowcount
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
            if not BROWSER_CHECK:
                await asyncio.gather(self.polling(),self.monitor_loop(),self.outbox())
                return
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                LOG.warning('Browser mode requires playwright: pip install playwright')
                await asyncio.gather(self.polling(),self.monitor_loop(),self.outbox())
                return
            async with async_playwright() as pw:
                executable=os.getenv('CHROMIUM_PATH') or shutil.which('chromium') or shutil.which('chromium-browser') or shutil.which('google-chrome')
                try:
                    options={'headless':True}
                    if executable: options['executable_path']=executable
                    self.browser=await pw.chromium.launch(**options)
                    LOG.info('Facebook public browser mode enabled')
                except Exception as exc:
                    LOG.warning('Chromium unavailable: %s',type(exc).__name__)
                try:
                    await asyncio.gather(self.polling(),self.monitor_loop(),self.outbox())
                finally:
                    if self.browser: await self.browser.close()

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+',TOKEN): raise SystemExit('Set BOT_TOKEN in environment or .env first.')
    if OWNER and not OWNER.isdigit(): raise SystemExit('OWNER_ID must be your numeric Telegram private chat ID.')
    asyncio.run(Monitor().run())
,title,re.I))
                        if code==200 and final and not final[2].startswith('share:') and not (lines & missing):
                            if any(post_controls(a) for a in data['articles']) or (named_title and post_controls(visible)):
                                return 'LIVE','Trình duyệt: thấy bài viết, thời gian đăng và Like/Comment'
                    if attempt<4: await asyncio.sleep(1)
                return 'UNKNOWN','Trình duyệt: chưa thấy dấu hiệu LIVE/DIE đủ rõ'
            except Exception as exc:
                LOG.warning('Browser check: %s',type(exc).__name__)
                return 'UNKNOWN','Lỗi trình duyệt hoặc hết thời gian chờ'
            finally:
                if ctx:
                    with contextlib.suppress(Exception): await ctx.close()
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
        row=self.db.execute('SELECT * FROM post_links WHERE url=?',(url,)).fetchone()
        if not row: return
        now=time.time(); old=row['status']; candidate=row['candidate']; streak=row['streak']; new=old
        if result=='UNKNOWN': candidate=''; streak=0
        elif result==old: candidate=''; streak=0
        else:
            streak=streak+1 if candidate==result else 1; candidate=result
            if streak>=2:
                new=result; candidate=''; streak=0
                if old!='UNKNOWN': self.db.execute('INSERT INTO post_events(url,old,new,reason,at) VALUES (?,?,?,?,?)',(url,old,new,reason,now))
        delay= self.interval() if not candidate else max(15,min(self.interval(),60))
        self.db.execute('UPDATE post_links SET status=?,observed=?,reason=?,candidate=?,streak=?,checked=?,due=? WHERE url=?',(new,result,reason,candidate,streak,now,now+delay,url)); self.db.commit()
    async def cycle(self,force=False):
        async with self.check_lock:
            rows=self.db.execute('SELECT * FROM post_links '+('' if force else 'WHERE due<=? ')+'ORDER BY due',() if force else (time.time(),)).fetchall()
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
            try: await asyncio.wait_for(self.wake.wait(),timeout=1)
            except asyncio.TimeoutError: pass
            self.wake.clear()
    async def outbox(self):
        while True:
            try:
                if OWNER:
                    for r in self.db.execute('SELECT * FROM post_events WHERE sent=0 ORDER BY id LIMIT 20').fetchall():
                        await self.send(OWNER,f'🔔 BÀI VIẾT ĐỔI TRẠNG THÁI\n{r["url"]}\n{LABELS[r["old"]]} → {LABELS[r["new"]]}\nPhát hiện: {stamp(r["at"])}\n{r["reason"]}')
                        self.db.execute('UPDATE post_events SET sent=1 WHERE id=?',(r['id'],)); self.db.commit()
            except Exception as exc: LOG.warning('Outbox: %s',type(exc).__name__)
            await asyncio.sleep(3)
    def listing(self):
        rows=self.db.execute('SELECT * FROM post_links ORDER BY platform,url').fetchall()
        if not rows: return 'Chưa có link. Gửi link bài viết để thêm.'
        return '\n\n'.join(f'{i}. {LABELS[r["status"]]} — {r["platform"]}\n{r["url"]}\nLần gần nhất: {stamp(r["checked"]) if r["checked"] else "Chưa kiểm tra"}\nQuan sát: {LABELS[r["observed"]]} — {r["reason"]}' + (' (đang xác minh)' if r['candidate'] else '') for i,r in enumerate(rows,1))
    def extract(self,s):
        raw=re.findall(r'(?<![\w.@/-])(?:(?:https?://)?(?:www\.|m\.|web\.)?(?:facebook\.com|instagram\.com|threads\.(?:net|com)|fb\.watch)/[^\s<>]+)',s,re.I)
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
            return await self.send(cid,'SOCIAL POST MONITOR\nGửi link bài viết hoặc /add + link để thêm.\n/list — danh sách\n/check — kiểm tra ngay\n/remove + link — xóa\n/interval 15 — đặt chu kỳ (15–3600 giây)\n/history — lịch sử\n/pause — dừng\n/resume — tiếp tục\n/stats — thống kê\nChỉ báo thay đổi sau 2 lần xác minh. DIE nghĩa là link không khả dụng, không khẳng định bài viết bị xóa.')
        if cmd=='/list': return await self.send(cid,self.listing())
        if cmd=='/stats':
            counts={r[0]:r[1] for r in self.db.execute('SELECT status,count(*) FROM post_links GROUP BY status')}
            return await self.send(cid,'Tổng: '+str(sum(counts.values()))+'\n'+'\n'.join(f'{v}: {counts.get(k,0)}' for k,v in LABELS.items())+f'\nChu kỳ: {self.interval()} giây\n'+('Tạm dừng' if self.setting('paused','0')=='1' else 'Đang theo dõi'))
        if cmd=='/history':
            rows=self.db.execute('SELECT * FROM post_events ORDER BY id DESC LIMIT 20').fetchall()
            return await self.send(cid,'\n\n'.join(f'{stamp(r["at"])}\n{r["url"]}\n{LABELS[r["old"]]} → {LABELS[r["new"]]}' for r in rows) or 'Chưa có thay đổi.')
        if cmd=='/interval':
            if not arg.isdigit() or not 15<=int(arg)<=3600: return await self.send(cid,'Ví dụ: /interval 15 (15–3600 giây).')
            self.put('interval',int(arg)); self.db.execute('UPDATE post_links SET due=? WHERE candidate=""',(time.time()+int(arg),)); self.db.commit(); self.wake.set()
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
            for _,url,_ in self.extract(arg): n+=self.db.execute('DELETE FROM post_links WHERE url=?',(url,)).rowcount
            self.db.commit(); return await self.send(cid,f'Đã xóa {n} link. Cú pháp: /remove https://...')
        links=self.extract(arg if cmd=='/add' else s)
        if not links: return await self.send(cid,'Gửi link bài viết Facebook, Instagram hoặc Threads. Hỗ trợ post, reel, video và link share Facebook.')
        n=0; total=self.db.execute('SELECT count(*) FROM post_links').fetchone()[0]
        for platform,url,user in links:
            if total+n>=MAX_LINKS: break
            n+=self.db.execute('INSERT OR IGNORE INTO post_links(url,platform,username) VALUES (?,?,?)',(url,platform,user)).rowcount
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
