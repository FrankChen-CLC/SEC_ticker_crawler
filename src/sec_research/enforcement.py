"""SEC enforcement source ledger. Allegations, references and outcomes stay distinct.

No respondent-name to issuer-CIK guesses; no global civil case-number identity.
Only bounded structured observations and evidence excerpts are retained.
"""
import hashlib
import json
import re
import sqlite3
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urljoin
from lxml import etree
from .common import digest,dumps,number,utcnow
from .http import validate_url
from .space import require_space

VERSION='enforcement-catalog-v2'
DETAIL_VERSION='enforcement-details-v5'
KINDS={'litigation_catalog','aaer_catalog','administrative_catalog','release','order_pdf'}
RELEASE=re.compile(r'\b(?:LR|AAER|33|34|IA|IC)-\d+\b',re.I)
FILE=re.compile(r'\b3-\d{3,8}\b')
MONEY=re.compile(r'(?<!\w)(US\$|USD\s*|\$)\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?!\d|,\s*\d|\.\s*\d)\s*(million|billion|thousand)?\b',re.I)
SCHEMA='''
CREATE TABLE IF NOT EXISTS en_sources(id INTEGER PRIMARY KEY,uri TEXT NOT NULL,sha256 TEXT NOT NULL,bytes INTEGER NOT NULL,
 parser TEXT NOT NULL,source_kind TEXT NOT NULL,fetched_at TEXT NOT NULL,status TEXT NOT NULL,issues TEXT NOT NULL,
 row_count INTEGER NOT NULL,structured_sha256 TEXT NOT NULL,UNIQUE(uri,sha256,parser,source_kind));
CREATE TABLE IF NOT EXISTS en_rows(id INTEGER PRIMARY KEY,source_id INTEGER NOT NULL REFERENCES en_sources(id),
 kind TEXT NOT NULL,locator TEXT NOT NULL,data TEXT NOT NULL,UNIQUE(source_id,kind,locator));
CREATE INDEX IF NOT EXISTS en_row_source ON en_rows(source_id,id);
CREATE TABLE IF NOT EXISTS en_keys(row_id INTEGER NOT NULL REFERENCES en_rows(id),namespace TEXT NOT NULL,value TEXT NOT NULL,
 basis TEXT NOT NULL,PRIMARY KEY(row_id,namespace,value,basis));
CREATE INDEX IF NOT EXISTS en_key_value ON en_keys(namespace,value,row_id);
CREATE TABLE IF NOT EXISTS en_legacy_snapshots(sha256 TEXT PRIMARY KEY,path TEXT NOT NULL,observed_at TEXT NOT NULL,rows INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS en_legacy_claims(snapshot_sha256 TEXT NOT NULL REFERENCES en_legacy_snapshots(sha256),
 source_row_id INTEGER NOT NULL,row_sha256 TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(snapshot_sha256,source_row_id));
CREATE TABLE IF NOT EXISTS en_catalog_frontier(id INTEGER PRIMARY KEY,uri TEXT NOT NULL,source_kind TEXT NOT NULL,
 discovered_from_source INTEGER NOT NULL REFERENCES en_sources(id),UNIQUE(uri,source_kind));
'''


def init(store):
    if store.db.in_transaction:raise ValueError('Enforcement requires a separate transaction boundary')
    store.db.executescript(SCHEMA)


def _version(kind):return DETAIL_VERSION if kind in {'release','order_pdf'} else VERSION


def clean(node):return ' '.join(' '.join(node.itertext()).replace('\u00a0',' ').split())


def day(text):
    value=re.sub(r'\bSept\b','Sep',text.replace('.','').replace(',',''))
    for fmt in ['%B %d %Y','%b %d %Y','%Y-%m-%d']:
        try:return datetime.strptime(value.strip(),fmt).date().isoformat()
        except ValueError:pass
    return None


def link(url,label):
    validate_url(url)
    name=label.lower()
    kind='complaint' if 'complaint' in name else 'judgment' if 'judgment' in name else 'settlement' if 'settlement' in name else 'administrative_summary' if 'administrative summary' in name else 'primary_document' if not name else 'related_document'
    return {'url':url,'label':label,'document_role':kind,'target_not_yet_parsed':True,'link_label_does_not_establish_case_outcome':True}


