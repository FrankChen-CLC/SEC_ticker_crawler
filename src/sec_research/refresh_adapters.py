"""Concrete local refresh branches sharing the existing SEC rate gate and parsers."""
import json
import time
import zipfile
from pathlib import Path
from urllib.parse import urljoin
from .common import dumps,digest,utcnow
from .store import Store
from .http import Client,validate_url
from .bulk import CATALOGS,SNAPSHOTS,catalog,download,import_tables

KINDS={'submissions','companyfacts','catalog_zip','enforcement_catalog','enforcement_pages','enforcement_details',
       'exchange_tickers','quarterly_indexes','filing_planner','filing_worker','taxonomy_packages','taxonomy_documents'}


def path(config,key,default=None,external=False):
    root=Path(config['project_root']).resolve();value=config.get(key,default)
    if value is None:return None
    p=Path(value);p=p if p.is_absolute() else root/p
    if p.is_symlink():raise ValueError('Refresh path may not be symlinked')
    resolved=p.resolve()
    if not external:
        try:resolved.relative_to(root)
        except ValueError:raise ValueError('Refresh writes restricted to independent project root')
    return resolved


def _client(config):
    return Client(path(config,'network_db','runtime/network.sqlite'),config['user_agent'],config.get('rate',1),taxonomy_publishers=config.get('taxonomy_publishers',False))


def _package(scheduler,client,uri,directory,refresh=False,max_bytes=3*1024**3,check_interval=3600):
    """Share conditional checks and repair only owned interrupted downloads."""
    directory=Path(directory);now=time.time()
    old=scheduler.db.execute('SELECT checked_at FROM refresh_http_checks WHERE uri=? AND directory=?',(uri,str(directory))).fetchone()
    effective=refresh and (not old or now-old[0]>=check_interval)
    try:meta=download(client,uri,directory,refresh=effective,max_bytes=max_bytes)
    except (ValueError,zipfile.BadZipFile) as exc:
        message=str(exc)
        if isinstance(exc,json.JSONDecodeError):
            key=digest(uri.encode());stamp=str(time.time_ns())
            for name in (key+'.json',key+'.transfer.json'):
                damaged=directory/name
                if damaged.is_symlink():raise ValueError('Symlinked cache metadata refused')
                if damaged.exists():damaged.rename(directory/(name+'.quarantine-'+stamp))
            meta=download(client,uri,directory,max_bytes=max_bytes,restart_partial=True)
        elif isinstance(exc,zipfile.BadZipFile) or any(s in message for s in ['no stable validator','Pinned ETag changed','Pinned Last-Modified changed','Pinned package length changed','Content-Range does not match','Invalid Range completion response','Invalid Content-Range total','Official response was not complete ZIP','ZIP CRC failed']):
            # User authorized unattended refresh. Only managed .part bytes are
            # discarded; download() records the restart receipt itself.
            meta=download(client,uri,directory,refresh=effective,max_bytes=max_bytes,restart_partial=True)
        elif 'Cached package/hash mismatch' in message:
            key=digest(uri.encode());manifest=directory/(key+'.json')
            if manifest.is_symlink():raise
            record=json.loads(manifest.read_text());name=record.get('artifact','')
            import re
            if not re.fullmatch(r'[0-9a-f]{64}\.zip',name):raise
            artifact=directory/name
            if artifact.is_symlink():raise
            stamp=str(time.time_ns())
            if artifact.exists():artifact.rename(directory/(name+'.quarantine-'+stamp))
            manifest.rename(directory/(key+'.json.quarantine-'+stamp))
            meta=download(client,uri,directory,max_bytes=max_bytes)
        else:raise
    if effective or not meta.get('cached'):
        with scheduler.db:scheduler.db.execute('INSERT OR REPLACE INTO refresh_http_checks VALUES(?,?,?,?)',(uri,str(directory),now,dumps(meta)))
    return meta


