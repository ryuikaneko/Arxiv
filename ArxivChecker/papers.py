#!/usr/bin/env python3
"""Manual arXiv inbox. Standard-library only. No AI or account connection."""
from __future__ import annotations
import argparse, contextlib, datetime as dt, json, os, re
import sqlite3, subprocess, sys, tempfile, textwrap, time, unicodedata, webbrowser
import urllib.request, urllib.error
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse
try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.7/3.8
    ZoneInfo = None

CATS=('cond-mat','quant-ph')
BASE='https://arxiv.org'
ID=r'(?:\d{4}\.\d{4,5}|[a-z][a-z.\-]*/\d{7})(?:v\d+)?'
ANCHOR=re.compile(r'/abs/('+ID+r')/?$',re.I)
ST={'new':'未読','first':'1軍','second':'2軍','read':'既読'}
OLD_READ=('candidate','skip')
UA='ArxivPersonalCUI/0.8 (personal manual reading; conservative request rate)'
MONTHS='Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
HEAD={'New submissions':'new','Cross-lists':'cross','Cross submissions':'cross','Replacements':'replace','Replacement submissions':'replace'}
SCHEMA="""
create table if not exists paper(id text primary key, title text not null, authors text not null, abstract text not null default '', pdf_ref text not null);
create table if not exists listing(day text, category text, id text, kind text, ord integer, primary key(day,category,id,kind));
create table if not exists batch(day text, category text, n integer, primary key(day,category));
create table if not exists day_decision(day text, id text, status text not null, star integer not null default 0, primary key(day,id));
create table if not exists legacy(day text, id text, credit text not null, ord integer not null, primary key(day,id));
create table if not exists cursor(day text primary key, id text not null);
"""
def date(s):
    if re.fullmatch(r'[0-9]{8}',s):s=s[:4]+'-'+s[4:6]+'-'+s[6:]
    return dt.date.fromisoformat(s).isoformat()
def ident(s):return re.sub(r'v\d+$','',s,flags=re.I)
def compact(s):return re.sub(r'\s+',' ',s).strip()
def slug(s):return s.replace('/','_')
def safeline(s):return compact(''.join(' ' if ord(c)<32 or ord(c)==127 else c for c in s))
def day_text(s):
    x=dt.date.fromisoformat(s)
    return f'{x.day} {MONTHS[x.month-1]} {x.year}'
def atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    f=tempfile.NamedTemporaryFile(prefix='.'+path.name+'.',dir=path.parent,delete=False)
    try:
        with f:f.write(data)
        os.replace(f.name,path)
    finally:
        Path(f.name).unlink(missing_ok=True)

