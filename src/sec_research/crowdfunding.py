"""Form C official tables: source observations, never inferred capital raised.

All columns remain strings. Source CIK roles and amendments remain separate;
accession prefixes and intermediary CIKs are never issuer identity evidence.
"""
import csv
import hashlib
import io
import json
import re
import time
import zipfile
from pathlib import Path
from .common import accession, cik, date, digest, dumps, number, utcnow
from .bulk import file_sha, download
from .space import require_space

VERSION='form-c-tables-v1'
TABLES={
 'FORM_C_SUBMISSION.tsv': {'ACCESSION_NUMBER','SUBMISSION_TYPE','FILING_DATE','CIK'},
 'FORM_C_ISSUER_INFORMATION.tsv': {'ACCESSION_NUMBER','NAMEOFISSUER','COMMISSIONCIK'},
 'FORM_C_DISCLOSURE.tsv': {'ACCESSION_NUMBER','OFFERINGAMOUNT','MAXIMUMOFFERINGAMOUNT'},
 'FORM_C_ISSUER_SIGNATURE.tsv': {'ACCESSION_NUMBER','ID'},
 'FORM_C_ISSUER_JURISDICTIONS.tsv': {'ACCESSION_NUMBER','ID'},
 'FORM_C_SIGNATURE.tsv': {'ACCESSION_NUMBER','ID'},
 'FORM_C_COISSUER_INFORMATION.tsv': {'ACCESSION_NUMBER','ID','COISSUERCIK'},
}
REQUIRED=set(TABLES)-{'FORM_C_COISSUER_INFORMATION.tsv'}
SCHEMA='''
CREATE TABLE IF NOT EXISTS fc_packages(sha256 TEXT PRIMARY KEY,uri TEXT NOT NULL,bytes INTEGER NOT NULL,
 parser TEXT NOT NULL,imported_at TEXT NOT NULL,metadata_sha256 TEXT NOT NULL,rows INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS fc_members(package_sha256 TEXT NOT NULL REFERENCES fc_packages(sha256),
 name TEXT NOT NULL,sha256 TEXT NOT NULL,columns_json TEXT NOT NULL,rows INTEGER NOT NULL,
 structured_sha256 TEXT NOT NULL,PRIMARY KEY(package_sha256,name));
CREATE TABLE IF NOT EXISTS fc_rows(id INTEGER PRIMARY KEY,package_sha256 TEXT NOT NULL,
 member TEXT NOT NULL,row_number INTEGER NOT NULL,accession TEXT NOT NULL,issuer_cik TEXT,
 row_sha256 TEXT NOT NULL,data TEXT NOT NULL,
 FOREIGN KEY(package_sha256,member) REFERENCES fc_members(package_sha256,name),
 UNIQUE(package_sha256,member,row_number));
CREATE INDEX IF NOT EXISTS fc_accession ON fc_rows(package_sha256,accession,member);
CREATE INDEX IF NOT EXISTS fc_issuer ON fc_rows(issuer_cik,accession);
CREATE TABLE IF NOT EXISTS fc_schema_notes(package_sha256 TEXT NOT NULL REFERENCES fc_packages(sha256),
 member TEXT NOT NULL,details TEXT NOT NULL,PRIMARY KEY(package_sha256,member));
CREATE TABLE IF NOT EXISTS fc_publications(package_sha256 TEXT PRIMARY KEY REFERENCES fc_packages(sha256),
 available_at TEXT NOT NULL);
'''


def init(store):
    if store.db.in_transaction:raise ValueError('Form C requires its own transaction boundary')
    store.db.executescript(SCHEMA)


def _inventory(z):
    names=z.namelist()
    if len(names)!=len(set(names)):raise ValueError('Duplicate ZIP members')
    members=[m for m in z.infolist() if not m.is_dir() and m.filename.lower().endswith('.tsv')]
    bases=[Path(m.filename).name for m in members]
    if len(bases)!=len(set(bases)) or set(bases)-set(TABLES) or REQUIRED-set(bases):
        raise ValueError('Unknown, duplicate, or missing Form C table schema')
    if sum(m.file_size for m in members)>512*1024**2 or any(m.file_size>128*1024**2 for m in members):
        raise ValueError('Form C uncompressed size budget exceeded')
    metadata=[n for n in names if Path(n).name=='cf_metadata.json']
    if len(metadata)!=1:raise ValueError('Exactly one official metadata document required')
    if z.getinfo(metadata[0]).file_size>4*1024**2:raise ValueError('Metadata size budget exceeded')
    body=z.read(metadata[0]);meta=json.loads(body)
    return members,body,meta


