"""Durable local refresh scheduler: independent leases, retries and checkpoints.

No shell commands, GUI or server deployment. Every adapter gets a bounded turn;
one failed source cannot stop the other branches or erase its last good data.
"""
import json
import signal
import sqlite3
import time
import uuid
import threading
from contextlib import contextmanager
from pathlib import Path
from .common import dumps,utcnow

SCHEMA='''
CREATE TABLE IF NOT EXISTS refresh_branches(name TEXT PRIMARY KEY,kind TEXT NOT NULL,config TEXT NOT NULL,
 config_sha TEXT NOT NULL,enabled INTEGER NOT NULL,next_at REAL NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
 checkpoint TEXT NOT NULL DEFAULT '{}',attempts INTEGER NOT NULL DEFAULT 0,consecutive_failures INTEGER NOT NULL DEFAULT 0,lease_token TEXT,lease_until REAL,
 last_error TEXT,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS refresh_runs(id INTEGER PRIMARY KEY,branch TEXT NOT NULL,token TEXT NOT NULL UNIQUE,
 config_sha TEXT NOT NULL,started_at TEXT NOT NULL,finished_at TEXT,outcome TEXT NOT NULL,report TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS refresh_due ON refresh_branches(enabled,next_at,lease_until);
CREATE TABLE IF NOT EXISTS refresh_items(id INTEGER PRIMARY KEY,branch TEXT NOT NULL,uri TEXT NOT NULL,
 stage TEXT NOT NULL DEFAULT 'pending',artifact_path TEXT,sha256 TEXT,next_at REAL NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0,last_error TEXT,metadata TEXT NOT NULL DEFAULT '{}',UNIQUE(branch,uri));
CREATE TABLE IF NOT EXISTS refresh_http_checks(uri TEXT NOT NULL,directory TEXT NOT NULL,checked_at REAL NOT NULL,
 metadata TEXT NOT NULL,PRIMARY KEY(uri,directory));
CREATE TABLE IF NOT EXISTS refresh_events(name TEXT PRIMARY KEY,error TEXT NOT NULL,occurrences INTEGER NOT NULL,last_at TEXT NOT NULL);
'''


