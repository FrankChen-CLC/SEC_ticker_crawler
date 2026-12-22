"""Independent source table comparison; no importer row/schema helper reuse."""
import hashlib
import json
import zipfile
from pathlib import Path
from .common import dumps


def verify(store,directory):
    if store.db.in_transaction:raise ValueError('Verification requires a separate read transaction')
    results=[]
    store.db.execute('BEGIN')
    try:
        for package in store.db.execute('SELECT * FROM fc_packages ORDER BY sha256').fetchall():
            report={'package_sha256':package['sha256'],'matched':False,'rows':0,'members':0}
            try:
                path=Path(directory)/(package['sha256']+'.zip')
                h=hashlib.sha256()
                with path.open('rb') as f:
                    for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
                if h.hexdigest()!=package['sha256']:raise ValueError('Package hash mismatch')
                with zipfile.ZipFile(path) as z:
                    source_members=[m for m in z.infolist() if m.filename.lower().endswith('.tsv') and not m.is_dir()]
                    stored=store.db.execute('SELECT name FROM fc_members WHERE package_sha256=?',(package['sha256'],)).fetchall()
                    if sorted(m.filename for m in source_members)!=sorted(r[0] for r in stored):raise ValueError('Member set mismatch')
                    metadata=z.read(next(n for n in z.namelist() if Path(n).name=='cf_metadata.json'))
                    if hashlib.sha256(metadata).hexdigest()!=package['metadata_sha256']:raise ValueError('Metadata hash mismatch')
                    for member in source_members:
                        m=store.db.execute('SELECT * FROM fc_members WHERE package_sha256=? AND name=?',(package['sha256'],member.filename)).fetchone()
                        content=hashlib.sha256();structured=hashlib.sha256();count=0
                        records=iter(store.db.execute('SELECT * FROM fc_rows WHERE package_sha256=? AND member=? ORDER BY row_number',(package['sha256'],member.filename)))
                        with z.open(member) as f:
                            header=f.readline();content.update(header);columns=header.decode('utf-8-sig').rstrip('\r\n').split('\t')
                            if columns!=json.loads(m['columns_json']):raise ValueError('Stored header mismatch')
                            for line_no,line in enumerate(f,2):
                                content.update(line);values=line.decode('utf-8').rstrip('\r\n').split('\t')
                                if len(values)!=len(columns):raise ValueError('Source row width mismatch')
                                fields=dict(zip(columns,values));row=next(records)
                                if json.loads(row['data'])!=fields:raise ValueError('Stored source fields mismatch')
                                rowsha=hashlib.sha256(line).hexdigest()
                                if row['row_number']!=line_no or row['row_sha256']!=rowsha:raise ValueError('Stored row provenance mismatch')
                                acc=fields['ACCESSION_NUMBER'];acc=acc[:10]+'-'+acc[10:12]+'-'+acc[12:] if len(acc)==18 else acc
                                if row['accession']!=acc:raise ValueError('Accession index mismatch')
                                key='CIK' if Path(member.filename).name=='FORM_C_SUBMISSION.tsv' else 'COISSUERCIK' if Path(member.filename).name=='FORM_C_COISSUER_INFORMATION.tsv' else None
                                issuer=str(int(fields[key])) if key and fields[key] else None
                                if row['issuer_cik']!=issuer:raise ValueError('Issuer role index mismatch')
                                structured.update(dumps([line_no,rowsha,row['data']]).encode()+b'\n');count+=1
                        if next(records,None) is not None:raise ValueError('Extra stored row')
                        if count!=m['rows'] or content.hexdigest()!=m['sha256'] or structured.hexdigest()!=m['structured_sha256']:
                            raise ValueError('Member count or hash mismatch')
                        report['rows']+=count;report['members']+=1
                if report['rows']!=package['rows']:raise ValueError('Package row count mismatch')
                report['matched']=True
            except (ValueError,OSError,KeyError,StopIteration,zipfile.BadZipFile) as exc:report['error']=str(exc) or 'Stored row missing'
            results.append(report)
    finally:store.db.rollback()
    return {'packages':results,'packages_compared':len(results),'rows_matched':sum(p['rows'] for p in results if p['matched']),
        'all_imported_packages_source_matched':bool(results) and all(p['matched'] for p in results),
        'scope':'all currently imported packages, all source TSV fields and identity indices; no unimported catalog or PDF coverage claim'}
