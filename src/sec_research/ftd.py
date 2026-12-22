"""SEC official FTD ZIPs: settlement balances, never daily flows or short sales."""
import hashlib
import json
import re
import time
import zipfile
from datetime import datetime
from pathlib import Path
from .bulk import file_sha
from .common import dumps,number,utcnow
from .http import validate_url
from .identifiers import cusip_valid
from .space import require_space

VERSION='ftd-pipe-v4'
HEADER=['SETTLEMENT DATE','CUSIP','SYMBOL','QUANTITY (FAILS)','DESCRIPTION','PRICE']
SCHEMA='''
CREATE TABLE IF NOT EXISTS ftd_packages(
 sha256 TEXT PRIMARY KEY,source_url TEXT NOT NULL,bytes INTEGER NOT NULL,imported_at TEXT NOT NULL,
 publication_at TEXT,state TEXT NOT NULL,parser TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ftd_members(
 id INTEGER PRIMARY KEY,package_sha256 TEXT NOT NULL REFERENCES ftd_packages(sha256),name TEXT NOT NULL,
 sha256 TEXT NOT NULL,rows INTEGER NOT NULL,min_date TEXT,max_date TEXT,issues INTEGER NOT NULL,
 state TEXT NOT NULL,parser TEXT NOT NULL,imported_at TEXT,structured_sha256 TEXT,UNIQUE(package_sha256,name,parser));
CREATE TABLE IF NOT EXISTS ftd_rows(
 id INTEGER PRIMARY KEY,member_id INTEGER NOT NULL REFERENCES ftd_members(id),row_number INTEGER NOT NULL,
 row_sha256 TEXT NOT NULL,settlement_date TEXT,cusip TEXT NOT NULL,symbol TEXT NOT NULL,
 quantity TEXT,description TEXT NOT NULL,price TEXT,price_reported TEXT NOT NULL,
 cusip_check_digit_valid INTEGER NOT NULL,reporting_minimum_shares INTEGER,details TEXT NOT NULL,
 UNIQUE(member_id,row_number));
CREATE INDEX IF NOT EXISTS ftd_cusip_date ON ftd_rows(cusip,settlement_date,id);
CREATE INDEX IF NOT EXISTS ftd_symbol_date ON ftd_rows(symbol,settlement_date,id);
CREATE TABLE IF NOT EXISTS ftd_row_issues(
 member_id INTEGER NOT NULL REFERENCES ftd_members(id),row_number INTEGER NOT NULL,
 row_sha256 TEXT NOT NULL,category TEXT NOT NULL,details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ftd_controls(
 member_id INTEGER NOT NULL REFERENCES ftd_members(id),kind TEXT NOT NULL,value TEXT NOT NULL,
 row_number INTEGER NOT NULL,row_sha256 TEXT NOT NULL,PRIMARY KEY(member_id,kind));
CREATE TABLE IF NOT EXISTS ftd_parser_promotions(
 member_id INTEGER NOT NULL REFERENCES ftd_members(id),old_parser TEXT NOT NULL,new_parser TEXT NOT NULL,
 member_sha256 TEXT NOT NULL,structured_sha256 TEXT NOT NULL,verified_at TEXT NOT NULL,basis TEXT NOT NULL,
 PRIMARY KEY(member_id,old_parser,new_parser));
'''


def init(store):
    if store.db.in_transaction:raise ValueError('FTD operations need their own transaction boundary')
    store.db.executescript(SCHEMA)


def read_catalog(raw):
    value=json.loads(raw)
    if isinstance(value,list):value={'packages':value}
    if not isinstance(value,dict) or not isinstance(value.get('packages'),list) or any(not isinstance(x,dict) or not isinstance(x.get('url'),str) for x in value['packages']):
        raise ValueError('Expected official catalog links or a snapshot with packages')
    return value


def decode(raw):
    try:return raw.decode('utf-8-sig'),'utf-8'
    except UnicodeDecodeError:return raw.decode('cp1252'),'cp1252'