def _snapshot(scheduler,job,client,store):
    config=job['config'];state=dict(job['checkpoint']);kind=job['kind'];seed=path(config,'seed_path',external=True)
    if not state.get('artifact_path'):
        if seed and not state.get('seed_completed'):
            state.update(artifact_path=str(seed),stage='import',is_seed=True)
        else:
            url=config.get('source_url',SNAPSHOTS[kind]);directory=path(config,'directory','runtime/refresh_packages/'+kind)
            m=_package(scheduler,client,url,directory,refresh=True,max_bytes=config.get('max_download_bytes',3*1024**3))
            state.update(artifact_path=str(directory/m['artifact']),artifact_sha256=m['sha256'],stage='import',is_seed=False)
        scheduler.save_checkpoint(job,state)
    artifact=Path(state['artifact_path'])
    if not artifact.exists():
        if state.get('is_seed'):
            state={'seed_completed':True,'missing_seed_preserved_as_review':str(artifact)}
            scheduler.save_checkpoint(job,state)
            return {'state':'review','checkpoint':state,'delay_seconds':5,'error':'Seed disappeared; next turn fetches official snapshot without changing external files'}
        if client is None:raise ValueError('Managed snapshot repair requires an initialized HTTP client')
        directory=path(config,'directory','runtime/refresh_packages/'+kind)
        m=_package(scheduler,client,config.get('source_url',SNAPSHOTS[kind]),directory,max_bytes=config.get('max_download_bytes',3*1024**3))
        artifact=directory/m['artifact'];state.update(artifact_path=str(artifact),artifact_sha256=m['sha256']);scheduler.save_checkpoint(job,state)
    if kind=='submissions':
        from .discovery import import_submissions
        report=import_submissions(store,artifact,max_members=config.get('max_members',5000),time_budget=config.get('time_budget',90),max_db_bytes=int(config.get('max_db_gib',24)*1024**3))
    else:
        from .compact_facts import import_compact
        report=import_compact(store,artifact,max_members=config.get('max_members',500),time_budget=config.get('time_budget',90),max_storage_bytes=int(config.get('max_storage_gib',8)*1024**3))
    if report.get('selection_completed'):
        is_seed=state.get('is_seed',False)
        state={'seed_completed':True,'last_snapshot_origin':'seed' if is_seed else 'remote','last_artifact_sha256':report.get('package_sha256',state.get('artifact_sha256')),'last_finished_at':utcnow()}
        return {'state':'progress' if is_seed else 'ok','delay_seconds':5 if is_seed else config.get('interval_seconds',86400),'checkpoint':state,'report':report}
    if report.get('failed_members') and not report.get('members') and not report.get('stopped_reason'):
        reviewed=list(state.get('reviewed_artifacts',[]));reviewed.append({'path':str(artifact),'failed_members':report['failed_members']})
        return {'state':'review','delay_seconds':5 if state.get('is_seed') else config.get('interval_seconds',86400),
            'checkpoint':{'seed_completed':True,'reviewed_artifacts':reviewed[-20:]},'report':report,'error':'Malformed members retained as review; next remote snapshot remains automatic'}
    stop=report.get('stopped_reason');delay=3600 if stop in {'free_space_floor','database_budget','artifact_budget'} else 5
    return {'state':'deferred' if delay==3600 else 'progress','delay_seconds':delay,'checkpoint':state,'report':report,
        'error':stop if delay==3600 else None}


def _discover(scheduler,job,client):
    config=job['config'];state=dict(job['checkpoint']);now=time.time()
    if state.get('catalog_next_at',0)>now:return state
    url=config.get('catalog_url') or CATALOGS[config['dataset']]
    response=client.get(url,max_bytes=8*1024**2);entries=catalog(response['body'],url)
    # Persistent URI work items survive additions/removals/reordering in the
    # catalog. An integer offset is never reused against a different snapshot.
    with scheduler.db:
        for n,item in enumerate(reversed(entries)):
            scheduler.db.execute('INSERT OR IGNORE INTO refresh_items(branch,uri,metadata) VALUES(?,?,?)',
                (job['name'],item['url'],dumps({'label':item.get('label'),'catalog_url':url,'catalog_sha256':digest(response['body'])})))
    state.update(catalog_next_at=now+config.get('catalog_interval_seconds',86400),catalog_sha256=digest(response['body']),catalog_items=len(entries),latest_urls=[x['url'] for x in entries[:config.get('recent_packages',2)]])
    scheduler.save_checkpoint(job,state);return state


