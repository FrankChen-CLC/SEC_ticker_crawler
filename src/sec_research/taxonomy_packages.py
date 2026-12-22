"""Official ZIP taxonomy libraries, streamed without extraction or recursive HTTP."""
import json
import re
import time
import zipfile
from pathlib import Path
from urllib.parse import urljoin,urlparse,unquote
from lxml import etree
from .bulk import file_sha
from .common import digest,dumps,utcnow
from .xmlparse import load
from .taxonomy import parse,VERSION,XS,LINK
from .space import require_space

CAT='urn:oasis:names:tc:entity:xmlns:xml:catalog'
SCHEMA='''CREATE TABLE IF NOT EXISTS taxonomy_packages(
 sha256 TEXT NOT NULL,parser TEXT NOT NULL,source_uri TEXT NOT NULL,metadata TEXT NOT NULL,
 state TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(sha256,parser));
CREATE TABLE IF NOT EXISTS taxonomy_package_documents(
 package_sha256 TEXT NOT NULL,member TEXT NOT NULL,document_uri TEXT NOT NULL,parser TEXT NOT NULL,
 source_sha256 TEXT NOT NULL,source_id INTEGER NOT NULL REFERENCES sources(id),rows INTEGER NOT NULL,
 state TEXT NOT NULL,PRIMARY KEY(package_sha256,member,document_uri,parser));
CREATE INDEX IF NOT EXISTS taxonomy_document_uri ON taxonomy_package_documents(document_uri,parser,state);
CREATE TABLE IF NOT EXISTS taxonomy_package_promotions(
 package_sha256 TEXT NOT NULL,member TEXT NOT NULL,document_uri TEXT NOT NULL,from_parser TEXT NOT NULL,
 to_parser TEXT NOT NULL,source_sha256 TEXT NOT NULL,basis TEXT NOT NULL,promoted_at TEXT NOT NULL,
 PRIMARY KEY(package_sha256,member,document_uri,to_parser));
'''


def _safe(name):
    if not name or name.startswith('/') or '\\' in name or any(x in {'.','..'} for x in name.rstrip('/').split('/')):
        raise ValueError('Unsafe taxonomy ZIP member or remapping')
    return name


def mappings(z,source_uri):
    """Invert declared OASIS rewriteURI mappings; never infer a taxonomy namespace."""
    names=z.namelist()
    if len(names)!=len(set(names)):raise ValueError('Duplicate taxonomy ZIP members')
    for n in names:_safe(n)
    rules=[];metadata=[]
    for name in names:
        if not name.endswith('/META-INF/catalog.xml') and name!='META-INF/catalog.xml':continue
        body=z.read(name)
        # The IFRS catalog declares an external OASIS DTD. Do not load it;
        # reject entities/internal subsets while permitting this harmless header.
        if re.search(br'<!\s*ENTITY\b|<!\s*DOCTYPE\b[^>]*\[',body,re.I):raise ValueError('Taxonomy catalog entities/internal DTD forbidden')
        root=etree.fromstring(body,etree.XMLParser(resolve_entities=False,load_dtd=False,no_network=True))
        if root.tag!='{'+CAT+'}catalog':raise ValueError('Unknown taxonomy catalog namespace')
        for node in root.iter():
            if node is root or not isinstance(node.tag,str):continue
            if node.tag!='{'+CAT+'}rewriteURI':raise ValueError('Unsupported taxonomy catalog directive: '+node.tag)
            start=node.get('uriStartString');prefix=node.get('rewritePrefix')
            if not start or prefix is None or urlparse(start).scheme not in {'http','https'}:raise ValueError('Invalid taxonomy rewriteURI')
            base='https://package.invalid/'+name
            for parent in list(reversed(list(node.iterancestors())))+[node]:base=urljoin(base,parent.get('{http://www.w3.org/XML/1998/namespace}base') or '')
            target=urlparse(urljoin(base,prefix))
            if target.hostname!='package.invalid' or target.query or target.fragment:raise ValueError('Taxonomy mapping escapes archive')
            local=unquote(target.path).lstrip('/')
            if local:_safe(local)
            rules.append((start,local,name))
        metadata.append({'member':name,'sha256':digest(body),'kind':'catalog'})
    for name in names:
        if name.endswith('/META-INF/taxonomyPackage.xml') or name=='META-INF/taxonomyPackage.xml':
            root=load(z.read(name))
            metadata.append({'member':name,'sha256':digest(z.read(name)),'kind':'taxonomyPackage',
               'fields':[{'qname':n.tag,'text':''.join(n.itertext()).strip() if not len(n) else None,
                          'attributes':dict(n.attrib)} for n in root.iter() if isinstance(n.tag,str)]})
    starts={}
    for start,local,name in rules:
        if start in starts and starts[start]!=local:raise ValueError('Conflicting taxonomy catalog rewriteURI')
        starts[start]=local
    documents=[]
    for name in names:
        if name.endswith('/') or not name.lower().endswith(('.xml','.xsd')) or '/META-INF/' in '/'+name:continue
        candidates=[]
        for start,local,origin in rules:
            if name.startswith(local):
                uri=start+name[len(local):]
                matching=[(s,p) for s,p,_ in rules if uri.startswith(s)]
                s,p=max(matching,key=lambda x:len(x[0]))
                if p+uri[len(s):]==name:candidates.append((uri,'catalog:'+origin))
        if not candidates and urlparse(source_uri).hostname=='xbrl.sec.gov':
            match=re.fullmatch(r'(?:\d{4}/)?xbrl\.sec\.gov/(.+)',name)
            if match:candidates=[('https://xbrl.sec.gov/'+match[1],'SEC_host_mirror_archive_path')]
        for uri,basis in sorted(set(candidates)):documents.append((name,uri,basis))
    if not documents:raise ValueError('No unambiguous mapped taxonomy documents')
    return documents,{'catalogs':metadata,'rewrite_rules':[{'uri_prefix':a,'member_prefix':b,'catalog':c} for a,b,c in rules]}


