"""Bounded acquisition jobs shared by explicit CLI and opt-in refresh loops."""
import json
import time
from pathlib import Path
from .common import dumps,utcnow
from .discovery import archive_url,import_index,_arrays,relevant
from .http import DeferredRequest
from .pipeline import ingest_document
from .bulk_catalog import BulkCatalogs,issuer_scope
from .common import accession,cik


def plan_filings(store,forms=None,purpose='auto',bulk_catalogs=None,max_filings=1000,time_budget=60,
                 selected_ciks=None,accessions=None,after_accession=None,dry_run=False,return_report=False,filed_since=None):
    """Queue source purposes, coalescing pending requests for one submission.

    Must be explicitly invoked. All original attachments are parsed transiently,
    not saved wholesale. Quarterly metadata does not equal document coverage.
    """
    if not max_filings or max_filings<1 or not time_budget or time_budget<=0:raise ValueError('Positive planning budgets required')
    where=["NOT EXISTS (SELECT 1 FROM filing_catalog_conflicts c WHERE c.accession=f.accession AND c.state='unresolved')"];args=[]
    if filed_since:
        from .common import date
        if date(filed_since)!=filed_since:raise ValueError('filed-since requires YYYY-MM-DD')
        where.append('f.filing_date>=?');args.append(filed_since)
    if forms:
        where.append('f.form IN ('+','.join('?' for _ in forms)+')');args.extend(forms)
    if selected_ciks:
        cs=[cik(c) for c in selected_ciks]
        if None in cs:raise ValueError('Invalid planning CIK')
        where.append('f.accession IN (SELECT accession FROM filing_entities WHERE cik IN ('+','.join('?' for _ in cs)+'))');args.extend(cs)
    if accessions:
        aa=[accession(a) for a in accessions]
        if None in aa:raise ValueError('Invalid planning accession')
        where.append('f.accession IN ('+','.join('?' for _ in aa)+')');args.extend(aa)
    if after_accession:
        if not accession(after_accession):raise ValueError('Invalid planning cursor')
        where.append('f.accession>?');args.append(accession(after_accession))
    # Finish the bounded read before writes, avoiding a WAL snapshot upgrade
    # failure while the independent metadata importer is committing batches.
    rows=[dict(r) for r in store.db.execute('SELECT * FROM filings f WHERE '+' AND '.join(where)+' ORDER BY f.accession LIMIT ?',args+[max_filings+1])]
    more=len(rows)>max_filings;rows=rows[:max_filings];started=time.monotonic()
    report={'new_jobs':0,'bulk_skipped':0,'bulk_deferred':0,'existing_jobs':0,'coalesced_jobs':0,'examined_filings':0,
            'dry_run':dry_run,'deferred_examples':[],'stopped_reason':'filing_budget' if more else None,
            'next_after_accession':None,'catalogs':[str(Path(p).resolve()) for p in (bulk_catalogs or [])]}
    from .availability import purpose_for
    with BulkCatalogs(store,bulk_catalogs) as catalogs:
        for f in rows:
            if time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            report['examined_filings']+=1;report['next_after_accession']=f['accession']
            if not relevant(f['form']):continue
            needed=purpose_for(f['form']) if purpose=='auto' else purpose
            scope=issuer_scope(store,f['accession']);lookup=catalogs.lookup(f['accession'],needed,scope)
            if lookup['state']=='covered':report['bulk_skipped']+=1;continue
            if lookup['state']!='missing':
                report['bulk_deferred']+=1
                if len(report['deferred_examples'])<20:report['deferred_examples'].append({'accession':f['accession'],**lookup})
                if not dry_run:
                    with store.db:store.coverage('filing_document',f['accession'],lookup['state'],purpose=needed,details=lookup['deferred'])
                continue
            key='filing:'+f['accession']+':'+needed
            if store.db.execute('SELECT 1 FROM jobs WHERE key=?',(key,)).fetchone():report['existing_jobs']+=1;continue
            active=store.db.execute("""SELECT id,payload FROM jobs WHERE kind='filing' AND json_extract(payload,'$.accession')=?
              AND state IN ('pending','retry','waiting_for_bulk') LIMIT 1""",(f['accession'],)).fetchone()
            if active:
                data=json.loads(active['payload']);requests=set(data.get('requested_purposes') or [data.get('requested_purpose','full_document')]);requests.add(needed)
                data.update(requested_purposes=sorted(requests),bulk_catalogs=sorted(set(data.get('bulk_catalogs',[])+report['catalogs'])))
                merged=True
                if not dry_run:
                    with store.db:
                        merged=bool(store.db.execute("""UPDATE jobs SET payload=?,updated_at=? WHERE id=? AND payload=?
                          AND state IN ('pending','retry','waiting_for_bulk')""",(dumps(data),utcnow(),active['id'],active['payload'])).rowcount)
                if merged:report['coalesced_jobs']+=1;continue
            uri=None
            if f["archive_path"]:
                uri="https://www.sec.gov/Archives/"+f["archive_path"]
            else:
                subject=store.db.execute("SELECT DISTINCT cik FROM filing_entities WHERE accession=? AND role='catalog_subject'",(f["accession"],)).fetchall()
                if len(subject)==1:
                    # Submissions association selects a real archive directory;
                    # it does NOT turn this person/entity into document issuer.
                    uri=archive_url(subject[0][0],f["accession"],f["accession"]+".txt")
            if not uri:
                if not dry_run:
                    with store.db:store.coverage("filing_document",f["accession"],"identity_or_path_unresolved")
                continue
            if not dry_run:
                with store.db:store.enqueue(key,'filing',uri,dict(f,requested_purpose=needed,requested_purposes=[needed],bulk_catalogs=report['catalogs']))
            report['new_jobs']+=1
    report['elapsed_seconds']=round(time.monotonic()-started,3)
    if not more and report['stopped_reason']!='time_budget':report['next_after_accession']=None
    report['pagination_note']='Restart after metadata ingestion changes; cursor traverses the current accession snapshot.'
    if not dry_run:
        with store.db:store.coverage('document_planner',purpose,'planned',**report)
    return report if return_report else report['new_jobs']