def _record(kind,locator,data,release_ids=(),file_ids=(),basis='source_explicit'):
    keys=[('release',v.upper(),basis) for v in release_ids]+[('admin_file',v,basis) for v in file_ids]
    return {'kind':kind,'locator':locator,'data':data,'keys':sorted(set(keys))}


def parse_catalog(body,uri,source_kind):
    if re.search(br'<!\s*ENTITY\b',body,re.I):raise ValueError('Entity declarations forbidden')
    root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True));records=[];issues=[]
    for row in root.xpath('//tr'):
        respondents=row.xpath('.//div[contains(concat(" ",normalize-space(@class)," ")," release-view__respondents ")]/a[@href]')
        if not respondents:continue
        path=row.getroottree().getpath(row)
        if len(respondents)!=1:issues.append({'category':'AMBIGUOUS_CATALOG_PRIMARY_LINK','locator':path});continue
        times=row.xpath('.//time');dates=[day(clean(t)) for t in times]
        subfields={}
        for div in row.xpath('.//div[contains(@class,"view-table_subfield")]'):
            label=div.xpath('./span[contains(@class,"subfield_label")]');value=div.xpath('./span[contains(@class,"subfield_value")]')
            if label and value:subfields[clean(label[0])]=clean(value[0])
        release_text=next((v for k,v in subfields.items() if k.startswith('Release No')), '')
        file_text=next((v for k,v in subfields.items() if k.startswith('File Number')), '')
        ids=[re.sub(r'\s+','',v).upper() for v in re.findall(r'\b(?:LR|AAER|33|34|IA|IC)\s*-\s*\d+\b',release_text,re.I)];files=FILE.findall(file_text)
        if len(times)!=1 or not dates or dates[0] is None or not ids:
            issues.append({'category':'CATALOG_DATE_OR_RELEASE_PENDING','locator':path})
        links=[]
        for a in row.xpath('.//a[@href]'):
            try:links.append(link(urljoin(uri,a.get('href')),clean(a)))
            except ValueError:issues.append({'category':'CATALOG_LINK_NOT_OFFICIAL','locator':a.getroottree().getpath(a)})
        data={'respondents_caption':clean(respondents[0]),'source_kind':source_kind,'release_ids':[v.upper() for v in ids],
            'release_number_reported':release_text,'file_number_reported':file_text,
            'administrative_file_ids':files,'release_date_reported':dates[0] if len(dates)==1 else None,
            'date_display_reported':clean(times[0]) if len(times)==1 else None,
            'catalog_datetime_reported':times[0].get('datetime') if len(times)==1 else None,
            'catalog_time_not_proven_first_publication':True,'links':links,'respondent_cik':None,
            'respondent_caption_not_split_into_guessed_people':True,'case_outcome_not_inferred':True}
        records.append(_record('catalog_entry',path,data,ids,files,'catalog_row_explicit'))
        if len(records)>=1000:issues.append({'category':'ENFORCEMENT_CATALOG_ROW_BUDGET'});break
    if not records:issues.append({'category':'NO_SUPPORTED_ENFORCEMENT_CATALOG_ROWS'})
    pagination=[]
    for a in root.xpath('//a[@href]'):
        label=clean(a);href=urljoin(uri,a.get('href'))
        if 'page=' in href:
            try:validate_url(href)
            except ValueError:continue
            if href not in {p['url'] for p in pagination}:pagination.append({'url':href,'label':label})
    if len(pagination)>1000:pagination=pagination[:1000];issues.append({'category':'PAGINATION_LINK_BUDGET'})
    return records,issues,{'pagination':pagination,'full_history_confirmed':False}