def _zip_branch(scheduler,job,client,store):
    config=job['config'];state=_discover(scheduler,job,client);now=time.time()
    latest=state.get('latest_urls',[]);cadence=state.get('item_cadence',0)
    args=[job['name'],now];priority=''
    if latest:
        recent_priority=1 if cadence%4==3 else 0
        priority='CASE WHEN uri IN ('+','.join('?' for _ in latest)+') THEN '+str(recent_priority)+' ELSE '+str(1-recent_priority)+' END,';args.extend(latest)
        if cadence%4!=3:
            priority+='CASE uri '+ ' '.join('WHEN ? THEN '+str(n) for n in range(len(latest)))+' ELSE '+str(len(latest))+' END,';args.extend(latest)
    item=scheduler.db.execute("SELECT * FROM refresh_items WHERE branch=? AND next_at<=? ORDER BY "+priority+"CASE WHEN stage='importing' THEN 0 ELSE 1 END,next_at,id LIMIT 1",args).fetchone()
    if item is None:
        due=scheduler.db.execute('SELECT min(next_at) FROM refresh_items WHERE branch=?',(job['name'],)).fetchone()[0]
        return {'state':'ok','checkpoint':state,'delay_seconds':max(5,min(state.get('catalog_next_at',now+86400),due or now+86400)-now),'report':{'no_items_due':True}}
    directory=path(config,'directory','runtime/refresh_packages/'+config['dataset']);meta=json.loads(item['metadata'])
    state['item_cadence']=cadence+1;scheduler.save_checkpoint(job,state)
    try:
        if item['stage']=='importing' and item['artifact_path']:
            artifact=Path(item['artifact_path']);sha=item['sha256']
        else:
            downloaded=_package(scheduler,client,item['uri'],directory,refresh=item['stage'] in {'done','retry'},max_bytes=config.get('max_download_bytes',3*1024**3))
            artifact=directory/downloaded['artifact'];sha=downloaded['sha256']
            with scheduler.db:scheduler.db.execute("UPDATE refresh_items SET stage='importing',artifact_path=?,sha256=? WHERE id=?",(str(artifact),sha,item['id']))
        mode=config['importer']
        if mode=='ftd':
            from .ftd import import_zip
            report=import_zip(store,artifact,item['uri'],time_budget=config.get('time_budget',90));complete=report.get('state')=='imported'
        elif mode=='plan_bulk':
            from .plan_bulk import ingest
            report=ingest(store,artifact,item['uri']);complete=True
        elif mode=='form_c':
            from .crowdfunding import ingest
            report=ingest(store,artifact,item['uri']);complete=True
        elif mode=='tables':
            report=import_tables(store,artifact,config['dataset'],item['uri'],max_members=config.get('max_members',2),time_budget=config.get('time_budget',90));complete=report['complete']
        elif mode=='taxonomy':
            from .taxonomy_packages import import_package
            report=import_package(store,artifact,item['uri'],max_members=config.get('max_members',50),time_budget=config.get('time_budget',90));complete=report['complete']
        else:raise ValueError('Unregistered ZIP importer '+mode)
        interval=config.get('recent_refresh_seconds',86400) if item['uri'] in state.get('latest_urls',[]) else config.get('historical_refresh_seconds',30*86400)
        with scheduler.db:scheduler.db.execute('UPDATE refresh_items SET stage=?,next_at=?,last_error=NULL,attempts=0 WHERE id=?',('done' if complete else 'importing',now+interval if complete else now+5,item['id']))
        return {'state':'progress','delay_seconds':5,'checkpoint':state,'report':{'uri':item['uri'],'complete':complete,'import':report}}
    except Exception as exc:
        from .http import DeferredRequest
        from .space import LowSpace
        delay=max(60,min(86400,60*2**min(item['attempts'],10)))
        if isinstance(exc,DeferredRequest):delay=max(delay,exc.until-time.time())
        if isinstance(exc,LowSpace):delay=max(delay,3600)
        # Keep the pinned artifact for retry, including malformed source input;
        # other URI work items and other branches remain runnable.
        with scheduler.db:scheduler.db.execute("UPDATE refresh_items SET stage='retry',next_at=?,attempts=attempts+1,last_error=? WHERE id=?",(time.time()+delay,str(exc),item['id']))
        if isinstance(exc,(DeferredRequest,LowSpace)):raise
        return {'state':'review','delay_seconds':5,'checkpoint':state,'error':str(exc),'report':{'quarantined_uri':item['uri'],'retry_at':time.time()+delay,'other_sources_continue':True}}