def claim(store,lease=900,kinds=None,recent_days=None):
    now=time.time()
    try:
        store.db.execute("BEGIN IMMEDIATE")
        store.db.execute("UPDATE jobs SET state='pending',last_error='expired worker lease' WHERE state='running' AND next_at<?",(now,))
        where='';args=[now]
        if kinds:
            where=' AND kind IN ('+','.join('?' for _ in kinds)+')';args.extend(kinds)
        # A durable 3:1 recent/history cadence survives process restarts. Retry
        # due times still apply; historical jobs retain one in four turns.
        order='id'
        if recent_days:
            from datetime import datetime,timedelta,timezone
            since=(datetime.now(timezone.utc)-timedelta(days=recent_days)).date().isoformat()
            turn=store.db.execute("SELECT value FROM http_state WHERE key='filing_claim_cadence'").fetchone()
            cadence=int(turn[0]) if turn else 0
            recent_priority=1 if cadence%4==3 else 0
            order="CASE WHEN kind='filing' AND json_extract(payload,'$.filing_date')>=? THEN "+str(recent_priority)+" ELSE "+str(1-recent_priority)+" END,id";args.append(since)
        row=store.db.execute("SELECT * FROM jobs WHERE state IN ('pending','retry','waiting_for_bulk') AND next_at<=?"+where+" ORDER BY "+order+" LIMIT 1",args).fetchone()
        if row is None:store.db.commit();return None
        if recent_days:store.db.execute("INSERT OR REPLACE INTO http_state VALUES('filing_claim_cadence',?)",(str(cadence+1),))
        store.db.execute("UPDATE jobs SET state='running',attempts=attempts+1,next_at=?,updated_at=? WHERE id=?",(now+lease,utcnow(),row['id']))
        store.db.commit();claimed=dict(row);claimed.update(attempts=row['attempts']+1,state='running',next_at=now+lease);return claimed
    except Exception:
        store.db.rollback();raise


