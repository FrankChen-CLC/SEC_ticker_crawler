"""Purpose-specific 345 ZIP projection. Does not claim full ownership coverage."""
import hashlib
import json
import re
import time
import zipfile
from pathlib import Path
from datetime import datetime
from .common import accession,boolean,cik,digest,dumps,utcnow
from .bulk import file_sha,download
from .space import require_space
from .trading_plans import RULE,reference

VERSION='plan-bulk-v1'
TABLES={'SUBMISSION.tsv','REPORTINGOWNER.tsv','FOOTNOTES.tsv','NONDERIV_TRANS.tsv','DERIV_TRANS.tsv'}
SCHEMA='''
CREATE TABLE IF NOT EXISTS pb_packages(sha256 TEXT PRIMARY KEY,uri TEXT NOT NULL,bytes INTEGER NOT NULL,parser TEXT NOT NULL,imported_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pb_members(package_sha256 TEXT NOT NULL REFERENCES pb_packages(sha256),name TEXT NOT NULL,
 sha256 TEXT NOT NULL,columns_json TEXT NOT NULL,rows_scanned INTEGER NOT NULL,rows_stored INTEGER NOT NULL,structured_sha256 TEXT NOT NULL,
 PRIMARY KEY(package_sha256,name));
CREATE TABLE IF NOT EXISTS pb_rows(id INTEGER PRIMARY KEY,package_sha256 TEXT NOT NULL,member TEXT NOT NULL,line INTEGER NOT NULL,
 accession TEXT NOT NULL,issuer_cik TEXT,flag INTEGER,row_sha256 TEXT NOT NULL,data TEXT NOT NULL,
 FOREIGN KEY(package_sha256,member) REFERENCES pb_members(package_sha256,name),UNIQUE(package_sha256,member,line));
CREATE INDEX IF NOT EXISTS pb_acc ON pb_rows(package_sha256,accession,member);
CREATE INDEX IF NOT EXISTS pb_cik ON pb_rows(issuer_cik,id);
CREATE TABLE IF NOT EXISTS pb_issues(package_sha256 TEXT NOT NULL,member TEXT NOT NULL,line INTEGER NOT NULL,details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pb_available(package_sha256 TEXT PRIMARY KEY REFERENCES pb_packages(sha256),available_at TEXT NOT NULL);
'''


def init(store):
    if store.db.in_transaction:raise ValueError('Plan bulk import needs a separate transaction boundary')
    store.db.executescript(SCHEMA)


def _read(z,member):
    """SEC TSV uses no quoted multiline records; every source line is anchored."""
    with z.open(member) as f:
        header=f.readline();columns=header.decode('utf-8-sig').rstrip('\r\n').split('\t')
        if len(set(columns))!=len(columns) or 'ACCESSION_NUMBER' not in columns:raise ValueError('Unknown or duplicate table columns')
        for line,raw in enumerate(f,2):
            if len(raw)>4*1024**2:raise ValueError('Source row exceeds explicit byte budget')
            values=raw.decode('utf-8').rstrip('\r\n').split('\t')
            if len(values)!=len(columns):raise ValueError('Malformed source row '+member.filename+':'+str(line))
            yield columns,line,raw,dict(zip(columns,values))


def _hash_rows(store,sha,member):
    h=hashlib.sha256();count=0
    for row in store.db.execute('SELECT line,accession,issuer_cik,flag,row_sha256,data FROM pb_rows WHERE package_sha256=? AND member=? ORDER BY line',(sha,member)):
        h.update(dumps(list(row)).encode()+b'\n');count+=1
    return count,h.hexdigest()


def _publish(store,sha):
    with store.db:store.db.execute('INSERT OR IGNORE INTO pb_available VALUES(?,?)',(sha,utcnow()))


