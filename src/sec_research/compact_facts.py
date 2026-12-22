"""Exact CompanyFacts in immutable Parquet parts with a SQLite evidence catalog.

Numeric values remain decimal TEXT, never Arrow/DuckDB floating point. Every
as-filed accession/period/unit row is preserved; snapshots are not concatenated
as if they were new observations. ZIP JSON is transient and never extracted.
"""
import fcntl
import json
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import zipfile
from .common import accession,cik,date,digest,dumps,number,utcnow
from .bulk import file_sha
from .space import require_space,LowSpace
from .availability import install as install_availability,record

PARSER='companyfacts-parquet-v1'
VALID_STATES={'available','review','empty_facts','unavailable'}


class ArtifactBudget(RuntimeError):pass
COLS=['cik','taxonomy','tag','concept','unit','value','value_state','accession','period_start','period_end',
      'filed','form','fy','fp','frame','label','description','locator','extra_fields','concept_extra','row_issues']
SCHEMA='''
CREATE TABLE IF NOT EXISTS cf_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cf_packages(
 sha256 TEXT PRIMARY KEY,input_path TEXT NOT NULL,input_bytes INTEGER NOT NULL,first_imported_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cf_parts(
 source_sha256 TEXT NOT NULL,parser TEXT NOT NULL,filename TEXT NOT NULL,sha256 TEXT NOT NULL,bytes INTEGER NOT NULL,
 rows INTEGER NOT NULL,issue_rows INTEGER NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(source_sha256,parser));
CREATE TABLE IF NOT EXISTS cf_members(
 package_sha256 TEXT NOT NULL REFERENCES cf_packages(sha256),member TEXT NOT NULL,parser TEXT NOT NULL,cik TEXT NOT NULL,
 source_sha256 TEXT NOT NULL,source_bytes INTEGER NOT NULL,rows INTEGER NOT NULL,issue_rows INTEGER NOT NULL,
 state TEXT NOT NULL,header TEXT NOT NULL,imported_at TEXT NOT NULL,PRIMARY KEY(package_sha256,member,parser));
CREATE INDEX IF NOT EXISTS cf_member_cik ON cf_members(cik,parser,package_sha256);
CREATE TABLE IF NOT EXISTS cf_repairs(
 id INTEGER PRIMARY KEY,source_sha256 TEXT NOT NULL,old_filename TEXT,new_filename TEXT NOT NULL,reason TEXT NOT NULL,repaired_at TEXT NOT NULL);
'''


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),
         default=lambda x:{'$decimal':format(x,'f')} if isinstance(x,Decimal) else str(x))


def _pointer(value):return str(value).replace('~','~0').replace('/','~1')


def _modules():
    import pyarrow as pa
    import pyarrow.parquet as pq
    pa.set_cpu_count(2)
    return pa,pq


def install(store,directory=None):
    store.db.executescript(SCHEMA);install_availability(store)
    old=store.db.execute("SELECT value FROM cf_settings WHERE key='artifact_root'").fetchone()
    root=Path(directory) if directory is not None else Path(old[0]) if old else store.path.parent/'companyfacts_parts'
    if root.is_symlink():raise ValueError('Parquet root may not be a symlink')
    root.mkdir(parents=True,exist_ok=True);root=root.resolve()
    if old and Path(old[0])!=root:raise ValueError('Catalog is already bound to another Parquet root')
    with store.db:store.db.execute("INSERT OR IGNORE INTO cf_settings VALUES('artifact_root',?)",(str(root),))
    return root


def _part_path(root,name):
    if not re.fullmatch(r'[0-9a-f]{64}\.parquet',name or ''):raise ValueError('Invalid managed Parquet name')
    path=root/name
    if path.is_symlink():raise ValueError('Parquet artifact may not be a symlink')
    return path