def _body_records(blocks):
    records=[]
    for locator,text_value in blocks:
        for n,match in enumerate(MONEY.finditer(text_value)):
            qualifier=re.search(r'\b(more than|less than|approximately|about|up to|at least|over|under)\s*$',text_value[max(0,match.start()-60):match.start()],re.I)
            records.append(_record('monetary_reference',locator+'/amount['+str(n+1)+']',{
                'reported':match.group(),'value':number(match[2],{'thousand':3,'million':6,'billion':9}.get((match[3] or '').lower(),0)),
                'currency':'USD' if match[1].strip().upper() in {'USD','US$'} else None,
                'qualifier_reported':qualifier[1] if qualifier else None,'value_is_numeric_anchor_not_confirmed_exact_total':True,
                'role_candidates':re.findall(r'civil penalt(?:y|ies)|disgorgement|prejudgment interest|forfeiture|illicit profits|misappropriat\w*',text_value,re.I),
                'roles_not_assigned_per_amount':True,'paid_or_collectible_not_inferred':True,'not_an_additive_case_total':True,
                'quote':text_value[max(0,match.start()-300):match.end()+500],'offsets_in_normalized_block':[match.start(),match.end()]}))
        stages=[]
        for pattern,label in [(r'\b(?:alleges?|alleged|allegedly|complaint)\b','allegation_reference'),
                              (r'\b(?:final judgment|entered.{0,40}judgment)\b','judgment_reference'),
                              (r'\b(?:settlement|settled|consented|consents)\b','settlement_reference'),
                              (r'\b(?:seeks?|seeking)\b','requested_relief_reference'),
                              (r'\b(?:instituting|instituted)\b','proceeding_institution_reference'),
                              (r'\b(?:dismissed|dismissal)\b','dismissal_reference'),
                              (r'\b(?:suspended|barred|reinstatement|officer.and.director bar)\b','sanction_or_eligibility_reference')]:
            if re.search(pattern,text_value,re.I):stages.append(label)
        if stages:
            records.append(_record('legal_stage_reference',locator+'/stage',{'reference_types':stages,'quote':text_value[:1500],
                'quote_complete':len(text_value)<=1500,'current_case_outcome_confirmed':False,'historical_other_proceedings_may_be_referenced':True,
                'eligibility_not_automatic_reinstatement':True}))
        if len(records)>=5000:break
    return records[:5000]


def parse_release(body,uri):
    if re.search(br'<!\s*ENTITY\b',body,re.I):raise ValueError('Entity declarations forbidden')
    root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True));issues=[]
    nodes=root.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," field--name-body ")]')
    if len(nodes)!=1:return [],[{'category':'ENFORCEMENT_BODY_BOUNDARY_PENDING'}],{}
    node=nodes[0];full=clean(node)
    heading=re.search(r'Litigation Release No\.\s*(\d+)\s*/\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4})',full,re.I)
    if not heading:return [],[{'category':'ENFORCEMENT_RELEASE_HEADING_PENDING'}],{}
    release_id='LR-'+heading[1];release_day=day(heading[2]);titles=root.xpath('//h1');caption=clean(titles[0]) if len(titles)==1 else None
    cover=_record('release_cover','document/heading',{'release_ids':[release_id],'release_date_reported':release_day,
        'respondents_caption':caption,'respondent_cik':None,'first_publication_at':None,'case_outcome_not_inferred':True},[release_id],basis='release_heading')
    records=[cover];blocks=[]
    for n in node.xpath('.//p[not(.//p)]|.//li[not(.//li)]'):
        value=clean(n)
        if value:blocks.append((n.getroottree().getpath(n),value))
    if not blocks:issues.append({'category':'ENFORCEMENT_PARAGRAPH_BOUNDARY_PENDING'})
    details=_body_records(blocks)
    for row in details:row['keys'].append(('release',release_id,'document_primary_context_not_party_or_outcome_assignment'))
    records.extend(details)
    for i,(path,value) in enumerate(blocks):
        if re.search(r'Securities and Exchange Commission\s+v\.',value,re.I) and re.search(r'\bNo\.',value):
            records.append(_record('civil_caption_reference',path+'/caption',{'caption_reported':value[:1500],
                'court_identity_not_normalized':True,'civil_case_number_not_globally_unique':True},[release_id],basis='release_document_context'))
    for a in node.xpath('.//a[@href]'):
        try:data=link(urljoin(uri,a.get('href')),clean(a))
        except ValueError:continue
        records.append(_record('document_link',a.getroottree().getpath(a),data,[release_id],basis='link_from_release'))
    # Resource links are often in a sibling field, so restrict to the actual
    # resource field rather than global navigation/header links.
    for a in root.xpath('//*[contains(@class,"field--name-field-release-see-also-files") or contains(@class,"field--name-field-see-also")]//a[@href]'):
        try:data=link(urljoin(uri,a.get('href')),clean(a))
        except ValueError:continue
        path=a.getroottree().getpath(a)
        if not any(r['kind']=='document_link' and r['locator']==path for r in records):
            records.append(_record('document_link',path,data,[release_id],basis='link_from_release'))
    if len(records)>=5000:issues.append({'category':'ENFORCEMENT_OBSERVATION_BUDGET'})
    return records[:5000],issues,{}


