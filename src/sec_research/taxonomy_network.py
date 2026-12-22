"""Discover the local DTS dependency closure and evaluate standard concept arcs.

Never requests a missing document. Incomplete closure produces provisional
decisions, not a claim that the issuer's effective network has been verified.
"""
import json
import re
import sqlite3
import time
from collections import defaultdict,deque,Counter
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from urllib.parse import urldefrag,unquote
from .common import accession,dumps,digest
from .taxonomy import LINK,XLINK,XDT,VERSION


def discover(store,acc,catalogs=None,max_documents=2000,max_arcs=200000,time_budget=60,include_declarations=False):
    if not accession(acc) or max_documents<1 or max_arcs<1 or time_budget<=0:raise ValueError('Valid accession and positive DTS budgets required')
    started=time.monotonic();issues=[];documents=[];arcs=[];declarations=[];roles=[];dependency_refs=[];concepts=defaultdict(set);seen=set();stop=None
    with ExitStack() as stack:
        databases=[('filing',store.db)]
        for p in catalogs or []:
            db=sqlite3.connect(Path(p).resolve().as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
            stack.callback(db.close);db.execute('PRAGMA query_only=ON');databases.append((str(Path(p).resolve()),db))
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('taxonomy_package_documents','taxonomy_single_documents')").fetchone():raise ValueError('Not a taxonomy catalog')
        # Pin each catalog while walking references. Primary connections that
        # already have a caller transaction remain under the caller's control.
        for _,db in databases:
            if not db.in_transaction:db.execute('BEGIN');stack.callback(db.rollback)
        roots=defaultdict(list)
        for r in store.db.execute('''SELECT s.id,s.uri,s.sha256,p.id parse_id,p.status,p.version,
          coalesce((SELECT json_extract(o.data,'$.document_uri') FROM observations o WHERE o.parse_id=p.id LIMIT 1),s.uri) document_uri
          FROM sources s JOIN parses p ON p.source_id=s.id WHERE s.accession=? AND p.parser='taxonomy'
          AND p.id=(SELECT max(q.id) FROM parses q WHERE q.source_id=s.id AND q.parser='taxonomy')''',(accession(acc),)):
            roots[urldefrag(r['document_uri'])[0]].append(('filing',store.db,dict(r)))
        queue=deque(sorted(roots));queued=set(queue)
        def lookup(uri):
            found=list(roots.get(uri,[]))
            for label,db in databases:
                from .taxonomy_documents import candidates
                for row in candidates(db,uri):
                    found.append((label,db,{'id':row['source_id'],'uri':row['document_uri'],'sha256':row['source_sha256'],
                      'parse_id':row['taxonomy_parse_id'],'status':row['state'],'version':row['parser'],
                      'document_uri':row['document_uri'],'component_parse_id':row['component_parse_id'],'transport_uri':row['source_uri']}))
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='taxonomy_package_documents'").fetchone():continue
                for r in db.execute('''SELECT DISTINCT s.id,s.uri,s.sha256,p.id parse_id,p.status,p.version,d.document_uri
                  FROM taxonomy_package_documents d JOIN sources s ON s.id=d.source_id JOIN parses p ON p.source_id=s.id
                  WHERE d.document_uri=? AND d.parser=? AND d.source_sha256=s.sha256 AND p.parser='taxonomy'
                  AND p.id=(SELECT max(q.id) FROM parses q WHERE q.source_id=s.id AND q.parser='taxonomy')''',(uri,VERSION)):
                    found.append((label,db,dict(r)))
            return found
        while queue:
            if len(documents)>=max_documents:stop='document_budget';break
            if time.monotonic()-started>=time_budget:stop='time_budget';break
            uri=queue.popleft()
            if uri in seen:continue
            seen.add(uri);found=lookup(uri)
            hashes={r['sha256'] for _,_,r in found}
            if not found:issues.append({'category':'DTS_DOCUMENT_NOT_AVAILABLE','uri':uri});continue
            if len(hashes)!=1:issues.append({'category':'DTS_DOCUMENT_VERSION_AMBIGUOUS','uri':uri,'hashes':sorted(hashes)});continue
            # Identical bytes found in more than one registered package are
            # one XML document, not multiple copies of all of its relationships.
            label,db,doc=found[0]
            documents.append(dict(doc,catalog=label))
            if doc['status'] not in {'parsed','review','not_applicable'}:
                issues.append({'category':'DTS_DOCUMENT_NOT_PARSED','uri':uri,'status':doc['status']});continue
            parse_issues=[dict(r) for r in db.execute('SELECT category,locator,details FROM issues WHERE parse_id=?',(doc['parse_id'],))]
            if doc.get('component_parse_id'):
                parse_issues.extend(dict(r) for r in db.execute('SELECT category,locator,details FROM issues WHERE parse_id=?',(doc['component_parse_id'],)))
            if parse_issues:issues.append({'category':'DTS_DOCUMENT_PARSE_ISSUES','uri':uri,'issues':parse_issues})
            rows=[dict(r) for r in db.execute('SELECT id,kind,concept,locator,data FROM observations WHERE parse_id=?',(doc['parse_id'],))]
            additions=sum(r['kind']=='taxonomy_arc' for r in rows)
            if len(arcs)+additions>max_arcs:stop='arc_budget';break
            references=set()
            for r in rows:
                data=json.loads(r['data'])
                if include_declarations and r['kind']=='taxonomy_concept' and r['concept']:
                    declarations.append({'concept':r['concept'],'data':data,'source_uri':uri,'source_sha256':doc['sha256'],'locator':r['locator']})
                if include_declarations and r['kind'] in {'taxonomy_role','taxonomy_dependency'}:
                    record={'data':data,'source_uri':uri,'source_sha256':doc['sha256'],'locator':r['locator']}
                    (roles if r['kind']=='taxonomy_role' else dependency_refs).append(record)
                if r['kind']=='taxonomy_concept' and data.get('id') and r['concept']:
                    concepts[(uri,data['id'])].add((r['concept'],doc['sha256']))
                elif r['kind']=='taxonomy_arc':
                    arcs.append({'key':digest((uri+'\0'+doc['sha256']+'\0'+r['locator']+'\0'+str(r['id'])).encode()),
                      'locator':r['locator'],'source_uri':uri,'source_sha256':doc['sha256'],'catalog':label,'data':data})
                elif r['kind'] in {'taxonomy_dependency','taxonomy_endpoint'}:
                    href=data.get('resolved_href')
                    if href:references.add(urldefrag(href)[0])
                    elif r['kind']=='taxonomy_dependency':issues.append({'category':'DTS_DEPENDENCY_LOCATION_UNKNOWN','uri':uri,'locator':r['locator'],'namespace':data.get('namespace')})
            for ref in sorted(references-seen-queued):queue.append(ref);queued.add(ref)
    if not roots:issues.append({'category':'DTS_ENTRYPOINT_NOT_AVAILABLE','accession':accession(acc)})
    if stop:issues.append({'category':'DTS_DISCOVERY_BUDGET','reason':stop,'pending_documents':len(queue)})
    for arc in arcs:
        for key in ['from_endpoint','to_endpoint']:
            e=arc['data'].get(key)
            if not e or e.get('endpoint_type')!='locator':continue
            doc,ident=urldefrag(e.get('resolved_href') or '');ident=unquote(ident)
            # Shorthand and element(ID) designate the same XML element. Child
            # sequence XPointers require an element-position map, still pending.
            match=re.fullmatch(r'element\(([^/()\s]+)\)',ident)
            if match:ident=match[1]
            candidates=concepts.get((doc,ident),set())
            e['resolved_concept']=next(iter(candidates))[0] if len(candidates)==1 else None
            e['fragment_identity']=[doc,ident,next(iter(candidates))[1]] if len(candidates)==1 else None
    report={'accession':accession(acc),'documents':documents,'arcs':arcs,'issues':issues,
            'dependency_closure_complete':bool(roots) and not issues,'stopped_reason':stop,
            'elapsed_seconds':round(time.monotonic()-started,3)}
    if include_declarations:report.update(declarations=declarations,roles=roles,dependency_refs=dependency_refs)
    return report


def _decimal(value):
    if not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)',value.strip()):raise ValueError('invalid_decimal')
    text=format(Decimal(value),'f')
    if '.' in text:text=text.rstrip('0').rstrip('.')
    return '0' if Decimal(text)==0 else text