class Scheduler:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.path,timeout=30);self.db.row_factory=sqlite3.Row
        self.db.executescript('PRAGMA journal_mode=WAL;'+SCHEMA)

    def register(self,name,kind,config,enabled=True):
        from .common import digest
        serialized=dumps(config);sha=digest(dumps({'kind':kind,'config':config}).encode())
        old=self.db.execute('SELECT * FROM refresh_branches WHERE name=?',(name,)).fetchone()
        with self.db:
            if old and old['config_sha']==sha:
                if old['enabled']==int(enabled):return
                self.db.execute('UPDATE refresh_branches SET enabled=? WHERE name=?',(int(enabled),name))
            elif old:
                # Config updates revoke the previous lease. A stale worker may
                # finish writing its source ledger but cannot replace new state.
                if old['lease_token']:self.db.execute("UPDATE refresh_runs SET outcome='configuration_replaced',finished_at=? WHERE token=? AND outcome='running'",(utcnow(),old['lease_token']))
                self.db.execute("UPDATE refresh_branches SET kind=?,config=?,config_sha=?,enabled=?,next_at=0,state='pending',checkpoint='{}',lease_token=NULL,lease_until=NULL,last_error=NULL,consecutive_failures=0,updated_at=? WHERE name=?",(kind,serialized,sha,int(enabled),utcnow(),name))
                self.db.execute('DELETE FROM refresh_items WHERE branch=?',(name,))
            else:self.db.execute('INSERT INTO refresh_branches(name,kind,config,config_sha,enabled,next_at,updated_at) VALUES(?,?,?,?,?,0,?)',(name,kind,serialized,sha,int(enabled),utcnow()))

    def claim(self,now=None,lease_seconds=900,names=None):
        now=time.time() if now is None else now
        self.db.execute('BEGIN IMMEDIATE')
        try:
            scope='';args=[now,now]
            if names:scope=' AND name IN ('+','.join('?' for _ in names)+')';args.extend(names)
            row=self.db.execute('''SELECT * FROM refresh_branches WHERE enabled=1 AND next_at<=?
              AND (lease_token IS NULL OR lease_until<=?)'''+scope+' ORDER BY next_at,name LIMIT 1',args).fetchone()
            if row is None:self.db.commit();return None
            if row['lease_token']:
                self.db.execute("UPDATE refresh_runs SET outcome='lease_expired',finished_at=? WHERE token=? AND outcome='running'",(utcnow(),row['lease_token']))
            token=uuid.uuid4().hex
            self.db.execute("UPDATE refresh_branches SET state='running',lease_token=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE name=?",(token,now+lease_seconds,utcnow(),row['name']))
            self.db.execute('INSERT INTO refresh_runs(branch,token,config_sha,started_at,outcome,report) VALUES(?,?,?,?,?,?)',(row['name'],token,row['config_sha'],utcnow(),'running','{}'))
            self.db.commit();job=dict(row);job.update(token=token,attempts=row['attempts']+1);job['config']=json.loads(job['config']);job['checkpoint']=json.loads(job['checkpoint']);return job
        except BaseException:self.db.rollback();raise

    def finish(self,job,result,now=None):
        now=time.time() if now is None else now;state=result.get('state','ok')
        if state not in {'ok','progress','deferred','review'}:raise ValueError('Invalid refresh result state')
        config=job['config'];delay=result.get('delay_seconds',config.get('interval_seconds',86400) if state=='ok' else 5)
        if delay<0:raise ValueError('Negative refresh delay')
        with self.db:
            updated=self.db.execute('''UPDATE refresh_branches SET state=?,checkpoint=?,next_at=?,lease_token=NULL,lease_until=NULL,
              last_error=?,updated_at=?,consecutive_failures=CASE WHEN ?='deferred' THEN consecutive_failures+1 ELSE 0 END
              WHERE name=? AND lease_token=? AND config_sha=?''',
              (state,dumps(result.get('checkpoint',job['checkpoint'])),now+delay,result.get('error'),utcnow(),state,job['name'],job['token'],job['config_sha'])).rowcount
            outcome=state if updated else 'lease_lost'
            self.db.execute('UPDATE refresh_runs SET finished_at=?,outcome=?,report=? WHERE token=?',(utcnow(),outcome,dumps(result),job['token']))
        return outcome

    def save_checkpoint(self,job,checkpoint):
        with self.db:
            changed=self.db.execute('UPDATE refresh_branches SET checkpoint=?,updated_at=? WHERE name=? AND lease_token=? AND config_sha=?',
                (dumps(checkpoint),utcnow(),job['name'],job['token'],job['config_sha'])).rowcount
        if not changed:raise RuntimeError('Refresh lease lost before checkpoint update')
        job['checkpoint']=checkpoint

    @contextmanager
    def heartbeat(self,job,interval=60,lease_seconds=900):
        stop=threading.Event()
        def renew():
            db=sqlite3.connect(self.path,timeout=5)
            try:
                while not stop.wait(interval):
                    try:
                        with db:
                            changed=db.execute('UPDATE refresh_branches SET lease_until=? WHERE name=? AND lease_token=? AND config_sha=?',(time.time()+lease_seconds,job['name'],job['token'],job['config_sha'])).rowcount
                        if not changed:break
                    except sqlite3.OperationalError:continue
            finally:db.close()
        thread=threading.Thread(target=renew,daemon=True);thread.start()
        try:yield
        finally:stop.set();thread.join(timeout=6)

    def run_once(self,handler,max_branches=1,now=None,should_stop=None,names=None):
        if max_branches<1:raise ValueError('Positive branch budget required')
        for name in names or []:
            if not self.db.execute('SELECT 1 FROM refresh_branches WHERE name=?',(name,)).fetchone():raise ValueError('Unknown refresh branch: '+name)
        if not 1<=max_branches<=100:raise ValueError('Branch budget must be 1..100')
        results=[]
        for _ in range(max_branches):
            if should_stop and should_stop():break
            current=time.time() if now is None else now;job=self.claim(current,names=names)
            if job is None:break
            try:
                with self.heartbeat(job):result=handler(self,job)
            except Exception as exc:
                from .http import DeferredRequest
                from .space import LowSpace
                delay=max(60,min(86400,60*2**min(job.get('consecutive_failures',0),10)))
                if isinstance(exc,DeferredRequest):delay=max(delay,exc.until-current)
                if isinstance(exc,LowSpace):delay=max(delay,3600)
                result={'state':'deferred','error':str(exc),'error_type':type(exc).__name__,'delay_seconds':delay,'checkpoint':job['checkpoint']}
            outcome=self.finish(job,result,time.time() if now is None else now)
            results.append({'branch':job['name'],'outcome':outcome,'result':result})
        return results

    def status(self):
        rows=[]
        for r in self.db.execute('SELECT name,kind,enabled,next_at,state,checkpoint,attempts,lease_until,last_error,updated_at FROM refresh_branches ORDER BY name'):
            item=dict(r);item['checkpoint']=json.loads(item['checkpoint']);rows.append(item)
        return {'branches':rows,'running_runs':self.db.execute("SELECT count(*) FROM refresh_runs WHERE outcome='running'").fetchone()[0],
                'source_items':dict(self.db.execute('SELECT stage,count(*) FROM refresh_items GROUP BY stage')),
                'events':[dict(r) for r in self.db.execute('SELECT * FROM refresh_events ORDER BY name')]}

    def close(self):self.db.close()