def _cached(store,sha):
    members=store.db.execute('SELECT * FROM fc_members WHERE package_sha256=? ORDER BY name',(sha,)).fetchall()
    if not members:raise ValueError('Cached package missing members')
    total=0
    for member in members:
        h=hashlib.sha256();count=0
        columns=json.loads(member['columns_json'])
        for row in store.db.execute('SELECT row_number,row_sha256,data,accession,issuer_cik FROM fc_rows WHERE package_sha256=? AND member=? ORDER BY row_number',(sha,member['name'])):
            data=json.loads(row['data']);base=Path(member['name']).name
            if set(data)!=set(columns) or accession(data.get('ACCESSION_NUMBER'))!=row['accession']:
                raise ValueError('Cached Form C fields/index mismatch')
            issuer=cik(data.get('CIK')) if base=='FORM_C_SUBMISSION.tsv' else cik(data.get('COISSUERCIK')) if base=='FORM_C_COISSUER_INFORMATION.tsv' else None
            if issuer!=row['issuer_cik']:raise ValueError('Cached Form C issuer index mismatch')
            h.update(dumps(list(row)[:3]).encode()+b'\n');count+=1
        if count!=member['rows'] or h.hexdigest()!=member['structured_sha256']:
            raise ValueError('Cached Form C structured hash/count mismatch')
        total+=count
    p=store.db.execute('SELECT * FROM fc_packages WHERE sha256=?',(sha,)).fetchone()
    if total!=p['rows'] or p['parser']!=VERSION:raise ValueError('Cached Form C package incompatible')
    return {'package_sha256':sha,'members':len(members),'rows':total,'cached':True}


def _publish(store,sha):
    # A second transaction records availability after the data commit. A crash
    # in between leaves no historical-availability claim until cache validation.
    with store.db:store.db.execute('INSERT OR IGNORE INTO fc_publications VALUES(?,?)',(sha,utcnow()))