def import_package(store,path,source_uri,max_members=None,time_budget=180):
    if time_budget<=0 or max_members is not None and max_members<1:raise ValueError('Positive taxonomy import budgets required')
    from .http import validate_url
    validate_url(source_uri,taxonomy_publishers=True)
    require_space(store.path.parent);store.db.executescript(SCHEMA);sha=file_sha(path);started=time.monotonic()
    report={'package_sha256':sha,'source_uri':source_uri,'parser':VERSION,'processed_documents':0,'rows':0,
            'cached_documents':0,'review_documents':0,'unsupported_documents':0,'failed_documents':[],
            'promoted_compatible_documents':0,'repaired_documents':0,'complete':False,'stopped_reason':None}
    def valid_checkpoint(old,uri):
        if not old:return False
        actual=store.db.execute('''SELECT s.sha256,s.uri,p.status,(SELECT count(*) FROM observations o WHERE o.parse_id=p.id) n
          FROM sources s JOIN parses p ON p.source_id=s.id WHERE s.id=? AND p.parser='taxonomy' ORDER BY p.id DESC LIMIT 1''',(old['source_id'],)).fetchone()
        return actual and actual['sha256']==old['source_sha256'] and actual['uri']==uri and actual['n']==old['rows'] and actual['status']==old['state']
    with zipfile.ZipFile(path) as z:
        docs,metadata=mappings(z,source_uri);report['mapped_documents']=len(docs)
        # Core schemas first makes issuer locator resolution useful before the
        # much larger label/reference libraries finish, without claiming closure.
        docs.sort(key=lambda d:(not ('/elts/' in d[0] or '/full_ifrs/' in d[0]),not d[0].endswith('.xsd'),d[0],d[1]))
        with store.db:store.db.execute('INSERT OR REPLACE INTO taxonomy_packages VALUES(?,?,?,?,?,?)',
            (sha,VERSION,source_uri,dumps(metadata),'partial',utcnow()))
        for name,uri,basis in docs:
            old=store.db.execute('SELECT * FROM taxonomy_package_documents WHERE package_sha256=? AND member=? AND document_uri=? AND parser=?',(sha,name,uri,VERSION)).fetchone()
            if valid_checkpoint(old,uri):report['cached_documents']+=1;continue
            if VERSION=='original-taxonomy-v2' and not old:
                prior=store.db.execute("SELECT * FROM taxonomy_package_documents WHERE package_sha256=? AND member=? AND document_uri=? AND parser='original-taxonomy-v1'",(sha,name,uri)).fetchone()
                # v2 only permits negative INTEGER priority and caches XPath
                # computation. An intact, issue-free v1 parse has identical
                # structured rows; reparse reviewed documents from the ZIP.
                if prior and prior['state']=='parsed' and valid_checkpoint(prior,uri):
                    with store.db:
                        store.db.execute('INSERT INTO taxonomy_package_documents VALUES(?,?,?,?,?,?,?,?)',
                          (sha,name,uri,VERSION,prior['source_sha256'],prior['source_id'],prior['rows'],prior['state']))
                        store.db.execute('INSERT OR REPLACE INTO taxonomy_package_promotions VALUES(?,?,?,?,?,?,?,?)',
                          (sha,name,uri,'original-taxonomy-v1',VERSION,prior['source_sha256'],'intact_issue_free_v1_rows_unchanged_by_v2_integer_priority_fix',utcnow()))
                    report['cached_documents']+=1;report['promoted_compatible_documents']+=1;continue
            if max_members is not None and report['processed_documents']>=max_members:report['stopped_reason']='member_budget';break
            if time.monotonic()-started>=time_budget:report['stopped_reason']='time_budget';break
            require_space(store.path.parent)
            try:
                if z.getinfo(name).file_size>64*1024**2:raise ValueError('Taxonomy member exceeds 64 MiB')
                body=z.read(name);parsed=parse(body,None,document_uri=uri)
                if old:parsed['version']=VERSION+'-repair-'+str(time.time_ns())
                for row in parsed['observations']:row['data']['package_mapping_basis']=basis
                saved=store.ingest(body,uri,None,parsed,package_sha256=sha,member=name)
                with store.db:store.db.execute('INSERT OR REPLACE INTO taxonomy_package_documents VALUES(?,?,?,?,?,?,?,?)',
                    (sha,name,uri,VERSION,digest(body),saved['source_id'],len(parsed['observations']),parsed['status']))
                report['processed_documents']+=1;report['rows']+=len(parsed['observations'])
                report['repaired_documents']+=bool(old)
                report['review_documents']+=parsed['status']=='review';report['unsupported_documents']+=parsed['status']=='unsupported'
            except (ValueError,etree.XMLSyntaxError,KeyError,zipfile.BadZipFile) as exc:
                report['failed_documents'].append({'member':name,'uri':uri,'error':str(exc)})
        report['complete']=report['cached_documents']+report['processed_documents']==len(docs) and not report['failed_documents']
        states={r[0]:r[1] for r in store.db.execute('SELECT state,count(*) FROM taxonomy_package_documents WHERE package_sha256=? AND parser=? GROUP BY state',(sha,VERSION))}
        report['document_states_total']=states;report['elapsed_seconds']=round(time.monotonic()-started,3)
        report['document_rows_total']=store.db.execute('SELECT coalesce(sum(rows),0) FROM taxonomy_package_documents WHERE package_sha256=? AND parser=?',(sha,VERSION)).fetchone()[0]
        report['complete_without_review_gaps']=report['complete'] and not (states.get('review') or states.get('unsupported'))
        state='imported' if report['complete_without_review_gaps'] else ('imported_with_gaps' if report['complete'] else 'partial')
        with store.db:
            store.db.execute('UPDATE taxonomy_packages SET state=?,updated_at=? WHERE sha256=? AND parser=?',(state,utcnow(),sha,VERSION))
            store.coverage('taxonomy_package',sha,state,**report)
    return report