def parse_order(body):
    from .pdftext import extract
    extracted=extract(body);issues=list(extracted['issues']);blocks=[(p,t) for p,t,m in extracted['blocks']]
    first=' '.join(t for p,t in blocks if p.startswith('pdf/page[1]/'))
    ids=[]
    for label,prefix in [('SECURITIES EXCHANGE ACT OF 1934','34'),('SECURITIES ACT OF 1933','33'),
                         ('INVESTMENT ADVISERS ACT OF 1940','IA'),('INVESTMENT COMPANY ACT OF 1940','IC'),
                         ('ACCOUNTING AND AUDITING ENFORCEMENT','AAER')]:
        for match in re.finditer(label+r'\s+Release No\.\s*(\d+)',first,re.I):ids.append(prefix+'-'+match[1])
    files=FILE.findall(first);dates=[day(m) for m in re.findall(r'Release No\.\s*\d+\s*/\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4})',first,re.I)]
    if not ids:issues.append({'category':'ORDER_RELEASE_IDENTIFIERS_PENDING'})
    if len(set(dates))!=1:issues.append({'category':'ORDER_RELEASE_DATE_PENDING'})
    records=[_record('order_cover','pdf/page[1]/heading',{'release_ids':sorted(set(ids)),'administrative_file_ids':sorted(set(files)),
        'release_date_reported':dates[0] if dates and len(set(dates))==1 else None,'first_publication_at':None,
        'pdf_pages':extracted['pages'],'native_text_only':extracted['native_only'],'text_complete':extracted['text_complete'],
        'respondent_cik':None,'case_outcome_not_inferred':True},ids,files,'order_heading')]
    details=_body_records(blocks)
    for row in details:
        row['keys'].extend([('release',v,'document_primary_context_not_party_or_outcome_assignment') for v in sorted(set(ids))])
        row['keys'].extend([('admin_file',v,'document_primary_context_not_party_or_outcome_assignment') for v in sorted(set(files))])
        row['keys']=sorted(set(row['keys']))
    records.extend(details)
    return records,issues,{}


def _structured(records):return digest(dumps(records).encode())


def _load(store,source_id):
    out=[]
    for row in store.db.execute('SELECT * FROM en_rows WHERE source_id=? ORDER BY id',(source_id,)):
        keys=[tuple(k) for k in store.db.execute('SELECT namespace,value,basis FROM en_keys WHERE row_id=? ORDER BY namespace,value,basis',(row['id'],))]
        out.append({'kind':row['kind'],'locator':row['locator'],'data':json.loads(row['data']),'keys':keys})
    return out