def ingest(store,path,source_url):
    """Atomic whole package import, preserving original fields and physical lines."""
    from .http import validate_url
    validate_url(source_url);init(store);require_space(store.path.parent)
    path=Path(path);sha=file_sha(path)
    if store.db.execute('SELECT 1 FROM fc_packages WHERE sha256=?',(sha,)).fetchone():
        report=_cached(store,sha);_publish(store,sha);return report
    csv.field_size_limit(4*1024**2)
    with zipfile.ZipFile(path) as z:
        members,body,meta=_inventory(z)
        declared={Path(t['url']).name:t['tableSchema'] for t in meta['tables']}
        if len(declared)!=len(meta['tables']) or {Path(m.filename).name for m in members}!=set(declared):
            raise ValueError('ZIP/metadata table set differs')
        count=0
        with store.db:
            store.db.execute('INSERT INTO fc_packages VALUES(?,?,?,?,?,?,?)',(sha,source_url,path.stat().st_size,VERSION,utcnow(),digest(body),0))
            for m in sorted(members,key=lambda m:m.filename):
                base=Path(m.filename).name;raw=z.read(m);rows=0;h=hashlib.sha256();keys=set()
                reader=csv.reader(io.StringIO(raw.decode('utf-8-sig'),newline=''),delimiter='\t',quoting=csv.QUOTE_NONE,strict=True)
                columns=next(reader)
                if len(columns)!=len(set(columns)) or TABLES[base]-set(columns):raise ValueError('Required columns absent or repeated: '+base)
                declared_columns=[c['name'] for c in declared[base]['columns']]
                # SEC metadata uses lower-case id in jurisdictions and a different
                # column order in modern issuer information. Map by unique name,
                # always read values using the actual source header order.
                folded={c.upper():c for c in columns}
                if len(folded)!=len(columns) or len(set(c.upper() for c in declared_columns))!=len(declared_columns) or set(folded)!=set(c.upper() for c in declared_columns):
                    raise ValueError('Metadata/header mismatch: '+base)
                if columns!=declared_columns:
                    store.db.execute('INSERT INTO fc_schema_notes VALUES(?,?,?)',(sha,m.filename,dumps({'reason':'metadata_case_or_order_differs','source_columns':columns,'metadata_columns':declared_columns})))
                pk=declared[base].get('primaryKey');pk=[pk] if isinstance(pk,str) else pk
                if not pk or any(k.upper() not in folded for k in pk):raise ValueError('Unusable metadata primary key')
                pk=[folded[k.upper()] for k in pk]
                store.db.execute('INSERT INTO fc_members VALUES(?,?,?,?,?,?)',(sha,m.filename,digest(raw),dumps(columns),0,''))
                # QUOTE_NONE means one source record per physical line.
                lines=raw.splitlines(keepends=True)
                for values in reader:
                    line=reader.line_num
                    if len(values)!=len(columns):raise ValueError('Malformed Form C row '+m.filename+':'+str(line))
                    data=dict(zip(columns,values));acc=accession(data['ACCESSION_NUMBER'])
                    if not acc:raise ValueError('Invalid accession at '+m.filename+':'+str(line))
                    key=tuple(data[k] for k in pk)
                    if key in keys:raise ValueError('Duplicate metadata primary key at '+m.filename+':'+str(line))
                    keys.add(key)
                    issuer=cik(data.get('CIK')) if base=='FORM_C_SUBMISSION.tsv' else cik(data.get('COISSUERCIK')) if base=='FORM_C_COISSUER_INFORMATION.tsv' else None
                    reported=data.get('CIK') if base=='FORM_C_SUBMISSION.tsv' else data.get('COISSUERCIK') if base=='FORM_C_COISSUER_INFORMATION.tsv' else None
                    if reported and issuer is None:raise ValueError('Invalid explicit issuer CIK')
                    serialized=dumps(data);rowsha=digest(lines[line-1])
                    store.db.execute('INSERT INTO fc_rows(package_sha256,member,row_number,accession,issuer_cik,row_sha256,data) VALUES(?,?,?,?,?,?,?)',
                        (sha,m.filename,line,acc,issuer,rowsha,serialized))
                    h.update(dumps([line,rowsha,serialized]).encode()+b'\n');rows+=1
                    if rows%2000==0:require_space(store.path.parent)
                    if rows>1000000:raise ValueError('Member row budget exceeded')
                store.db.execute('UPDATE fc_members SET rows=?,structured_sha256=? WHERE package_sha256=? AND name=?',(rows,h.hexdigest(),sha,m.filename));count+=rows
            # No orphaned disclosures or co-issuers can silently become issuer records.
            orphan=store.db.execute("SELECT 1 FROM fc_rows r WHERE r.package_sha256=? AND NOT EXISTS (SELECT 1 FROM fc_rows s WHERE s.package_sha256=r.package_sha256 AND s.accession=r.accession AND (s.member='FORM_C_SUBMISSION.tsv' OR s.member LIKE '%/FORM_C_SUBMISSION.tsv')) LIMIT 1",(sha,)).fetchone()
            if orphan:raise ValueError('Form C detail without submission identity')
            store.db.execute('UPDATE fc_packages SET rows=? WHERE sha256=?',(count,sha))
    _publish(store,sha)
    return {'package_sha256':sha,'members':len(members),'rows':count,'cached':False,'parser':VERSION}