def ingest(store,path,uri):
    from .http import validate_url
    validate_url(uri);init(store);require_space(store.path.parent);path=Path(path);sha=file_sha(path)
    old=store.db.execute('SELECT * FROM pb_packages WHERE sha256=?',(sha,)).fetchone()
    if old:
        if old['parser']!=VERSION:raise ValueError('Incompatible plan bulk cache')
        members=store.db.execute('SELECT * FROM pb_members WHERE package_sha256=?',(sha,)).fetchall()
        if len(members)!=len(TABLES):raise ValueError('Plan bulk cache members missing')
        for m in members:
            if _hash_rows(store,sha,m['name'])!=(m['rows_stored'],m['structured_sha256']):raise ValueError('Plan bulk structured cache damaged')
        _publish(store,sha);return {'package_sha256':sha,'cached':True,'rows':sum(m['rows_stored'] for m in members)}
    with zipfile.ZipFile(path) as z:
        files=[m for m in z.infolist() if Path(m.filename).name in TABLES and not m.is_dir()]
        if len(z.namelist())!=len(set(z.namelist())) or len(files)!=len(TABLES) or len({Path(m.filename).name for m in files})!=len(TABLES):raise ValueError('Missing/duplicate 345 projection input tables')
        if sum(m.file_size for m in files)>512*1024**2:raise ValueError('345 projection input size budget')
        byname={Path(m.filename).name:m for m in files};issuers={};notes={};counts={};total=0
        with store.db:
            store.db.execute('INSERT INTO pb_packages VALUES(?,?,?,?,?)',(sha,uri,path.stat().st_size,VERSION,utcnow()))
            for name in ['SUBMISSION.tsv','REPORTINGOWNER.tsv','FOOTNOTES.tsv','NONDERIV_TRANS.tsv','DERIV_TRANS.tsv']:
                member=byname[name];content=hashlib.sha256()
                with z.open(member) as f:
                    header=f.readline();columns=header.decode('utf-8-sig').rstrip('\r\n').split('\t')
                    content.update(header)
                    for chunk in iter(lambda:f.read(1024*1024),b''):content.update(chunk)
                required={'ACCESSION_NUMBER'}|({'ISSUERCIK','DOCUMENT_TYPE'} if name=='SUBMISSION.tsv' else {'FOOTNOTE_ID','FOOTNOTE_TXT'} if name=='FOOTNOTES.tsv' else {'RPTOWNERCIK','RPTOWNERNAME'} if name=='REPORTINGOWNER.tsv' else {'TRANS_DATE','TRANS_CODE'})
                if required-set(columns):raise ValueError('Unsupported 345 table schema: '+name)
                store.db.execute('INSERT INTO pb_members VALUES(?,?,?,?,?,?,?)',(sha,member.filename,content.hexdigest(),dumps(columns),0,0,''))
                scanned=stored=0;keys=set()
                for cols,line,raw,data in _read(z,member):
                    scanned+=1;acc=accession(data['ACCESSION_NUMBER'])
                    if scanned>1000000:raise ValueError('345 member row budget exceeded')
                    if scanned%2000==0:require_space(store.path.parent)
                    if not acc:raise ValueError('Invalid source accession')
                    if name=='SUBMISSION.tsv':
                        if acc in issuers:raise ValueError('Duplicate submission accession')
                        issuer=cik(data['ISSUERCIK']);flagraw=data.get('AFF10B5ONE');flag=boolean(flagraw)
                        if not issuer:raise ValueError('Invalid explicit issuer CIK')
                        issuers[acc]=issuer
                        if flagraw and flag is None:store.db.execute('INSERT INTO pb_issues VALUES(?,?,?,?)',(sha,member.filename,line,dumps({'category':'INVALID_PLAN_FLAG','reported':flagraw})))
                        payload={'fields':data,'flag_missing_is_not_false':not flagraw,'flag_not_assigned_to_every_transaction':True,'scope':'submission_level_disclosure_only'}
                    else:
                        if acc not in issuers:raise ValueError('Table row without submission identity')
                        issuer=issuers[acc];flag=None
                        if name=='REPORTINGOWNER.tsv':
                            owner=cik(data['RPTOWNERCIK'])
                            if not owner:raise ValueError('Invalid reporting-owner CIK')
                            payload={'fields':{k:data[k] for k in ['ACCESSION_NUMBER','RPTOWNERCIK','RPTOWNERNAME','RPTOWNER_RELATIONSHIP','RPTOWNER_TITLE'] if k in data},'owner_cik':owner,'not_fanned_out_as_independent_trades':True}
                        elif name=='FOOTNOTES.tsv':
                            key=(acc,data['FOOTNOTE_ID'])
                            if key in keys:raise ValueError('Duplicate accession/footnote ID')
                            keys.add(key)
                            if not RULE.search(data['FOOTNOTE_TXT']):continue
                            notes.setdefault(acc,set()).add(data['FOOTNOTE_ID']);payload={'fields':data,'analysis':reference(data['FOOTNOTE_TXT'])}
                        else:
                            references={v.strip() for k,value in data.items() if k.endswith('_FN') for v in value.split(',') if v.strip()}
                            matching=sorted(references & notes.get(acc,set()))
                            if not matching:continue
                            payload={'fields':data,'plan_footnote_ids':matching,'link_basis':'same_package_accession_and_unique_footnote_ID','disclosure_flag_not_used_to_assign_link':True,'plan_identity_not_confirmed':True}
                    serialized=dumps(payload);rowsha=digest(raw)
                    store.db.execute('INSERT INTO pb_rows(package_sha256,member,line,accession,issuer_cik,flag,row_sha256,data) VALUES(?,?,?,?,?,?,?,?)',(sha,member.filename,line,acc,issuer,int(flag) if flag is not None else None,rowsha,serialized));stored+=1
                    if stored%2000==0:require_space(store.path.parent)
                count,h=_hash_rows(store,sha,member.filename);assert count==stored
                store.db.execute('UPDATE pb_members SET rows_scanned=?,rows_stored=?,structured_sha256=? WHERE package_sha256=? AND name=?',(scanned,stored,h,sha,member.filename));counts[name]={'scanned':scanned,'stored':stored};total+=stored
    _publish(store,sha)
    return {'package_sha256':sha,'cached':False,'rows':total,'tables':counts,'scope':'plan-disclosure projection only, not all 345 fields or all ownership rows'}


