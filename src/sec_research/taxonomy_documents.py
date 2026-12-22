"""Explicit fallback for official schemas absent from registered ZIP packages.

Cache only structured observations and receipts. Legacy HTTP identifiers may
use the same publisher/path over HTTPS; that transport mapping is explicit.
"""
import json
import time
from urllib.parse import urlparse,urlunparse
from .common import digest,dumps,utcnow
from .http import validate_url
from .taxonomy import parse as parse_taxonomy,VERSION
from .schema_components import parse as parse_components,VERSION as COMPONENT_VERSION

DOCUMENT_VERSION=VERSION+'+'+COMPONENT_VERSION+'+single-v1'
SCHEMA='''CREATE TABLE IF NOT EXISTS taxonomy_single_documents(
 document_uri TEXT NOT NULL,source_sha256 TEXT NOT NULL,parser TEXT NOT NULL,source_uri TEXT NOT NULL,
 source_id INTEGER NOT NULL REFERENCES sources(id),taxonomy_parse_id INTEGER NOT NULL REFERENCES parses(id),
 component_parse_id INTEGER NOT NULL REFERENCES parses(id),rows_hash TEXT NOT NULL,metadata TEXT NOT NULL,
 state TEXT NOT NULL,fetched_at TEXT NOT NULL,PRIMARY KEY(document_uri,source_sha256,parser));
CREATE INDEX IF NOT EXISTS taxonomy_single_uri ON taxonomy_single_documents(document_uri,parser);
'''


def transport(uri):
    p=urlparse(uri)
    if p.fragment or p.username or p.password or p.port is not None:raise ValueError('Plain official schema document URI required')
    if p.scheme=='http':
        if p.hostname not in {'www.xbrl.org','www.w3.org'}:raise ValueError('Legacy HTTP mapping restricted to XBRL/W3C schema publishers')
        actual=urlunparse(p._replace(scheme='https'))
    elif p.scheme=='https':actual=uri
    else:raise ValueError('HTTP identifier or HTTPS transport required')
    validate_url(actual,taxonomy_publishers=True)
    if not p.path.endswith('.xsd'):raise ValueError('Single-document fallback is limited to explicit XSD schemas')
    return actual


def _rows_hash(db,ids):
    rows=[tuple(r) for r in db.execute('''SELECT p.parser,o.row_key,o.kind,o.concept,o.locator,o.data
      FROM observations o JOIN parses p ON p.id=o.parse_id WHERE o.parse_id IN (?,?) ORDER BY p.parser,o.row_key''',ids)]
    return digest(dumps(rows).encode())


def valid(db,row):
    source=db.execute('SELECT uri,sha256 FROM sources WHERE id=?',(row['source_id'],)).fetchone()
    if not source or source['uri']!=row['document_uri'] or source['sha256']!=row['source_sha256']:return False
    for parser,ident in [('taxonomy',row['taxonomy_parse_id']),('schema_components',row['component_parse_id'])]:
        latest=db.execute('SELECT id FROM parses WHERE source_id=? AND parser=? ORDER BY id DESC LIMIT 1',(row['source_id'],parser)).fetchone()
        if not latest or latest[0]!=ident:return False
    return _rows_hash(db,(row['taxonomy_parse_id'],row['component_parse_id']))==row['rows_hash']


