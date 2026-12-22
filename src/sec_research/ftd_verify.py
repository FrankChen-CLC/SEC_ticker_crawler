"""Independent streaming source comparison; does not call the FTD row parser."""
import hashlib
import re
import time
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from .ftd import VERSION,init


def require(condition,message):
    if not condition:raise ValueError(message)


def text(value):
    try:return value.decode('utf-8')
    except UnicodeDecodeError:return value.decode('cp1252')


def verify(store,directory,max_packages=20,after_sha='',time_budget=180):
    if not 1<=max_packages<=100 or time_budget<=0 or after_sha and not re.fullmatch(r'[0-9a-f]{64}',after_sha):raise ValueError('Invalid verification window')
    init(store);started=time.monotonic()
    packages=store.db.execute('SELECT DISTINCT p.sha256 FROM ftd_packages p JOIN ftd_members m ON m.package_sha256=p.sha256 WHERE m.parser=? AND p.sha256>? ORDER BY p.sha256 LIMIT ?',(VERSION,after_sha,max_packages+1)).fetchall()
    more=len(packages)>max_packages;packages=packages[:max_packages];reports=[];cursor=after_sha;stopped=None
    for package in packages:
        if time.monotonic()-started>=time_budget:stopped='time_budget';more=True;break
        sha=package[0];path=Path(directory)/(sha+'.zip');result={'package_sha256':sha,'members':[],'matched':False}
        try:
            h=hashlib.sha256()
            with path.open('rb') as f:
                for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
            require(h.hexdigest()==sha,'Source ZIP hash mismatch')
            with zipfile.ZipFile(path) as z:
                members=[i for i in z.infolist() if not i.is_dir()]
                stored=store.db.execute('SELECT count(*) FROM ftd_members WHERE package_sha256=? AND parser=?',(sha,VERSION)).fetchone()[0]
                require(stored==len(members),'ZIP/member catalog count mismatch')
                for member in members:
                    m=store.db.execute('SELECT * FROM ftd_members WHERE package_sha256=? AND name=? AND parser=?',(sha,member.filename,VERSION)).fetchone()
                    require(m is not None,'Missing current member parse')
                    rows=iter(store.db.execute('SELECT * FROM ftd_rows WHERE member_id=? ORDER BY row_number',(m['id'],)))
                    content=hashlib.sha256();count=0;total=0;controls={};control_evidence={};embedded=0;missing=0;terminal_markers=0
                    with z.open(member) as f:
                        raw=f.readline();content.update(raw)
                        require(raw.decode('utf-8-sig').rstrip('\r\n')=='SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE','Unknown source header')
                        for line_no,raw in enumerate(f,2):
                            content.update(raw)
                            if not raw.strip():continue
                            line=raw.rstrip(b'\r\n')
                            if line==b'\x1a' and (count or controls):
                                for rest in iter(lambda:f.read(1024*1024),b''):
                                    content.update(rest);require(not rest.strip(b' \t\r\n'),'Data after terminal Ctrl-Z')
                                control_evidence['terminal_ctrl_z']=('26',line_no,hashlib.sha256(raw).hexdigest());terminal_markers+=1;break
                            if line.startswith(b'Trailer record count '):
                                value=line.rsplit(b' ',1)[1].decode();controls['record_count']=int(value)
                                control_evidence['record_count']=(value,line_no,hashlib.sha256(raw).hexdigest());continue
                            if line.startswith(b'Trailer total quantity of shares '):
                                value=line.rsplit(b' ',1)[1].decode();controls['quantity_sum']=int(value)
                                control_evidence['quantity_sum']=(value,line_no,hashlib.sha256(raw).hexdigest());continue
                            # Greedy middle capture independently anchors the description
                            # between four leading fields and the terminal price field.
                            match=re.fullmatch(rb'(\d{8})\|([^|]*)\|([^|]*)\|(\d+)\|(.*)\|(\d+(?:\.\d+)?|\.\d+|\.)',line)
                            require(match is not None,'Source data format requires independent review at '+member.filename+':'+str(line_no))
                            d,c,s,q,name,p=[text(v) for v in match.groups()];row=next(rows)
                            day=date(int(d[:4]),int(d[4:6]),int(d[6:8])).isoformat()
                            expected=(line_no,hashlib.sha256(raw).hexdigest(),day,c,s,str(int(q)),name,p)
                            observed=tuple(row[k] for k in ['row_number','row_sha256','settlement_date','cusip','symbol','quantity','description','price_reported'])
                            require(expected==observed,'Source field mismatch at '+member.filename+':'+str(line_no))
                            require(row['price']==(None if p=='.' else format(Decimal(p),'f')),'Price mismatch')
                            require(row['reporting_minimum_shares']==(10000 if day<'2008-09-16' else 1),'Historical reporting threshold mismatch')
                            count+=1;total+=int(q);embedded+='|' in name;missing+=p=='.'
                    require(next(rows,None) is None,'Extra stored data rows')
                    require(count==m['rows'] and content.hexdigest()==m['sha256'],'Source member hash/count mismatch')
                    require(all(v==(count if k=='record_count' else total) for k,v in controls.items()),'Source trailer count/quantity mismatch')
                    stored_controls={r[0]:tuple(r[1:]) for r in store.db.execute('SELECT kind,value,row_number,row_sha256 FROM ftd_controls WHERE member_id=?',(m['id'],))}
                    require(stored_controls==control_evidence,'Stored control-field provenance mismatch')
                    result['members'].append({'name':member.filename,'member_sha256':content.hexdigest(),'rows_matched':count,
                        'quantity_sum':str(total),'source_controls':controls,'embedded_description_rows':embedded,'missing_price_rows':missing,'terminal_ctrl_z_markers':terminal_markers,'matched':True})
            result['matched']=True
        except (ValueError,OSError,UnicodeError,StopIteration,zipfile.BadZipFile) as exc:result['error']=str(exc) or 'Stored row missing'
        reports.append(result);cursor=sha
    return {'parser':VERSION,'packages':reports,'rows_matched':sum(m['rows_matched'] for p in reports for m in p['members']),
        'all_selected_packages_matched':bool(reports) and all(p['matched'] for p in reports),
        'has_more':more,'next_after_sha':cursor if more else None,'stopped_reason':stopped,
        'scope':'exact source ZIP window only; no full-market or continuous-history claim','no_network_requests':True}