def _valid(root,part):
    if not part:return False
    path=_part_path(root,part['filename'])
    if not path.is_file() or path.stat().st_size!=part['bytes'] or file_sha(path)!=part['sha256']:return False
    try:
        pa,pq=_modules();meta=pq.read_metadata(path);schema=pq.read_schema(path)
        return meta.num_rows==part['rows'] and schema.names==COLS and all(pa.types.is_string(f.type) for f in schema) and \
               (schema.metadata or {}).get(b'source_sha256')==part['source_sha256'].encode() and \
               (schema.metadata or {}).get(b'parser')==PARSER.encode()
    except (OSError,ValueError):return False


def _identity_compatible(root,part,member):
    if not part:return False
    if part['rows']==0:return True
    if json.loads(member['header']).get('cik') is not None:return True
    # Older provisional exports wrote the filename CIK into missing-CIK facts.
    # Such parts must be rebuilt with NULL issuer identity, not reused across
    # two catalog filenames that happen to contain the same source payload.
    try:return (_modules()[1].read_schema(_part_path(root,part['filename'])).metadata or {}).get(b'issuer_cik_basis')==b'absent_in_payload'
    except (ValueError,OSError):return False


def flatten(body,expected_cik):
    """Build one bounded member; invalid fields remain NULL with explicit issues."""
    def bad_constant(value):raise ValueError('Nonfinite JSON numeric constant '+value)
    obj=json.loads(body,parse_float=Decimal,parse_constant=bad_constant)
    if not isinstance(obj,dict):raise ValueError('CompanyFacts member must be an object')
    if not obj:return None,{},set(),0
    missing_cik=obj.get('cik') is None
    if not missing_cik and cik(obj.get('cik'))!=expected_cik:raise ValueError('CompanyFacts CIK does not match ZIP member')
    if not isinstance(obj.get('facts'),dict):raise ValueError('CompanyFacts facts mapping missing')
    out={c:[] for c in COLS};accessions=set();issue_rows=0;date_cache={}
    def cached_date(raw):
        if isinstance(raw,str):
            if raw not in date_cache:date_cache[raw]=date(raw)
            return date_cache[raw]
        return date(raw)
    for taxonomy,tags in obj['facts'].items():
        if not isinstance(tags,dict):raise ValueError('Invalid taxonomy mapping')
        for tag,meta in tags.items():
            if not isinstance(meta,dict) or not isinstance(meta.get('units'),dict):raise ValueError('Invalid concept units mapping')
            concept_extra=_json({k:x for k,x in meta.items() if k not in {'label','description','units'}})
            for unit,values in meta['units'].items():
                if not isinstance(values,list):raise ValueError('Concept unit observations must be a list')
                prefix='/facts/'+_pointer(taxonomy)+'/'+_pointer(tag)+'/units/'+_pointer(unit)+'/'
                for index,v in enumerate(values):
                    if not isinstance(v,dict):raise ValueError('Fact observation must be an object')
                    extra={k:x for k,x in v.items() if k not in {'val','accn','start','end','filed','form','fy','fp','frame'}}
                    issues=['issuer_cik_absent_in_payload'] if missing_cik else []
                    raw_value=v.get('val')
                    exact=str(raw_value) if type(raw_value) is int else format(raw_value,'f') if isinstance(raw_value,Decimal) and raw_value.is_finite() else number(raw_value)
                    if isinstance(raw_value,str):issues.append('numeric_value_encoded_as_string');extra['reported_val']=raw_value
                    if exact is None:issues.append('missing_or_invalid_numeric');extra['reported_val']=v.get('val')
                    acc=accession(v.get('accn'))
                    if not acc:issues.append('missing_or_invalid_accession');extra['reported_accn']=v.get('accn')
                    dates={}
                    for source,dest in [('start','period_start'),('end','period_end'),('filed','filed')]:
                        raw=v.get(source);dates[dest]=cached_date(raw) if raw else None
                        if (raw and not dates[dest]) or (source in {'end','filed'} and not raw):
                            issues.append('missing_or_invalid_'+source);extra['reported_'+source]=raw
                    if dates['period_start'] and dates['period_end'] and dates['period_start']>dates['period_end']:issues.append('period_start_after_end')
                    row={'cik':None if missing_cik else expected_cik,'taxonomy':taxonomy,'tag':tag,'concept':taxonomy+':'+tag,'unit':unit,
                      'value':exact,'value_state':'reported' if exact is not None else 'missing_or_invalid_numeric','accession':acc,
                      **dates,'form':v.get('form'),'fy':str(v['fy']) if v.get('fy') is not None else None,'fp':v.get('fp'),'frame':v.get('frame'),
                      'label':meta.get('label'),'description':meta.get('description'),
                      'locator':prefix+str(index),
                      'extra_fields':_json(extra) if extra else '{}','concept_extra':concept_extra,
                      'row_issues':_json(issues) if issues else '[]'}
                    if any(x is not None and not isinstance(x,str) for x in row.values()):raise ValueError('Unexpected non-string fact metadata')
                    for name in COLS:out[name].append(row[name])
                    if acc:accessions.add(acc)
                    issue_rows+=bool(issues)
    return out,{k:v for k,v in obj.items() if k!='facts'},accessions,issue_rows


