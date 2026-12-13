import asyncio
import contextlib
import html
import json
import logging
import os
import re
import sqlite3
import uuid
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
EXTRA_OWNERS = tuple(x.strip() for x in os.getenv('OWNER_IDS','').split(',') if x.strip())
OWNER_IDS = tuple(dict.fromkeys(x for x in (OWNER,*EXTRA_OWNERS) if x))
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

MENU_COMMANDS = [
    {'command':'start','description':'🏠 Bảng điều khiển'},
    {'command':'add_fb','description':'➕ Thêm post Facebook'},
    {'command':'add_ig','description':'➕ Thêm post Instagram'},
    {'command':'add_threads','description':'➕ Thêm post Threads'},
    {'command':'list_fb','description':'📋 Xem danh sách Facebook'},
    {'command':'list_ig','description':'📋 Xem danh sách Instagram'},
    {'command':'list_threads','description':'📋 Xem danh sách Threads'},
]
ADD_PLATFORMS = {'/add_fb':'Facebook','/add_ig':'Instagram','/add_threads':'Threads'}
LIST_PLATFORMS = {'/list_fb':'Facebook','/list_ig':'Instagram','/list_threads':'Threads'}
MENU_LABELS = {item['description']:'/'+item['command'] for item in MENU_COMMANDS}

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
        if len(parts)==3 and parts[0]=='stories' and re.fullmatch(r'[A-Za-z0-9._]{1,30}',parts[1]) and re.fullmatch(r'[0-9]{1,30}',parts[2]):
            username=parts[1].lower()
            return platform,base+'/stories/'+username+'/'+parts[2]+'/', 'story:'+username+':'+parts[2]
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
    if len(parts)==2 and parts[0] in ('reel','reels') and token(parts[1]):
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

def facebook_video_link(url):
    n=normalize(url)
    if not n or n[0]!='Facebook': return False
    p=urlsplit(n[1]); parts=p.path.strip('/').split('/')
    return (parts[0] in ('reel','watch','video.php') or 'videos' in parts
            or parts[:2] in (['share','r'],['share','v']) or p.hostname=='fb.watch')

def facebook_technical_error(visible):
    text=re.sub(r'\s+',' ',visible.casefold().replace('’',"'")).strip()
    technical=("lỗi kỹ thuật","lỗi kĩ thuật","technical error","technical issue","technical problem")
    reload=("tải lại trang","thử tải lại","reload this page","reload page","refresh this page","try reloading","try refreshing")
    headings=("trang này hiện không hiển thị","trang này hiện không khả dụng","this page isn't available right now","this page is not available right now","this page isn't available at the moment")
    return any(x in text for x in technical) and (any(x in text for x in reload) or any(x in text for x in headings))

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
    if not exact and not resolved: return 'UNKNOWN','Chuyển hướng không xác định được bài viết/Story đích'
    generic={'facebook','instagram','threads','log in','login','đăng nhập','facebook – log in or sign up','facebook - log in or sign up','instagram photos and videos','threads • instagram'}
    login_title=any(x in head for x in ('log in to','login to','đăng nhập để','log in or sign up','sign in to'))
    if login_title and not public_articles:
        return 'UNKNOWN','Trang phản hồi có tiêu đề yêu cầu đăng nhập; chưa xác minh bài viết'
    if platform=='Instagram' and original and original[2].startswith('story:'):
        story_text=re.sub(r'\s+',' ',short_page.replace('’',"'")).strip()
        story_missing=("this story is unavailable","this story isn't available","this story is no longer available","story unavailable","this story has expired","this story has been deleted","tin này không khả dụng","tin này không còn hiển thị","tin này không hiển thị","tin này đã hết hạn","tin này đã bị xóa")
        if exact and (code in (404,410) or any(x in story_text for x in story_missing)):
            return 'UNAVAILABLE','Instagram: Story không còn truy cập được; có thể đã hết hạn, bị gỡ hoặc đổi quyền xem'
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
    if platform=='Instagram' and original and original[2].startswith('story:'):
        if code==200 and exact and any(public_object(obj) for obj in structured):
            return 'LIVE','Instagram: dữ liệu nội dung công khai khớp đúng Story'
        if code==200 and exact and public_articles:
            return 'LIVE','Instagram: tìm thấy nội dung công khai khớp đúng Story'
        return 'UNKNOWN','Instagram Story: chưa đủ dữ liệu nội dung công khai; có thể yêu cầu đăng nhập'
    if code==200 and final and not final[2].startswith('share:'):
        if public_articles:
            return 'LIVE','Tìm thấy nội dung article và permalink bài viết khớp'
        if any(public_object(obj) for obj in structured):
            return 'LIVE','Tìm thấy dữ liệu công khai JSON-LD khớp bài viết'
        if canonical_ok and title_ok and (media or content_ok):
            return 'LIVE','Có metadata nhận dạng bài viết công khai'
    return 'UNKNOWN',f'HTTP {code}; metadata khớp={int(canonical_ok)}, tiêu đề bài={int(title_ok)}, nội dung/media={int(content_ok or media)}. Chưa đủ dữ liệu công khai'