def history(store,issuer,limit=100,after_id=0,known_at=None):
    init(store);issuer=cik(issuer)
    if not issuer or not 1<=limit<=500 or after_id<0:raise ValueError('Invalid plan bulk query window')
    args=[issuer,after_id];where='r.issuer_cik=? AND r.id>?'
    if known_at:
        if datetime.fromisoformat(known_at.replace('Z','+00:00')).tzinfo is None:raise ValueError('known-at requires timezone')
        where+=' AND julianday(a.available_at)<=julianday(?)';args.append(known_at)
    rows=[dict(r) for r in store.db.execute('''SELECT r.*,p.uri,p.parser,a.available_at,m.sha256 member_sha256 FROM pb_rows r
      JOIN pb_packages p ON p.sha256=r.package_sha256 JOIN pb_members m ON m.package_sha256=r.package_sha256 AND m.name=r.member
      LEFT JOIN pb_available a ON a.package_sha256=r.package_sha256 WHERE '''+where+' ORDER BY r.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,'public_acceptance_time_available':False,
        'scope':'as-filed cover flags, reporting groups, matching footnotes and exact referenced transactions; not current plan states'}


def backfill(store,client,catalog_file,directory,start_index=0,max_packages=5,time_budget=180):
    import fcntl
    from .http import DeferredRequest
    init(store)
    if start_index<0 or not 1<=max_packages<=100 or time_budget<=0:raise ValueError('Invalid backfill window')
    body=Path(catalog_file).read_bytes();catalog=json.loads(body);observed=catalog['packages'] if isinstance(catalog,dict) else catalog
    if not isinstance(observed,list) or any(not isinstance(v,dict) or not isinstance(v.get('url'),str) for v in observed):raise ValueError('Observed catalog ZIP links required')
    packages=list(reversed(observed))
    if start_index>len(packages):raise ValueError('Cursor outside catalog')
    results=[];cursor=start_index;stopped=None;started=time.monotonic()
    with Path(str(store.path)+'.plan-bulk.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for item in packages[start_index:start_index+max_packages]:
            if time.monotonic()-started>=time_budget:stopped='time_budget';break
            try:
                m=download(client,item['url'],directory,max_bytes=128*1024**2)
                result=ingest(store,Path(directory)/m['artifact'],item['url'])
            except (ValueError,OSError,DeferredRequest) as exc:results.append({'url':item['url'],'error':str(exc)});stopped='deferred_or_review';break
            results.append(result);cursor+=1
    return {'catalog_sha256':digest(body),'expected_packages':len(packages),'next_index':cursor,'results':results,'stopped_reason':stopped,
        'catalog_window_finished':cursor==len(packages),'full_ownership_history_confirmed':False}