def handle(scheduler,job):
    config=job['config'];kind=job['kind']
    if kind not in KINDS:raise ValueError('Missing refresh adapter: '+kind)
    db=path(config,'db');store=Store(db);client=None
    try:
        # Offline seed processing needs no User-Agent or network connection.
        if kind in {'submissions','companyfacts'}:
            pinned=job['checkpoint'].get('artifact_path')
            if (pinned and (Path(pinned).exists() or job['checkpoint'].get('is_seed'))) or (not pinned and path(config,'seed_path',external=True) and not job['checkpoint'].get('seed_completed')):
                return _snapshot(scheduler,job,None,store)
        client=_client(config)
        if kind in {'submissions','companyfacts'}:return _snapshot(scheduler,job,client,store)
        if kind=='catalog_zip':return _zip_branch(scheduler,job,client,store)
        if kind=='enforcement_catalog':
            from .enforcement import fetch
            report=fetch(store,client,config['source_url'],config['source_kind'],refresh=True)
        elif kind=='enforcement_pages':
            from .enforcement import catalog_backfill
            report=catalog_backfill(store,client,config.get('max_pages',1),config.get('time_budget',60))
            return {'state':'progress' if report['discovered_pages_remaining'] else 'ok','delay_seconds':10 if report['discovered_pages_remaining'] else config.get('interval_seconds',86400),'report':report}
        elif kind=='enforcement_details':
            return _enforcement_details(scheduler,job,client,store)
        elif kind=='exchange_tickers':
            from .identity import import_exchange_tickers
            response=client.get(config['source_url'],max_bytes=8*1024**2);report=import_exchange_tickers(store,response['body'],config['source_url'])
        elif kind=='quarterly_indexes':
            from .discovery import plan_indexes
            from .jobs import run
            plan_indexes(store,config.get('start_year',1993));report=run(store,client,max_jobs=config.get('max_jobs',1),time_budget=config.get('time_budget',60),kinds=['master_index','submissions'])
            from datetime import datetime,timezone
            now=time.time();checkpoint=dict(job['checkpoint'])
            if checkpoint.get('current_index_next_at',0)<=now:
                from .discovery import import_index
                today=datetime.now(timezone.utc);quarter=(today.month-1)//3+1
                uri=f'https://www.sec.gov/Archives/edgar/full-index/{today.year}/QTR{quarter}/master.gz'
                response=client.get(uri,max_bytes=64*1024**2);n=import_index(store,response['body'],uri)
                checkpoint['current_index_next_at']=now+config.get('current_index_interval_seconds',21600)
                report.append({'current_quarter_rows':n,'uri':uri});scheduler.save_checkpoint(job,checkpoint)
            pending=store.db.execute("SELECT count(*) FROM jobs WHERE kind IN ('master_index','submissions') AND state IN ('pending','retry','running')").fetchone()[0]
            return {'state':'progress' if pending else 'ok','delay_seconds':10 if pending else config.get('interval_seconds',21600),'checkpoint':checkpoint,'report':report}
        elif kind=='filing_worker':
            from .jobs import run
            report=run(store,client,max_jobs=config.get('max_jobs',1),time_budget=config.get('time_budget',60),allow_ocr=config.get('allow_ocr',False),kinds=['filing'],recent_days=config.get('recent_days',14))
            cooldown=[r for r in report if r.get('state')=='retry' and any(s in r.get('error','').lower() for s in ['cooldown','refused/rate','budget reserved'])]
            if cooldown:return {'state':'deferred','delay_seconds':max(60,min(r['next_at'] for r in cooldown)-time.time()),'report':report,'error':'Shared SEC cooldown'}
        elif kind=='filing_planner':
            from .jobs import plan_filings
            from datetime import datetime,timedelta,timezone
            catalogs=[str(path(config,'_temporary',v)) for v in config.get('bulk_catalogs',[])]
            # Empty catalogs are not registered as available; each source's
            # importer creates its own receipts before suppressing body fetches.
            from .availability import install as install_availability
            for p in catalogs:
                other=Store(p)
                try:install_availability(other)
                finally:other.close()
            since=(datetime.now(timezone.utc)-timedelta(days=config['recent_days'])).date().isoformat() if config.get('recent_days') else None
            report=plan_filings(store,forms=config.get('forms'),purpose=config.get('purpose','auto'),bulk_catalogs=catalogs,
                max_filings=config.get('max_filings',200),time_budget=config.get('time_budget',30),after_accession=job['checkpoint'].get('after_accession'),return_report=True,filed_since=since)
            cursor=report['next_after_accession'];return {'state':'progress' if cursor else 'ok','checkpoint':{'after_accession':cursor},'delay_seconds':5 if cursor else config.get('interval_seconds',3600),'report':report}
        elif kind in {'taxonomy_packages','taxonomy_documents'}:
            return _taxonomy(scheduler,job,client,store)
        else:raise ValueError('Adapter execution missing: '+kind)
        return {'state':'ok','report':report}
    finally:
        store.close()
        if client:client.session.close();client.db.close()