def structured_sha(store,member_id):
    h=hashlib.sha256()
    for tag,sql in [('row','SELECT row_number,row_sha256,settlement_date,cusip,symbol,quantity,description,price,price_reported,cusip_check_digit_valid,reporting_minimum_shares,details FROM ftd_rows WHERE member_id=? ORDER BY row_number'),
                    ('issue','SELECT row_number,row_sha256,category,details FROM ftd_row_issues WHERE member_id=? ORDER BY row_number'),
                    ('control','SELECT kind,value,row_number,row_sha256 FROM ftd_controls WHERE member_id=? ORDER BY kind')]:
        for row in store.db.execute(sql,(member_id,)):h.update((dumps([tag,list(row)])+'\n').encode())
    return h.hexdigest()


def fields_to_row(fields):
    embedded=0
    if len(fields)>6 and re.fullmatch(r'\d{8}',fields[0]) and re.fullmatch(r'[0-9A-Z*@#]{9}',fields[1]) and len(fields[2])<=10 and re.fullmatch(r'\d+',fields[3]) and re.fullmatch(r'(?:\d+(?:\.\d+)?|\.\d+|\.)',fields[-1]):
        # Some historical company descriptions contain literal, unescaped pipes.
        # The fixed four leading fields and final numeric/sentinel price anchor
        # the description. Preserve every embedded delimiter, not a guessed name.
        embedded=len(fields)-6;fields=fields[:4]+['|'.join(fields[4:-1]),fields[-1]]
    if len(fields)!=6:raise ValueError('FTD row requires exactly six fields')
    d,c,s,q,description,p=fields;details={}
    if embedded:details['description_embedded_delimiters']=embedded
    try:
        if not re.fullmatch(r'\d{8}',d):raise ValueError('Invalid settlement date')
        day=datetime.strptime(d,'%Y%m%d').date().isoformat()
    except ValueError:day=None;details['invalid_settlement_date']=d
    quantity=number(q) if re.fullmatch(r'\d+',q) else None
    if quantity is None:details['invalid_quantity']=q
    elif quantity!=q:details['reported_quantity']=q
    price=number(p) if re.fullmatch(r'(?:\d+(?:\.\d+)?|\.\d+)',p) else None
    if p!='.' and price is None:details['invalid_price']=p
    if p=='.':details['price_missing_or_below_penny']=True
    cusip=c.strip().upper();symbol=s.strip().upper()
    if c!=cusip:details['reported_cusip']=c
    if s!=symbol:details['reported_symbol']=s
    valid=cusip_valid(cusip)
    if not valid:details['invalid_cusip_check_digit_or_format']=True
    minimum=10000 if day and day<'2008-09-16' else 1 if day else None
    if quantity is not None and minimum is not None and int(quantity)<minimum:
        details['quantity_below_documented_reporting_minimum']=True
    return (day,cusip,symbol,quantity,description,price,p,int(valid),minimum,details)


