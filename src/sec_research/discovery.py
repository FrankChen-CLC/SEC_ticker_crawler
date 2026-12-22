"""Bulk-first identity and filing discovery, including foreign and former issuers.

CIK is an entity identifier, not proof of US listing. No citizenship or form-based
exclusion is applied. Historical issuer links require explicit evidence.
"""
import gzip
import json
import re
import zipfile
import time
from pathlib import Path
from datetime import date
from urllib.parse import quote
from .common import accession, cik, digest, dumps, utcnow

CORE_FORMS = {
    "3","4","5","144","D","SCHEDULE 13D","SCHEDULE 13G","SC 13D","SC 13G",
    "8-K","6-K","10-K","10-Q","20-F","40-F","10-K405","10-KSB","10-QSB",
    "NT 10-K","NT 10-Q","NT 20-F","NT 11-K","NT 15D2",
    "UPLOAD","CORRESP","LETTER","N-PX","N-PX CTR",
    "S-1","S-3","S-3ASR","S-4","S-8","S-11","F-1","F-3","F-3ASR","F-4","F-10",
    "424B1","424B2","424B3","424B4","424B5","424B7","424B8","FWP","EFFECT","RW",
    "DEF 14A","DEFA14A","PRE 14A","DEFM14A","DEFA14C","DEF 14C","PX14A6G",
    "SC TO-I","SC TO-T","SC TO-C","SC 14D9","SC 13E3","SC 13E4","SC 13E4F",
    "25","25-NSE","15-12B","15-12G","15-15D","SD",
    '10-KT','10-QT','10KSB','10QSB','NT 10-KT','NT 10-QT','8-K12B','8-K12G3','8-K15D5',
    'SB-1','SB-2','SB-2MEF','S-1MEF','S-3MEF','F-1MEF','F-3MEF','S-4EF','F-4EF',
    'F-6','F-6EF','F-6 POS',
}
SUBMISSIONS_PARSER='submissions-v2-all-forms'
MEMBER_RECEIPTS='''CREATE TABLE IF NOT EXISTS submissions_member_receipts(
 package_sha256 TEXT NOT NULL,member TEXT NOT NULL,parser TEXT NOT NULL,cik TEXT NOT NULL,source_sha256 TEXT NOT NULL,
 rows INTEGER NOT NULL,reused_from_package TEXT,created_at TEXT NOT NULL,PRIMARY KEY(package_sha256,member,parser));
CREATE INDEX IF NOT EXISTS submissions_member_content ON submissions_member_receipts(cik,member,parser,source_sha256);
'''


def relevant(form):
    return re.sub(r"/A$", "", form.upper()) in CORE_FORMS


def archive_url(cik_value, acc, document):
    c, a = cik(cik_value), accession(acc)
    if not c or not a or not document or ".." in document.split("/"):
        raise ValueError("Unverified archive identity/path")
    # Prefix CIK of an accession can be a filing agent, never use as issuer.
    return "https://www.sec.gov/Archives/edgar/data/{}/{}/{}".format(c,a.replace("-",""),quote(document,safe="/"))


def _arrays(store, arrays, c, evidence):
    required = ("accessionNumber","form","filingDate")
    if any(not isinstance(arrays.get(k),list) for k in required):
        raise ValueError("Malformed submissions arrays")
    n = len(arrays["accessionNumber"])
    if any(len(arrays[k]) != n for k in arrays if isinstance(arrays[k],list)):
        raise ValueError("Unequal submissions array lengths")
    fields = {"filingDate":"filing_date","reportDate":"report_date","acceptanceDateTime":"accepted_at",
              "primaryDocument":"primary_document","items":"items"}
    for key in fields:
        if arrays.get(key) is not None and not isinstance(arrays[key],list):raise ValueError('Submissions field must be an array: '+key)
    rows=[]
    for i, a in enumerate(arrays["accessionNumber"]):
        row = {"accession":a,"form":arrays["form"][i]}
        # Preserve every catalog form, including historical/unknown families.
        # Parser support and body acquisition are separate from metadata scope.
        for src,dest in fields.items():
            row[dest] = (arrays.get(src) or [None] * n)[i] or None
        rows.append(row)
    return store.catalog_filings_many(rows,c,evidence=evidence)