def _enforcement_details(scheduler,job,client,store):
    from .enforcement import fetch,init
    init(store)
    config=job['config'];now=time.time()
    for row in store.db.execute("SELECT data FROM en_rows WHERE kind='catalog_entry'").fetchall():
        data=json.loads(row[0]);links=data.get('links',[])
        if links:
            uri=links[0]['url'];validate_url(uri)
            metadata={'kind':'order_pdf' if uri.lower().endswith('.pdf') else 'release','release_date_reported':data.get('release_date_reported')}
            with scheduler.db:scheduler.db.execute('INSERT INTO refresh_items(branch,uri,metadata) VALUES(?,?,?) ON CONFLICT(branch,uri) DO UPDATE SET metadata=excluded.metadata',(job['name'],uri,dumps(metadata)))
    item=scheduler.db.execute("SELECT * FROM refresh_items WHERE branch=? AND next_at<=? ORDER BY next_at,json_extract(metadata,'$.release_date_reported') DESC,id LIMIT 1",(job['name'],now)).fetchone()
    if not item:return {'state':'ok','report':{'no_primary_details_due':True}}
    kind=json.loads(item['metadata'])['kind']
    try:
        report=fetch(store,client,item['uri'],kind,refresh=True)
        with scheduler.db:scheduler.db.execute("UPDATE refresh_items SET stage='done',next_at=?,last_error=NULL WHERE id=?",(now+config.get('source_refresh_seconds',30*86400),item['id']))
    except Exception as exc:
        with scheduler.db:scheduler.db.execute('UPDATE refresh_items SET attempts=attempts+1,next_at=?,last_error=? WHERE id=?',(now+600,str(exc),item['id']))
        raise
    return {'state':'progress','delay_seconds':5,'report':report}


def _taxonomy(scheduler,job,client,store):
    try:return _taxonomy_item(scheduler,job,client,store)
    except Exception as exc:
        from .http import DeferredRequest
        from .space import LowSpace
        item=scheduler.db.execute('SELECT id FROM refresh_items WHERE id=?',(job.get('_active_item_id',-1),)).fetchone()
        if item:
            with scheduler.db:scheduler.db.execute("UPDATE refresh_items SET stage='retry',next_at=?,attempts=attempts+1,last_error=? WHERE id=?",(time.time()+600,str(exc),item['id']))
        if isinstance(exc,(DeferredRequest,LowSpace)):raise
        return {'state':'review','delay_seconds':5,'error':str(exc),'report':{'other_sources_continue':True}}