def ingest(store,body,uri,source_kind):
    init(store);validate_url(uri);require_space(store.path.parent)
    if source_kind not in KINDS:raise ValueError('Unknown enforcement source kind')
    if len(body)>16*1024**2:raise ValueError('Enforcement source exceeds byte budget')
    sha=digest(body);parser=_version(source_kind);prior=store.db.execute('SELECT * FROM en_sources WHERE uri=? AND sha256=? AND parser=? AND source_kind=?',(uri,sha,parser,source_kind)).fetchone()
    if prior:
        records=_load(store,prior['id'])
        if len(records)!=prior['row_count'] or _structured(records)!=prior['structured_sha256']:raise ValueError('Enforcement structured cache damaged')
        return {'source_id':prior['id'],'rows':len(records),'cached':True,'status':prior['status']}
    if source_kind.endswith('_catalog'):records,issues,extra=parse_catalog(body,uri,source_kind)
    elif source_kind=='release':records,issues,extra=parse_release(body,uri)
    else:records,issues,extra=parse_order(body)
    # Parser metadata (e.g. actual pagination URLs) is structured, not retained HTML.
    if extra:records.append(_record('source_metadata','document/metadata',extra))
    status='review' if issues else 'parsed'
    with store.db:
        source_id=store.db.execute('INSERT INTO en_sources(uri,sha256,bytes,parser,source_kind,fetched_at,status,issues,row_count,structured_sha256) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (uri,sha,len(body),parser,source_kind,utcnow(),status,dumps(issues),len(records),_structured(records))).lastrowid
        for record in records:
            row_id=store.db.execute('INSERT INTO en_rows(source_id,kind,locator,data) VALUES(?,?,?,?)',(source_id,record['kind'],record['locator'],dumps(record['data']))).lastrowid
            for namespace,value,basis in record['keys']:store.db.execute('INSERT INTO en_keys VALUES(?,?,?,?)',(row_id,namespace,value,basis))
    return {'source_id':source_id,'rows':len(records),'cached':False,'status':status,'issues':issues}


def import_legacy(store,path):
    init(store);require_space(store.path.parent);path=Path(path).resolve()
    source=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True);source.row_factory=sqlite3.Row
    try:
        source.execute('BEGIN');rows=[dict(r) for r in source.execute('SELECT * FROM enforcement_actions ORDER BY id')]
        sha=digest(dumps(rows).encode())
    finally:source.close()
    with store.db:
        store.db.execute('INSERT OR IGNORE INTO en_legacy_snapshots VALUES(?,?,?,?)',(sha,str(path),utcnow(),len(rows)))
        for row in rows:
            data={'legacy_fields':row,'verification_state':'legacy_claim_not_source_verified','dates_not_proven_first_publication':True,
                'respondent_cik':None,'no_automatic_case_outcome':True}
            serialized=dumps(data)
            old=store.db.execute('SELECT row_sha256,data FROM en_legacy_claims WHERE snapshot_sha256=? AND source_row_id=?',(sha,row['id'])).fetchone()
            if old and (old['data']!=serialized or old['row_sha256']!=digest(serialized.encode())):raise ValueError('Legacy migrated claim damaged')
            store.db.execute('INSERT OR IGNORE INTO en_legacy_claims VALUES(?,?,?,?)',(sha,row['id'],digest(serialized.encode()),serialized))
        if store.db.execute('SELECT count(*) FROM en_legacy_claims WHERE snapshot_sha256=?',(sha,)).fetchone()[0]!=len(rows):raise ValueError('Legacy snapshot row count mismatch')
    return {'snapshot_sha256':sha,'legacy_claims':len(rows),'source_database_read_only':True,'network_requests':0,'verified_case_details':0}


def history(store,release=None,admin_file=None,limit=100,after_id=0,known_at=None):
    init(store)
    if not 1<=limit<=500 or after_id<0:raise ValueError('Invalid enforcement query window')
    if release and not RELEASE.fullmatch(release):raise ValueError('Explicit SEC release identifier required')
    if admin_file and not FILE.fullmatch(admin_file):raise ValueError('Explicit administrative file number required')
    args=[after_id,DETAIL_VERSION,VERSION];where=['r.id>?',"s.parser=CASE WHEN s.source_kind IN ('release','order_pdf') THEN ? ELSE ? END"]
    for value,namespace in [(release,'release'),(admin_file,'admin_file')]:
        if value:where.append('EXISTS(SELECT 1 FROM en_keys k WHERE k.row_id=r.id AND k.namespace=? AND k.value=?)');args.extend([namespace,value.upper()])
    if known_at:
        dt=datetime.fromisoformat(known_at.replace('Z','+00:00'))
        if dt.tzinfo is None:raise ValueError('known-at requires timezone')
        where.append('julianday(s.fetched_at)<=julianday(?)');args.append(dt.astimezone(timezone.utc).isoformat())
    records=[dict(r) for r in store.db.execute('SELECT r.*,s.uri,s.sha256,s.parser,s.source_kind,s.fetched_at,s.status,s.issues FROM en_rows r JOIN en_sources s ON s.id=r.source_id WHERE '+' AND '.join(where)+' ORDER BY r.id LIMIT ?',args+[limit+1])]
    more=len(records)>limit;records=records[:limit]
    for row in records:row['data']=json.loads(row['data']);row['issues']=json.loads(row['issues'])
    return {'rows':records,'has_more':more,'next_after_id':records[-1]['id'] if more else None,
        'scope':'source observations, not deduplicated cases or current outcomes; legacy claims queried separately','issuer_cik_mapping_confirmed':False}