def import_zip(store,path,source_url,time_budget=180,max_expanded_bytes=512*1024**2):
    validate_url(source_url)
    if not source_url.lower().split('?')[0].endswith('.zip'):raise ValueError('Expected official ZIP source URL')
    if time_budget<=0 or max_expanded_bytes<=0:raise ValueError('Positive import budgets required')
    if store.db.in_transaction:raise ValueError('FTD import needs its own transaction boundary')
    init(store);require_space(store.path.parent);path=Path(path);sha=file_sha(path);started=time.monotonic()
    report={'package_sha256':sha,'source_url':source_url,'parser':VERSION,'members':[],'failed_members':[],
            'rows_imported_now':0,'stopped_reason':None,'sample':False,'publication_time_unknown':True}
    with zipfile.ZipFile(path) as z:
        members=[i for i in z.infolist() if not i.is_dir()]
        if not members or len({i.filename for i in members})!=len(members):raise ValueError('Empty or duplicate-name FTD package')
        if sum(i.file_size for i in members)>max_expanded_bytes:raise ValueError('FTD expanded byte budget exceeded')
        if any(not i.filename.lower().endswith('.txt') or i.flag_bits&1 for i in members):raise ValueError('Unknown or encrypted FTD ZIP members')
        with store.db:
            prior=store.db.execute('SELECT source_url FROM ftd_packages WHERE sha256=?',(sha,)).fetchone()
            if prior and prior[0]!=source_url:raise ValueError('Package source URL differs; preserve independent attribution')
            store.db.execute('INSERT OR IGNORE INTO ftd_packages VALUES(?,?,?,?,?,?,?)',
                             (sha,source_url,path.stat().st_size,utcnow(),None,'importing',VERSION))
        for item in members:
            if time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            old=store.db.execute('SELECT * FROM ftd_members WHERE package_sha256=? AND name=? AND parser=?',(sha,item.filename,VERSION)).fetchone()
            promoted=None
            if old is None and VERSION in {'ftd-pipe-v3','ftd-pipe-v4'}:
                candidates=['ftd-pipe-v3','ftd-pipe-v2'] if VERSION=='ftd-pipe-v4' else ['ftd-pipe-v2']
                prior=None
                for candidate in candidates:
                    prior=store.db.execute("SELECT * FROM ftd_members WHERE package_sha256=? AND name=? AND parser=? AND state='imported' AND issues=0",(sha,item.filename,candidate)).fetchone()
                    if prior:break
                if prior:
                    # v3 recovers rejected description delimiters; v4 accepts
                    # terminal Ctrl-Z. Prior zero-issue members contain neither
                    # rejected case. Verify before sharing unchanged stored rows.
                    with z.open(item) as f:
                        source_hash=hashlib.sha256()
                        for chunk in iter(lambda:f.read(1024*1024),b''):source_hash.update(chunk)
                    stored_count=store.db.execute('SELECT count(*) FROM ftd_rows WHERE member_id=?',(prior['id'],)).fetchone()[0]
                    if source_hash.hexdigest()!=prior['sha256'] or stored_count!=prior['rows'] or structured_sha(store,prior['id'])!=prior['structured_sha256']:
                        raise ValueError('FTD promotion verification failed')
                    with store.db:
                        store.db.execute('INSERT INTO ftd_parser_promotions VALUES(?,?,?,?,?,?,?)',
                            (prior['id'],prior['parser'],VERSION,prior['sha256'],prior['structured_sha256'],utcnow(),'v3 only recovers rejected description delimiters; v4 only accepts terminal Ctrl-Z; prior imported with zero issues; input/structured hashes and row count verified'))
                        store.db.execute('UPDATE ftd_members SET parser=? WHERE id=?',(VERSION,prior['id']))
                    old=store.db.execute('SELECT * FROM ftd_members WHERE id=?',(prior['id'],)).fetchone();promoted=prior['parser']
            if old:
                # Verify the member and stored row count before reusing a checkpoint.
                with z.open(item) as f:
                    h=hashlib.sha256()
                    for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
                actual=store.db.execute('SELECT count(*) FROM ftd_rows WHERE member_id=?',(old['id'],)).fetchone()[0]
                bad=store.db.execute("SELECT count(*) FROM ftd_row_issues WHERE member_id=? AND category='FTD_UNPARSED_ROW'",(old['id'],)).fetchone()[0]
                if h.hexdigest()!=old['sha256'] or actual+bad!=old['rows'] or structured_sha(store,old['id'])!=old['structured_sha256']:
                    raise ValueError('FTD checkpoint content/count mismatch; explicit repair required')
                report['members'].append({'name':item.filename,'rows':old['rows'],'state':old['state'],'cached':True,'promoted_from':promoted});continue
            try:
                with store.db:
                    cursor=store.db.execute('INSERT INTO ftd_members(package_sha256,name,sha256,rows,issues,state,parser) VALUES(?,?,?,0,0,?,?)',
                                            (sha,item.filename,'pending','importing',VERSION));mid=cursor.lastrowid
                    rows=0;issues=0;minimum=None;maximum=None;h=hashlib.sha256();batch=[];controls={};quantity_sum=0;invalid_quantities=0;terminal_markers=0
                    with z.open(item) as f:
                        raw=f.readline();h.update(raw);header,_=decode(raw)
                        if header.rstrip('\r\n').split('|')!=HEADER:raise ValueError('Unknown FTD pipe header')
                        for line_no,raw in enumerate(f,2):
                            h.update(raw)
                            if not raw.strip():continue
                            row_sha=hashlib.sha256(raw).hexdigest()
                            try:
                                text,encoding=decode(raw);text=text.rstrip('\r\n')
                            except UnicodeError:text=None
                            if text=='\x1a' and (rows or controls):
                                for rest in iter(lambda:f.read(1024*1024),b''):
                                    h.update(rest)
                                    if rest.strip(b' \t\r\n'):raise ValueError('Non-whitespace data follows terminal FTD Ctrl-Z')
                                store.db.execute('INSERT INTO ftd_controls VALUES(?,?,?,?,?)',(mid,'terminal_ctrl_z','26',line_no,row_sha))
                                terminal_markers+=1;break
                            control=re.fullmatch(r'Trailer (record count|total quantity of shares)\s+(\d+)',text or '')
                            if control:
                                kind='record_count' if control[1]=='record count' else 'quantity_sum'
                                if kind in controls:raise ValueError('Duplicate FTD trailer control')
                                controls[kind]={'value':control[2],'row_number':line_no,'row_sha256':row_sha}
                                store.db.execute('INSERT INTO ftd_controls VALUES(?,?,?,?,?)',(mid,kind,control[2],line_no,row_sha));continue
                            if controls:raise ValueError('Data or unknown record after FTD trailer')
                            rows+=1
                            try:
                                if text is None:raise ValueError('Unsupported source encoding')
                                fields=text.split('|');values=fields_to_row(fields)
                            except (ValueError,UnicodeError) as exc:
                                import base64
                                invalid_quantities+=1
                                store.db.execute('INSERT INTO ftd_row_issues VALUES(?,?,?,?,?)',
                                    (mid,line_no,row_sha,'FTD_UNPARSED_ROW',dumps({'error':str(exc),'raw_base64':base64.b64encode(raw[:4096]).decode(),'truncated':len(raw)>4096})))
                                issues+=1;continue
                            day,c,s,q,description,p,reported,valid,threshold,details=values
                            if q is None:invalid_quantities+=1
                            else:quantity_sum+=int(q)
                            if encoding!='utf-8':details['source_encoding']=encoding
                            # Missing price is a documented sentinel, not a parser failure.
                            needs_review=set(details)-{'price_missing_or_below_penny','reported_quantity','reported_cusip','reported_symbol','source_encoding','description_embedded_delimiters'}
                            issues+=bool(needs_review)
                            if day:minimum=min(minimum,day) if minimum else day;maximum=max(maximum,day) if maximum else day
                            batch.append((mid,line_no,row_sha,day,c,s,q,description,p,reported,valid,threshold,dumps(details)))
                            if len(batch)>=2000:
                                require_space(store.path.parent);store.db.executemany('INSERT INTO ftd_rows(member_id,row_number,row_sha256,settlement_date,cusip,symbol,quantity,description,price,price_reported,cusip_check_digit_valid,reporting_minimum_shares,details) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',batch);batch=[]
                    if batch:store.db.executemany('INSERT INTO ftd_rows(member_id,row_number,row_sha256,settlement_date,cusip,symbol,quantity,description,price,price_reported,cusip_check_digit_valid,reporting_minimum_shares,details) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',batch)
                    checks=[]
                    for kind,control in controls.items():
                        observed=rows if kind=='record_count' else quantity_sum
                        matched=int(control['value'])==observed and (kind!='quantity_sum' or not invalid_quantities)
                        checks.append({'kind':kind,'expected':control['value'],'observed':str(observed),'matched':matched})
                        if not matched:
                            issues+=1;store.db.execute('INSERT INTO ftd_row_issues VALUES(?,?,?,?,?)',
                                (mid,control['row_number'],control['row_sha256'],'FTD_CONTROL_MISMATCH',dumps(checks[-1])))
                    if not rows and not ('record_count' in controls and int(controls['record_count']['value'])==0):
                        raise ValueError('Empty FTD member has no positive completeness evidence')
                    state='review' if issues else 'imported'
                    store.db.execute('UPDATE ftd_members SET sha256=?,rows=?,min_date=?,max_date=?,issues=?,state=?,imported_at=?,structured_sha256=? WHERE id=?',
                                     (h.hexdigest(),rows,minimum,maximum,issues,state,utcnow(),structured_sha(store,mid),mid))
                report['rows_imported_now']+=rows;report['members'].append({'name':item.filename,'rows':rows,'min_date':minimum,'max_date':maximum,'issues':issues,'state':state,'cached':False,'trailer_checks':checks,'terminal_ctrl_z_markers':terminal_markers})
            except (ValueError,UnicodeError,zipfile.BadZipFile) as exc:
                report['failed_members'].append({'name':item.filename,'error':str(exc)})
        states=store.db.execute('SELECT state FROM ftd_members WHERE package_sha256=? AND parser=?',(sha,VERSION)).fetchall()
        state='partial' if len(states)!=len(members) or report['failed_members'] else 'review' if any(r[0]!='imported' for r in states) else 'imported'
        with store.db:
            store.db.execute('UPDATE ftd_packages SET state=?,parser=? WHERE sha256=?',(state,VERSION,sha))
            store.coverage('ftd',sha,'ftd_'+state,**report)
        report['state']=state;report['package_members']=len(members)
    return report