def _taxonomy_item(scheduler,job,client,store):
    config=job['config'];kind=job['kind'];now=time.time()
    state=dict(job['checkpoint'])
    if kind=='taxonomy_packages' and config.get('catalog_urls') and state.get('catalog_next_at',0)<=now:
        from lxml import html
        from urllib.parse import urlparse
        receipts=[]
        for catalog_uri in config['catalog_urls']:
            validate_url(catalog_uri)
            response=client.get(catalog_uri,max_bytes=8*1024**2)
            tree=html.fromstring(response['body']);found=set()
            for href in tree.xpath('//a/@href'):
                uri=urljoin(catalog_uri,href);parsed=urlparse(uri)
                if not parsed.path.lower().endswith('.zip') or parsed.query or parsed.fragment or 'draft' in uri.lower():continue
                try:validate_url(uri,taxonomy_publishers=True)
                except ValueError:continue
                found.add(uri)
            if not found:raise ValueError('Taxonomy catalog yielded no approved ZIP URLs: '+catalog_uri)
            with scheduler.db:
                for uri in sorted(found):scheduler.db.execute('INSERT OR IGNORE INTO refresh_items(branch,uri,metadata) VALUES(?,?,?)',(job['name'],uri,dumps({'catalog_url':catalog_uri,'catalog_sha256':digest(response['body'])})))
            receipts.append({'uri':catalog_uri,'sha256':digest(response['body']),'packages':len(found)})
        state.update(catalog_next_at=now+config.get('catalog_interval_seconds',86400),catalogs=receipts)
        scheduler.save_checkpoint(job,state)
    query='SELECT DISTINCT source_uri FROM taxonomy_packages' if kind=='taxonomy_packages' else 'SELECT DISTINCT document_uri FROM taxonomy_single_documents'
    table='taxonomy_packages' if kind=='taxonomy_packages' else 'taxonomy_single_documents'
    existing=store.db.execute(query).fetchall() if store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() else []
    for row in existing:
        with scheduler.db:scheduler.db.execute('INSERT OR IGNORE INTO refresh_items(branch,uri) VALUES(?,?)',(job['name'],row[0]))
    for uri in config.get('urls',[]):
        with scheduler.db:scheduler.db.execute('INSERT OR IGNORE INTO refresh_items(branch,uri) VALUES(?,?)',(job['name'],uri))
    item=scheduler.db.execute('SELECT * FROM refresh_items WHERE branch=? AND next_at<=? ORDER BY next_at,id LIMIT 1',(job['name'],now)).fetchone()
    if not item:
        total=scheduler.db.execute('SELECT count(*) FROM refresh_items WHERE branch=?',(job['name'],)).fetchone()[0]
        return {'state':'ok' if total else 'review','delay_seconds':config.get('interval_seconds',3600),'error':None if total else 'No registered taxonomy sources; bootstrap discovery required','report':{'no_taxonomy_sources_due':True}}
    job['_active_item_id']=item['id']
    if kind=='taxonomy_packages':
        from .taxonomy_packages import import_package
        directory=path(config,'directory','runtime/taxonomy_packages')
        if item['stage']=='importing' and item['artifact_path']:artifact=Path(item['artifact_path'])
        else:
            meta=_package(scheduler,client,item['uri'],directory,refresh=item['stage'] in {'done','retry'});artifact=directory/meta['artifact']
            with scheduler.db:scheduler.db.execute("UPDATE refresh_items SET stage='importing',artifact_path=?,sha256=? WHERE id=?",(str(artifact),meta['sha256'],item['id']))
        report=import_package(store,artifact,item['uri'],max_members=config.get('max_members',50),time_budget=config.get('time_budget',90));complete=report['complete']
        if report.get('failed_documents') and not report.get('processed_documents') and not report.get('stopped_reason'):
            raise ValueError('Taxonomy members failed validation: '+dumps(report['failed_documents'][:3]))
        if complete:
            from .schema_components import import_package as import_components
            components=import_components(store,artifact,item['uri'],max_members=config.get('max_members',50),time_budget=config.get('time_budget',90))
            report['schema_components']=components;complete=components['complete']
            if components.get('failed_documents') and not components.get('processed_documents') and not components.get('stopped_reason'):
                raise ValueError('Schema components failed validation: '+dumps(components['failed_documents'][:3]))
    else:
        from .taxonomy_documents import fetch
        report=fetch(store,client,item['uri'],refresh=True);complete=True
    with scheduler.db:scheduler.db.execute('UPDATE refresh_items SET stage=?,next_at=? WHERE id=?',('done' if complete else 'importing',now+config.get('source_refresh_seconds',30*86400) if complete else now+5,item['id']))
    return {'state':'progress','delay_seconds':5,'checkpoint':state,'report':report}