def fetch(store,client,uri,source_kind,refresh=False):
    init(store);validate_url(uri)
    if source_kind not in KINDS:raise ValueError('Unknown enforcement source kind')
    prior=store.db.execute('SELECT * FROM en_sources WHERE uri=? AND parser=? AND source_kind=? ORDER BY id DESC LIMIT 1',(uri,_version(source_kind),source_kind)).fetchone()
    if prior and not refresh:
        records=_load(store,prior['id'])
        if len(records)!=prior['row_count'] or _structured(records)!=prior['structured_sha256']:raise ValueError('Enforcement structured cache damaged; refusing automatic HTTP fallback')
        return {'source_id':prior['id'],'cached':True,'network_requests':0,'status':prior['status']}
    response=client.get(uri,max_bytes=16*1024**2)
    return dict(ingest(store,response['body'],uri,source_kind),network_requests=1)


def legacy_history(store,release=None,limit=100,after_id=0,snapshot=None):
    init(store)
    if not 1<=limit<=500 or after_id<0 or release and not RELEASE.fullmatch(release):raise ValueError('Invalid legacy query window')
    args=[after_id];where='source_row_id>?'
    if release:where+=" AND json_extract(data,'$.legacy_fields.source_id')=?";args.append(release.upper())
    # Source-row pagination is unambiguous only within one logical snapshot.
    if snapshot:
        if not re.fullmatch(r'[0-9a-f]{64}',snapshot):raise ValueError('Exact legacy snapshot SHA required')
        where+=' AND snapshot_sha256=?';args.append(snapshot)
    elif store.db.execute('SELECT count(*) FROM en_legacy_snapshots').fetchone()[0]>1:
        raise ValueError('Multiple legacy snapshots; explicit snapshot query required')
    rows=[dict(r) for r in store.db.execute('SELECT * FROM en_legacy_claims WHERE '+where+' ORDER BY source_row_id,snapshot_sha256 LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['source_row_id'] if more else None,'verification_state':'legacy_claim_not_source_verified'}


def _frontier(store):
    from urllib.parse import urlsplit
    rows=store.db.execute("SELECT r.data,s.uri,s.id,s.source_kind FROM en_rows r JOIN en_sources s ON s.id=r.source_id WHERE r.kind='source_metadata' AND s.parser=?",(VERSION,)).fetchall()
    with store.db:
        for row in rows:
            parent=urlsplit(row['uri'])
            for item in json.loads(row['data']).get('pagination',[]):
                target=urlsplit(item['url'])
                if target.path!=parent.path or target.netloc!=parent.netloc:continue
                store.db.execute('INSERT OR IGNORE INTO en_catalog_frontier(uri,source_kind,discovered_from_source) VALUES(?,?,?)',(item['url'],row['source_kind'],row['id']))


def _catalog_backfill(store,client,max_pages=5,time_budget=60):
    import time
    from .http import DeferredRequest
    if not 1<=max_pages<=50 or not 0<time_budget<=600:raise ValueError('Invalid catalog acquisition budget')
    init(store);started=time.monotonic();reports=[];stopped=None
    for _ in range(max_pages):
        _frontier(store)
        candidate=store.db.execute('''SELECT f.* FROM en_catalog_frontier f WHERE NOT EXISTS
            (SELECT 1 FROM en_sources s WHERE s.uri=f.uri AND s.source_kind=f.source_kind AND s.parser=?) ORDER BY f.id LIMIT 1''',(VERSION,)).fetchone()
        if candidate is None:break
        if time.monotonic()-started>=time_budget:stopped='time_budget';break
        try:result=fetch(store,client,candidate['uri'],candidate['source_kind'])
        except DeferredRequest as exc:stopped='SEC_cooldown';reports.append({'uri':candidate['uri'],'error':str(exc),'until':exc.until});break
        reports.append(dict(result,uri=candidate['uri']))
        if result['status']!='parsed':stopped='source_schema_review';break
    _frontier(store)
    remaining=store.db.execute('''SELECT count(*) FROM en_catalog_frontier f WHERE NOT EXISTS
        (SELECT 1 FROM en_sources s WHERE s.uri=f.uri AND s.source_kind=f.source_kind AND s.parser=?)''',(VERSION,)).fetchone()[0]
    return {'results':reports,'stopped_reason':stopped,'discovered_pages_remaining':remaining,'full_history_confirmed':False,
        'scope':'observed same-path pagination only; no generated release URLs or all-history coverage claim'}


def catalog_backfill(store,client,max_pages=5,time_budget=60):
    import fcntl
    with Path(str(store.path)+'.enforcement-catalog.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return _catalog_backfill(store,client,max_pages,time_budget)