def import_submissions(store, path, selected_ciks=None, max_members=None, time_budget=None, max_db_bytes=None, commit_members=100):
    """Read members directly; all history pages in ZIP, no expansion to disk.

    A selected_ciks filter is explicit and recorded as sample coverage. Default
    imports all entities, even unlisted/foreign ones, to avoid losing history.
    """
    from .space import require_space,LowSpace
    if max_members is not None and max_members<1:raise ValueError('Positive member budget required')
    if time_budget is not None and time_budget<=0:raise ValueError('Positive time budget required')
    if max_db_bytes is not None and max_db_bytes<=0:raise ValueError('Positive database budget required')
    if not 1<=commit_members<=1000:raise ValueError('Commit batch must be 1..1000 members')
    if store.db.in_transaction:raise ValueError('Submissions import needs its own transaction boundary')
    store.db.executescript(MEMBER_RECEIPTS)
    require_space(store.path.parent)
    selected = {cik(c) for c in selected_ciks} if selected_ciks else None
    if selected is not None and None in selected:raise ValueError('Invalid selected CIK')
    report = {"members":0,"filings":0,"failed_members":[],"matched_members":0,"sample":selected is not None,'promoted_complete_v1_members':0,'reused_unchanged_members':0,
              'attempted_members':0,'stopped_reason':None,'completed_members_total':0,'selection_completed':False}
    started=time.monotonic()
    def db_bytes():return sum(p.stat().st_size for p in [store.path,Path(str(store.path)+'-wal'),Path(str(store.path)+'-shm')] if p.exists())
    with open(path,"rb") as f:
        import hashlib
        h=hashlib.sha256()
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
        package=h.hexdigest()
    with zipfile.ZipFile(path) as z:
        names=set(z.namelist())
        if len(names)!=len(z.infolist()):raise ValueError('Duplicate submissions ZIP member names')
        members=[];seen_selected=set();excluded=[]
        for member in z.infolist():
            match = re.fullmatch(r"CIK(\d{10})(?:-submissions-\d+)?\.json",member.filename)
            if not match:
                excluded.append({'member':member.filename,'reason':'not_a_submissions_member'})
                continue
            c=cik(match.group(1))
            if not c:excluded.append({'member':member.filename,'reason':'invalid_CIK'});continue
            if selected is not None and c not in selected:continue
            members.append((member,c))
            if selected is not None:seen_selected.add(c)
        if not members:raise ValueError('No submissions members matched this import')
        done={r[0]:r[1] for r in store.db.execute("SELECT member,rows FROM bulk_checkpoints WHERE package_sha256=? AND parser=?",(package,SUBMISSIONS_PARSER))}
        prior={r[0]:r[1] for r in store.db.execute("SELECT member,rows FROM bulk_checkpoints WHERE package_sha256=? AND parser='submissions-v1'",(package,))}
        report['matched_members']=len(members);report['completed_members_total']=sum(m.filename in done for m,c in members)
        report['catalog_rows_completed_total']=sum(done.get(m.filename,0) for m,c in members)
        report['missing_requested_ciks']=sorted(selected-seen_selected) if selected else []
        report['package_sha256']=package
        # A focused cohort must not replace the full-package coverage record.
        coverage_scope=package if selected is None else package+':selection:'+digest(dumps(sorted(selected)).encode())
        report['coverage_scope']=coverage_scope
        report['input_path']=str(Path(path).resolve());report['archive_size_bytes']=Path(path).stat().st_size
        report['parser']=SUBMISSIONS_PARSER;report['form_scope']='all_catalog_forms'
        report['archive_members_total']=len(z.infolist());report['excluded_members']=excluded
        # Commit batches reduce fsync pressure; savepoints keep a malformed
        # member atomic. A crash rolls back only the current uncommitted batch.
        pending=0
        store.db.execute('BEGIN')
        def progress():
            report['elapsed_seconds']=round(time.monotonic()-started,3);report['database_bytes']=db_bytes()
            report['selection_completed']=report['completed_members_total']==report['matched_members'] and not report['missing_requested_ciks']
            report['catalog_form_conflicts_total']=store.db.execute('SELECT COUNT(*) FROM filing_catalog_conflicts').fetchone()[0]
            state='metadata_imported' if report['selection_completed'] and selected is None else 'partial'
            store.coverage('submissions',coverage_scope,state,**report)
        try:
          for member,c in members:
            if member.filename in done:continue
            if max_members is not None and report['attempted_members']>=max_members:report['stopped_reason']='member_budget';break
            if time_budget is not None and time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            if max_db_bytes is not None and db_bytes()>=max_db_bytes:report['stopped_reason']='database_budget';break
            try:require_space(store.path.parent)
            except LowSpace as exc:report['stopped_reason']='free_space_floor';report['space_error']=str(exc);break
            report['attempted_members']+=1
            store.db.execute('SAVEPOINT submissions_member')
            try:
                if member.file_size>64*1024*1024:raise ValueError("Unexpectedly large submissions member")
                body=z.read(member);j=json.loads(body)
                if not isinstance(j,dict):raise ValueError('Submissions member is not an object')
                if not j:raise ValueError("Empty SEC submissions object")
                if j.get("cik") and cik(j["cik"])!=c:raise ValueError("ZIP/member entity mismatch")
                arrays=j.get('filings',{}).get('recent',j)
                body_sha=digest(body)
                receipt=store.db.execute('''SELECT r.* FROM submissions_member_receipts r JOIN bulk_checkpoints b
                  ON b.package_sha256=r.package_sha256 AND b.member=r.member AND b.parser=r.parser AND b.rows=r.rows
                  WHERE r.cik=? AND r.member=? AND r.parser=? AND r.source_sha256=? ORDER BY r.created_at LIMIT 1''',
                  (c,member.filename,SUBMISSIONS_PARSER,body_sha)).fetchone()
                # Same ZIP SHA + member checkpoint + equal original catalog
                # row count proves v1 omitted no forms in this member. Avoid
                # rewriting millions of unchanged rows during scope upgrade.
                promote=member.filename in prior and isinstance(arrays.get('accessionNumber'),list) and prior[member.filename]==len(arrays['accessionNumber'])
                if receipt:
                    n=receipt['rows'];report['reused_unchanged_members']+=1
                elif promote:
                    n=prior[member.filename];report['promoted_complete_v1_members']+=1
                elif "filings" in j:
                    store.entity(dict(j,cik=c))
                    exchanges=j.get("exchanges") or [];tickers=j.get('tickers') or []
                    if not isinstance(exchanges,list) or not isinstance(tickers,list) or any(v is not None and (not isinstance(v,str) or not v) for v in exchanges) or any(not isinstance(v,str) or not v for v in tickers):
                        raise ValueError('Malformed submissions ticker/exchange arrays')
                    for symbol in tickers:
                        exchange=(exchanges[0] or '') if len(exchanges)==1 else ""
                        store.db.execute("""INSERT INTO securities(cik,symbol,exchange,source,observed_at)
                             VALUES(?,?,?,?,?) ON CONFLICT(cik,symbol,exchange,source) DO UPDATE SET observed_at=excluded.observed_at""",
                                             (c,symbol,exchange,"submissions.zip",utcnow()))
                    n=_arrays(store,j["filings"]["recent"],c,package+":"+member.filename)
                    # History references are coverage, not proof of downloaded bodies.
                    for page in j["filings"].get("files",[]):
                        name=page.get("name","")
                        if not re.fullmatch('CIK'+c.zfill(10)+r'-submissions-\d+\.json',name):raise ValueError('Historical page name does not match parent CIK')
                        if name not in names:
                            store.enqueue("submissions:"+name,"submissions","https://data.sec.gov/submissions/"+quote(name),{"cik":c,"expected":page})
                else:
                    n=_arrays(store,j,c,package+":"+member.filename)
                store.db.execute("INSERT INTO bulk_checkpoints VALUES(?,?,?,?,?)",(package,member.filename,SUBMISSIONS_PARSER,n,utcnow()))
                store.db.execute('INSERT INTO submissions_member_receipts VALUES(?,?,?,?,?,?,?,?)',
                    (package,member.filename,SUBMISSIONS_PARSER,c,body_sha,n,receipt['package_sha256'] if receipt else None,utcnow()))
                store.db.execute('RELEASE SAVEPOINT submissions_member')
                report["members"]+=1;report["filings"]+=n
                report['completed_members_total']+=1;report['catalog_rows_completed_total']+=n;done[member.filename]=n
            except (ValueError,KeyError,zipfile.BadZipFile) as exc:
                store.db.execute('ROLLBACK TO SAVEPOINT submissions_member');store.db.execute('RELEASE SAVEPOINT submissions_member')
                report["failed_members"].append({"member":member.filename,"error":str(exc)})
            pending+=1
            if pending>=commit_members:
                progress();store.db.commit();pending=0;store.db.execute('BEGIN')
          progress();store.db.commit()
        except BaseException:
            store.db.rollback();raise
    return report


