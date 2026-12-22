"""Market coverage evidence, keeping legacy heuristics separate from facts.

Read-only legacy CSV migration does not endorse prior delisting decisions,
name/fuzzy CIK matches, or observed ticker spans as legal validity intervals.
"""
import csv
import json
from collections import Counter
from pathlib import Path
from .common import cik,dumps,utcnow
from .bulk import file_sha
from .space import require_space

SCHEMA='''
CREATE TABLE IF NOT EXISTS legacy_identity_sources(
 sha256 TEXT PRIMARY KEY,path TEXT NOT NULL,kind TEXT NOT NULL,columns_json TEXT NOT NULL,rows INTEGER NOT NULL,imported_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_identity_claims(
 source_sha256 TEXT NOT NULL REFERENCES legacy_identity_sources(sha256),row_number INTEGER NOT NULL,
 cik TEXT NOT NULL,ticker TEXT,first_seen TEXT,last_seen TEXT,kind TEXT NOT NULL,quality TEXT NOT NULL,data TEXT NOT NULL,
 PRIMARY KEY(source_sha256,row_number));
CREATE INDEX IF NOT EXISTS legacy_identity_cik ON legacy_identity_claims(cik,kind);
CREATE INDEX IF NOT EXISTS legacy_identity_ticker ON legacy_identity_claims(ticker,cik);
'''


def import_legacy(store,path,kind):
    if kind not in {'entity_claims','ticker_claims'}:raise ValueError('Unknown legacy identity kind')
    require_space(store.path.parent);path=Path(path);sha=file_sha(path);store.db.executescript(SCHEMA)
    old=store.db.execute('SELECT * FROM legacy_identity_sources WHERE sha256=?',(sha,)).fetchone()
    if old:
        if old['kind']!=kind:raise ValueError('Same legacy input has a different claimed schema')
        return {'sha256':sha,'rows':old['rows'],'cached':True,'quality':'unverified_legacy_claims'}
    count=0
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f);columns=reader.fieldnames
        required={'cik','ticker','first_seen','last_seen'} if kind=='ticker_claims' else {'cik','name'}
        if not columns or len(columns)!=len(set(columns)) or not required.issubset(columns):raise ValueError('Unexpected legacy columns')
        with store.db:
            store.db.execute('INSERT INTO legacy_identity_sources VALUES(?,?,?,?,?,?)',(sha,str(path.resolve()),kind,dumps(columns),0,utcnow()))
            for line,row in enumerate(reader,2):
                if line%2000==0:require_space(store.path.parent)
                if None in row or any(v is None for v in row.values()) or not cik(row['cik']):raise ValueError('Invalid legacy row '+str(line))
                data=dict(row,legacy_decisions_not_revalidated=True,observed_span_is_not_verified_listing_interval=True)
                store.db.execute('INSERT INTO legacy_identity_claims VALUES(?,?,?,?,?,?,?,?,?)',
                   (sha,line,cik(row['cik']),row.get('ticker') or None,row.get('first_seen') or None,row.get('last_seen') or None,
                    kind,'unverified_legacy_claim',dumps(data)));count+=1
            if not count:raise ValueError('Empty legacy identity source')
            store.db.execute('UPDATE legacy_identity_sources SET rows=? WHERE sha256=?',(count,sha))
            store.coverage('legacy_security_identity',sha,'candidate_claims_imported',rows=count,kind=kind,
                           no_name_based_join_applied=True,source_sha256=sha)
    return {'sha256':sha,'rows':count,'cached':False,'quality':'unverified_legacy_claims'}


def audit(store):
    metadata=[dict(r) for r in store.db.execute("SELECT scope,state,details FROM coverage WHERE dataset='submissions'")]
    for r in metadata:r['details']=json.loads(r['details'])
    tables={r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    legacy={}
    if 'legacy_identity_sources' in tables:
        legacy['sources']=[dict(r) for r in store.db.execute('SELECT sha256,kind,rows FROM legacy_identity_sources')]
        legacy['candidate_entities']=store.db.execute('SELECT COUNT(DISTINCT cik) FROM legacy_identity_claims').fetchone()[0]
        legacy['candidate_ciks_missing_profile']=store.db.execute('''SELECT COUNT(*) FROM
          (SELECT DISTINCT c.cik FROM legacy_identity_claims c LEFT JOIN entities e ON e.cik=c.cik WHERE e.cik IS NULL)''').fetchone()[0]
        legacy['ticker_ambiguities']=[dict(r) for r in store.db.execute('''SELECT ticker,COUNT(DISTINCT cik) candidate_ciks
          FROM legacy_identity_claims WHERE ticker IS NOT NULL GROUP BY ticker HAVING COUNT(DISTINCT cik)>1 ORDER BY candidate_ciks DESC,ticker LIMIT 25''')]
    venues=[dict(r) for r in store.db.execute('SELECT exchange,COUNT(*) observations,COUNT(DISTINCT cik) entities FROM securities GROUP BY exchange ORDER BY observations DESC')]
    forms=[dict(r) for r in store.db.execute('SELECT form,COUNT(*) filings,MIN(filing_date) first_filed,MAX(filing_date) last_filed FROM filings GROUP BY form ORDER BY filings DESC')]
    foreign=[r for r in forms if r['form'] in {'20-F','20-F/A','40-F','40-F/A','6-K','6-K/A'}]
    return {'generated_at':utcnow(),'metadata_packages':metadata,
       'entities':store.db.execute('SELECT COUNT(*) FROM entities').fetchone()[0],
       'filings':store.db.execute('SELECT COUNT(*) FROM filings').fetchone()[0],
       'unresolved_catalog_form_conflicts':store.db.execute("SELECT COUNT(*) FROM filing_catalog_conflicts WHERE state='unresolved'").fetchone()[0],
       'security_observations':store.db.execute('SELECT COUNT(*) FROM securities').fetchone()[0],
       'venues':venues,'forms':forms,'foreign_reporting_forms':foreign,'legacy_candidates':legacy,
       'complete_market_history_confirmed':False,'verified_complete_stock_universe':False,
       'limits':['CIK profiles include individuals, funds, private issuers and other non-stock entities.',
          'Current ticker/exchange observations do not establish common-stock type, historical membership or delisting date.',
          'Legacy ticker matches and dates remain candidates; no issuer/successor mapping is upgraded automatically.',
          'Metadata imports do not establish document acquisition, accurate parsing, CompanyFacts or pre-EDGAR paper coverage.']}
