"""Structured XML Schema type/group/attribute declarations, not raw XML or PSVI."""
import json
import time
import zipfile
from lxml import etree
from .common import digest,dumps
from .xmlparse import load,result
from .taxonomy import XS

VERSION='schema-components-v1'
COMPONENTS={'simpleType','complexType','attribute','attributeGroup','group','notation'}
QNAME_ATTRS={'base','type','ref','itemType','substitutionGroup'}


def parse(body,document_uri=None):
    try:root=load(body)
    except (ValueError,etree.XMLSyntaxError) as exc:
        p=result('schema_components',[],[{'category':'INVALID_SCHEMA_COMPONENT_XML','error':str(exc)}],'unsupported');p['version']=VERSION;return p
    if root.tag!='{'+XS+'}schema':
        p=result('schema_components',[],status='not_applicable');p['version']=VERSION;return p
    rows=[];issues=[];namespace=root.get('targetNamespace')
    def expand(node,value):
        if ':' in value:
            prefix,name=value.split(':',1);ns='http://www.w3.org/XML/1998/namespace' if prefix=='xml' else node.nsmap.get(prefix)
        else:
            name=value;ns=node.nsmap.get(None)
            if ns is None:return name
        if ns is None:
            issues.append({'category':'SCHEMA_QNAME_NAMESPACE_UNKNOWN','locator':node.getroottree().getpath(node),'value':value});return None
        return '{'+ns+'}'+name
    def structure(node):
        resolved={k:expand(node,v) for k,v in node.attrib.items() if k in QNAME_ATTRS}
        if node.get('memberTypes'):resolved['memberTypes']=[expand(node,v) for v in node.get('memberTypes').split()]
        return {'qname':node.tag,'attributes':dict(node.attrib),'resolved_qnames':resolved,
          'children':[structure(n) for n in node if isinstance(n.tag,str) and n.tag!='{'+XS+'}annotation']}
    for node in root:
        if not isinstance(node.tag,str) or not node.tag.startswith('{'+XS+'}'):continue
        local=etree.QName(node).localname
        if local not in COMPONENTS and not (local=='element' and any(isinstance(n.tag,str) and n.tag!='{'+XS+'}annotation' for n in node)):continue
        name=node.get('name')
        rows.append({'kind':'schema_component','concept':'{'+namespace+'}'+name if namespace and name else None,
          'locator':node.getroottree().getpath(node),'quality':'reported_structure',
          'data':{'document_uri':document_uri,'namespace':namespace,'name':name,'id':node.get('id'),
                  'component_type':local,'definition':structure(node),'constraints_validated':False}})
    p=result('schema_components',rows,issues,status='not_applicable' if not rows and not issues else None);p['version']=VERSION;return p