def history(store,issuer_cik,limit=100,after_id=0,known_at=None):
    init(store);issuer=cik(issuer_cik)
    if not issuer or not 1<=limit<=500 or after_id<0:raise ValueError('Invalid query window')
    where='';args=[issuer,after_id]
    if known_at:
        from datetime import datetime,timezone
        dt=datetime.fromisoformat(known_at.replace('Z','+00:00'))
        if dt.tzinfo is None:raise ValueError('known-at needs timezone')
        known_at=dt.astimezone(timezone.utc).isoformat(timespec='seconds');where=' AND a.available_at<=?';args.append(known_at)
    args.append(limit+1)
    seeds=store.db.execute('SELECT r.*,p.uri,p.imported_at,a.available_at FROM fc_rows r JOIN fc_packages p ON p.sha256=r.package_sha256 LEFT JOIN fc_publications a ON a.package_sha256=p.sha256 WHERE r.issuer_cik=? AND r.id>?'+where+' ORDER BY r.id LIMIT ?',args).fetchall()
    more=len(seeds)>limit;out=[]
    for seed in seeds[:limit]:
        sources=store.db.execute('SELECT r.*,m.sha256 member_sha256 FROM fc_rows r JOIN fc_members m ON m.package_sha256=r.package_sha256 AND m.name=r.member WHERE r.package_sha256=? AND r.accession=? ORDER BY r.member,r.row_number LIMIT 5001',(seed['package_sha256'],seed['accession'])).fetchall()
        if len(sources)>5000:
            out.append({'id':seed['id'],'accession':seed['accession'],'state':'review','reason':'source_row_budget'});continue
        detail=[]
        for row in sources:
            fields=json.loads(row['data']);base=Path(row['member']).name;normalized={};issues=[]
            if base=='FORM_C_DISCLOSURE.tsv':
                for key,value in fields.items():
                    if key in {'NOOFSECURITYOFFERED','PRICE','OFFERINGAMOUNT','MAXIMUMOFFERINGAMOUNT','CURRENTEMPLOYEES'} or key.startswith(('TOTALASSET','CASHEQUI','ACTRECEIVED','SHORTTERMDEBT','LONGTERMDEBT','REVENUE','COSTGOODSSOLD','TAXPAID','NETINCOME')):
                        normalized[key]=number(value)
                        if value.strip() and normalized[key] is None:issues.append({'field':key,'reason':'invalid_decimal'})
            if base=='FORM_C_SUBMISSION.tsv':
                normalized['filing_date']=date(fields.get('FILING_DATE'))
                if normalized['filing_date'] is None:issues.append({'field':'FILING_DATE','reason':'invalid_date'})
            detail.append({'member':row['member'],'member_sha256':row['member_sha256'],'row_number':row['row_number'],
                'row_sha256':row['row_sha256'],'fields':fields,'normalized':normalized,'issues':issues})
        out.append({'id':seed['id'],'accession':seed['accession'],'matched_role':'issuer' if Path(seed['member']).name=='FORM_C_SUBMISSION.tsv' else 'coissuer',
            'package_sha256':seed['package_sha256'],'source_url':seed['uri'],'known_at':seed['available_at'],'import_started_at':seed['imported_at'],
            'accepted_at':None,'reported_amounts_are_not_actual_capital_raised':True,'observations':detail})
    return {'parser':VERSION,'issuer_cik':issuer,'records':out,'has_more':more,'next_after_id':seeds[limit-1]['id'] if more else None,
        'scope':'source filings and amendments, not deduplicated offerings; no public acceptance time or listed-stock inference'}


def backfill(store,client,catalog_file,directory,start_index=0,max_packages=10,time_budget=180):
    init(store)
    if start_index<0 or not 1<=max_packages<=100 or time_budget<=0:raise ValueError('Invalid backfill budget')
    body=Path(catalog_file).read_bytes();catalog=json.loads(body);packages=catalog['packages']
    if start_index>len(packages):raise ValueError('Cursor past catalog')
    started=time.monotonic();reports=[];cursor=start_index;stopped=None
    for item in list(reversed(packages))[start_index:start_index+max_packages]:
        if time.monotonic()-started>=time_budget:stopped='time_budget';break
        from .http import DeferredRequest
        from .space import LowSpace
        try:
            meta=download(client,item['url'],directory,max_bytes=64*1024**2)
            report=ingest(store,Path(directory)/meta['artifact'],item['url'])
        except (ValueError,OSError,DeferredRequest,LowSpace) as exc:
            reports.append({'url':item['url'],'state':'deferred_or_review','error':str(exc)})
            stopped='deferred_or_review';break
        reports.append(report);cursor+=1
    return {'catalog_sha256':digest(body),'expected_packages':len(packages),'next_index':cursor,'packages':reports,
        'stopped_reason':stopped,'catalog_window_finished':cursor==len(packages),'full_historical_coverage_confirmed':False}