def history(store,cusip=None,symbol=None,start=None,end=None,limit=100,after_id=0,known_at=None,as_of=None):
    init(store)
    if not (cusip or symbol):raise ValueError('Provide exact CUSIP or symbol; neither is a verified issuer CIK')
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Limit must be 1..5000 and after-id nonnegative')
    where=['r.id>?','m.parser=?'];args=[after_id,VERSION]
    for value,column in [(cusip,'r.cusip'),(symbol,'r.symbol')]:
        if value:where.append(column+'=?');args.append(value.strip().upper())
    for value,column,op in [(start,'r.settlement_date','>='),(end,'r.settlement_date','<=')]:
        if value:
            if datetime.strptime(value,'%Y-%m-%d').date().isoformat()!=value:raise ValueError('ISO date required')
            where.append(column+op+'?');args.append(value)
    for label,value,column in [('known_at',known_at,'m.imported_at'),('as_of',as_of,'p.publication_at')]:
        if value:
            if datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError(label+' requires an explicit UTC offset')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT r.*,m.name member,m.sha256 member_sha256,m.package_sha256,p.source_url,m.imported_at,p.publication_at
      FROM ftd_rows r JOIN ftd_members m ON m.id=r.member_id JOIN ftd_packages p ON p.sha256=m.package_sha256
      WHERE '''+' AND '.join(where)+' ORDER BY r.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['details']=json.loads(row['details']);row['issuer_cik']=None;row['price_currency']=None
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
        'scope':'as-filed settlement balances; source vintages not merged; missing rows not imputed to zero',
        'not_daily_new_fails':True,'not_evidence_of_naked_short_selling':True,'publication_time_not_inferred':True}


def status(store,catalog_path=None):
    init(store)
    packages=[dict(r) for r in store.db.execute('SELECT p.*,count(m.id) members,coalesce(sum(m.rows),0) data_rows,coalesce(sum(m.issues),0) issues,min(m.min_date) min_date,max(m.max_date) max_date FROM ftd_packages p LEFT JOIN ftd_members m ON m.package_sha256=p.sha256 AND m.parser=? GROUP BY p.sha256 ORDER BY min_date,p.sha256',(VERSION,))]
    current=[p for p in packages if p['parser']==VERSION]
    out={'parser':VERSION,'packages':packages,'current_package_versions':len(current),
         'data_rows':sum(p['data_rows'] for p in current),'issues':sum(p['issues'] for p in current),
         'publication_time_not_inferred':True,'full_historical_coverage_confirmed':False}
    if catalog_path:
        catalog=read_catalog(Path(catalog_path).read_bytes());expected=set()
        for link in catalog['packages']:
            validate_url(link['url'])
            if not link['url'].lower().split('?')[0].endswith('.zip'):raise ValueError('Non-ZIP FTD catalog target')
            expected.add(link['url'])
        imported={p['source_url'] for p in current if p['state']=='imported'}
        out.update(catalog_source=catalog.get('source_url'),catalog_source_sha256=catalog.get('source_sha256'),
                   expected_packages=len(expected),imported_catalog_urls=len(expected&imported),
                   missing_catalog_urls=sorted(expected-imported),catalog_snapshot_complete=bool(expected) and expected<=imported)
        # Even a complete URL list does not prove continuous daily history,
        # publication timestamps, securities identity, or source accuracy.
    return out


def backfill(store,client,catalog_path,directory,start_index=0,max_packages=10,time_budget=180):
    """A bounded window of the exact observed official catalog, oldest first.

    Return the cursor even for cached packages. A deferred/incomplete package
    keeps its index; no URL guessing, silent refresh, or unbounded retries.
    """
    from .bulk import download
    from .http import DeferredRequest
    from .space import LowSpace
    if start_index<0 or not 1<=max_packages<=100 or time_budget<=0:raise ValueError('Invalid backfill budgets')
    raw=Path(catalog_path).read_bytes();catalog=read_catalog(raw)
    urls=list(dict.fromkeys(link['url'] for link in reversed(catalog['packages'])))
    for url in urls:
        validate_url(url)
        if not url.lower().split('?')[0].endswith('.zip'):raise ValueError('Non-ZIP catalog target')
    if start_index>len(urls):raise ValueError('Catalog cursor out of range')
    started=time.monotonic();out={'catalog_file_sha256':hashlib.sha256(raw).hexdigest(),'expected_packages':len(urls),
        'start_index':start_index,'next_index':start_index,'results':[],'stopped_reason':None,
        'order':'reverse of observed SEC catalog; no generated URLs','full_historical_coverage_confirmed':False}
    for index in range(start_index,min(len(urls),start_index+max_packages)):
        remaining=time_budget-(time.monotonic()-started)
        if remaining<=0:out['stopped_reason']='time_budget';break
        try:
            package=download(client,urls[index],directory,max_bytes=64*1024**2)
            remaining=time_budget-(time.monotonic()-started)
            if remaining<=0:out['stopped_reason']='time_budget_after_download';break
            imported=import_zip(store,Path(directory)/package['artifact'],urls[index],time_budget=remaining)
            out['results'].append({'index':index,'url':urls[index],'cached_download':package.get('cached',False),'import':imported})
            if imported['state']=='partial':out['stopped_reason']='incomplete_package';break
            out['next_index']=index+1
        except DeferredRequest as exc:
            out.update(stopped_reason='request_deferred',deferred_until=exc.until);break
        except LowSpace as exc:
            out.update(stopped_reason='low_space',error=str(exc));break
        except (ValueError,OSError,zipfile.BadZipFile) as exc:
            out.update(stopped_reason='review_required',error=str(exc));break
    out['catalog_window_finished']=out['next_index']==len(urls)
    return out