def _attributes(d):
    """Known standard arc attribute types; unknown PSVI types remain gaps."""
    attrs={k:v for k,v in d.get('attributes',{}).items() if k not in {'use','priority'} and not k.startswith('{'+XLINK+'}')}
    attrs.setdefault('order','1')
    role=d.get('arcrole','')
    if role in {'http://xbrl.org/int/dim/arcrole/domain-member','http://xbrl.org/int/dim/arcrole/dimension-domain'}:attrs.setdefault('{'+XDT+'}usable','true')
    if role in {'http://xbrl.org/int/dim/arcrole/all','http://xbrl.org/int/dim/arcrole/notAll'}:attrs.setdefault('{'+XDT+'}closed','false')
    out={}
    for key,value in attrs.items():
        if key in {'order','weight'}:out[key]=_decimal(value)
        elif key in {'{'+XDT+'}usable','{'+XDT+'}closed'}:
            if value.strip() not in {'true','false','1','0'}:raise ValueError('invalid_boolean')
            out[key]='true' if value.strip() in {'true','1'} else 'false'
        elif key in {'preferredLabel','{'+XDT+'}targetRole','{'+XDT+'}contextElement'}:out[key]=' '.join(value.split())
        else:raise ValueError('unvalidated_attribute_type:'+key)
    return out


