"""Source comparison for the explicit 345 projection, without importer helpers."""
import hashlib
import json
import re
import zipfile
from pathlib import Path


def verify(store,directory):
    if store.db.in_transaction:raise ValueError('Verifier requires separate read transaction')
    reports=[];store.db.execute('BEGIN')
    try:
        for package in store.db.execute('SELECT * FROM pb_packages ORDER BY sha256').fetchall():
            report={'package_sha256':package['sha256'],'matched':False,'rows_matched':0,'members':[]}
            try:
                path=Path(directory)/(package['sha256']+'.zip');h=hashlib.sha256()
                with path.open('rb') as f:
                    for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
                if h.hexdigest()!=package['sha256']:raise ValueError('Package hash mismatch')
                with zipfile.ZipFile(path) as z:
                    names={Path(n).name:n for n in z.namelist()};issuers={};notes={}
                    for name in ['SUBMISSION.tsv','FOOTNOTES.tsv']:
                        with z.open(names[name]) as f:
                            columns=f.readline().decode('utf-8-sig').rstrip('\r\n').split('\t')
                            for raw in f:
                                values=raw.decode().rstrip('\r\n').split('\t')
                                if len(values)!=len(columns):raise ValueError('Source table row width')
                                d=dict(zip(columns,values));acc=d['ACCESSION_NUMBER']
                                if name=='SUBMISSION.tsv':issuers[acc]=str(int(d['ISSUERCIK']))
                                elif re.search(r'\b10b5\s*[-\u2010\u2011\u2012\u2013\u2212]\s*1\b',d['FOOTNOTE_TXT'],re.I):notes.setdefault(acc,set()).add(d['FOOTNOTE_ID'])
                    for member in store.db.execute('SELECT * FROM pb_members WHERE package_sha256=? ORDER BY name',(package['sha256'],)).fetchall():
                        base=Path(member['name']).name;count=scanned=0;content=hashlib.sha256();structured=hashlib.sha256()
                        stored=iter(store.db.execute('SELECT * FROM pb_rows WHERE package_sha256=? AND member=? ORDER BY line',(package['sha256'],member['name'])))
                        with z.open(member['name']) as f:
                            raw=f.readline();content.update(raw);columns=raw.decode('utf-8-sig').rstrip('\r\n').split('\t')
                            if columns!=json.loads(member['columns_json']):raise ValueError('Stored schema mismatch')
                            for line,raw in enumerate(f,2):
                                content.update(raw);scanned+=1;values=raw.decode().rstrip('\r\n').split('\t')
                                if len(values)!=len(columns):raise ValueError('Source row width')
                                d=dict(zip(columns,values));acc=d['ACCESSION_NUMBER'];matching=[]
                                if base=='FOOTNOTES.tsv' and d['FOOTNOTE_ID'] not in notes.get(acc,set()):continue
                                if base in {'NONDERIV_TRANS.tsv','DERIV_TRANS.tsv'}:
                                    references={part.strip() for key,value in d.items() if key.endswith('_FN') for part in value.split(',') if part.strip()}
                                    matching=sorted(references & notes.get(acc,set()))
                                    if not matching:continue
                                row=next(stored);payload=json.loads(row['data']);expected={k:d[k] for k in ['ACCESSION_NUMBER','RPTOWNERCIK','RPTOWNERNAME','RPTOWNER_RELATIONSHIP','RPTOWNER_TITLE'] if k in d} if base=='REPORTINGOWNER.tsv' else d
                                if payload['fields']!=expected:raise ValueError('Source fields mismatch at '+member['name']+':'+str(line))
                                if row['line']!=line or row['row_sha256']!=hashlib.sha256(raw).hexdigest() or row['accession']!=acc or row['issuer_cik']!=issuers[acc]:raise ValueError('Provenance or issuer index mismatch')
                                if base=='SUBMISSION.tsv':
                                    flag={'0':0,'false':0,'no':0,'1':1,'true':1,'yes':1}.get(d.get('AFF10B5ONE','').strip().lower())
                                    if row['flag']!=flag:raise ValueError('Cover flag mismatch')
                                elif row['flag'] is not None:raise ValueError('Cover flag leaked to a transaction/owner/note')
                                if matching and payload['plan_footnote_ids']!=matching:raise ValueError('Exact footnote linkage mismatch')
                                if base=='REPORTINGOWNER.tsv' and payload['owner_cik']!=str(int(d['RPTOWNERCIK'])):raise ValueError('Reporting owner index mismatch')
                                fields=[row[k] for k in ['line','accession','issuer_cik','flag','row_sha256','data']]
                                structured.update(json.dumps(fields,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()+b'\n');count+=1
                        if next(stored,None) is not None:raise ValueError('Extra stored projection row')
                        if scanned!=member['rows_scanned'] or count!=member['rows_stored'] or content.hexdigest()!=member['sha256'] or structured.hexdigest()!=member['structured_sha256']:raise ValueError('Member count/hash mismatch')
                        report['members'].append({'name':member['name'],'rows_scanned':scanned,'rows_matched':count});report['rows_matched']+=count
                report['matched']=True
            except (ValueError,KeyError,OSError,StopIteration,zipfile.BadZipFile) as exc:report['error']=str(exc) or 'Stored projection row missing'
            reports.append(report)
    finally:store.db.rollback()
    return {'packages':reports,'packages_compared':len(reports),'rows_matched':sum(p['rows_matched'] for p in reports if p['matched']),
        'all_imported_projections_source_matched':bool(reports) and all(p['matched'] for p in reports),
        'scope':'selected source columns, cover flags, issuer indices and footnote-based transaction inclusion; semantic action/date parsing is not independently certified'}