class DatePage(HTMLParser):
    """Parse paired dt/dd records as well as listing group and count."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows=[]; self.kind=None; self.entry=None
        self.record=None; self.stack=[]; self.headlines=[]; self.text=[]
        self.in_list=False;self.in_desc=False;self.id_seen=False
    def handle_starttag(self,tag,items):
        at=dict(items); cls=set(at.get('class','').split()); field=None
        if tag=='dl' and at.get('id')=='articles':self.in_list=True
        if tag in ('h1','h3'):field=tag
        if self.in_list and tag=='dt':
            self.entry={'kind':self.kind}; self.in_desc=False;self.id_seen=False
        if self.in_list and tag=='dd':self.in_desc=True
        if self.in_list and self.entry is not None:
            if tag=='a' and not self.in_desc:
                path=urlparse(at.get('href','')).path; a=ANCHOR.fullmatch(path)
                if a and not self.id_seen:
                    self.entry['id']=ident(a[1]); self.entry['pdf_ref']=a[1];self.id_seen=True
            elif self.in_desc and 'list-title' in cls:field='title'
            elif self.in_desc and 'list-authors' in cls:field='authors'
            elif self.in_desc and ('abstract' in cls or 'list-abstract' in cls or 'mathjax' in cls and tag=='p'):
                field='abstract'
        if tag not in ('br','img','input','link','meta','hr','source','wbr','area','col','embed','param','track'):
            self.stack.append((tag,field,[]))
        if tag=='br':self.handle_data(' ')
    def handle_data(self,data):
        self.text.append(data)
        if any(k=='descriptor' for _,k,_ in self.stack):return
        for _,f,b in self.stack:
            if f:b.append(data)
    def handle_endtag(self,tag):
        k=next((i for i in range(len(self.stack)-1,-1,-1) if self.stack[i][0]==tag),None)
        if k is not None:
            for _,fld,buf in reversed(self.stack[k:]):
                if not fld:continue
                val=compact(''.join(buf))
                if fld=='h1':self.headlines.append(val)
                elif fld=='h3':
                    self.kind=next((v for z,v in HEAD.items() if val.startswith(z)),None)
                elif self.entry is not None and val:
                    val=re.sub(r'^(Title|Authors|Abstract)\s*:\s*','',val,flags=re.I)
                    self.entry[fld]=val
            del self.stack[k:]
        if self.in_list and tag=='dd':
            e=self.entry
            if not e or not e.get('id') or not e.get('title') or not e.get('kind'):raise ValueError(f'unexpected entry in Catchup HTML: {e!r}')
            self.rows.append(e)
            self.entry=None; self.in_desc=False
        if self.in_list and tag=='dl':self.in_list=False

def parse(html,day):
    p=DatePage();p.feed(html);p.close()
    date_pattern=day_text(day).lstrip('0').replace(' ','\\s+')
    full=compact(' '.join(p.text))
    counts=re.findall(r'Total of\s+([\d,]+)\s+entries',full)
    if not any(re.search(r'\b0?'+date_pattern+r'\b',h) and 'Catchup results' in h for h in p.headlines):
        raise ValueError(f'{day}: wrong day or Catchup page unavailable (not recorded as empty)')
    if counts:
        n=int(counts[0].replace(',',''))
        if any(int(z.replace(',',''))!=n for z in counts) or len(p.rows)!=n:
            raise ValueError(f'{day}: incomplete Catchup listing: {len(p.rows)}/{n}; existing DB left intact')
    elif not p.rows and not re.search(r'\b(?:no (?:updates|new submissions|entries|articles|papers)|0 (?:entries|articles))\b',full,re.I):
        raise ValueError(f'{day}: cannot confirm empty listing')
    elif p.rows:raise ValueError(f'{day}: cannot confirm complete listing')
    return p.rows

class Net:
    def __init__(self,home,offline=False):
        self.offline=offline;self.home=home;self.home.mkdir(parents=True,exist_ok=True)
        self.abs_pages={}
    def get(self,url,delay=15,limit=100*1024*1024,timeout=35):
        if self.offline:raise ValueError(f"オフラインなので取得しません: {url}")
        # Serialize even across simultaneous terminal processes running this inbox.
        import fcntl
        with open(self.home/'arxiv_request.lock','a+') as f:
            fcntl.flock(f,fcntl.LOCK_EX); f.seek(0)
            try:last=float(f.read().strip() or 0)
            except ValueError:last=0.
            time.sleep(max(0,min(delay,last+delay-time.time())))
            try:
                req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept-Encoding':'identity'})
                with urllib.request.urlopen(req,timeout=timeout) as r:
                    body=r.read(limit+1)
                    if len(body)>limit:raise ValueError('response too large')
                    return body
            finally:
                f.seek(0);f.truncate();f.write(str(time.time()));f.flush()
    def listing_path(self,day,cat):
        return self.home/'cache'/'listings'/f'{day}_{cat}.html'
    def page(self,day,cat,refresh=False):
        cache=self.listing_path(day,cat)
        if cache.is_file() and not refresh:return parse(cache.read_text(),day)
        data=self.get(f'{BASE}/catchup/{cat}/{day}?abs=True',limit=12*1024*1024)
        rows=parse(data.decode('utf-8'),day)
        atomic(cache,data)
        return rows
    def abstract(self,paper_id):
        path=self.home/'cache'/'abstracts'/f'{slug(paper_id)}.txt'
        if path.exists():return path.read_text()
        parser=AbstractHTML()
        parser.feed(self.get(f'{BASE}/abs/{paper_id}',limit=5*1024*1024).decode())
        z=compact(' '.join(parser.value))
        if not z:raise ValueError('abstract not found')
        atomic(path,z.encode());return z
    def recent(self):
        cache=self.home/'cache'/'recent.html'
        if cache.exists() and (self.offline or time.time()-cache.stat().st_mtime<900):
            return parse_recent(cache.read_text())
        if self.offline:raise ValueError('保存済みのrecent一覧がありません')
        data=self.get(f'{BASE}/list/cond-mat/recent',limit=5*1024*1024,timeout=8)
        days=parse_recent(data.decode('utf-8'))
        atomic(cache,data)
        return days
    def metadata(self,paper_id):
        if not re.fullmatch(ID,paper_id,re.I):raise ValueError('invalid arXiv identifier')
        p=MetaHTML()
        p.feed(self.abs_page(paper_id))
        if not p.title or not p.authors:raise ValueError(f'{paper_id}: タイトルまたは著者を取得できませんでした')
        return p.title,', '.join(p.authors)
    def abs_page(self,paper_id):
        if paper_id not in self.abs_pages:
            self.abs_pages[paper_id]=self.get(f'{BASE}/abs/{paper_id}',limit=5*1024*1024).decode()
        return self.abs_pages[paper_id]
    def save_pdf(self,paper_id,day):
        if not re.fullmatch(ID,paper_id,re.I):raise ValueError('invalid arXiv identifier')
        ref=paper_id
        pin=None
        if ident(ref)==ref:
            pin=self.home/'cache'/'pdf_versions'/date(day)/(slug(ref)+'.txt')
            candidate=pin.read_text().strip() if pin.is_file() else ''
            if not re.fullmatch(re.escape(ref)+r'v[1-9]\d*',candidate):
                history=SubmissionHistory()
                # Versionless links mean the latest version at first successful export for this date.
                history.feed(self.abs_page(ref));history.close()
                version=history.latest()
                if version is None:raise ValueError(f'{ref}: arXivの版番号を確認できませんでした')
                candidate=f'{ref}v{version}'
            ref=candidate
        name=slug(ref)+'.pdf'
        cached=self.home/'cache'/'pdf'/name
        saved=self.home/'pdf'/name
        if saved.is_file():
            with saved.open('rb') as old:
                if old.read(5)!=b'%PDF-':
                    raise ValueError(f'{saved}: 既存ファイルがPDFではないので上書きしません')
        else:
            data=cached.read_bytes() if cached.is_file() else b''
            if not data.startswith(b'%PDF-'):data=self.get(f'{BASE}/pdf/{ref}')
            if not data.startswith(b'%PDF-'):raise ValueError('download is not a PDF')
            atomic(saved,data)
        if pin is not None and candidate != (pin.read_text().strip() if pin.is_file() else ''):
            atomic(pin,(ref+'\n').encode('ascii'))
        return saved

class SubmissionHistory(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth=0
        self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag=='div' and (self.depth or 'submission-history' in dict(attrs).get('class','').split()):
            self.depth+=1
    def handle_endtag(self,tag):
        if tag=='div' and self.depth:self.depth-=1
    def handle_data(self,data):
        if self.depth:self.parts.append(data)
    def latest(self):
        refs=re.findall(r'\[v([1-9]\d*)\]\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),',
                        ' '.join(self.parts))
        return max((int(a) for a in refs),default=None)

class MetaHTML(HTMLParser):
    def __init__(self):
        super().__init__();self.title='';self.authors=[]
    def handle_starttag(self,tag,attrs):
        if tag!='meta':return
        a=dict(attrs)
        if a.get('name')=='citation_title':self.title=a.get('content','')
        if a.get('name')=='citation_author' and a.get('content'):self.authors.append(a['content'])

def parse_recent(html):
    class Text(HTMLParser):
        def handle_data(self,data):parts.append(data)
    parts=[];Text().feed(html)
    body=' '.join(parts)
    rx=r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s+(\d{1,2})\s+('+'|'.join(MONTHS)+r')\s+(\d{4})\b'
    days={dt.date(int(y),MONTHS.index(m)+1,int(d)).isoformat() for d,m,y in re.findall(rx,body)}
    if not days:raise ValueError('arXivのrecent一覧から公開日を確認できませんでした')
    return sorted(days,reverse=True)

class AbstractHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.value=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='meta' and a.get('name','').lower() in ('description','dc.description') and a.get('content'):
            s=re.sub(r'^arXiv:\S+\s*(?:v\d+)?\s*(?:Announce Type:.*?Abstract:\s*)?','',a['content'],flags=re.I|re.S)
            if s and not self.value:self.value.append(s)

def open_db(home):
    home.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(home/'papers.sqlite3',timeout=10);c.row_factory=sqlite3.Row;c.executescript(SCHEMA)
    return c

def ingest(c,day,lists):
    # All source pages have been fetched and validated at this point.
    with c:
        for cat,rr in lists.items():
            c.execute('delete from listing where day=? and category=?',(day,cat))
            for i,z in enumerate(rr):
                p=z['id']
                c.execute("""insert into paper values(?,?,?,?,?) on conflict(id) do update set
                     title=excluded.title, authors=excluded.authors,
                     abstract=case when excluded.abstract<>'' then excluded.abstract else paper.abstract end,
                     pdf_ref=excluded.pdf_ref""",(p,z['title'],z.get('authors',''),z.get('abstract',''),z.get('pdf_ref',p)))
                c.execute('insert or ignore into listing values(?,?,?,?,?)',(day,cat,p,z['kind'],i))
            c.execute('insert or replace into batch values(?,?,?)',(day,cat,len(rr)))

def listings(c,day,replace=False):
    return c.execute("""with eligible as (
          select l.id,l.category,l.kind,(case l.category when 'cond-mat' then 0 else 100000 end)+l.ord ord
          from listing l where l.day=? and (? or l.kind<>'replace')
          union all
          select g.id, 'import', 'saved',200000+g.ord from legacy g where g.day=?
          and not exists(select 1 from listing l where l.day=g.day and l.id=g.id
                         and (? or l.kind<>'replace'))
        )
        select p.*,case when p.title='' then coalesce(g.credit,'') else p.title end display_title,
          case when d.status in ('candidate','skip') then 'read' else coalesce(d.status,'new') end status,group_concat(distinct e.category) cats,group_concat(distinct e.kind) kinds
        from eligible e join paper p on p.id=e.id left join day_decision d on d.id=e.id and d.day=?
        left join legacy g on g.id=e.id and g.day=? group by p.id order by min(e.ord),p.id""",
        (day,int(replace),day,int(replace),day,day)).fetchall()

REVIEW_HELP = (
    'j/Enter 次（未読は既読に）｜k 前｜s/l 2軍｜x 既読｜m 未読に戻す｜q 終了',
    'v 全件 ↔ 1軍・2軍｜1 / 2 一軍・二軍に仕分け直す',
    '/ 検索｜L 周辺一覧｜a アブスト｜p ブラウザでPDFを開く',
    'I 月別ファイルを読み込み｜E 表示日の書き出し｜d 手元の日付を開く',
    '? このヘルプを表示',
)

def review_help():
    print('\n'.join(REVIEW_HELP),flush=True)

def standard_review(c, net, day, replace, plain=False, root=Path('.')):
    """Review one paper at the top of the normal terminal screen."""
    import os, shutil
    mode='all'; query=''; modes={'all':'全件','ranked':'1軍・2軍'}
    use_keys=not plain and sys.stdin.isatty() and sys.stdout.isatty()
    use_screen=use_keys and os.environ.get('TERM','') not in ('','dumb')
    use_color=use_screen and 'NO_COLOR' not in os.environ
    last_view=None
    show_full=False
    def open_day(d):
        saved=c.execute('select id from cursor where day=?',(d,)).fetchone()
        print(f'\n下書き | {d} arXiv / {len(listings(c,d,replace))}件',flush=True)
        return saved[0] if saved else None
    current=open_day(day)
    if not use_screen:
        review_help()
        print(f'絞込: {modes[mode]}',flush=True)
    if not use_keys:print('コマンドを入力して Enter を押します。',flush=True)
    def get():
        if not use_keys:
            try:return input('> ').strip()
            except EOFError:return 'q'
        import termios, tty
        fd=sys.stdin.fileno()
        old=termios.tcgetattr(fd)
        print('> ',end='',flush=True)
        try:
            tty.setcbreak(fd)
            raw=os.read(fd,1)
        finally:termios.tcsetattr(fd,termios.TCSADRAIN,old)
        key=raw.decode('ascii','ignore') if raw else 'q'
        print(key if key.isprintable() and key not in ('\r','\n') else '',flush=True)
        return key.strip()
    def show_row(r,i,n,viewport,full=False):
        w=max(16,min(viewport.columns,130))
        lines=[]
        for k in ('display_title','authors'):
            t=safeline(r[k]) if r[k] else ''
            lines.extend(textwrap.wrap(t,width=w))
        abstract=safeline(r['abstract']) if r['abstract'] else 'アブストなし。a で取得。'
        abstract_lines=textwrap.wrap(abstract,width=w)
        if use_screen:
            print('\x1b[H\x1b[2J',end='')
        else:
            print()
        print(f'[{i+1}/{n}] {r["id"]}  {r["cats"]} / {r["kinds"]}  {ST[r["status"]]}')
        for line in lines:
            print(f'\x1b[1;33m{line}\x1b[0m' if use_color else line)
        if use_screen:
            print()
            room=max(1,viewport.lines-len(lines)-6)
            if not full and len(abstract_lines)>room:
                abstract_lines=abstract_lines[:max(0,room-1)]+['… a: アブスト全文']
        print('\n'.join(abstract_lines))
        if use_screen:
            print(f'\n{day} ｜ 絞込: {modes[mode]} ｜ ? ヘルプ')
        sys.stdout.flush()
    while True:
        allrows=listings(c,day,replace)
        rows=[r for r in allrows if (mode=='all' or r['status'] in ('first','second'))
              and all(word.lower() in ' '.join(r[k] for k in ('id','display_title','authors','abstract')).lower() for word in query.split())]
        i=next((k for k,r in enumerate(rows) if r['id']==current),0)
        r=rows[i] if rows else None
        if r:
            current=r['id']
            with c:c.execute('insert or replace into cursor values(?,?)',(day,current))
        viewport=shutil.get_terminal_size((100,30))
        view=(day,mode,query,i,len(rows),tuple(r) if r else None,viewport)
        if not use_screen or view!=last_view or show_full:
            if r:
                show_row(r,i,len(rows),viewport,show_full)
            else:
                if use_screen:print('\x1b[H\x1b[2J',end='')
                print(f'対象なし（{modes[mode]}、検索 {query!r}）。v または / で戻れます。',flush=True)
            last_view=view
            show_full=False
        key=get()
        if key=='q':return
        if key=='?':
            review_help()
            continue
        if key=='v':
            mode='ranked' if mode=='all' else 'all'
            print(f'絞込: {modes[mode]}',flush=True);continue
        if key=='/':
            try:query=input('検索語（空で解除）: ').strip()
            except EOFError:return
            continue
        if key in ('I','E','d'):
            try:
                if key=='I':
                    default=monthly_path(root,day)
                    name=prompt(f'月別ファイル [{default}]（空で既定、q で戻る）: ','q')
                    if name=='q':continue
                    path=Path(name).expanduser() if name else default
                    if not path.is_file():raise ValueError(f'ファイルが見つかりません: {path}')
                    choice=prompt('仕分け [Enter: 下書きを優先 / r: ファイル内の仕分けを優先 / q: 中止]: ','q')
                    if choice not in ('','r'):continue
                    counts=import_month(c,path,choice=='r')
                    print(f'読み込み: {len(counts)}日 / {sum(n for _,n in counts)}件（一覧の取得なし）')
                    available=[d for d,n in counts if n]
                    if available and day not in available:
                        day=max(available);current=open_day(day);query=''
                elif key=='E':
                    path=monthly_path(root,day)
                    choice=prompt(f'{path} の {day} [y: テキスト / p: テキスト＋1軍PDF / Enter: 中止]: ')
                    if choice in ('y','p'):
                        export_month(c,net,root,day,save=choice=='p')
                else:
                    name=prompt('開く日付 YYYY-MM-DD または YYYYMMDD（空で戻る）: ')
                    if not name:continue
                    selected=date(name)
                    restore_cached_listings(c,net.home,selected)
                    sync_day(c,root,selected)
                    if not listings(c,selected,replace):
                        raise ValueError(f'{selected}: 手元に表示できる論文がありません（通信なし）')
                    day=selected;current=open_day(day);query=''
            except (OSError,ValueError,sqlite3.Error) as e:
                print(f'ERROR: {e}',file=sys.stderr)
            continue
        if not r:continue
        if key=='L':
            for k,row in enumerate(rows[max(0,i-4):i+6],max(0,i-4)):
                print(f'{" > " if k==i else "   "}{k+1:3} {row["id"]} [{ST[row["status"]]}] {row["display_title"]}')
            continue
        if key in ('p','a'):
            try:
                if key=='a':
                    ab=r['abstract'] or net.abstract(current)
                    with c:c.execute('update paper set abstract=? where id=?',(ab,current))
                    show_full=True
                else:
                    preview_pdf(r['pdf_ref'])
            except (OSError,ValueError) as e:print(f'ERROR: {e}',file=sys.stderr)
            continue
        status=r['status']
        action={'s':'second','l':'second','x':'read','m':'new',
                '1':'first','2':'second','0':'new'}
        advance=key in ('','j','n','s','l','x','1','2')
        nex=action.get(key,'read' if advance and status=='new' else status)
        if nex!=status:
            set_status(c,day,current,nex)
            print(f'{r["id"]}: {ST[nex]}',flush=True)
        if advance or (mode=='ranked' and nex not in ('first','second')):
            if i+1<len(rows):current=rows[i+1]['id']
            elif mode=='ranked' and nex not in ('first','second') and i>0:
                current=rows[i-1]['id']
        if key=='k' and i>0:current=rows[i-1]['id']


HEADER=re.compile(r'^[ \t]*(\d{8})[ \t]*$')
ITEM=re.compile(r'^\s*(\*\s+)?https?://(?:www\.)?arxiv\.org/abs/('+ID+r')/?(?:\s+#\s*(.*?))?\s*$',re.I)
SMART=str.maketrans({'’':"'",'‘':"'",'“':'"','”':'"','–':'-','—':'-','−':'-','…':'...','×':'x','ı':'i','ø':'o','Ø':'O','Ł':'L','ł':'l','ß':'ss','Æ':'AE','æ':'ae','œ':'oe','Œ':'OE'})

def ascii_line(s):
    s=unicodedata.normalize('NFKD',safeline(s).translate(SMART))
    s=''.join(x for x in s if not unicodedata.combining(x))
    return s.encode('ascii','backslashreplace').decode('ascii')

def monthly_path(root,day):
    return root/('MyTodaysArxiv_'+day[:7].replace('-','')+'.txt')

def text_lines(path):
    if not path.exists():return []
    return path.read_bytes().decode('utf-8').splitlines(keepends=True)

def sections(lines):
    found=[]
    for i,line in enumerate(lines):
        m=HEADER.fullmatch(line.rstrip('\r\n').lstrip('\ufeff') if i==0 else line.rstrip('\r\n'))
        if m:
            try:d=date(m[1])
            except ValueError:continue
            found.append((d,i))
    return [(d,i,found[j+1][1] if j+1<len(found) else len(lines)) for j,(d,i) in enumerate(found)]

def read_item(line):
    m=ITEM.fullmatch(line.rstrip('\r\n'))
    if not m:return None
    return ('first' if m[1] else 'second',ident(m[2]),m[2],m[3] or '')

def import_section(c,day,lines,start,end,override=False):
    count=0;seen=set()
    for j,line in enumerate(lines[start+1:end]):
        row=read_item(line)
        if not row:continue
        tier,aid,ref,credit=row
        if aid in seen:continue
        seen.add(aid)
        c.execute('insert or ignore into paper values(?,?,?,?,?)',(aid,'','','',ref))
        c.execute('insert or replace into legacy values(?,?,?,?)',(day,aid,credit,j))
        verb='replace' if override else 'ignore'
        c.execute(f'insert or {verb} into day_decision values(?,?,?,?)',(day,aid,tier,int(tier=='first')))
        count+=1
    return count

def import_month(c,path,override=False):
    lines=text_lines(path)
    ss=sections(lines)
    if not ss:raise ValueError(f'{path}: 日付見出しがありません')
    if len(ss)!=len({s[0] for s in ss}):raise ValueError('日付見出しが重複しています')
    with c:return [(d,import_section(c,d,lines,x,y,override)) for d,x,y in ss]

def sync_day(c,root,day):
    f=monthly_path(root,day); lines=text_lines(f)
    matching=[(a,b) for d,a,b in sections(lines) if d==day]
    if len(matching)>1:raise ValueError(f'{f.name}: 同じ日付が複数あるので自動更新しません: {day}')
    if not matching:return 0
    with c:return import_section(c,day,lines,*matching[0])

def set_status(c,day,aid,status):
    if status in OLD_READ:status='read'
    if status not in ST:raise ValueError('invalid status')
    with c:c.execute('insert or replace into day_decision values(?,?,?,?)',(day,aid,status,int(status=='first')))

def complete(c,day):
    return {r[0] for r in c.execute('select category from batch where day=?',(day,))}>=set(CATS)

def restore_cached_listings(c,home,day):
    """Read only local HTML for categories not yet recorded in SQLite."""
    have={r[0] for r in c.execute('select category from batch where day=?',(day,))}
    net=Net(home,offline=True)
    cached={cat:net.page(day,cat) for cat in CATS
            if cat not in have and net.listing_path(day,cat).is_file()}
    if cached:
        ingest(c,day,cached)
        print(f'{day}: 保存済みHTMLを読み込み（{", ".join(cached)}、通信なし）。')
    return bool(have or cached)


def fetch(c,net,day,refresh=False):
    if complete(c,day) and not refresh:
        print(f'{day}: 保存済み一覧を使用（fetchなし）');return
    missing=set(CATS) if refresh else set(CATS)-{r[0] for r in c.execute('select category from batch where day=?',(day,))}
    rr={cat:net.page(day,cat,refresh) for cat in CATS if cat in missing}
    ingest(c,day,rr)
    print(f'{day}: 新規・分類追加 {len(listings(c,day))}件、改訂込み {len(listings(c,day,True))}件')

def preview_pdf(aid):
    if not re.fullmatch(ID,aid,re.I):raise ValueError('invalid arXiv identifier')
    url=f'{BASE}/pdf/{aid}'
    print(url,flush=True)
    if sys.platform=='darwin':subprocess.run(['open',url],check=False)
    else:webbrowser.open(url)

def today_jst():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()

def cached_listing_days(home):
    days=set()
    for html in (home/'cache'/'listings').glob('*.html'):
        if not html.is_file():continue
        m=re.fullmatch(r'(\d{4}-\d{2}-\d{2})_(cond-mat|quant-ph)\.html',html.name)
        if m:
            try:days.add(date(m[1]))
            except ValueError:continue
    return sorted(days,reverse=True)

def tentative_ny_day():
    # Used only to propose an unconfirmed weekday when no data source can
    # provide a date. Older Pythons can use fixed UTC-5 to make that guess.
    tz=dt.timezone(dt.timedelta(hours=-5))
    if ZoneInfo is not None:
        try:tz=ZoneInfo('America/New_York')
        except KeyError:pass  # timezone database unavailable
    return dt.datetime.now(tz).date()

def preferred_day(c,net,root):
    today=today_jst()
    try:
        online=[d for d in net.recent() if d<=today]
        if online:return online[0],'arXiv recent'
    except (ValueError,OSError) as e:
        if not net.offline:print(f'最新日を照会できませんでした: {e}',file=sys.stderr)
    local=[r[0] for r in c.execute('select day from batch union select day from legacy') if r[0]<=today]
    local.extend(d for d in cached_listing_days(net.home) if d<=today)
    for f in sorted(root.glob('MyTodaysArxiv_*.txt'),reverse=True)[:2]:
        local.extend(x[0] for x in sections(text_lines(f)) if x[0]<=today)
    if local:return max(local),'手元の最新日'
    d=tentative_ny_day()
    while d.weekday()>=5:d-=dt.timedelta(days=1)
    return d.isoformat(),'平日を仮表示、公開日は未確認'

def prompt(s,default=''):
    try:return input(s).strip()
    except EOFError:return default

def edit_month(lines,day,picks):
    """Replace only recognized arXiv lines in one day; preserve other bytes."""
    ss=sections(lines)
    same=[(a,b) for d,a,b in ss if d==day]
    if len(same)>1:raise ValueError(f'{day}: 日付見出しが重複しています。ファイルは変更していません。')
    if lines and not ss and any(z.strip() for z in lines):
        raise ValueError('月別ファイルに日付見出しがないので上書きしません')
    nl='\r\n' if any(z.endswith('\r\n') for z in lines[:50]) else '\n'
    if not same:
        if not picks: return lines
        # The supplied archives are newest first, but existing blocks never move.
        pos=next((a for d,a,b in ss if d<day),len(lines))
        before=lines[:pos];after=lines[pos:]
        bom=''
        if not before and after and after[0].startswith('\ufeff'):
            bom='\ufeff';after=[after[0][1:]]+after[1:]
        if before and not before[-1].endswith(('\n','\r')):before=before[:-1]+[before[-1]+nl]
        sep=[] if not before or not before[-1].strip() else [nl]
        return before+sep+[bom+day.replace('-','')+nl,nl]+[z+nl for z in picks.values()]+([nl] if after else [])+after
    a,b=same[0]
    current=lines[a+1:b]
    ar=[j for j,z in enumerate(current) if read_item(z)]
    last=ar[-1] if ar else -1; seen={}; block=[]
    where=None
    for j,line in enumerate(current):
        old=read_item(line)
        if not old:
            block.append(line)
        elif old[1] in picks:
            new=picks[old[1]]
            if old[1] in seen:
                # Preserve even inconsistent duplicates unless this ID was edited.
                if seen[old[1]]:block.append(line)
            elif old==read_item(new):
                block.append(line);seen[old[1]]=True
            else:
                block.append(new+(nl if line.endswith(('\n','\r')) else ''))
                seen[old[1]]=False
        if j==last:where=len(block)
    missing=[z+nl for aid,z in picks.items() if aid not in seen]
    if missing:
        if where is None:
            where=next((j for j,l in enumerate(block) if l.strip()),len(block))
            if where==0 and (not block or block[0].strip()):missing=[nl]+missing
            if where<len(block) and block[where].strip():missing+= [nl]
        if where and not block[where-1].endswith(('\n','\r')):block[where-1]+=nl
        block[where:where]=missing
    before=lines[:a+1]
    if block and not before[-1].endswith(('\n','\r')):before[-1]+=nl
    return before+block+lines[b:]

def export_month(c,net,root,day,save=True,dry=False):
    # Read the current archive under a lock; other dates and APS entries are not reserialized.
    import fcntl
    target=monthly_path(root,day)
    if dry:
        # A dry run does not create a directory or a lock file.
        lockctx=contextlib.nullcontext(None)
    else:
        root.mkdir(parents=True,exist_ok=True)
        lockctx=open(root/('.'+target.name+'.lock'),'a+')
    with lockctx as fp:
        if fp is not None:fcntl.flock(fp,fcntl.LOCK_EX)
        sync_day(c,root,day)
        rows=c.execute("""select p.*,d.status,coalesce(l.credit,'') credit
         from day_decision d join paper p on p.id=d.id
         left join legacy l on l.day=d.day and l.id=d.id where d.day=? and d.status in ('first','second')
         order by coalesce((select min((case category when 'cond-mat' then 0 else 100000 end)+ord)
         from listing ll where ll.id=d.id and ll.day=d.day),200000+coalesce(l.ord,10000)), d.id""",(day,)).fetchall()
        current=text_lines(target)
        if not rows and not any(d==day for d,_,_ in sections(current)) and not complete(c,day):
            raise ValueError(f'{day}: 下書きも保存済みの一覧もありません')
        old={}
        for d,a,b in sections(current):
            if d==day:
                for line in current[a+1:b]:
                    x=read_item(line)
                    if x and x[1] not in old:old[x[1]]=x
        picks={};first=[]
        for z in rows:
            aid=z['id'];previous=old.get(aid)
            url=f'{BASE}/abs/{(previous[2] if previous else aid)}'
            if z['status']=='first':
                credit=(previous[3] if previous and previous[0]=='first' else '') or z['credit']
                if not credit:
                    title,authors=z['title'],z['authors']
                    if not title or not authors:
                        if dry:raise ValueError(f'{aid}: タイトル・著者が未取得のため、dry-runでは取得しません')
                        title,authors=net.metadata(aid)
                        with c:c.execute('update paper set title=?, authors=? where id=?',(title,authors,aid))
                    credit=ascii_line(title+', '+authors)
                picks[aid]=f'* {url} # {credit}'
                first.append(previous[2] if previous and re.search(r'v\d+$',previous[2]) else z['pdf_ref'])
            else:picks[aid]=url
        updated=edit_month(current,day,picks)
        if dry:
            print(f'書き出し先（プレビューのみ）: {target}')
            print(day.replace('-',''))
            print('\n'.join(picks.values()))
        elif updated!=current:
            if target.exists():atomic(target.with_name(target.name+'.bak'),''.join(current).encode('utf-8'))
            atomic(target,''.join(updated).encode('utf-8'))
    failures=[]
    if save and not dry:
        for aid in first:
            try:print('PDF:',net.save_pdf(aid,day))
            except (OSError,ValueError) as e:failures.append((aid,str(e)))
    print(f'{day}: 1軍 {len(first)}件 / 2軍 {len(rows)-len(first)}件 → {target}')
    if failures:
        for aid,e in failures:print(f'PDF未保存 {aid}: {e}',file=sys.stderr)
        print('月別テキストは書き出し済み。exportを再実行すると未保存PDFを再試行します。',file=sys.stderr)
    return int(bool(failures))

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--home',default=os.environ.get('PAPERS_HOME',str(Path.cwd()/'pilot-inbox')))
    p.add_argument('--out',type=Path,default=Path(os.environ.get('PAPERS_EXPORT_DIR','.')))
    p.add_argument('--date',type=date,default=None)
    p.add_argument('--plain',action='store_true')
    p.add_argument('--offline',action='store_true')
    p.add_argument('--latest',action='store_true',help='保存済みHTMLを優先せず、arXivの最新公開日を照会')
    p.add_argument('--include-replacements',action='store_true')
    sub=p.add_subparsers(dest='cmd')
    for name in ('draft','review','fetch','status','export','mark','pdf','import-month','seed-demo','compare'):
        q=sub.add_parser(name)
        for field,kind in [('--out',Path),('--date',date)]:
            q.add_argument(field,type=kind,default=argparse.SUPPRESS)
        for field in ('--offline','--plain','--include-replacements','--latest'):
            q.add_argument(field,action='store_true',default=argparse.SUPPRESS)
        q.add_argument('--new-only',dest='include_replacements',action='store_false',default=argparse.SUPPRESS,help=argparse.SUPPRESS)
        if name=='fetch':q.add_argument('--refresh',action='store_true')
        if name=='export':
            q.add_argument('--no-pdf',action='store_true')
            q.add_argument('--pdf',action='store_true',help=argparse.SUPPRESS)
            q.add_argument('--dry-run','--draft',dest='dry',action='store_true')
        if name=='mark':q.add_argument('id');q.add_argument('status',choices=(*ST,*OLD_READ))
        if name=='pdf':q.add_argument('id')
        if name=='import-month':
            q.add_argument('file',type=Path)
            q.add_argument('--replace-decisions',action='store_true')
        if name=='seed-demo':q.add_argument('--file',type=Path,default=Path(__file__).with_name('demo.json.gz'))
        if name=='compare':q.add_argument('old_first',type=Path)
    a=p.parse_args(argv)
    home=Path(a.home).expanduser().resolve()
    root=a.out.expanduser().resolve()
    if a.cmd=='pdf':
        preview_pdf(a.id);return 0
    c=open_db(home);net=Net(home,a.offline)
    if a.cmd=='seed-demo':
        import gzip
        d=json.loads(gzip.decompress(a.file.read_bytes()))
        for day,lists in d.items():ingest(c,day,lists);print(day,len(listings(c,day,True)))
        return 0
    if a.cmd=='import-month':
        for d,n in import_month(c,a.file,a.replace_decisions):print(d,n)
        return 0
    day=a.date; already_yes=False
    if a.cmd in (None,'draft','review'):
        if day is None and not a.latest:
            today=today_jst()
            local=next((d for d in cached_listing_days(home) if d<=today),None)
            if local:
                day=local
                print(f'{day}: 手元の最新HTMLの日付を開きます（別の日は --date、新着確認は --latest）。')
        if day is None:
            default,source=preferred_day(c,net,root)
            u=prompt(f'公開日 [{default} / {source}]（Enterまたは y で採用、YYYY-MM-DD で変更、q で終了）: ','q')
            if u.lower() in ('q','n'):return 0
            day=default if u.lower() in ('','y') else date(u)
            already_yes=u.lower()=='y'
        cached_or_saved=restore_cached_listings(c,home,day)
        old=sync_day(c,root,day)
        if not cached_or_saved and not old and not c.execute('select 1 from listing where day=? union select 1 from legacy where day=?',(day,day)).fetchone():
            if a.offline:print(f'{day}: 保存済みの一覧はありません。');return 1
            if not already_yes and prompt(f'{day} をarXivから取得しますか？ [y/N] ').lower() not in ('y','yes'):return 0
            fetch(c,net,day)
        else:print(f'{day}: 手元のデータを使用。通しの一覧が必要なら fetch を明示してください。' if not complete(c,day) else f'{day}: 保存済み一覧を使用（fetchなし）。')
        standard_review(c,net,day,a.include_replacements,a.plain,root)
        return 0
    if day is None:p.error(f'{a.cmd} には --date YYYY-MM-DD が必要です')
    if a.cmd=='fetch':
        fetch(c,net,day,a.refresh);return 0
    sync_day(c,root,day)
    if a.cmd=='export':return export_month(c,net,root,day,not a.no_pdf,a.dry)
    rs=listings(c,day,a.include_replacements)
    if a.cmd=='status':
        print(day,f'対象 {len(rs)}件',*(f'{label}={sum(r["status"]==k for r in rs)}' for k,label in ST.items()))
    elif a.cmd=='mark':
        aid=ident(a.id)
        if not re.fullmatch(ID,aid,re.I) or not c.execute('select 1 from listing where day=? and id=? union select 1 from legacy where day=? and id=?',(day,aid,day,aid)).fetchone():
            raise ValueError(f'{aid}: {day} の一覧にはありません')
        set_status(c,day,aid,a.status)
    elif a.cmd=='compare':
        lines=text_lines(a.old_first); old=set()
        for d,i,j in sections(lines):
            if d==day:
                old.update(z[1] for z in map(read_item,lines[i+1:j]) if z and z[0]=='first')
        now={r['id'] for r in rs if r['status']=='first'}
        for name,v in [('共通',old&now),('比較ファイルのみ',old-now),('下書きのみ',now-old)]:print(name,len(v),' '.join(sorted(v)))
    return 0

if __name__=='__main__':
    try:raise SystemExit(main())
    except KeyboardInterrupt:
        print('\n中断しました。確定済みの仕分けはSQLiteに残っています。',file=sys.stderr)
        raise SystemExit(130)
    except (ValueError,OSError,sqlite3.Error) as e:
        print(f'ERROR: {e}',file=sys.stderr)
        raise SystemExit(1)