def fetch(store,client,uri,refresh=False,max_bytes=4*1024**2):
    actual=transport(uri);store.db.executescript(SCHEMA)
    if not refresh and store.db.execute("SELECT 1 FROM sqlite_master WHERE name='taxonomy_package_documents'").fetchone():
        packaged=store.db.execute('''SELECT d.*,s.uri,s.sha256 FROM taxonomy_package_documents d JOIN sources s ON s.id=d.source_id
          WHERE d.document_uri=? AND d.parser=? AND d.source_sha256=s.sha256''',(uri,VERSION)).fetchall()
        if len({r['source_sha256'] for r in packaged})>1:raise ValueError('Registered ZIP schema versions are ambiguous; no automatic HTTP')
        if packaged:
            row=packaged[0]
            latest=store.db.execute("SELECT id,status FROM parses WHERE source_id=? AND parser='taxonomy' ORDER BY id DESC LIMIT 1",(row['source_id'],)).fetchone()
            count=store.db.execute('SELECT count(*) FROM observations WHERE parse_id=?',(latest['id'],)).fetchone()[0] if latest else -1
            if not latest or count!=row['rows'] or latest['status']!=row['state']:raise ValueError('Registered ZIP schema needs local repair; no automatic HTTP')
            return {'document_uri':uri,'sha256':row['source_sha256'],'state':row['state'],'cached':True,
              'cache_kind':'registered_zip','package_sha256':row['package_sha256'],'member':row['member']}
    old=store.db.execute('SELECT * FROM taxonomy_single_documents WHERE document_uri=? AND parser=? ORDER BY fetched_at DESC,rowid DESC LIMIT 1',(uri,DOCUMENT_VERSION)).fetchone()
    if old and not refresh:
        if not valid(store.db,old):raise ValueError('Structured schema cache damaged; explicit repair/refresh required, no automatic HTTP')
        return {'document_uri':uri,'source_uri':old['source_uri'],'sha256':old['source_sha256'],'state':old['state'],'cached':True,'cache_kind':'structured_single_document'}
    if not old and not refresh and store.db.execute('SELECT 1 FROM taxonomy_single_documents WHERE document_uri=? LIMIT 1',(uri,)).fetchone():
        raise ValueError('Older structured schema cache needs local upgrade or explicit refresh, no automatic HTTP')
    r=client.get(actual,max_bytes=max_bytes);body=r['body'];sha=digest(body)
    taxonomy=parse_taxonomy(body,None,document_uri=uri);components=parse_components(body,uri)
    # A type-only/empty schema has no concept arcs but is still accounted for
    # by the companion component parser. Unsupported XML is never promoted.
    if taxonomy['status']=='unsupported' and not taxonomy['issues'] and components['status'] in {'parsed','not_applicable'}:
        taxonomy['status']='not_applicable'
    taxonomy['version']=VERSION+'-single-v1'
    if old and sha==old['source_sha256'] and not valid(store.db,old):
        suffix='-repair-'+str(time.time_ns());taxonomy['version']+=suffix;components['version']+=suffix
    t=store.ingest(body,uri,None,taxonomy);c=store.ingest(body,uri,None,components)
    state='parsed' if all(p['status'] in {'parsed','not_applicable'} for p in [taxonomy,components]) else ('review' if any(p['status']=='review' for p in [taxonomy,components]) else 'unsupported')
    meta={'transport_mapping':'same_publisher_same_path_http_identifier_over_https' if uri!=actual else 'exact_https_uri',
      'response_url':r.get('url',actual),'bytes':len(body),'etag':r.get('headers',{}).get('ETag'),
      'last_modified':r.get('headers',{}).get('Last-Modified'),'raw_source_retained':False,
      'taxonomy_rows':len(taxonomy['observations']),'component_rows':len(components['observations'])}
    with store.db:store.db.execute('INSERT OR REPLACE INTO taxonomy_single_documents VALUES(?,?,?,?,?,?,?,?,?,?,?)',
      (uri,sha,DOCUMENT_VERSION,actual,t['source_id'],t['parse_id'],c['parse_id'],_rows_hash(store.db,(t['parse_id'],c['parse_id'])),dumps(meta),state,utcnow()))
    return {'document_uri':uri,'source_uri':actual,'sha256':sha,'state':state,'cached':False,**meta}


def candidates(db,uri):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='taxonomy_single_documents'").fetchone():return []
    out=[]
    for row in db.execute('SELECT * FROM taxonomy_single_documents WHERE document_uri=? AND parser=?',(uri,DOCUMENT_VERSION)).fetchall():
        if valid(db,row):out.append(row)
    return out