def _publish(root,columns,source_sha,issues,remaining_budget):
    pa,pq=_modules();metadata={b'parser':PARSER.encode(),b'source_sha256':source_sha.encode()}
    if columns['cik'] and all(v is None for v in columns['cik']):metadata[b'issuer_cik_basis']=b'absent_in_payload'
    schema=pa.schema([(c,pa.string()) for c in COLS],metadata=metadata)
    table=pa.Table.from_pydict(columns,schema=schema)
    fd,name=tempfile.mkstemp(prefix='.pending-',suffix='.parquet',dir=root);os.close(fd);temp=Path(name)
    try:
        pq.write_table(table,temp,compression='zstd',compression_level=6,use_dictionary=True,write_statistics=True,
                       row_group_size=65536,write_page_checksum=True)
        with temp.open('rb') as f:os.fsync(f.fileno())
        if pq.read_metadata(temp).num_rows!=table.num_rows:raise ValueError('Parquet row count differs after write')
        sha=file_sha(temp);target=_part_path(root,sha+'.parquet')
        replaced_bytes=target.stat().st_size if target.exists() else 0
        delta=temp.stat().st_size-replaced_bytes
        if delta>remaining_budget:raise ArtifactBudget('Compressed part would exceed artifact storage budget')
        temp.replace(target)
        directory_fd=os.open(root,os.O_RDONLY)
        try:os.fsync(directory_fd)
        finally:os.close(directory_fd)
        return {'source_sha256':source_sha,'parser':PARSER,'filename':target.name,'sha256':sha,'bytes':target.stat().st_size,
                'rows':table.num_rows,'issue_rows':issues,'created_at':utcnow(),'_disk_delta':delta}
    finally:temp.unlink(missing_ok=True)


def import_compact(store,path,selected_ciks=None,directory=None,max_members=None,time_budget=None,max_storage_bytes=8*1024**3):
    if max_members is not None and max_members<1:raise ValueError('Positive member budget required')
    if time_budget is not None and time_budget<=0:raise ValueError('Positive time budget required')
    if max_storage_bytes<=0:raise ValueError('Positive artifact storage budget required')
    selected={cik(c) for c in selected_ciks} if selected_ciks else None
    if selected is not None and None in selected:raise ValueError('Invalid selected CIK')
    require_space(store.path.parent);root=install(store,directory)
    with (root/'.import.lock').open('a+b') as lock:
        try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError('Another importer holds this Parquet root lock')
        return _import_locked(store,Path(path),selected,root,max_members,time_budget,max_storage_bytes)