def parse_master(body):
    if body[:2]==b"\x1f\x8b":body=gzip.decompress(body)
    text=body.decode("latin1")
    if "CIK|Company Name|Form Type|Date Filed|Filename" not in text:
        raise ValueError("SEC master index header missing; not an empty market")
    for line in text.splitlines():
        fields=line.split("|")
        if len(fields)!=5 or not fields[0].strip().isdigit():continue
        c,name,form,day,filename=fields
        if not relevant(form):continue
        match=re.search(r"(\d{10}-\d{2}-\d{6})\.txt$",filename)
        if not match:raise ValueError("Index has invalid accession: "+filename)
        yield {"accession":match.group(1),"cik":cik(c),"name":name,"form":form,"filing_date":day,"archive_path":filename}


def import_index(store, body, uri):
    count=0
    from itertools import islice
    rows=iter(parse_master(body))
    with store.db:
        while True:
            batch=list(islice(rows,1000))
            if not batch:break
            grouped={}
            for row in batch:grouped.setdefault(row['cik'],[]).append(row)
            for entity,claims in grouped.items():
                # Index CIK may be a reporting owner. Conflicting catalog
                # claims are quarantined; other rows and branches continue.
                store.catalog_filings_many(claims,entity,evidence=uri,role='index_filer')
            count+=len(batch)
        store.coverage("master_index",uri,"metadata_imported",rows=count,sha256=digest(body))
    return count