def import_package(store,path,source_uri,max_members=None,time_budget=180):
    """Backfill type structures from existing official ZIPs; no network calls."""
    from .taxonomy_packages import mappings
    from .bulk import file_sha
    from .space import require_space
    if time_budget<=0 or max_members is not None and max_members<1:raise ValueError('Positive component import budgets required')
    require_space(store.path.parent);package=file_sha(path);started=time.monotonic()
    store.db.executescript('''CREATE TABLE IF NOT EXISTS schema_component_receipts(
      package_sha256 TEXT NOT NULL,member TEXT NOT NULL,document_uri TEXT NOT NULL,parser TEXT NOT NULL,
      source_sha256 TEXT NOT NULL,parse_id INTEGER NOT NULL REFERENCES parses(id),rows INTEGER NOT NULL,rows_hash TEXT NOT NULL,
      PRIMARY KEY(package_sha256,member,document_uri,parser));''')
    def stored(ident):
        return [tuple(r) for r in store.db.execute('SELECT kind,concept,locator,quality,data FROM observations WHERE parse_id=? ORDER BY id',(ident,))]
    def signature(rows):return digest(dumps(rows).encode())
    report={'package_sha256':package,'processed_documents':0,'cached_documents':0,'component_rows':0,
      'failed_documents':[],'review_documents':0,'unsupported_documents':0,'stopped_reason':None,'complete':False}
    with zipfile.ZipFile(path) as z:
        docs,_=mappings(z,source_uri)
        report['mapped_documents']=len(docs);report['scope']='inspect_all_mapped_XML_XSD_roots'
        for name,uri,basis in docs:
            if time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            require_space(store.path.parent)
            try:
                if z.getinfo(name).file_size>64*1024**2:raise ValueError('Schema member exceeds 64 MiB')
                body=z.read(name);sha=digest(body)
                old=store.db.execute('''SELECT p.id,p.status,(SELECT count(*) FROM observations o WHERE o.parse_id=p.id) n
                  FROM sources s JOIN parses p ON p.source_id=s.id WHERE s.uri=? AND s.sha256=? AND p.parser='schema_components'
                  AND (p.version=? OR p.version LIKE ?) ORDER BY p.id DESC LIMIT 1''',(uri,sha,VERSION,VERSION+'-repair-%')).fetchone()
                receipt=store.db.execute('SELECT * FROM schema_component_receipts WHERE package_sha256=? AND member=? AND document_uri=? AND parser=?',(package,name,uri,VERSION)).fetchone()
                if old and receipt and receipt['parse_id']==old['id'] and receipt['source_sha256']==sha and receipt['rows']==old['n'] and signature(stored(old['id']))==receipt['rows_hash']:
                    report['cached_documents']+=1;report['component_rows']+=old['n']
                    report['review_documents']+=old['status']=='review';report['unsupported_documents']+=old['status']=='unsupported';continue
                if max_members is not None and report['processed_documents']>=max_members:report['stopped_reason']='member_budget';break
                parsed=parse(body,uri)
                expected=[(r['kind'],r.get('concept'),r['locator'],r.get('quality','reported'),dumps(r.get('data',{}))) for r in parsed['observations']]
                if old and stored(old['id'])==expected and old['status']==parsed['status']:
                    ident=old['id']
                else:
                    if old:parsed['version']+='-repair-'+str(time.time_ns())
                    ident=store.ingest(body,uri,None,parsed,package_sha256=package,member=name)['parse_id']
                with store.db:store.db.execute('INSERT OR REPLACE INTO schema_component_receipts VALUES(?,?,?,?,?,?,?,?)',
                  (package,name,uri,VERSION,sha,ident,len(expected),signature(expected)))
                report['processed_documents']+=1;report['component_rows']+=len(parsed['observations'])
                report['review_documents']+=parsed['status']=='review'
                report['unsupported_documents']+=parsed['status']=='unsupported'
            except (ValueError,etree.XMLSyntaxError,zipfile.BadZipFile) as exc:report['failed_documents'].append({'member':name,'error':str(exc)})
        report['complete']=report['cached_documents']+report['processed_documents']==len(docs) and not report['failed_documents']
        report['elapsed_seconds']=round(time.monotonic()-started,3)
        report['complete_without_review_gaps']=report['complete'] and not report['review_documents'] and not report['unsupported_documents']
    return report


def query(store,uri=None,concept=None,limit=500,after_id=0):
    if not (uri or concept) or not 1<=limit<=5000 or after_id<0:raise ValueError('Document URI or expanded concept QName and bounded page required')
    where=["o.kind='schema_component'","o.id>?"];args=[after_id]
    if uri:where.append('s.uri=?');args.append(uri)
    if concept:where.append('o.concept=?');args.append(concept)
    rows=[dict(r) for r in store.db.execute('''SELECT o.id,o.concept,o.locator,o.data,o.quality,s.uri,s.sha256,p.status,p.version
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id WHERE '''+
      ' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data'])
    return {'rows':rows,'next_after_id':rows[-1]['id'] if more else None,'schema_constraints_validated':False}