def _finish(store,job,state,result,error=None,next_at=0):
    """Persist evidence for this attempt, never overwrite a newer worker lease."""
    with store.db:
        changed=store.db.execute("UPDATE jobs SET state=?,next_at=?,last_error=?,updated_at=? WHERE id=? AND attempts=? AND state='running'",
          (state,next_at,error,utcnow(),job['id'],job['attempts'])).rowcount
        actual=state if changed else 'lease_lost'
        store.db.execute('INSERT OR REPLACE INTO job_outcomes VALUES(?,?,?,?,?)',(job['id'],job['attempts'],actual,dumps(result),utcnow()))
    return actual


def run(store,client,max_jobs=1,time_budget=60,max_document_bytes=64*1024*1024,allow_ocr=False,kinds=None,recent_days=None):
    if max_jobs<1 or time_budget<=0:raise ValueError("Explicit positive job/time budgets required")
    started=time.monotonic();report=[]
    for _ in range(max_jobs):
        if time.monotonic()-started>=time_budget:break
        job=claim(store,kinds=kinds,recent_days=recent_days)
        if job is None:break
        try:
            payload=json.loads(job['payload'])
            if job['kind']=='filing' and store.db.execute("SELECT 1 FROM filing_catalog_conflicts WHERE accession=? AND state='unresolved'",(payload.get('accession'),)).fetchone():
                state=_finish(store,job,'needs_identity_review',{'reason':'conflicting source catalog forms'},'conflicting source catalog forms')
                report.append({'id':job['id'],'state':state});continue
            if job['kind']=='filing':
                requested=payload.get('requested_purposes') or [payload.get('requested_purpose','full_document')]
                with BulkCatalogs(store,payload.get('bulk_catalogs')) as catalogs:
                    checks=[catalogs.lookup(payload.get('accession'),p,issuer_scope(store,payload.get('accession'))) for p in requested]
                state='satisfied_by_bulk' if all(c['state']=='covered' for c in checks) else 'waiting_for_bulk' if all(c['state']!='missing' for c in checks) else None
                if state:
                    state=_finish(store,job,state,{'bulk_checks':checks},None if state=='satisfied_by_bulk' else 'local bulk verification/repair required',time.time()+60 if state=='waiting_for_bulk' else 0)
                    report.append({'id':job['id'],'state':state,'bulk_checks':checks});continue
            owned=store.db.execute("SELECT 1 FROM jobs WHERE id=? AND attempts=? AND state='running'",(job['id'],job['attempts'])).fetchone()
            if not owned:
                state=_finish(store,job,'lease_lost',{'reason':'lease changed before HTTP'})
                report.append({'id':job['id'],'state':state});continue
            response=client.get(job['uri'],max_bytes=max_document_bytes)
            body=response['body']
            if job['kind']=='master_index':out={'rows':import_index(store,body,job['uri'])}
            elif job['kind']=='submissions':
                j=json.loads(body)
                arrays=j.get('filings',{}).get('recent',j)
                with store.db:out={'rows':_arrays(store,arrays,payload['cik'],job['uri'])}
            elif job['kind']=='filing':out=ingest_document(store,body,job['uri'],payload,allow_ocr=allow_ocr)
            else:raise ValueError("Unknown job type "+job['kind'])
            state='processed_with_gaps' if isinstance(out,list) and any(x.get('status') not in {'parsed','not_applicable'} for x in out) else 'done'
            state=_finish(store,job,state,{'result':out})
            report.append({'id':job['id'],'state':state,'result':out})
        except Exception as exc:
            next_at=getattr(exc,'until',time.time()+min(86400,60*2**min(max(job['attempts']-1,0),10)))
            state=_finish(store,job,'retry',{'error':str(exc),'next_at':next_at},str(exc),next_at)
            report.append({'id':job['id'],'state':state,'error':str(exc),'next_at':next_at})
            if isinstance(exc,DeferredRequest):break
    return report