def evaluate(arcs,closure_complete=False):
    """Evaluate complete base sets, never a pagination slice of an arc list."""
    groups=defaultdict(list);blocked=set();decisions=[]
    for arc in arcs:
        d=arc['data'];base=tuple(d.get(k) for k in ['link_qname','link_role','arc_qname','arcrole'])
        local=(d.get('arc_qname') or '').removeprefix('{'+LINK+'}')
        if local not in {'presentationArc','calculationArc','definitionArc'} or not (d.get('arc_qname') or '').startswith('{'+LINK+'}'):
            decisions.append(dict(arc,state='unsupported_arc_type'));continue
        try:
            if not all(base):raise ValueError('base_set_identity_missing')
            expected_link={'presentationArc':'presentationLink','calculationArc':'calculationLink','definitionArc':'definitionLink'}[local]
            if d['link_qname']!='{'+LINK+'}'+expected_link:raise ValueError('standard_arc_link_type_mismatch')
            if d.get('use','optional') not in {'optional','prohibited'}:raise ValueError('invalid_use')
            if not re.fullmatch(r'[+-]?\d+',d.get('priority','0').strip()):raise ValueError('invalid_priority')
            identities=[]
            for side in ['from_endpoint','to_endpoint']:
                e=d.get(side)
                if not e or not e.get('fragment_identity'):raise ValueError('endpoint_fragment_not_resolved')
                identities.append(tuple(e['fragment_identity']))
            attributes=_attributes(d)
            if local=='calculationArc' and 'weight' not in attributes:raise ValueError('calculation_weight_missing')
            key=(base,tuple(identities),dumps(attributes))
            groups[key].append((arc,int(d.get('priority','0')),d.get('use','optional')))
        except (ValueError,ArithmeticError) as exc:
            blocked.add(base);decisions.append(dict(arc,state='unresolved_base_set',reason=str(exc)))
    for (base,_,_),members in groups.items():
        highest=max(p for _,p,_ in members);top=[m for m in members if m[1]==highest]
        prohibited=any(use=='prohibited' for _,_,use in top)
        chosen=min((a['key'] for a,_,use in top if use=='optional'),default=None)
        for arc,priority,use in members:
            if base in blocked:state='unresolved_base_set'
            elif use=='prohibited':state='prohibiting'
            elif prohibited:state='prohibited'
            elif priority<highest:state='overridden'
            elif arc['key']!=chosen:state='equivalent_duplicate'
            else:state='effective' if closure_complete else 'provisional_effective'
            decisions.append(dict(arc,state=state,highest_priority=str(highest)))
    decisions.sort(key=lambda r:r['key'])
    for row in decisions:
        row['decision_final_in_discovered_closure']=closure_complete and row['state'] not in {'unresolved_base_set','unsupported_arc_type'}
    return {'decisions':decisions,'counts':dict(Counter(r['state'] for r in decisions)),
            'unresolved_base_sets':len(blocked),'supported_networks_complete':closure_complete and not blocked,
            'all_network_types_supported':not any(r['state']=='unsupported_arc_type' for r in decisions),
            'schema_validation_complete':False,'role_and_arcrole_validation_complete':False,
            'dimension_validation_complete':False}


def network(store,acc,catalogs=None,role=None,limit=500,after_key=None,max_documents=2000,max_arcs=200000,time_budget=60):
    if not 1<=limit<=5000 or after_key is not None and not re.fullmatch(r'[0-9a-f]{64}',after_key):raise ValueError('Bounded page and valid network cursor required')
    dts=discover(store,acc,catalogs,max_documents,max_arcs,time_budget);result=evaluate(dts.pop('arcs'),dts['dependency_closure_complete'])
    decisions=result.pop('decisions');fingerprint=digest(dumps([(r['document_uri'],r['sha256'],r['catalog'],r['version'],r['parse_id']) for r in dts['documents']]).encode())
    rows=[r for r in decisions if (not role or r['data'].get('link_role')==role) and (not after_key or r['key']>after_key)]
    more=len(rows)>limit;rows=rows[:limit]
    return dict(dts,**result,rows=rows,next_after_key=rows[-1]['key'] if more else None,snapshot_fingerprint=fingerprint,
       counts_scope='all_discovered_arcs_before_role_and_pagination_filters',
       pagination_note='Evaluate the whole closure before filtering; restart pagination when the fingerprint changes.')