def _import_locked(store,path,selected,root,max_members,time_budget,max_storage_bytes):
    started=time.monotonic();package=file_sha(path)
    with store.db:store.db.execute('INSERT OR IGNORE INTO cf_packages VALUES(?,?,?,?)',(package,str(path.resolve()),path.stat().st_size,utcnow()))
    report={'package_sha256':package,'parser':PARSER,'sample':selected is not None,'members':0,'facts':0,'reused_parts':0,
      'repaired_parts':0,'failed_members':[],'stopped_reason':None,'matched_members':0,'selection_completed':False}
    disk_bytes=sum(p.stat().st_size for p in root.glob('*.parquet') if not p.is_symlink())
    def progress():
        report['elapsed_seconds']=round(time.monotonic()-started,3);report['artifact_bytes']=disk_bytes
        reports=[dict(r) for r in store.db.execute('SELECT cik,rows,issue_rows,state FROM cf_members WHERE package_sha256=? AND parser=?',(package,PARSER)) if selected is None or r['cik'] in selected]
        report['invalid_members_total']=sum(r['state'] not in VALID_STATES for r in reports)
        reports=[r for r in reports if r['state'] in VALID_STATES]
        report['completed_members_total']=len(reports);report['facts_completed_total']=sum(r['rows'] for r in reports)
        report['issue_rows_total']=sum(r['issue_rows'] for r in reports)
        report['unavailable_members_total']=sum(r['state']=='unavailable' for r in reports)
        report['selection_completed']=len(reports)==report['matched_members'] and not report['failed_members'] and not report['missing_requested_ciks']
        state=('snapshot_imported_with_gaps' if report['issue_rows_total'] else 'snapshot_imported') if report['selection_completed'] and selected is None else 'partial'
        scope=package if selected is None else package+':selection:'+digest(dumps(sorted(selected)).encode())
        report['coverage_scope']=scope
        with store.db:store.coverage('companyfacts_compact',scope,state,**report)
    with zipfile.ZipFile(path) as z:
        if len(z.namelist())!=len(set(z.namelist())):raise ValueError('Duplicate CompanyFacts ZIP member names')
        members=[];seen=set()
        for m in z.infolist():
            match=re.fullmatch(r'CIK(\d{10})\.json',m.filename)
            if not match:continue
            c=cik(match[1])
            if not c:raise ValueError('Invalid member CIK')
            if selected is not None and c not in selected:continue
            members.append((m,c));seen.add(c)
        if not members:raise ValueError('No CompanyFacts members matched selection')
        report['matched_members']=len(members);report['missing_requested_ciks']=sorted(selected-seen) if selected else []
        attempts=0
        for m,c in members:
            old=store.db.execute('SELECT * FROM cf_members WHERE package_sha256=? AND member=? AND parser=?',(package,m.filename,PARSER)).fetchone()
            old_part=store.db.execute('SELECT * FROM cf_parts WHERE source_sha256=? AND parser=?',(old['source_sha256'],PARSER)).fetchone() if old else None
            if old and old['state'] in VALID_STATES and (old['state']=='unavailable' or
               (_valid(root,old_part) and _identity_compatible(root,old_part,old) and old['rows']==old_part['rows'] and old['issue_rows']==old_part['issue_rows'])):continue
            if old:
                # Invalidate receipts as soon as an artifact is found unusable,
                # even if this run's budget prevents immediate reconstruction.
                with store.db:
                    store.db.execute("UPDATE cf_members SET state='artifact_invalid' WHERE source_sha256=? AND parser=?",(old['source_sha256'],PARSER))
                    store.db.execute("UPDATE structured_availability SET state='artifact_invalid' WHERE json_extract(details,'$.source_sha256')=?",(old['source_sha256'],))
            if max_members is not None and attempts>=max_members:report['stopped_reason']='member_budget';break
            if time_budget is not None and time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            if disk_bytes>=max_storage_bytes:report['stopped_reason']='artifact_budget';break
            try:require_space(root,reserve=min(m.file_size,128*1024**2))
            except LowSpace as exc:report['stopped_reason']='free_space_floor';report['space_error']=str(exc);break
            attempts+=1
            try:
                if m.file_size>128*1024**2:raise ValueError('CompanyFacts member exceeds memory budget')
                body=z.read(m);source_sha=digest(body);columns,header,accs,issues=flatten(body,c)
                part=store.db.execute('SELECT * FROM cf_parts WHERE source_sha256=? AND parser=?',(source_sha,PARSER)).fetchone()
                missing_identity=header.get('cik') is None
                compatible=part is not None and (not missing_identity or _identity_compatible(root,part,{'header':_json(header)}))
                repair=part is not None and (not _valid(root,part) or not compatible)
                if columns is not None:
                    if part and not repair:part=dict(part);report['reused_parts']+=1
                    else:
                        previous=dict(part) if part else None;part=_publish(root,columns,source_sha,issues,max_storage_bytes-disk_bytes);disk_bytes+=part.pop('_disk_delta')
                        if not _valid(root,part):raise ValueError('Newly published artifact failed verification')
                        with store.db:
                            store.db.execute('INSERT OR REPLACE INTO cf_parts VALUES(?,?,?,?,?,?,?,?)',tuple(part[k] for k in ['source_sha256','parser','filename','sha256','bytes','rows','issue_rows','created_at']))
                            if repair:
                                store.db.execute('INSERT INTO cf_repairs(source_sha256,old_filename,new_filename,reason,repaired_at) VALUES(?,?,?,?,?)',
                                  (source_sha,previous['filename'],part['filename'],'artifact_missing_corrupt_or_wrong_schema',utcnow()))
                        if repair:
                            report['repaired_parts']+=1;old_path=_part_path(root,previous['filename'])
                            if old_path.name!=part['filename'] and old_path.exists():disk_bytes-=old_path.stat().st_size;old_path.unlink()
                    count=part['rows'];state='review' if issues else 'available' if count else 'empty_facts'
                else:count=0;state='unavailable'
                now=utcnow()
                with store.db:
                    store.db.execute('INSERT OR REPLACE INTO cf_members VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                      (package,m.filename,PARSER,c,source_sha,len(body),count,issues,state,_json(header),old['imported_at'] if old else now))
                    if count and not issues:
                        for acc in accs:record(store,acc,'standard_entity_facts',package,issuer_cik=c,source_member=m.filename,
                                              storage='parquet',source_sha256=source_sha,parser=PARSER)
                report['members']+=1;report['facts']+=count
            except ArtifactBudget:
                report['stopped_reason']='artifact_budget';break
            except (ValueError,KeyError,TypeError,zipfile.BadZipFile) as exc:
                report['failed_members'].append({'member':m.filename,'error':str(exc)})
                if old:
                    with store.db:
                        store.db.execute('DELETE FROM cf_members WHERE package_sha256=? AND member=? AND parser=?',(package,m.filename,PARSER))
                        store.db.execute("UPDATE structured_availability SET state='artifact_invalid' WHERE package_sha256=? AND json_extract(details,'$.source_sha256')=?",(package,old['source_sha256']))
            if attempts%25==0:progress()
        progress()
    return report


def query(store,issuer,concept=None,unit=None,package_sha256=None,as_of=None,known_at=None,metadata_db=None,limit=1000,offset=0):
    c=cik(issuer)
    if not c or not 1<=limit<=10000 or offset<0:raise ValueError('Valid CIK, limit 1..10000 and nonnegative offset required')
    root=install(store)
    for value in (as_of,known_at):
        if value and datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError('Historical timestamps require explicit UTC offset')
    if as_of and metadata_db is None:raise ValueError('As-of requires an explicit local metadata database for SEC acceptance times')
    members=[dict(r) for r in store.db.execute('SELECT * FROM cf_members WHERE cik=? AND parser=?',(c,PARSER))]
    packages={r['package_sha256'] for r in members}
    if package_sha256:members=[r for r in members if r['package_sha256']==package_sha256]
    elif len(packages)>1:raise ValueError('Multiple source snapshots available; select package_sha256 explicitly')
    if known_at:members=[r for r in members if datetime.fromisoformat(r['imported_at'])<=datetime.fromisoformat(known_at.replace('Z','+00:00'))]
    rows=[]
    import duckdb
    connection=duckdb.connect(config={'threads':2,'memory_limit':'512MB','autoinstall_known_extensions':False,'autoload_known_extensions':False})
    try:
        for member in members:
            if member['state']=='unavailable':continue
            part=store.db.execute('SELECT * FROM cf_parts WHERE source_sha256=? AND parser=?',(member['source_sha256'],PARSER)).fetchone()
            if not _valid(root,part) or not _identity_compatible(root,part,member):raise ValueError('Missing, corrupt or obsolete identity binding; resume import to repair')
            missing_identity=json.loads(member['header']).get('cik') is None
            where=['cik IS NULL' if missing_identity else 'cik=?'];args=[str(_part_path(root,part['filename']))]
            if not missing_identity:args.append(c)
            if concept:where.append('concept=?');args.append(concept)
            if unit:where.append('unit=?');args.append(unit)
            result=connection.execute('SELECT * FROM read_parquet(?) WHERE '+' AND '.join(where)+' ORDER BY period_end,accession,locator',args)
            names=[col[0] for col in result.description]
            identity_basis='payload_cik_matches_member' if cik(json.loads(member['header']).get('cik'))==c else 'source_filename_only_requires_review'
            for values in result.fetchall():
                row=dict(zip(names,values));row.update(package_sha256=member['package_sha256'],source_sha256=member['source_sha256'],
                    uri='https://data.sec.gov/api/xbrl/companyfacts/'+member['member'],known_at=member['imported_at'],accepted_at=None,
                    issuer_identity_basis=identity_basis,catalog_cik=member['cik'])
                rows.append(row)
    finally:connection.close()
    if metadata_db:
        path=Path(metadata_db).resolve();db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
        try:
            accepted={};accs=list({r['accession'] for r in rows if r['accession']})
            for start in range(0,len(accs),800):
                chunk=accs[start:start+800]
                accepted.update(db.execute('SELECT accession,accepted_at FROM filings WHERE accession IN ('+','.join('?' for _ in chunk)+')',chunk))
            for r in rows:r['accepted_at']=accepted.get(r['accession'])
        finally:db.close()
    if as_of:
        cutoff=datetime.fromisoformat(as_of.replace('Z','+00:00'))
        def visible(r):
            try:
                stamp=datetime.fromisoformat(r['accepted_at'].replace('Z','+00:00')) if r['accepted_at'] else None
                return stamp is not None and stamp.tzinfo is not None and stamp<=cutoff
            except (ValueError,TypeError,AttributeError):return False
        rows=[r for r in rows if visible(r)]
    for r in rows:
        for field in ['extra_fields','concept_extra','row_issues']:r[field]=json.loads(r[field])
    return {'rows':rows[offset:offset+limit],'has_more':len(rows)>offset+limit,'next_offset':offset+limit if len(rows)>offset+limit else None,
       'matching_rows':len(rows),'snapshots':sorted({r['package_sha256'] for r in members}),
       'semantics':'all_as_filed_rows_exact_decimal_text_no_fx_or_revision_netting',
       'as_of_note':'Unknown SEC acceptance is excluded; source filed day and period end are not availability timestamps.'}


def status(store):
    root=install(store)
    packages=[]
    for p in store.db.execute('SELECT * FROM cf_packages ORDER BY first_imported_at'):
        counts=store.db.execute('''SELECT COUNT(*) members,COALESCE(SUM(rows),0) facts,COALESCE(SUM(issue_rows),0) issue_rows
          FROM cf_members WHERE package_sha256=? AND parser=? AND state IN ('available','review','unavailable','empty_facts')''',(p['sha256'],PARSER)).fetchone()
        packages.append({**dict(p),**dict(counts)})
    return {'artifact_root':str(root),'parser':PARSER,'packages':packages,
       'parts':store.db.execute('SELECT COUNT(*) FROM cf_parts WHERE parser=?',(PARSER,)).fetchone()[0],
       'artifact_bytes':sum(p.stat().st_size for p in root.glob('*.parquet') if not p.is_symlink()),
       'repairs':store.db.execute('SELECT COUNT(*) FROM cf_repairs').fetchone()[0],
       'complete_market_history_confirmed':False,'scope':'Standard entity-level CompanyFacts only; custom notes/segments/untagged filings require their own data paths.'}
