"""Independent full-row source comparison; not the producing flatten routine."""
import json
import re
import time
import zipfile
from decimal import Decimal
from .common import cik,digest,dumps,utcnow
from .bulk import file_sha
from .compact_facts import PARSER,VALID_STATES,install,_modules,_part_path,_valid,_identity_compatible

SCHEMA='''CREATE TABLE IF NOT EXISTS cf_verifications(
 source_sha256 TEXT NOT NULL,parser TEXT NOT NULL,artifact_sha256 TEXT NOT NULL,verifier TEXT NOT NULL,
 state TEXT NOT NULL,rows INTEGER NOT NULL,details TEXT NOT NULL,checked_at TEXT NOT NULL,
 PRIMARY KEY(source_sha256,parser,artifact_sha256,verifier));'''


def verify_source(store,path,selected_ciks=None,max_members=None,time_budget=None):
    """Direct Decimal/source strings verify every row of each selected member.

    Does not call flatten(), number(), or date(). A budgeted/partial traversal
    never proves the whole package. Passing artifacts have resumable receipts.
    """
    if max_members is not None and max_members<1 or time_budget is not None and time_budget<=0:raise ValueError('Positive verification budgets required')
    root=install(store);store.db.executescript(SCHEMA);package=file_sha(path)
    selected={cik(c) for c in selected_ciks} if selected_ciks else None
    if selected is not None and None in selected:raise ValueError('Invalid selected CIK')
    verifier='independent-source-rows-v1';started=time.monotonic();attempts=0
    coverage_scope=package if selected is None else package+':selection:'+digest(dumps(sorted(selected)).encode())
    report={'package_sha256':package,'verifier':verifier,'sample':selected is not None,'checked_members':0,
       'checked_rows':0,'cached_members':0,'passed_members':0,'pending_members':0,'failed_members':[],
       'matched_members':0,'stopped_reason':None,'complete_selection_verified':False,
       'source_compared_members':0,'source_matched_members':0,'cached_rows':0,'source_rows_compared_total':0,
       'review_members':0,'complete_selection_compared':False,'complete_selection_source_matched':False,'coverage_scope':coverage_scope}
    names=['cik','concept','unit','value','accession','period_start','period_end','filed','form','fy','fp','frame','label','description','locator']
    pa,pq=_modules()
    with zipfile.ZipFile(path) as z:
        selected_members=[];seen=set()
        for m in z.infolist():
            match=re.fullmatch(r'CIK(\d{10})\.json',m.filename)
            if match and (selected is None or cik(match[1]) in selected):selected_members.append((m,str(int(match[1]))));seen.add(str(int(match[1])))
        if not selected_members:raise ValueError('No verification members matched')
        report['matched_members']=len(selected_members);report['missing_requested_ciks']=sorted(selected-seen) if selected else []
        for m,c in selected_members:
            if max_members is not None and attempts>=max_members:report['stopped_reason']='member_budget';break
            if time_budget is not None and time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            member=store.db.execute('SELECT * FROM cf_members WHERE package_sha256=? AND member=? AND parser=?',(package,m.filename,PARSER)).fetchone()
            if member is None or member['state'] not in VALID_STATES:report['pending_members']+=1;continue
            body=z.read(m);source_sha=digest(body)
            if source_sha!=member['source_sha256']:
                attempts+=1;report['failed_members'].append({'member':m.filename,'reason':'source_hash_mismatch'});continue
            if member['state']=='unavailable':
                if json.loads(body)=={}:
                    report['passed_members']+=1;report['source_compared_members']+=1;report['source_matched_members']+=1
                else:report['failed_members'].append({'member':m.filename,'reason':'unavailable_is_not_empty_object'})
                continue
            part=store.db.execute('SELECT * FROM cf_parts WHERE source_sha256=? AND parser=?',(source_sha,PARSER)).fetchone()
            if not _valid(root,part) or not _identity_compatible(root,part,member):attempts+=1;report['failed_members'].append({'member':m.filename,'reason':'invalid_artifact_or_identity_binding'});continue
            old=store.db.execute('SELECT * FROM cf_verifications WHERE source_sha256=? AND parser=? AND artifact_sha256=? AND verifier=?',
                (source_sha,PARSER,part['sha256'],verifier)).fetchone()
            if old and old['state']=='passed' and old['rows']==member['rows']:
                report['cached_members']+=1;report['passed_members']+=1
                report['cached_rows']+=old['rows'];report['source_rows_compared_total']+=old['rows']
                report['source_compared_members']+=1;report['source_matched_members']+=1;continue
            attempts+=1
            obj=json.loads(body,parse_float=Decimal);source_count=0;differences=[];mismatch_count=0
            def actual_rows():
                for batch in pq.ParquetFile(_part_path(root,part['filename'])).iter_batches(batch_size=8192,columns=names):
                    columns=batch.to_pydict()
                    yield from zip(*(columns[name] for name in names))
            actual=iter(actual_rows())
            def esc(s):return s.replace('~','~0').replace('/','~1')
            for taxonomy,tags in obj['facts'].items():
                for tag,meta in tags.items():
                    for unit,values in meta['units'].items():
                        for index,v in enumerate(values):
                            pointer='/facts/'+esc(taxonomy)+'/'+esc(tag)+'/units/'+esc(unit)+'/'+str(index)
                            try:value=format(Decimal(str(v['val'])),'f')
                            except (ValueError,TypeError,KeyError,ArithmeticError):value=None
                            expected=(c if obj.get('cik') is not None else None,taxonomy+':'+tag,unit,value,v.get('accn'),v.get('start'),v.get('end'),v.get('filed'),
                                v.get('form'),str(v['fy']) if v.get('fy') is not None else None,v.get('fp'),v.get('frame'),meta.get('label'),meta.get('description'),pointer)
                            observed=next(actual,None);source_count+=1
                            if observed!=expected or value is None:
                                mismatch_count+=1
                                if len(differences)<30:differences.append({'locator':pointer,'expected':expected,'observed':observed})
            extra_rows=sum(1 for _ in actual)
            passed=not mismatch_count and not extra_rows and source_count==member['rows'] and not member['issue_rows']
            details={'member':m.filename,'source_sha256':source_sha,'artifact_sha256':part['sha256'],'source_rows':source_count,
                     'mismatches':mismatch_count,'extra_artifact_rows':extra_rows,'issue_rows':member['issue_rows'],'differences':differences}
            with store.db:store.db.execute('INSERT OR REPLACE INTO cf_verifications VALUES(?,?,?,?,?,?,?,?)',
                (source_sha,PARSER,part['sha256'],verifier,'passed' if passed else 'needs_review',source_count,dumps(details),utcnow()))
            report['checked_members']+=1;report['checked_rows']+=source_count
            report['source_compared_members']+=1;report['source_rows_compared_total']+=source_count
            if not mismatch_count and not extra_rows and source_count==member['rows']:report['source_matched_members']+=1
            if passed:report['passed_members']+=1
            else:report['failed_members'].append(details);report['review_members']+=1
        report['complete_selection_compared']=report['source_compared_members']==report['matched_members'] and not report['missing_requested_ciks']
        report['complete_selection_source_matched']=report['source_matched_members']==report['matched_members'] and not report['missing_requested_ciks']
        report['complete_selection_verified']=report['passed_members']==report['matched_members'] and not report['missing_requested_ciks']
        report['elapsed_seconds']=round(time.monotonic()-started,3)
        state='verified' if report['complete_selection_verified'] else ('source_matched_with_review_gaps' if report['complete_selection_source_matched'] else 'partial')
        with store.db:store.coverage('companyfacts_compact_verification',coverage_scope,state,**report)
    return report
