"""Official package catalog, verified downloads, and direct ZIP member ingestion.

Never expands a ZIP to a directory. A package may be deleted only explicitly
after successful import. Structured as-filed tables retain source row numbers,
not the complete original HTML/XML. Schemas are inspected, not guessed by URL.
"""
import csv
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urljoin
from lxml import html
from .common import accession,cik,digest,dumps,number,utcnow
from .http import validate_url
from .xmlparse import result
from .space import require_space

CATALOGS={
 "form_c":"https://www.sec.gov/data-research/sec-markets-data/crowdfunding-offerings-data-sets",
 "ftd":"https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data",
 "notes":"https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets",
 "financial_statements":"https://www.sec.gov/data-research/sec-markets-data/financial-statement-data-sets",
 "form_d":"https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets",
 "insider_345":"https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets",
 "13f":"https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets",
 "nport":"https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets",
}
SNAPSHOTS={"submissions":"https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip",
 "companyfacts":"https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"}


def file_sha(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()


def catalog(body,url):
    root=html.fromstring(body);links=[]
    for a in root.xpath("//a[@href]"):
        target=urljoin(url,a.get("href"))
        if not re.search(r"\.zip(?:$|\?)",target,re.I):continue
        validate_url(target)
        if target not in {x["url"] for x in links}:
            links.append({"url":target,"label":" ".join(a.itertext()).strip()})
    if not links:raise ValueError("No official ZIP links found; catalog schema/reachability needs review")
    return links


def download(client,url,directory,max_bytes=3*1024**3,min_free=10*1024**3,refresh=False,restart_partial=False):
    """Pinned Range resume, conditional refresh, CRC/hash publication, no expansion."""
    from .space import require_space
    if max_bytes<=0 or min_free<0:raise ValueError('Positive byte budget and nonnegative free-space floor required')
    getattr(client,'validate_url',validate_url)(url);directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    if directory.is_symlink():raise ValueError("Package directory may not be symlinked")
    key=digest(url.encode());manifest=directory/(key+".json")
    part=directory/(key+".part");transfer=directory/(key+".transfer.json")
    def atomic_json(path,data):
        temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(dumps(data));temp.replace(path)
    def cached():
        if not manifest.exists():return None
        m=json.loads(manifest.read_text());name=m.get('artifact','')
        if not re.fullmatch(r'[0-9a-f]{64}\.zip',name) or name!=m.get('sha256','')+'.zip':
            raise ValueError('Unsafe package manifest artifact')
        artifact=directory/name
        if artifact.is_symlink():raise ValueError('Package artifact symlink refused')
        if not artifact.exists() and m.get('pruned_at'):return None
        if not artifact.exists() or file_sha(artifact)!=m['sha256'] or not zipfile.is_zipfile(artifact):
            raise ValueError('Cached package/hash mismatch; refusing silent replacement')
        return m
    import fcntl
    with open(directory/(key+".lock"),"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for path in (manifest,part,transfer):
            if path.is_symlink():raise ValueError('Symlinked transfer file refused')
        prior=cached()
        if prior and not refresh:return dict(prior,cached=True)
        require_space(directory,min_free=min_free)
        state=json.loads(transfer.read_text()) if transfer.exists() else {}
        if state and state.get('url')!=url:raise ValueError('Transfer URL mismatch')
        if restart_partial:
            restarted_bytes=part.stat().st_size if part.exists() else 0
            if part.exists():part.unlink()
            if transfer.exists():transfer.unlink()
            atomic_json(directory/(key+'.restart.json'),{'url':url,'discarded_partial_bytes':restarted_bytes,'at':utcnow()})
            state={}
        offset=part.stat().st_size if part.exists() else 0
        validator=state.get('etag') or state.get('last_modified')
        # Unpinned bytes cannot safely be appended. Retain them for inspection;
        # refuse automatic re-download rather than silently wasting bandwidth.
        if offset and not validator:raise ValueError('Partial download has no stable validator; explicit --restart-partial required')
        headers={'Accept-Encoding':'identity'}
        if offset:
            headers.update(Range='bytes={}-'.format(offset),**{'If-Range':validator})
        elif prior and refresh:
            if prior.get('etag'):headers['If-None-Match']=prior['etag']
            elif prior.get('last_modified'):headers['If-Modified-Since']=prior['last_modified']
        mode='r+b' if part.exists() else 'w+b'
        with part.open(mode) as raw:
            class GuardedSink:
                def write(self,chunk):
                    if raw.tell()+len(chunk)>max_bytes:raise ValueError('Package exceeds explicit byte budget')
                    require_space(directory,reserve=len(chunk),min_free=min_free)
                    raw.write(chunk)
            def response_headers(response):
                nonlocal state,offset
                h=response.headers;status=response.status_code
                if status==304:
                    if not prior:raise ValueError('304 without verified prior artifact')
                    return
                if status==416:
                    match=re.fullmatch(r'bytes \*/(\d+)',h.get('Content-Range',''))
                    if not match or int(match[1])!=offset or state.get('expected_bytes')!=offset:
                        raise ValueError('Invalid Range completion response')
                    return
                if status not in (200,206):return
                encoding=h.get('Content-Encoding','identity').lower()
                if encoding not in ('','identity'):raise ValueError('Range download requires unencoded response')
                new_etag=h.get('ETag');new_last=h.get('Last-Modified')
                strong_etag=new_etag if new_etag and not new_etag.startswith('W/') else None
                if status==206:
                    match=re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',h.get('Content-Range',''))
                    if not match or int(match[1])!=offset or int(match[2])<offset:
                        raise ValueError('Content-Range does not match retained bytes')
                    total=int(match[3])
                    if int(match[2])>=total:raise ValueError('Invalid Content-Range total')
                    if state.get('expected_bytes') not in (None,total):raise ValueError('Pinned package length changed')
                    if state.get('etag') and new_etag!=state['etag']:raise ValueError('Pinned ETag changed during Range response')
                    if not state.get('etag') and state.get('last_modified') and new_last!=state['last_modified']:
                        raise ValueError('Pinned Last-Modified changed during Range response')
                    raw.seek(offset)
                else:
                    # If-Range deliberately allows a full new 200 representation.
                    # Start fresh instead of appending it to the old snapshot.
                    raw.seek(0);raw.truncate();offset=0
                    total=int(h['Content-Length']) if h.get('Content-Length') else None
                if total is not None:
                    if total>max_bytes:raise ValueError('Package exceeds explicit byte budget')
                    require_space(directory,reserve=max(0,total-offset),min_free=min_free)
                state={'url':url,'expected_bytes':total,'etag':strong_etag,'last_modified':new_last,
                       'started_at':state.get('started_at',utcnow()),'headers_checked_at':utcnow()}
                atomic_json(transfer,state)
            response=client.get(url,max_bytes=max_bytes,sink=GuardedSink(),headers=headers,
                                on_headers=response_headers,allowed_statuses={304,416})
            raw.flush()
            if response.get('status')==304:return dict(prior,cached=True,not_modified=True)
        size=part.stat().st_size
        if state.get('expected_bytes') is not None and size!=state['expected_bytes']:
            raise ValueError('Partial package retained for resume: {} of {}'.format(size,state['expected_bytes']))
        if not zipfile.is_zipfile(part):raise ValueError('Official response was not complete ZIP')
        with zipfile.ZipFile(part) as z:
            bad=z.testzip()
            if bad:raise ValueError('ZIP CRC failed: '+bad)
        sha=file_sha(part);artifact=sha+'.zip';target=directory/artifact
        if target.is_symlink():raise ValueError('Hash artifact is symlinked')
        part.replace(target)
        meta={'url':url,'sha256':sha,'artifact':artifact,'bytes':size,'downloaded_at':utcnow(),
              'last_modified':state.get('last_modified'),'etag':state.get('etag')}
        # Keep ownership receipts for superseded nightly snapshots so their
        # verified ZIPs remain eligible for explicit cleanup after a refresh.
        if prior:atomic_json(directory/(key+'.'+prior['sha256']+'.receipt.json'),prior)
        atomic_json(directory/(key+'.'+sha+'.receipt.json'),meta)
        atomic_json(manifest,meta)
        if transfer.exists():transfer.unlink()
        return dict(meta,resumed_from=offset)


TABLE_SCHEMA="""
CREATE TABLE IF NOT EXISTS bulk_packages(sha256 TEXT PRIMARY KEY,dataset TEXT NOT NULL,uri TEXT NOT NULL,bytes INTEGER NOT NULL,imported_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bulk_table_schemas(package_sha256 TEXT NOT NULL,member TEXT NOT NULL,columns TEXT NOT NULL,PRIMARY KEY(package_sha256,member));
CREATE TABLE IF NOT EXISTS bulk_rows(
 package_sha256 TEXT NOT NULL REFERENCES bulk_packages(sha256),member TEXT NOT NULL,row_number INTEGER NOT NULL,
 accession TEXT,cik TEXT,tag TEXT,taxonomy_version TEXT,dimh TEXT,data TEXT NOT NULL,
 PRIMARY KEY(package_sha256,member,row_number));
CREATE INDEX IF NOT EXISTS bulk_accession ON bulk_rows(accession,member);
CREATE INDEX IF NOT EXISTS bulk_package_accession ON bulk_rows(package_sha256,accession,member);
CREATE INDEX IF NOT EXISTS bulk_tag ON bulk_rows(tag,taxonomy_version);
CREATE INDEX IF NOT EXISTS bulk_dim ON bulk_rows(package_sha256,dimh);
"""


def import_tables(store,path,dataset,uri=None,selected_accessions=None,max_members=None,time_budget=None):
    """Lossless structured table import; keeps numeric strings and all columns.

    Suitable for Notes SUB/NUM/TXT/REN/PRE/CAL/DIM/TAG, DERA Form D, 345,
    13F and NPORT tabular packages. Normalized semantic projections are separate;
    importing table rows does not claim those projections are production-ready.
    """
    import time
    if max_members is not None and max_members<1 or time_budget is not None and time_budget<=0:raise ValueError('Positive table import budgets required')
    started=time.monotonic();processed=0
    require_space(store.path.parent)
    path=Path(path);sha=file_sha(path);uri=uri or path.resolve().as_uri()
    selected={accession(x) for x in selected_accessions} if selected_accessions else None
    if selected is not None and None in selected:raise ValueError("Invalid selected accession")
    selection_key=digest(dumps(sorted(selected)).encode()) if selected else "all"
    store.db.executescript(TABLE_SCHEMA);report={"dataset":dataset,"package_sha256":sha,"tables":{},"schemas":{},"sample":selected is not None,'complete':False,'stopped_reason':None}
    csv.field_size_limit(100_000_000)
    with store.db:
        previous=store.db.execute('SELECT dataset FROM bulk_packages WHERE sha256=?',(sha,)).fetchone()
        if previous and previous[0]!=dataset:raise ValueError('Package previously registered with a different dataset')
        store.db.execute("INSERT OR IGNORE INTO bulk_packages VALUES(?,?,?,?,?)",(sha,dataset,uri,path.stat().st_size,utcnow()))
    with zipfile.ZipFile(path) as z:
        tables=[m for m in z.infolist() if m.filename.lower().endswith((".tsv",".txt",".csv")) and not m.is_dir()]
        order={"sub.tsv":0,"num.tsv":1,"pre.tsv":2,"cal.tsv":3,"txt.tsv":4,"ren.tsv":5,"dim.tsv":6,"tag.tsv":7}
        tables.sort(key=lambda m:order.get(m.filename.rsplit('/',1)[-1].lower(),0))
        dim_refs=set();tag_refs=set()
        if selected:
            # Restarted sample imports still need references from completed NUM/PRE/CAL.
            for stored in store.db.execute("SELECT data FROM bulk_rows WHERE package_sha256=?",(sha,)):
                values={k.lower():v for k,v in json.loads(stored[0]).items()}
                if accession(values.get('adsh') or values.get('accessionnumber')) not in selected:continue
                if values.get('dimh'):dim_refs.add(values['dimh'])
                for t,v in [('tag','version'),('ptag','pversion'),('ctag','cversion')]:
                    if values.get(t):tag_refs.add((values[t],values.get(v)))
        if not tables:raise ValueError("No structured tables in package")
        for member in tables:
            parser="tables-v2:"+dataset+":"+selection_key
            checkpoint=store.db.execute("SELECT rows FROM bulk_checkpoints WHERE package_sha256=? AND member=? AND parser=?",(sha,member.filename,parser)).fetchone()
            if checkpoint:
                report["tables"][member.filename]={"rows":checkpoint[0],"cached":True}
                schema=store.db.execute('SELECT columns FROM bulk_table_schemas WHERE package_sha256=? AND member=?',(sha,member.filename)).fetchone()
                if schema:report['schemas'][member.filename]=json.loads(schema[0])
                else:
                    old=store.db.execute('SELECT data FROM bulk_rows WHERE package_sha256=? AND member=? LIMIT 1',(sha,member.filename)).fetchone()
                    if old:
                        columns=list(json.loads(old[0]))
                        with store.db:store.db.execute('INSERT OR IGNORE INTO bulk_table_schemas VALUES(?,?,?)',(sha,member.filename,dumps(columns)))
                        report['schemas'][member.filename]=columns
                continue
            if max_members is not None and processed>=max_members:report['stopped_reason']='member_budget';break
            if time_budget is not None and time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            delimiter="," if member.filename.lower().endswith(".csv") else "\t"
            with z.open(member) as stream:
                reader=csv.DictReader(io.TextIOWrapper(stream,encoding="utf-8-sig",newline=""),delimiter=delimiter,
                                      quoting=csv.QUOTE_NONE if delimiter=='\t' else csv.QUOTE_MINIMAL)
                if not reader.fieldnames or len(reader.fieldnames)<2:
                    raise ValueError("Not a delimited table: "+member.filename)
                if len(set(reader.fieldnames))!=len(reader.fieldnames):raise ValueError("Duplicate table headers")
                report["schemas"][member.filename]=reader.fieldnames
                count=0
                # Member transaction: interruption rolls back this member only.
                with store.db:
                    store.db.execute('INSERT OR REPLACE INTO bulk_table_schemas VALUES(?,?,?)',(sha,member.filename,dumps(reader.fieldnames)))
                    for line,row in enumerate(reader,2):
                        if line%2000==0:require_space(store.path.parent)
                        if None in row or any(v is None for v in row.values()):raise ValueError("Malformed table row {}:{}".format(member.filename,line))
                        keys={k.lower():v for k,v in row.items()}
                        acc=accession(keys.get("adsh") or keys.get("accession_number") or keys.get("accessionnumber"))
                        c=cik(keys.get("cik") or keys.get("issuer_cik") or keys.get("issuercik"))
                        name=member.filename.rsplit('/',1)[-1].lower()
                        if selected:
                            if name=='dim.tsv':
                                if (keys.get('dimhash') or keys.get('dimh')) not in dim_refs:continue
                            elif name=='tag.tsv':
                                if (keys.get('tag'),keys.get('version')) not in tag_refs:continue
                            elif acc not in selected:continue
                            if keys.get('dimh'):dim_refs.add(keys['dimh'])
                            for t,v in [('tag','version'),('ptag','pversion'),('ctag','cversion')]:
                                if keys.get(t):tag_refs.add((keys[t],keys.get(v)))
                        store.db.execute("INSERT OR IGNORE INTO bulk_rows VALUES(?,?,?,?,?,?,?,?,?)",(
                            sha,member.filename,line,acc,c,keys.get("tag"),keys.get("version"),keys.get("dimh") or keys.get("dimhash"),dumps(row)))
                        count+=1
                    store.db.execute("INSERT INTO bulk_checkpoints VALUES(?,?,?,?,?)",(sha,member.filename,parser,count,utcnow()))
                report["tables"][member.filename]={"rows":count,"cached":False}
                processed+=1
        report['complete']=len(report['tables'])==len(tables)
    from .availability import table_receipts
    report['availability']=table_receipts(store,sha,dataset,report['tables'],selected)
    state='sample_imported' if selected else 'structured_tables_imported' if report['availability']['schema_verified'] else 'unverified_package_schema'
    with store.db:store.coverage(dataset,sha+":"+selection_key,state,**{k:v for k,v in report.items() if k!="dataset"})
    return report


def import_companyfacts(store,path,selected_ciks=None):
    """Per-member atomic import, preserving every as-filed revision and currency."""
    require_space(store.path.parent)
    from .availability import install,record
    install(store)
    sha=file_sha(path);selected={cik(c) for c in selected_ciks} if selected_ciks else None
    if selected is not None and None in selected:raise ValueError('Invalid selected CIK')
    report={"members":0,"facts":0,"empty_members":[],"failed_members":[],"matched_members":0,"sample":selected is not None}
    seen_ciks=set()
    with zipfile.ZipFile(path) as z:
        for m in z.infolist():
            match=re.fullmatch(r"CIK(\d{10})\.json",m.filename)
            if not match:continue
            c=cik(match.group(1))
            if selected is not None and c not in selected:continue
            if c is None:raise ValueError('Invalid CIK in CompanyFacts member name')
            seen_ciks.add(c);report['matched_members']+=1
            require_space(store.path.parent)
            if store.db.execute("SELECT 1 FROM bulk_checkpoints WHERE package_sha256=? AND member=? AND parser='companyfacts-v1'",(sha,m.filename)).fetchone():continue
            if m.file_size>128*1024*1024:raise ValueError("CompanyFacts member exceeds memory budget")
            try:
                from decimal import Decimal
                body=z.read(m);j=json.loads(body,parse_float=Decimal)
                if not isinstance(j,dict):raise ValueError('CompanyFacts member is not an object')
                if not j:
                    report["empty_members"].append(m.filename)
                    with store.db:
                        store.coverage("companyfacts_member",sha+'/'+m.filename,"unavailable",reason="SEC empty object",package_sha256=sha,sha256=digest(body))
                        store.db.execute('INSERT OR IGNORE INTO bulk_checkpoints VALUES(?,?,?,?,?)',(sha,m.filename,'companyfacts-v1',0,utcnow()))
                    continue
                if j.get("cik") and cik(j["cik"])!=c:raise ValueError("CompanyFacts CIK mismatch")
                if not isinstance(j.get('facts'),dict):raise ValueError('CompanyFacts facts mapping missing')
                # One source per entity snapshot; accepted time belongs to the
                # accession, not to the later bulk snapshot collection date.
                rows=[]
                for taxonomy,tags in j.get("facts",{}).items():
                    for tag,meta in tags.items():
                        for unit,values in meta.get("units",{}).items():
                            for n,value in enumerate(values):
                                exact=number(value.get("val"))
                                if exact is None:raise ValueError("Invalid numeric CompanyFacts value")
                                rows.append({"kind":"financial_fact","issuer_cik":c,"period_start":value.get("start"),"period_end":value.get("end"),
                                    "concept":taxonomy+":"+tag,"value":exact,"unit":unit,"locator":"/facts/{}/{}/units/{}/{}".format(taxonomy,tag,unit,n),
                                    "data":{"accession":value.get("accn"),"filed":value.get("filed"),"form":value.get("form"),
                                            "fy":value.get("fy"),"fp":value.get("fp"),"frame":value.get("frame"),"label":meta.get("label"),"snapshot_only":True}})
                store.ingest(body,"https://data.sec.gov/api/xbrl/companyfacts/"+m.filename,None,result("companyfacts",rows),sha,m.filename)
                with store.db:
                    for acc in {row['data']['accession'] for row in rows if accession(row['data'].get('accession'))}:
                        record(store,acc,'standard_entity_facts',sha,issuer_cik=c,source_member=m.filename)
                    store.db.execute("INSERT INTO bulk_checkpoints VALUES(?,?,?,?,?)",(sha,m.filename,"companyfacts-v1",len(rows),utcnow()))
                report["members"]+=1;report["facts"]+=len(rows)
            except (ValueError,KeyError) as exc:report["failed_members"].append({"member":m.filename,"error":str(exc)})
    if not report['matched_members']:raise ValueError('No CompanyFacts members matched this import')
    report['missing_requested_ciks']=sorted(selected-seen_ciks) if selected else []
    report['unavailable_members_verified']=True
    with store.db:store.coverage("companyfacts",sha,"partial" if selected or report["failed_members"] else "snapshot_imported",**report)
    return report