def plan_indexes(store, start_year=1993, end_year=None):
    today=date.today();end_year=end_year or today.year
    if start_year<1993 or end_year>today.year or start_year>end_year:
        raise ValueError("Available quarterly EDGAR index history starts 1993; invalid range")
    with store.db:
        for year in range(start_year,end_year+1):
            for q in range(1,5):
                if year==today.year and q>(today.month-1)//3+1:continue
                url="https://www.sec.gov/Archives/edgar/full-index/{}/QTR{}/master.gz".format(year,q)
                store.enqueue("index:{}Q{}".format(year,q),"master_index",url,{"year":year,"quarter":q})
        store.coverage("history_discovery","quarterly_indexes","planned",start_year=start_year,end_year=end_year,
                       note="Queue does not establish downloaded/parsed history; current quarter requires refresh")


def refresh_reasons(form):
    """All supported changes, including 13D/G and foreign reports, invalidate consumers."""
    if not relevant(form):return []
    base=re.sub(r"/A$","",form.upper())
    out=["issuer_timeline"]
    if base in {"SCHEDULE 13D","SCHEDULE 13G","SC 13D","SC 13G","3","4","5","144"}:out.append("ownership")
    if base in {"10-K","10-Q","20-F","40-F","6-K"}:out.append("financials")
    if base in {"8-K","6-K"} or base.startswith("NT "):out.append("risk")
    if base.startswith(("S-","F-","424B")):out.append("financing")
    return out
