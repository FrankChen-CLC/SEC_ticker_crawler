"""One persisted request budget across local processes. No proxy rotation.

SEC HTTPS; optional official taxonomy publisher paths share the same gate.
Every redirect/retry consumes a slot. Cooldowns survive restart.
Do not hold an application DB transaction during HTTP. This gate covers only
this independent project, not older collectors sharing the same exit address.
"""
import email.utils
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urljoin,urlparse,unquote
import requests
from .common import utcnow

ALLOWED_HOSTS={"www.sec.gov","sec.gov","data.sec.gov","files.sec.gov","xbrl.sec.gov"}
TAXONOMY_PATHS={'xbrl.fasb.org':('/us-gaap/','/srt/'),
 'www.ifrs.org':('/content/dam/ifrs/standards/taxonomy/',),'xbrl.ifrs.org':('/taxonomy/',),
 'www.xbrl.org':('/2003/','/2005/','/2006/','/2020/','/2023/','/dtr/','/lrr/'),
 'www.w3.org':('/2001/xml.xsd','/2001/XMLSchema.xsd','/2001/XMLSchema-instance.xsd')}


class DeferredRequest(RuntimeError):
    def __init__(self,reason,until):
        super().__init__(reason);self.until=until


def validate_url(url,taxonomy_publishers=False):
    p=urlparse(url)
    taxonomy_path=unquote(p.path)
    safe_taxonomy_path='\\' not in taxonomy_path and not any(part in {'.','..'} for part in taxonomy_path.split('/'))
    allowed=p.hostname in ALLOWED_HOSTS or taxonomy_publishers and safe_taxonomy_path and any(taxonomy_path==v or v.endswith('/') and taxonomy_path.startswith(v) for v in TAXONOMY_PATHS.get(p.hostname,()))
    if p.scheme!="https" or not allowed or p.port not in (None,443) or p.username or p.password:
        raise ValueError("Only official SEC HTTPS endpoints permitted")
    return url


class Client:
    def __init__(self,state_path,user_agent,rate=1.0,timeout=(15,60),taxonomy_publishers=False):
        if not 0<rate<=2:raise ValueError("Shared local request limit must be >0 and <=2/sec")
        if "@" not in user_agent:raise ValueError("SEC User-Agent must include research contact email")
        self.path=Path(state_path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(str(self.path),timeout=30)
        self.db.executescript("CREATE TABLE IF NOT EXISTS gate(key TEXT PRIMARY KEY,value REAL NOT NULL); CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY,url TEXT,at TEXT,status INTEGER,bytes INTEGER,error TEXT);")
        self.rate=rate;self.timeout=timeout
        self.taxonomy_publishers=taxonomy_publishers
        self.session=requests.Session();self.session.trust_env=False
        self.session.headers.update({"User-Agent":user_agent,"Accept-Encoding":"gzip, deflate"})

    def validate_url(self,url):return validate_url(url,self.taxonomy_publishers)

    def _slot(self):
        now=time.time()
        try:
            self.db.execute("BEGIN IMMEDIATE")
            state=dict(self.db.execute("SELECT key,value FROM gate"))
            cooldown=state.get("cooldown",0)
            if cooldown>now:
                self.db.rollback();raise DeferredRequest("SEC cooldown active",cooldown)
            at=max(now,state.get("next",0))
            if at-now>60:
                self.db.rollback();raise DeferredRequest("Request budget reserved",at)
            # Slowest configured pace persists, so a faster worker cannot defeat it.
            gap=max(1/self.rate,state.get("min_gap",0))
            self.db.execute("INSERT OR REPLACE INTO gate VALUES('min_gap',?)",(gap,))
            self.db.execute("INSERT OR REPLACE INTO gate VALUES('next',?)",(at+gap,));self.db.commit()
        except Exception:
            if self.db.in_transaction:self.db.rollback()
            raise
        if at>now:time.sleep(at-now)

    def _cooldown(self,response):
        delay=600
        retry=response.headers.get("Retry-After","")
        try:delay=max(delay,float(retry))
        except ValueError:
            try:delay=max(delay,email.utils.parsedate_to_datetime(retry).timestamp()-time.time())
            except (ValueError,TypeError,OverflowError):pass
        until=time.time()+delay
        with self.db:self.db.execute("INSERT OR REPLACE INTO gate VALUES('cooldown',?)",(until,))
        return until

    def get(self,url,max_bytes=64*1024*1024,sink=None,headers=None,on_headers=None,allowed_statuses=None):
        self.validate_url(url)
        if max_bytes<=0:raise ValueError('Positive response byte budget required')
        for attempt in range(4):
            try:
                current=url
                for redirect in range(6):
                    self.validate_url(current);self._slot()
                    at=utcnow()
                    r=self.session.get(current,headers=headers,timeout=self.timeout,allow_redirects=False,stream=True)
                    with self.db:request_id=self.db.execute("INSERT INTO requests(url,at,status) VALUES(?,?,?)",(current,at,r.status_code)).lastrowid
                    if r.status_code in (301,302,303,307,308):
                        target=urljoin(current,r.headers.get("Location",""));r.close();self.validate_url(target);current=target;continue
                    if r.status_code in (403,429):
                        until=self._cooldown(r);r.close();raise DeferredRequest("SEC refused/rate-limited request",until)
                    try:
                        if on_headers:on_headers(r)
                    except Exception:
                        r.close();raise
                    if r.status_code in (allowed_statuses or ()):
                        meta={'body':None,'bytes':0,'headers':dict(r.headers),'url':current,'status':r.status_code}
                        r.close();return meta
                    try:r.raise_for_status()
                    except requests.RequestException:
                        r.close();raise
                    size=0;chunks=[]
                    try:
                        for chunk in r.iter_content(1024*1024):
                            size+=len(chunk)
                            if size>max_bytes:raise ValueError("Response exceeds explicit byte budget")
                            if sink:sink.write(chunk)
                            else:chunks.append(chunk)
                        with self.db:self.db.execute("UPDATE requests SET bytes=? WHERE id=?",(size,request_id))
                        return {"body":b"".join(chunks) if sink is None else None,"bytes":size,"headers":dict(r.headers),"url":current,"status":r.status_code}
                    finally:r.close()
                raise ValueError("Too many redirects")
            except requests.RequestException as exc:
                with self.db:self.db.execute("INSERT INTO requests(url,at,error) VALUES(?,?,?)",(url,utcnow(),str(exc)))
                # Streaming into a sink is never replayed/appended after partial failure.
                if sink is not None or attempt==3 or (getattr(exc,"response",None) is not None and exc.response.status_code<500):raise
                time.sleep(2**attempt)
        raise RuntimeError("Unreachable")