def concept_candidates(db,uris):
    """Exact mapped URI and source-bound declarations; no cross-version fallback."""
    out=[]
    from .taxonomy_documents import candidates
    for uri in sorted(uris):
        for record in candidates(db,uri):
            for r in db.execute("SELECT concept,data FROM observations WHERE parse_id=? AND kind='taxonomy_concept'",(record['taxonomy_parse_id'],)):
                data=json.loads(r['data'])
                if data.get('schema_uri')==uri and data.get('id') and r['concept']:
                    out.append((uri,data['id'],r['concept'],{'source_sha256':record['source_sha256'],'transport_uri':record['source_uri'],'scope':'single_document'}))
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='taxonomy_package_documents'").fetchone():return out
    for uri in sorted(uris):
        for r in db.execute('''SELECT DISTINCT o.concept,o.data,s.sha256,d.package_sha256,d.member FROM taxonomy_package_documents d
          JOIN sources s ON s.id=d.source_id JOIN parses p ON p.source_id=s.id JOIN active_observations o ON o.parse_id=p.id
          WHERE d.document_uri=? AND d.parser=? AND d.source_sha256=s.sha256 AND d.state IN ('parsed','review')
          AND p.parser='taxonomy' AND o.kind='taxonomy_concept' ''',(uri,VERSION)):
            data=json.loads(r['data'])
            if data.get('schema_uri')==uri and data.get('id') and r['concept']:
                out.append((uri,data['id'],r['concept'],{'source_sha256':r['sha256'],'package_sha256':r['package_sha256'],'member':r['member']}))
    return out


def library_candidates(paths,uris):
    import sqlite3
    out=[]
    for path in paths or []:
        db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
        try:
            db.execute('PRAGMA query_only=ON')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('taxonomy_package_documents','taxonomy_single_documents')").fetchone():raise ValueError('Not a taxonomy catalog: '+str(path))
            out.extend(concept_candidates(db,uris))
        finally:db.close()
    return out