def load_configuration(scheduler,path):
    data=json.loads(Path(path).read_text())
    from .refresh_adapters import KINDS
    names=set();prepared=[]
    root=Path(data['project_root'])
    if not root.is_absolute() or not root.is_dir():raise ValueError('Existing absolute project_root required')
    for branch in data['branches']:
        if branch['kind'] not in KINDS:raise ValueError('Refresh adapter missing: '+branch['kind'])
        if branch['name'] in names:raise ValueError('Duplicate refresh branch name')
        names.add(branch['name'])
        config=dict(branch['config'],project_root=data['project_root'])
        from .refresh_adapters import path
        path(config,'db')
        if not config.get('db'):raise ValueError('Each refresh branch requires a database')
        if config.get('interval_seconds',86400)<=0:raise ValueError('Positive refresh interval required')
        prepared.append((branch,config))
    for branch,config in prepared:
        scheduler.register(branch['name'],branch['kind'],config,branch.get('enabled',True))
        # A local seed proves baseline coverage, not a current remote check.
        # Recover older seed-only scheduler states without waiting a full day.
        if branch['kind'] in {'submissions','companyfacts'}:
            row=scheduler.db.execute('SELECT state,checkpoint FROM refresh_branches WHERE name=?',(branch['name'],)).fetchone()
            checkpoint=json.loads(row['checkpoint'])
            if row['state']=='ok' and checkpoint.get('seed_completed') and not checkpoint.get('last_snapshot_origin'):
                from .bulk import SNAPSHOTS
                checked=scheduler.db.execute('SELECT 1 FROM refresh_http_checks WHERE uri=? LIMIT 1',(config.get('source_url',SNAPSHOTS[branch['kind']]),)).fetchone()
                if not checked:
                    with scheduler.db:scheduler.db.execute("UPDATE refresh_branches SET state='progress',next_at=0 WHERE name=?",(branch['name'],))
    with scheduler.db:
        if names:scheduler.db.execute('UPDATE refresh_branches SET enabled=0 WHERE name NOT IN ('+','.join('?' for _ in names)+')',sorted(names))
        else:scheduler.db.execute('UPDATE refresh_branches SET enabled=0')
    return data


def loop(scheduler,handler,max_cycles=0,poll_seconds=5,max_branches=1,before_cycle=None):
    if max_cycles<0 or not 1<=poll_seconds<=60:raise ValueError('Invalid loop budget')
    stopping=False
    def stop(*_):
        nonlocal stopping
        stopping=True
    previous={}
    for sig in (signal.SIGINT,signal.SIGTERM):previous[sig]=signal.signal(sig,stop)
    cycles=0;reports=[]
    try:
        while not stopping and (not max_cycles or cycles<max_cycles):
            if before_cycle:
                try:
                    before_cycle()
                    with scheduler.db:scheduler.db.execute("DELETE FROM refresh_events WHERE name='configuration_reload'")
                except (ValueError,OSError,KeyError,TypeError) as exc:
                    # A broken hot edit cannot stop branches from the last valid
                    # configuration. Initial startup still validates strictly.
                    with scheduler.db:scheduler.db.execute("INSERT INTO refresh_events VALUES('configuration_reload',?,1,?) ON CONFLICT(name) DO UPDATE SET error=excluded.error,occurrences=occurrences+1,last_at=excluded.last_at",(str(exc),utcnow()))
            reports=scheduler.run_once(handler,max_branches,should_stop=lambda:stopping);cycles+=1
            # Detailed logs are already durable in SQLite; this bounded return
            # avoids accumulating all history in a long-running process.
            if not stopping and (not max_cycles or cycles<max_cycles):time.sleep(poll_seconds)
    finally:
        for sig,old in previous.items():signal.signal(sig,old)
    return {'cycles':cycles,'stopped_by_signal':stopping,'last_results':reports}
