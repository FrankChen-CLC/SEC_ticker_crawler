"""Evidence-separated listed security observations; never name-only issuer joins."""
import json
from .common import cik,digest,dumps,utcnow

SCHEMA="""
CREATE TABLE IF NOT EXISTS listing_snapshots(
 sha256 TEXT PRIMARY KEY,uri TEXT NOT NULL,observed_at TEXT NOT NULL,rows INTEGER NOT NULL,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listing_observations(
 snapshot_sha256 TEXT NOT NULL REFERENCES listing_snapshots(sha256),cik TEXT NOT NULL,
 symbol TEXT NOT NULL,exchange TEXT NOT NULL,name TEXT,security_type TEXT NOT NULL DEFAULT 'unknown',
 PRIMARY KEY(snapshot_sha256,cik,symbol,exchange));
CREATE INDEX IF NOT EXISTS listing_symbol ON listing_observations(symbol,cik);
"""


def import_exchange_tickers(store,body,uri):
    j=json.loads(body);fields=j.get('fields');rows=j.get('data')
    if not isinstance(fields,list) or not isinstance(rows,list) or not rows:raise ValueError('Malformed/empty SEC exchange ticker snapshot')
    if len(set(fields))!=len(fields) or not {'cik','name','ticker','exchange'}.issubset(fields):raise ValueError('Unexpected SEC exchange ticker fields')
    parsed=[]
    for values in rows:
        if len(values)!=len(fields):raise ValueError('Unequal exchange ticker fields')
        row=dict(zip(fields,values));c=cik(row['cik'])
        if not c or not row['ticker'] or (row['exchange'] is not None and not isinstance(row['exchange'],str)):raise ValueError('Invalid listing identity')
        # SEC includes some ticker observations with no exchange. This is
        # unknown listing venue, not an invalid CIK or proof of US listing.
        row['exchange']=row['exchange'] or ''
        parsed.append(dict(row,cik=c))
    sha=digest(body);store.db.executescript(SCHEMA)
    with store.db:
        store.db.execute('INSERT OR IGNORE INTO listing_snapshots VALUES(?,?,?,?,?)',(sha,uri,utcnow(),len(parsed),'sec_exchange_snapshot'))
        for row in parsed:
            if store.db.execute('SELECT 1 FROM entities WHERE cik=?',(row['cik'],)).fetchone() is None:
                store.entity({'cik':row['cik'],'name':row['name']})
            store.db.execute('INSERT OR IGNORE INTO listing_observations(snapshot_sha256,cik,symbol,exchange,name) VALUES(?,?,?,?,?)',
                             (sha,row['cik'],row['ticker'],row['exchange'],row['name']))
            store.db.execute("""INSERT INTO securities(cik,symbol,exchange,source,observed_at,listing_status)
             VALUES(?,?,?,?,?,'sec_exchange_observed') ON CONFLICT(cik,symbol,exchange,source)
             DO UPDATE SET observed_at=excluded.observed_at,listing_status=excluded.listing_status""",
                             (row['cik'],row['ticker'],row['exchange'],uri,utcnow()))
        store.coverage('security_identity',sha,'candidate_universe',rows=len(parsed),
                       note='SEC exchange ticker observations include non-common-stock instruments; type and complete historical membership still require verification. Foreign issuers retained.')
    return {'snapshot_sha256':sha,'rows':len(parsed),'unknown_exchange_rows':sum(not r['exchange'] for r in parsed),'security_type':'unknown_until_verified'}