class Monitor:
    def __init__(self,owner='',db_path=DB,network=None):
        self.owner=owner
        self.db=sqlite3.connect(db_path)
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS post_links(url TEXT PRIMARY KEY, platform TEXT, username TEXT, status TEXT DEFAULT 'UNKNOWN', observed TEXT DEFAULT 'UNKNOWN', reason TEXT DEFAULT '', candidate TEXT DEFAULT '', streak INTEGER DEFAULT 0, checked REAL DEFAULT 0, due REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS post_events(id INTEGER PRIMARY KEY AUTOINCREMENT,url TEXT,old TEXT,new TEXT,reason TEXT,at REAL,sent INTEGER DEFAULT 0);
        ''')
        if 'note' not in {row[1] for row in self.db.execute('PRAGMA table_info(post_links)')}:
            self.db.execute("ALTER TABLE post_links ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        if 'note' not in {row[1] for row in self.db.execute('PRAGMA table_info(post_events)')}:
            self.db.execute("ALTER TABLE post_events ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        for table in ('post_links','post_events'):
            cols={row[1] for row in self.db.execute('PRAGMA table_info('+table+')')}
            for col in ('deal_owner','remarks'):
                if col not in cols:
                    self.db.execute('ALTER TABLE '+table+' ADD COLUMN '+col+" TEXT NOT NULL DEFAULT ''")
        if 'delete_key' not in {row[1] for row in self.db.execute('PRAGMA table_info(post_links)')}:
            self.db.execute("ALTER TABLE post_links ADD COLUMN delete_key TEXT NOT NULL DEFAULT ''")
        for row in self.db.execute("SELECT url FROM post_links WHERE delete_key=''").fetchall():
            self.db.execute('UPDATE post_links SET delete_key=? WHERE url=?',(uuid.uuid4().hex,row['url']))
        self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS post_links_delete_key ON post_links(delete_key)')
        if 'initial_reported' not in {row[1] for row in self.db.execute('PRAGMA table_info(post_links)')}:
            self.db.execute('ALTER TABLE post_links ADD COLUMN initial_reported INTEGER NOT NULL DEFAULT 0')
        if 'confirmation_message_id' not in {row[1] for row in self.db.execute('PRAGMA table_info(post_links)')}:
            self.db.execute('ALTER TABLE post_links ADD COLUMN confirmation_message_id INTEGER NOT NULL DEFAULT 0')
        columns={row[1] for row in self.db.execute('PRAGMA table_info(post_links)')}
        if 'resolved_url' not in columns:
            self.db.execute("ALTER TABLE post_links ADD COLUMN resolved_url TEXT NOT NULL DEFAULT ''")
        if 'unknown_streak' not in columns:
            self.db.execute('ALTER TABLE post_links ADD COLUMN unknown_streak INTEGER NOT NULL DEFAULT 0')
        bound=self.db.execute("SELECT value FROM settings WHERE key='telegram_owner'").fetchone()
        if owner and bound and bound[0]!=owner:
            self.db.close()
            raise RuntimeError('Database is bound to a different Telegram owner; keep the original OWNER_ID')
        if owner and not bound:
            self.db.execute("INSERT INTO settings(key,value) VALUES ('telegram_owner',?)",(owner,))
        self.db.execute('''CREATE TABLE IF NOT EXISTS live_list_views(
            delete_key TEXT PRIMARY KEY, message_id INTEGER NOT NULL,
            position INTEGER NOT NULL, signature TEXT NOT NULL)''')
        self.db.commit()
        self.network=network if network is not None else {'cooldown':{},'next_request':0.0,'browser_lock':asyncio.Lock()}
        self.cooldown=self.network['cooldown']; self.check_lock=asyncio.Lock(); self.wake=asyncio.Event(); self.browser=None; self.browser_lock=self.network['browser_lock']; self.pending_platform=None; self.pending_links=[]; self.pending_name=''; self.pending_deal_owner=''; self.pending_step='name'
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
    async def send(self,chat,msg,reply_markup=None,parse_mode=None):
        # Split by line to stay under Telegram's message length limit.
        first_message=None
        while msg:
            i=len(msg) if len(msg)<=3800 else msg.rfind('\n',0,3800)
            if i<=0: i=3800
            extra={'reply_markup':reply_markup} if reply_markup else {}
            if parse_mode: extra['parse_mode']=parse_mode
            sent=await self.tg('sendMessage',chat_id=int(chat),text=msg[:i],link_preview_options={'is_disabled':True},**extra)
            if first_message is None: first_message=sent
            reply_markup=None
            msg=msg[i:].lstrip('\n')
        return first_message
    async def browser_fetch(self,row):
        platform,url=row['platform'],row['url']
        # Once a public share link has resolved to a verified post, check that exact post.
        request_url=row['resolved_url'] or url
        def remember_target(final):
            if final and not final[2].startswith('share:') and final[0]==platform:
                with self.db:
                    self.db.execute("UPDATE post_links SET resolved_url=? WHERE url=? AND delete_key=? AND resolved_url=''",(final[1],url,row['delete_key']))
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
                response=await page.goto(request_url,wait_until='domcontentloaded',timeout=20000)
                code=response.status if response else 0
                if code in (403,429) or throttled:
                    retry=await response.header_value('retry-after') if response else None
                    delay=max(300,int(retry)) if retry and retry.isdigit() else 300
                    self.cooldown[platform]=time.monotonic()+delay
                    return 'UNKNOWN',f'HTTP {code}: tạm ngừng kiểm tra nền tảng'
                last_reason='Chưa nhận được trang bài viết'
                for attempt in range(5):
                    if throttled:
                        self.cooldown[platform]=time.monotonic()+300
                        return 'UNKNOWN','HTTP 429: tạm ngừng kiểm tra nền tảng'
                    final_url=page.url
                    original=normalize(request_url); final=normalize(final_url)
                    if HOSTS.get(urlsplit(final_url).hostname)!=platform:
                        return 'UNKNOWN','Chuyển hướng ngoài nền tảng'
                    if any(x in urlsplit(final_url).path.lower() for x in ('/login','/checkpoint','/challenge','/consent')):
                        return 'UNKNOWN','Trang đăng nhập hoặc xác minh bắt buộc'
                    if code not in (200,404,410):
                        return 'UNKNOWN',f'HTTP {code}'
                    data=await page.evaluate("""() => ({
                        title: document.title,
                        text: document.body?.innerText?.slice(0,80000) || '',
                        articles: Array.from(document.querySelectorAll('article,[role="article"]')).filter(e=>e.getClientRects().length).slice(0,20).map(e=>e.innerText.slice(0,10000)),
                        videos: Array.from(document.querySelectorAll('video')).filter(v=>{
                            const r=v.getBoundingClientRect(), style=getComputedStyle(v);
                            return r.width>=80 && r.height>=80 && style.visibility!=='hidden' &&
                                style.display!=='none' && r.bottom>0 && r.right>0 &&
                                r.top<innerHeight && r.left<innerWidth;
                        }).map(v=>({ready:v.readyState,width:v.videoWidth,height:v.videoHeight,
                            duration:Number.isFinite(v.duration)?v.duration:0, error:!!v.error})),
                        ogUrl: document.querySelector('meta[property="og:url"]')?.content || '',
                        canonical: document.querySelector('link[rel="canonical"]')?.href || '',
                        ogVideo: document.querySelector('meta[property="og:video"],meta[property="og:video:url"],meta[property="og:video:secure_url"]')?.content || '',
                        ogType: document.querySelector('meta[property="og:type"]')?.content || ''
                    })""")
                    visible=data['text']; lower=visible.casefold(); title=data['title'].strip()
                    lines={re.sub(r'\s+',' ',x.strip().casefold()).rstrip('.!').replace('’',"'") for x in visible.splitlines() if x.strip()}
                    if any(x in lower for x in ('confirm you are human','verify you are human','security check required','checking your browser','too many requests','temporarily blocked','captcha')):
                        self.cooldown[platform]=time.monotonic()+300
                        return 'UNKNOWN','Trang yêu cầu xác minh; tạm ngừng kiểm tra'
                    matched=same_post(final_url,request_url) or bool(original and original[2].startswith('share:') and final and final[0]==platform and not final[2].startswith('share:'))
                    is_video=facebook_video_link(url) or facebook_video_link(final_url)
                    if facebook_technical_error(visible):
                        error_headings={"trang này hiện không hiển thị","trang này hiện không khả dụng","this page isn't available right now","this page is not available right now","this page isn't available at the moment","this page isn't available"}
                        reload_actions={"tải lại trang","reload page","reload this page","refresh page","refresh this page","try again"}
                        loaded_video=any(v['ready']>=2 and v['width']>0 and v['height']>0 and not v['error'] for v in data['videos'])
                        if matched and lines & error_headings and lines & reload_actions and not loaded_video and not data['articles']:
                            return 'UNAVAILABLE','Facebook: trang không hiển thị, không truy cập được (màn hình lỗi kỹ thuật); không khẳng định bài đã bị xóa.'
                        return 'UNKNOWN','Facebook: lỗi kỹ thuật — chưa xác minh đúng màn hình lỗi của bài viết đích.'
                    if matched:
                        missing={"this content isn't available right now","this content isn’t available right now","this content isn't available","this content isn’t available","this page isn't available","this page isn’t available","bài viết không khả dụng","nội dung này hiện không có","nội dung này hiện không khả dụng"}
                        if is_video:
                            missing.update({"this video isn't available","this video isn’t available","this video is unavailable","this reel isn't available","this reel isn’t available","this reel is unavailable","video unavailable","reel unavailable","video này không khả dụng","thước phim này không khả dụng"})
                        missing={x.replace('’',"'") for x in missing}
                        if is_video:
                            missing.update({"this video is no longer available","this reel is no longer available","this video is not available","this reel is not available","sorry, this video isn't available","sorry, this reel isn't available","this video isn't available right now","this reel isn't available right now","video not available","reel not available","video không còn khả dụng","video này không còn khả dụng","thước phim này không còn khả dụng"})
                        if is_video:
                            # Facebook's localized Reel unavailable screen, including wrapped text.
                            normalized_text=re.sub(r'\s+',' ',visible.casefold().replace('’',"'")).strip()
                            reel_headings={"thước phim này không hiển thị","reel này không hiển thị","this reel is unavailable","this reel isn't available","this reel is not available","this reel is no longer available","this reel isn't visible"}
                            reel_details=("thước phim này đã bị gỡ hoặc không hiển thị với bạn","this reel has been removed or isn't available to you","this reel has been removed or is not available to you","this reel was removed or isn't available to you","this reel has been removed or isn't visible to you")
                            reel_next={"xem thước phim tiếp theo","watch next reel","see next reel","watch the next reel","see the next reel","view next reel","next reel"}
                            heading_found=bool(lines & reel_headings)
                            detail_found=any(x in normalized_text for x in reel_details)
                            next_found=bool(lines & reel_next)
                            video_loaded=any(v['ready']>=2 and v['width']>0 and v['height']>0 and not v['error'] for v in data['videos'])
                            if not video_loaded and ((heading_found and (detail_found or next_found)) or (detail_found and next_found)):
                                return 'UNAVAILABLE','Facebook: Thước phim này không hiển thị — đã bị gỡ hoặc không xem được từ phiên kiểm tra'
                            missing.update({"thước phim này không hiển thị","reel này không hiển thị","this reel isn't visible","this reel has been removed","thước phim này đã bị gỡ"})
                        error_nav=bool(lines & {'go to feed','go back','visit help center','quay lại','đi tới bảng feed','truy cập trung tâm trợ giúp'})
                        if (lines & missing and (error_nav or title.casefold()=='facebook' or (is_video and not data['videos']))) or code in (404,410):
                            return 'UNAVAILABLE','Trình duyệt: Facebook báo nội dung không khả dụng'+(' — '+sorted(lines & missing)[0] if lines & missing else f' (HTTP {code})')
                        def post_controls(text):
                            ls={x.strip().casefold() for x in text.splitlines() if x.strip()}
                            actions=bool(ls & {'like','thích'}) and bool(ls & {'comment','bình luận'})
                            timestamp=any(re.fullmatch(r'\d+\s*(?:s|m|h|d|w|y|phút|giờ|ngày|tuần)(?:\s+ago)?',x) or x in ('just now','vừa xong') for x in ls)
                            return actions and timestamp
                        named_title=bool(re.search(r'.+\s[-–]\s.+\|\s*Facebook$',title,re.I))
                        if code==200 and final and not final[2].startswith('share:') and not (lines & missing):
                            if is_video and facebook_video_link(final_url):
                                loaded=[v for v in data['videos'] if v['ready']>=2 and v['width']>0 and v['height']>0 and not v['error']]
                                canonical_ok=any(x and same_post(urljoin(final_url,x),final_url) for x in (data['ogUrl'],data['canonical']))
                                if len(data['videos'])==1 and loaded:
                                    remember_target(final)
                                    return 'LIVE','Trình duyệt: Reel/Video đích hiển thị và đã tải dữ liệu hình ảnh'
                                if canonical_ok and (data['ogVideo'] or data['ogType'].startswith('video')) and loaded:
                                    remember_target(final)
                                    return 'LIVE','Trình duyệt: video đã tải và metadata khớp link'
                            if not is_video and (any(post_controls(a) for a in data['articles']) or (named_title and post_controls(visible))):
                                remember_target(final)
                                return 'LIVE','Trình duyệt: thấy bài viết, thời gian đăng và Like/Comment'
                    if not matched:
                        last_reason='Chuyển hướng không khớp bài viết đích'
                    elif final and final[2].startswith('share:'):
                        last_reason='Link share chưa chuyển tới link bài viết đích'
                    elif is_video:
                        last_reason=f'HTTP {code}; video hiển thị: {len(data["videos"])}; chưa có đủ dấu hiệu video đích khả dụng hoặc thông báo không khả dụng'
                    else:
                        last_reason=f'HTTP {code}; chưa có dấu hiệu LIVE/DIE đủ rõ'
                    if attempt<4: await asyncio.sleep(1)
                return 'UNKNOWN','Trình duyệt: '+last_reason
            except Exception as exc:
                LOG.warning('Browser check: %s',type(exc).__name__)
                return 'UNKNOWN','Lỗi trình duyệt hoặc hết thời gian chờ'
            finally:
                if ctx:
                    with contextlib.suppress(Exception): await ctx.close()
    async def fetch(self,row):
        platform,url,user=row['platform'],row['url'],row['username']
        if self.cooldown.get(platform,0)>time.monotonic(): return 'UNKNOWN','Đang chờ hết giới hạn truy cập'
        now=time.monotonic(); slot=max(now,self.network['next_request']); self.network['next_request']=slot+1.5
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
        initial_reported=row['initial_reported']
        unknown_streak=row['unknown_streak']+1 if result=='UNKNOWN' else 0
        if result=='UNKNOWN' and reason.startswith('Facebook: lỗi kỹ thuật') and not row['reason'].startswith('Facebook: lỗi kỹ thuật'):
            unknown_streak=1
        if result=='UNKNOWN':
            candidate=''; streak=0
            if old=='UNKNOWN' and not initial_reported:
                self.db.execute('INSERT INTO post_events(url,old,new,reason,at,note,deal_owner,remarks) VALUES (?,?,?,?,?,?,?,?)',(url,'UNKNOWN','UNKNOWN',reason,now,row['note'],row['deal_owner'],row['remarks']))
                initial_reported=1
            elif old=='LIVE' and unknown_streak==2:
                self.db.execute('INSERT INTO post_events(url,old,new,reason,at,note,deal_owner,remarks) VALUES (?,?,?,?,?,?,?,?)',(url,old,'UNKNOWN','Hai lần quét liên tiếp không xác minh được bài viết; chưa đủ căn cứ kết luận DIE. '+reason,now,row['note'],row['deal_owner'],row['remarks']))
        elif result==old: candidate=''; streak=0
        else:
            streak=streak+1 if candidate==result else 1; candidate=result
            # Establish the first known status immediately; later changes need two observations.
            if streak>=2 or (old=='UNKNOWN' and not reason.startswith('Facebook: trang không hiển thị, không truy cập được')):
                new=result; candidate=''; streak=0
                self.db.execute('INSERT INTO post_events(url,old,new,reason,at,note,deal_owner,remarks) VALUES (?,?,?,?,?,?,?,?)',(url,old,new,reason,now,row['note'],row['deal_owner'],row['remarks']))
                initial_reported=1
        delay= self.interval() if not candidate else max(15,min(self.interval(),60))
        self.db.execute('UPDATE post_links SET status=?,observed=?,reason=?,candidate=?,streak=?,checked=?,due=?,initial_reported=?,unknown_streak=? WHERE url=?',(new,result,reason,candidate,streak,now,now+delay,initial_reported,unknown_streak,url)); self.db.commit()
    async def cycle(self,force=False):
        async with self.check_lock:
            rows=self.db.execute('SELECT * FROM post_links '+('' if force else 'WHERE due<=? ')+'ORDER BY CASE WHEN checked=0 THEN 0 ELSE 1 END, due',() if force else (time.time(),)).fetchall()
            for i in range(0,len(rows),3):
                batch=rows[i:i+3]
                results=await asyncio.gather(*(self.fetch(r) for r in batch),return_exceptions=True)
                for r,result in zip(batch,results):
                    if isinstance(result,Exception):
                        LOG.warning('Post check failed: %s',type(result).__name__)
                        result=('UNKNOWN','Lỗi kiểm tra nội bộ: '+type(result).__name__)
                    current=self.db.execute('SELECT delete_key FROM post_links WHERE url=?',(r['url'],)).fetchone()
                    if current and current['delete_key']==r['delete_key']:
                        self.record(r['url'],*result)
                        LOG.info('Automatic check: %s observed=%s',r['platform'],result[0])
            return len(rows)
    async def monitor_loop(self):
        while True:
            try:
                if self.owner and self.setting('paused','0')!='1': await self.cycle()
            except Exception as exc: LOG.warning('Monitor: %s',type(exc).__name__)
            try: await asyncio.wait_for(self.wake.wait(),timeout=1)
            except asyncio.TimeoutError: pass
            self.wake.clear()
    async def outbox(self):
        while True:
            try:
                if self.owner:
                    for r in self.db.execute('SELECT * FROM post_events WHERE sent=0 ORDER BY id LIMIT 20').fetchall():
                        heading='🔍 KẾT QUẢ KIỂM TRA BÀI VIẾT' if r['old']=='UNKNOWN' else '🔔 BÀI VIẾT ĐỔI TRẠNG THÁI'
                        status=LABELS[r['new']] if r['old']=='UNKNOWN' else f'{LABELS[r["old"]]} → {LABELS[r["new"]]}'
                        if r['old']!='UNKNOWN' and r['new']=='UNKNOWN':
                            heading='⚠️ KHÔNG CÒN XÁC MINH ĐƯỢC BÀI VIẾT'
                            status='⚪ CHƯA XÁC ĐỊNH (trạng thái xác nhận gần nhất: '+LABELS[r['old']]+')'
                            if 'Facebook: lỗi kỹ thuật' in r['reason']:
                                heading='⚠️ TẠM KHÔNG TRUY CẬP ĐƯỢC BÀI VIẾT'
                                status='⚠️ LỖI KỸ THUẬT — chưa xác nhận DIE'
                        message=f'{heading}\n━━━━━━━━━━━━━━━━━━\n🔗 Link: {r["url"]}\n👤 Tên: {r["note"] or "Chưa đặt tên"}\n🤝 Kèo của: {r["deal_owner"] or "Không có"}\n📝 Ghi chú: {r["remarks"] or "Không có"}\n📊 Trạng thái: {status}\n⏰ Time: {stamp(r["at"])}\n{r["reason"]}'
                        edited=False
                        if r['old']=='UNKNOWN':
                            post=self.db.execute('SELECT confirmation_message_id FROM post_links WHERE url=?',(r['url'],)).fetchone()
                            if post and post['confirmation_message_id']:
                                try:
                                    await self.tg('editMessageText',chat_id=int(self.owner),message_id=post['confirmation_message_id'],text=message,link_preview_options={'is_disabled':True},reply_markup=self.back_menu())
                                    edited=True
                                except Exception as exc:
                                    LOG.info('Initial message edit: %s',type(exc).__name__)
                        if not edited:
                            await self.send(self.owner,message)
                        self.db.execute('UPDATE post_events SET sent=1 WHERE id=?',(r['id'],)); self.db.commit()
            except Exception as exc: LOG.warning('Outbox: %s',type(exc).__name__)
            await asyncio.sleep(1)
    def list_rows(self,platform=None):
        if platform:
            return self.db.execute('SELECT * FROM post_links WHERE platform=? ORDER BY url',(platform,)).fetchall()
        return self.db.execute('SELECT * FROM post_links ORDER BY platform,url').fetchall()
    def format_post(self,r,i):
        latest=LABELS[r['observed']] if r['checked'] else '⚪ CHỜ KIỂM TRA'
        if r['candidate']=='UNAVAILABLE' and r['status']!='UNAVAILABLE':
            latest='⚠️ KHÔNG TRUY CẬP — đang xác minh DIE'
        if r['observed']=='UNKNOWN' and r['reason'].startswith('Facebook: lỗi kỹ thuật'):
            latest='⚠️ TẠM KHÔNG TRUY CẬP (chưa xác nhận DIE)'
        return f'{i}. {r["platform"]}\n🔗 Link: {r["url"]}\n👤 Tên: {r["note"] or "Chưa đặt tên"}\n🤝 Kèo của: {r["deal_owner"] or "Không có"}\n📝 Ghi chú: {r["remarks"] or "Không có"}\n📊 Trạng thái hiện tại: {latest}\n📌 Xác nhận gần nhất: {LABELS[r["status"]]}\n⏰ Lần quét mới nhất: {stamp(r["checked"]) if r["checked"] else "Chưa kiểm tra"}\nLý do: {r["reason"] or "Chưa có kết quả"}' + (' (đang xác minh)' if r['candidate'] else '')
    def list_signature(self,row):
        return json.dumps([row['status'],row['observed'],row['candidate'],row['reason']],ensure_ascii=False)
    async def refresh_lists(self):
        # Edit only the newest list card for each post, when its displayed state changes.
        while True:
            delay=2
            try:
                rows=self.db.execute('''SELECT p.*,v.message_id AS live_message_id,
                    v.position AS live_position,v.signature AS live_signature
                    FROM post_links p JOIN live_list_views v ON p.delete_key=v.delete_key''').fetchall()
                for row in rows:
                    signature=self.list_signature(row)
                    if signature==row['live_signature']: continue
                    try:
                        await self.tg('editMessageText',chat_id=int(self.owner),
                            message_id=row['live_message_id'],
                            text=self.format_post(row,row['live_position']),
                            link_preview_options={'is_disabled':True},
                            reply_markup={'inline_keyboard':[[{'text':'🗑 Xóa link này','callback_data':'delete:'+row['delete_key']}]]})
                    except RuntimeError as exc:
                        if str(exc)=='Telegram editMessageText HTTP 400':
                            # Old/deleted or no longer editable message. A new /list registers a fresh card.
                            self.db.execute('DELETE FROM live_list_views WHERE delete_key=? AND message_id=?',(row['delete_key'],row['live_message_id']))
                            self.db.commit()
                            continue
                        raise
                    self.db.execute('UPDATE live_list_views SET signature=? WHERE delete_key=? AND message_id=?',(signature,row['delete_key'],row['live_message_id']))
                    self.db.commit()
                    await asyncio.sleep(.2)
            except Exception as exc:
                LOG.warning('Live list refresh: %s',type(exc).__name__)
                delay=30
            await asyncio.sleep(delay)
    def listing(self,platform=None):
        rows=self.list_rows(platform)
        if not rows: return 'Chưa có bài viết '+(platform or 'nào')+' trong danh sách.'
        return '\n\n'.join(self.format_post(r,i) for i,r in enumerate(rows,1))
    async def send_list(self,cid,platform=None,page=0):
        rows=self.list_rows(platform)
        if not rows:
            return await self.send(cid,'📋 DANH SÁCH '+(platform or 'BÀI VIẾT').upper()+'\n\nChưa có bài viết trong danh sách.',reply_markup=self.back_menu())
        page_size=5
        pages=(len(rows)+page_size-1)//page_size
        page=max(0,min(page,pages-1))
        code={'Facebook':'fb','Instagram':'ig','Threads':'th',None:'all'}[platform]
        await self.send(cid,f'📋 DANH SÁCH {(platform or "BÀI VIẾT").upper()}\nTổng: {len(rows)} post — Trang {page+1}/{pages}')
        for i,r in enumerate(rows[page*page_size:(page+1)*page_size],page*page_size+1):
            keyboard={'inline_keyboard':[[{'text':'🗑 Xóa link này','callback_data':'delete:'+r['delete_key']}]]}
            sent=await self.send(cid,self.format_post(r,i),reply_markup=keyboard)
            if sent and sent.get('message_id'):
                self.db.execute('INSERT OR REPLACE INTO live_list_views(delete_key,message_id,position,signature) VALUES (?,?,?,?)',(r['delete_key'],sent['message_id'],i,self.list_signature(r)))
                self.db.commit()
        nav=[]
        if page>0: nav.append({'text':'◀ Trang trước','callback_data':f'list:{code}:{page-1}'})
        if page+1<pages: nav.append({'text':'Trang sau ▶','callback_data':f'list:{code}:{page+1}'})
        keyboard=([nav] if nav else [])+[[{'text':'🔙 Menu chính','callback_data':'main_menu'}]]
        await self.send(cid,'Chọn bài viết cần xóa hoặc quay lại Menu.',reply_markup={'inline_keyboard':keyboard})
    def delete_link(self,url,key=None):
        with self.db:
            if key:
                n=self.db.execute('DELETE FROM post_links WHERE url=? AND delete_key=?',(url,key)).rowcount
            else:
                n=self.db.execute('DELETE FROM post_links WHERE url=?',(url,)).rowcount
            if n:
                self.db.execute('DELETE FROM live_list_views WHERE delete_key NOT IN (SELECT delete_key FROM post_links)')
                self.db.execute('UPDATE post_events SET sent=1 WHERE url=? AND sent=0',(url,))
        return n
    def extract(self,s):
        raw=re.findall(r'(?<![\w.@/-])(?:(?:https?://)?(?:www\.|m\.|web\.)?(?:facebook\.com|instagram\.com|threads\.(?:net|com)|fb\.watch)/[^\s<>]+)',s,re.I)
        return list(dict.fromkeys(n for x in raw if (n:=normalize(x))))
    async def add_prompt(self,cid,platform=None):
        label=platform or 'Facebook/Instagram/Threads'
        back={'inline_keyboard':[[{'text':'🔙 Menu chính','callback_data':'main_menu'}]]}
        await self.send(cid,'<b>➕ THÊM POST MỚI</b>\n━━━━━━━━━━━━━━━━━━\n\nVui lòng gửi Post '+label+'.\n\n<i>👇 Hoặc bấm nút bên dưới để quay lại.</i>',reply_markup=back,parse_mode='HTML')
    def back_menu(self):
        return {'inline_keyboard':[[{'text':'🔙 Menu chính','callback_data':'main_menu'}]]}
    async def note_prompt(self,cid,received,skipped=0):
        self.pending_name=''; self.pending_deal_owner=''; self.pending_step='name'
        msg='<b>✅ Đã nhận:</b> '+html.escape(received)
        if skipped: msg+=f'\nĐã bỏ qua {skipped} link khác nền tảng.'
        msg+='\n\n👤 Vui lòng nhập <b>TÊN</b>.\nVí dụ: <i>Nguyễn Văn A</i>'
        if len(self.pending_links)>1: msg+='\n\nThông tin nhập sẽ dùng chung cho các link vừa gửi.'
        await self.send(cid,msg,reply_markup=self.back_menu(),parse_mode='HTML')
    async def save_pending(self,cid,value):
        if '\n' in value or '\r' in value or len(value)>200 or self.extract(value):
            return await self.send(cid,'Vui lòng nhập thông tin bằng một dòng, tối đa 200 ký tự, không phải link.',reply_markup=self.back_menu())
        if self.pending_step=='name':
            self.pending_name=value; self.pending_step='deal_owner'
            return await self.send(cid,'🤝 Vui lòng nhập <b>KÈO CỦA</b>.\n\n<i>Nhập 0 nếu không có.</i>',reply_markup=self.back_menu(),parse_mode='HTML')
        if self.pending_step=='deal_owner':
            self.pending_deal_owner='' if value=='0' else value
            self.pending_step='remarks'
            return await self.send(cid,'📝 Vui lòng nhập <b>GHI CHÚ</b>.\n\n<i>Nhập 0 nếu không có ghi chú.</i>',reply_markup=self.back_menu(),parse_mode='HTML')
        remarks='' if value=='0' else value
        name=self.pending_name; deal_owner=self.pending_deal_owner
        total=self.db.execute('SELECT count(*) FROM post_links').fetchone()[0]
        added=[]
        with self.db:
            for platform,url,user in self.pending_links:
                if total+len(added)>=MAX_LINKS: break
                if self.db.execute('INSERT OR IGNORE INTO post_links(url,platform,username,note,deal_owner,remarks,delete_key) VALUES (?,?,?,?,?,?,?)',(url,platform,user,name,deal_owner,remarks,uuid.uuid4().hex)).rowcount:
                    added.append((platform,url))
        self.pending_links=[]; self.pending_platform=None; self.pending_name=''; self.pending_deal_owner=''; self.pending_step='name'
        if not added:
            return await self.send(cid,'Không có link mới hoặc đã đạt giới hạn.',reply_markup=self.back_menu())
        heading='✅ ĐÃ THÊM POST THÀNH CÔNG\n━━━━━━━━━━━━━━━━━━'
        for platform,url in added:
            msg=f'{heading}\n🔗 Link: {url}\n🌐 Nền tảng: {platform}\n👤 Tên: {name}\n🤝 Kèo của: {deal_owner or "Không có"}\n📝 Ghi chú: {remarks or "Không có"}\n📊 Trạng thái: ⚪ CHỜ KIỂM TRA\n⏰ Time: {stamp()} (lúc thêm)\n🔔 Đã thêm vào danh sách theo dõi. Bot sẽ gửi kết quả kiểm tra qua tin nhắn tiếp theo.'
            sent=await self.send(cid,msg,reply_markup=self.back_menu())
            if sent and sent.get('message_id'):
                self.db.execute('UPDATE post_links SET confirmation_message_id=? WHERE url=?',(sent['message_id'],url))
                self.db.commit()
        self.wake.set()
    async def handle_callback(self,callback):
        msg=callback.get('message') or {}
        chat=msg.get('chat') or {}
        sender=str((callback.get('from') or {}).get('id',''))
        if not self.owner or sender!=self.owner or str(chat.get('id',''))!=self.owner or chat.get('type')!='private':
            return
        await self.tg('answerCallbackQuery',callback_query_id=callback['id'])
        data=callback.get('data','')
        if data=='main_menu':
            return await self.handle({'chat':chat,'text':'/start'})
        if data.startswith('list:'):
            parts=data.split(':')
            codes={'fb':'Facebook','ig':'Instagram','th':'Threads','all':None}
            if len(parts)==3 and parts[1] in codes and parts[2].isdigit():
                return await self.send_list(self.owner,codes[parts[1]],int(parts[2]))
            return
        if data.startswith(('delete:','confirm_delete:')):
            action,key=data.split(':',1)
            if not re.fullmatch(r'[0-9a-f]{32}',key): return
            row=self.db.execute('SELECT * FROM post_links WHERE delete_key=?',(key,)).fetchone()
            if not row:
                return await self.send(self.owner,'Link này đã được xóa hoặc không còn trong danh sách.',reply_markup=self.back_menu())
            code={'Facebook':'fb','Instagram':'ig','Threads':'th'}[row['platform']]
            back={'text':'📋 Quay lại danh sách','callback_data':f'list:{code}:0'}
            if action=='delete':
                keyboard={'inline_keyboard':[[{'text':'✅ Xác nhận xóa','callback_data':'confirm_delete:'+key}],[back]]}
                return await self.send(self.owner,f'⚠️ XÁC NHẬN XÓA LINK\n\n👤 Tên: {row["note"] or "Chưa đặt tên"}\n🔗 {row["url"]}\n\nBot sẽ ngừng theo dõi link này. Lịch sử cũ vẫn được giữ.',reply_markup=keyboard)
            n=self.delete_link(row['url'],key)
            return await self.send(self.owner,'✅ Đã xóa link khỏi danh sách và ngừng theo dõi.' if n else 'Link không còn trong danh sách.',reply_markup={'inline_keyboard':[[back],[{'text':'🔙 Menu chính','callback_data':'main_menu'}]]})
    async def handle(self,msg):
        chat=msg.get('chat',{}); cid=str(chat.get('id','')); s=msg.get('text','').strip()
        if chat.get('type')!='private' or not s: return
        cmd=s.split(maxsplit=1)[0].split('@')[0].lower(); arg=s.split(maxsplit=1)[1] if len(s.split(maxsplit=1))>1 else ''
        if not self.owner:
            if cmd=='/start': await self.send(cid,'ID Telegram của bạn: '+cid+'\nNhập ID này vào OWNER_ID trên Instabox rồi khởi động lại. Chưa bật giám sát.')
            return
        if cid!=self.owner: return
        if s in MENU_LABELS:
            cmd=MENU_LABELS[s]; arg=''
        if cmd=='/start':
            self.pending_platform=None; self.pending_links=[]
            counts=dict(self.db.execute('SELECT platform,count(*) FROM post_links GROUP BY platform').fetchall())
            dashboard='🏠 BẢNG ĐIỀU KHIỂN\n\n'
            dashboard+='\n'.join(f'{p}: {counts.get(p,0)} bài viết' for p in ('Facebook','Instagram','Threads'))
            dashboard+=f'\n\n⏱ Chu kỳ: {self.interval()} giây\n'+('⏸ Tạm dừng' if self.setting('paused','0')=='1' else '🟢 Đang theo dõi')+'\n\nChọn chức năng bên dưới hoặc mở Menu.'
            keyboard=[[{'text':x['description']}] for x in MENU_COMMANDS[1:]]
            return await self.send(cid,dashboard,reply_markup={'keyboard':keyboard,'resize_keyboard':True,'is_persistent':True})
        if cmd=='/help':
            return await self.send(cid,'Lệnh bổ sung:\n/add + link — thêm link bất kỳ\n/list — toàn bộ danh sách\n/check — kiểm tra ngay\n/remove + link — xóa\n/interval 15 — đặt chu kỳ\n/history — lịch sử\n/pause — dừng\n/resume — tiếp tục\n/stats — thống kê\n/cancel — hủy thao tác thêm.\nDIE nghĩa là link không khả dụng, không khẳng định bài viết bị xóa.')
        if cmd=='/cancel':
            self.pending_platform=None; self.pending_links=[]
            return await self.send(cid,'Đã hủy thao tác.')
        if cmd in LIST_PLATFORMS:
            self.pending_platform=None; self.pending_links=[]
            p=LIST_PLATFORMS[cmd]
            return await self.send_list(cid,p)
        if cmd in ADD_PLATFORMS:
            self.pending_links=[]; self.pending_platform=ADD_PLATFORMS[cmd]
            if not arg:
                return await self.add_prompt(cid,self.pending_platform)
        elif cmd.startswith('/'):
            self.pending_platform=None; self.pending_links=[]
        elif self.pending_links:
            return await self.save_pending(cid,s)
        if cmd=='/add' and not arg: return await self.add_prompt(cid)
        if cmd=='/list': return await self.send_list(cid)
        if cmd=='/stats':
            counts={r[0]:r[1] for r in self.db.execute('SELECT status,count(*) FROM post_links GROUP BY status')}
            return await self.send(cid,'Tổng: '+str(sum(counts.values()))+'\n'+'\n'.join(f'{v}: {counts.get(k,0)}' for k,v in LABELS.items())+f'\nChu kỳ: {self.interval()} giây\n'+('Tạm dừng' if self.setting('paused','0')=='1' else 'Đang theo dõi'))
        if cmd=='/history':
            rows=self.db.execute('SELECT * FROM post_events ORDER BY id DESC LIMIT 20').fetchall()
            return await self.send(cid,'\n\n'.join(f'⏰ Time: {stamp(r["at"])}\n👤 Tên: {r["note"] or "Chưa đặt tên"}\n🤝 Kèo của: {r["deal_owner"] or "Không có"}\n📝 Ghi chú: {r["remarks"] or "Không có"}\n{r["url"]}\n📊 Trạng thái: {LABELS[r["old"]]} → {LABELS[r["new"]]}' for r in rows) or 'Chưa có thay đổi.')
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
            for _,url,_ in self.extract(arg): n+=self.delete_link(url)
            self.db.commit(); return await self.send(cid,f'Đã xóa {n} link. Cú pháp: /remove https://...')
        if cmd.startswith('/') and cmd not in ADD_PLATFORMS and cmd!='/add':
            return await self.send(cid,'Lệnh không hợp lệ. Gửi /start hoặc /help.')
        links=self.extract(arg if cmd=='/add' or cmd in ADD_PLATFORMS else s)
        target=self.pending_platform
        skipped=sum(1 for x in links if target and x[0]!=target)
        if target: links=[x for x in links if x[0]==target]
        if not links:
            return await self.send(cid,'Vui lòng gửi link bài viết '+(target or 'Facebook, Instagram hoặc Threads')+' hợp lệ.'+(f' Đã bỏ qua {skipped} link khác nền tảng.' if skipped else ''))
        total=self.db.execute('SELECT count(*) FROM post_links').fetchone()[0]
        available=MAX_LINKS-total
        new_links=[x for x in links if not self.db.execute('SELECT 1 FROM post_links WHERE url=?',(x[1],)).fetchone()]
        if not new_links:
            return await self.send(cid,'Các link này đã có trong danh sách.',reply_markup=self.back_menu())
        if available<=0:
            return await self.send(cid,'Danh sách đã đủ '+str(MAX_LINKS)+' link.',reply_markup=self.back_menu())
        self.pending_links=new_links[:available]
        received=self.pending_links[0][1] if len(self.pending_links)==1 else f'{len(self.pending_links)} link bài viết'
        if len(new_links)>available:
            received+=f' (giới hạn còn {available} link)'
        return await self.note_prompt(cid,received,skipped)
    async def polling(self,users):
        offset=0
        while True:
            try:
                updates=await self.tg('getUpdates',offset=offset,timeout=25,allowed_updates=['message','callback_query'])
                for upd in updates:
                    offset=upd['update_id']+1
                    try:
                        if 'callback_query' in upd:
                            cb=upd['callback_query']
                            cid=str((cb.get('from') or {}).get('id',''))
                            worker=users.get(cid)
                            if worker:
                                await worker.handle_callback(cb)
                            else:
                                await self.tg('answerCallbackQuery',callback_query_id=cb['id'],text='Chưa được cấp quyền.')
                        else:
                            msg=upd.get('message',{})
                            chat=msg.get('chat') or {}
                            cid=str(chat.get('id',''))
                            if chat.get('type')!='private' or str((msg.get('from') or {}).get('id',''))!=cid:
                                continue
                            worker=users.get(cid)
                            if worker:
                                await worker.handle(msg)
                            elif msg.get('text','').strip().split('@')[0]=='/start':
                                await self.send(cid,'ID Telegram của bạn: '+cid+'\nBạn chưa được cấp quyền. Gửi ID này cho người quản trị bot.')
                    except Exception as exc: LOG.warning('Command: %s',type(exc).__name__)
            except Exception as exc:
                LOG.warning('Telegram polling: %s',str(exc) if isinstance(exc,RuntimeError) and str(exc).startswith('Telegram getUpdates HTTP ') else type(exc).__name__); await asyncio.sleep(5)
    async def run(self):
        # One Telegram poller, independent database and conversation state per allowed ID.
        users={self.owner:self} if self.owner else {}
        for uid in OWNER_IDS:
            if uid not in users:
                users[uid]=Monitor(uid,DB+'.user-'+uid+'.db',self.network)
        workers=list(users.values())
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as self.http:
            for worker in workers: worker.http=self.http
            while True:
                try:
                    await self.tg('getMe')
                    break
                except (aiohttp.ClientError,asyncio.TimeoutError) as exc:
                    LOG.warning('Telegram connection failed: %s; retrying',type(exc).__name__)
                    await asyncio.sleep(10)
            try:
                await self.tg('setMyCommands',commands=MENU_COMMANDS)
                LOG.info('Telegram command menu registered')
            except Exception as exc:
                LOG.warning('Telegram menu: %s',type(exc).__name__)
            for uid in users:
                try:
                    await self.tg('setMyCommands',scope={'type':'chat','chat_id':int(uid)},commands=MENU_COMMANDS)
                    await self.tg('setChatMenuButton',chat_id=int(uid),menu_button={'type':'commands'})
                except Exception as exc:
                    LOG.info('Per-chat menu not yet set: %s',type(exc).__name__)
            LOG.info('Bot connected. Authorized users: %d',len(users))
            async def serve(browser=None):
                for worker in workers: worker.browser=browser
                await asyncio.gather(self.polling(users),*(w.monitor_loop() for w in workers),*(w.outbox() for w in workers),*(w.refresh_lists() for w in workers))
            if not BROWSER_CHECK:
                await serve()
                return
            # Start Telegram immediately; browser startup must not prevent /start.
            async def browser_service():
                try:
                    from playwright.async_api import async_playwright
                    async with async_playwright() as pw:
                        executable=os.getenv('CHROMIUM_PATH') or shutil.which('chromium') or shutil.which('chromium-browser') or shutil.which('google-chrome')
                        options={'headless':True,'timeout':30000}
                        if executable: options['executable_path']=executable
                        browser=await pw.chromium.launch(**options)
                        for worker in workers: worker.browser=browser
                        LOG.info('Facebook public browser mode enabled')
                        try:
                            await asyncio.Future()
                        finally:
                            for worker in workers: worker.browser=None
                            with contextlib.suppress(Exception): await browser.close()
                except Exception as exc:
                    LOG.warning('Browser startup failed: %s; Telegram remains available',type(exc).__name__)
            await asyncio.gather(serve(),browser_service())

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+',TOKEN): raise SystemExit('Set BOT_TOKEN in environment or .env first.')
    if any(not re.fullmatch(r'[1-9][0-9]{0,19}',uid) for uid in OWNER_IDS):
        raise SystemExit('OWNER_ID and OWNER_IDS must contain positive numeric Telegram private chat IDs.')
    if EXTRA_OWNERS and not OWNER:
        raise SystemExit('Keep your original OWNER_ID when adding OWNER_IDS.')
    async def main():
        await Monitor(OWNER,DB).run()
    asyncio.run(main())
