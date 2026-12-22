"""SQLite evidence ledger. Structured rows only; original documents are transient.

Source hashes and exact field paths/short quotations permit source re-verification.
An ingestion is one transaction; a failed new parser cannot erase old results.
Amendments and observations from different dates are never added together.
"""
import json
import sqlite3
from pathlib import Path
from .common import accession, cik, digest, dumps, utcnow

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO schema_version VALUES(1);
CREATE TABLE IF NOT EXISTS entities(
 cik TEXT PRIMARY KEY, name TEXT, entity_type TEXT, sic TEXT, incorporation TEXT,
 business_country TEXT, metadata TEXT NOT NULL, observed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS securities(
 id INTEGER PRIMARY KEY, cik TEXT NOT NULL REFERENCES entities(cik), symbol TEXT NOT NULL,
 exchange TEXT NOT NULL DEFAULT '', source TEXT NOT NULL, observed_at TEXT NOT NULL,
 listing_status TEXT NOT NULL DEFAULT 'observed', security_type TEXT NOT NULL DEFAULT 'unknown',
 UNIQUE(cik,symbol,exchange,source));
CREATE INDEX IF NOT EXISTS security_symbol ON securities(symbol,cik);
CREATE TABLE IF NOT EXISTS filings(
 accession TEXT PRIMARY KEY, form TEXT NOT NULL, filing_date TEXT, report_date TEXT,
 accepted_at TEXT, primary_document TEXT, archive_path TEXT, items TEXT,
 metadata TEXT NOT NULL, discovered_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS filing_date_form ON filings(form,filing_date,accession);
CREATE INDEX IF NOT EXISTS filing_form_accession ON filings(form,accession);
CREATE TABLE IF NOT EXISTS filing_entities(
 accession TEXT NOT NULL REFERENCES filings(accession), cik TEXT NOT NULL,
 role TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(accession,cik,role,evidence));
CREATE INDEX IF NOT EXISTS filing_entity_cik ON filing_entities(cik,accession);
CREATE TABLE IF NOT EXISTS filing_catalog_conflicts(
 accession TEXT PRIMARY KEY REFERENCES filings(accession),reason TEXT NOT NULL,state TEXT NOT NULL,observed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS filing_catalog_form_claims(
 accession TEXT NOT NULL REFERENCES filings(accession),cik TEXT NOT NULL,form TEXT NOT NULL,evidence TEXT NOT NULL,
 claim_basis TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(accession,cik,form,evidence));
CREATE TABLE IF NOT EXISTS sources(
 id INTEGER PRIMARY KEY, accession TEXT REFERENCES filings(accession), uri TEXT NOT NULL,
 sha256 TEXT NOT NULL, byte_length INTEGER NOT NULL, fetched_at TEXT NOT NULL,
 package_sha256 TEXT, member_name TEXT, document_type TEXT, UNIQUE(uri,sha256));
CREATE TABLE IF NOT EXISTS parses(
 id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id), parser TEXT NOT NULL,
 version TEXT NOT NULL, status TEXT NOT NULL, parsed_at TEXT NOT NULL,
 UNIQUE(source_id,parser,version));
CREATE TABLE IF NOT EXISTS observations(
 id INTEGER PRIMARY KEY, parse_id INTEGER NOT NULL REFERENCES parses(id) ON DELETE CASCADE,
 row_key TEXT NOT NULL, kind TEXT NOT NULL, issuer_cik TEXT, owner_cik TEXT,
 event_date TEXT, period_start TEXT, period_end TEXT, concept TEXT, value TEXT, unit TEXT,
 dimensions TEXT NOT NULL DEFAULT '{}', quality TEXT NOT NULL, locator TEXT NOT NULL,
 quote TEXT, data TEXT NOT NULL, UNIQUE(parse_id,row_key));
CREATE INDEX IF NOT EXISTS obs_issuer_kind_date ON observations(issuer_cik,kind,event_date);
CREATE INDEX IF NOT EXISTS obs_owner_kind_date ON observations(owner_cik,kind,event_date);
CREATE INDEX IF NOT EXISTS obs_concept_period ON observations(concept,period_end);
CREATE TABLE IF NOT EXISTS issues(
 id INTEGER PRIMARY KEY, parse_id INTEGER REFERENCES parses(id) ON DELETE CASCADE,
 category TEXT NOT NULL, locator TEXT, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS coverage(
 dataset TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL,
 details TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(dataset,scope));
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, uri TEXT NOT NULL,
 payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 next_at REAL NOT NULL DEFAULT 0, last_error TEXT, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state,next_at,id);
CREATE INDEX IF NOT EXISTS jobs_filing_accession ON jobs(kind,json_extract(payload,'$.accession'),state);
CREATE TABLE IF NOT EXISTS job_outcomes(
 job_id INTEGER NOT NULL REFERENCES jobs(id),attempt INTEGER NOT NULL,state TEXT NOT NULL,
 result TEXT NOT NULL,completed_at TEXT NOT NULL,PRIMARY KEY(job_id,attempt));
CREATE TABLE IF NOT EXISTS http_state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS http_requests(
 id INTEGER PRIMARY KEY, uri TEXT NOT NULL, requested_at TEXT NOT NULL, status INTEGER,
 bytes INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS bulk_checkpoints(
 package_sha256 TEXT NOT NULL, member TEXT NOT NULL, parser TEXT NOT NULL,
 rows INTEGER NOT NULL, completed_at TEXT NOT NULL, PRIMARY KEY(package_sha256,member,parser));
CREATE VIEW IF NOT EXISTS active_observations AS SELECT o.* FROM observations o JOIN parses p ON p.id=o.parse_id
 WHERE p.id=(SELECT q.id FROM parses q WHERE q.source_id=p.source_id AND q.parser=p.parser
 AND q.status IN ('parsed','review','not_applicable') ORDER BY q.id DESC LIMIT 1);
CREATE VIEW IF NOT EXISTS financial_facts AS SELECT o.*,COALESCE(s.accession,json_extract(o.data,'$.accession')) accession,s.uri,s.sha256,f.accepted_at,
 f.filing_date FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
 LEFT JOIN filings f ON f.accession=COALESCE(s.accession,json_extract(o.data,'$.accession')) WHERE kind IN ('financial_fact','note_fact','financial_table_fact');
CREATE VIEW IF NOT EXISTS risk_events AS SELECT * FROM active_observations WHERE kind='risk_event';
CREATE VIEW IF NOT EXISTS offering_events AS SELECT * FROM active_observations WHERE kind='offering';
CREATE VIEW IF NOT EXISTS proposed_sales AS SELECT * FROM active_observations WHERE kind='proposed_sale';
CREATE VIEW IF NOT EXISTS beneficial_ownership AS SELECT * FROM active_observations WHERE kind='beneficial';
CREATE VIEW IF NOT EXISTS proxy_votes AS SELECT * FROM active_observations WHERE kind='proxy_vote';
CREATE VIEW IF NOT EXISTS correspondence AS SELECT * FROM active_observations WHERE kind IN ('correspondence','correspondence_document','correspondence_item');
CREATE VIEW IF NOT EXISTS financing_ledger AS SELECT * FROM active_observations WHERE kind='financing_event';
CREATE VIEW IF NOT EXISTS financing_terms AS SELECT * FROM active_observations WHERE kind='financing_term';
CREATE VIEW IF NOT EXISTS atm_activity AS SELECT * FROM active_observations WHERE kind IN ('atm_activity','atm_program_capacity');
"""


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute('PRAGMA cache_size=-65536')
        self.db.executescript(SCHEMA)
        if self.db.execute('SELECT MAX(version) FROM schema_version').fetchone()[0]<2:
            names=('financial_facts','risk_events','offering_events','proposed_sales','beneficial_ownership','proxy_votes','correspondence','active_observations')
            for name in names:self.db.execute('DROP VIEW IF EXISTS '+name)
            self.db.executescript(SCHEMA[SCHEMA.index('CREATE VIEW IF NOT EXISTS active_observations'):])
            with self.db:self.db.execute('INSERT OR IGNORE INTO schema_version VALUES(2)')
        if self.db.execute('SELECT MAX(version) FROM schema_version').fetchone()[0]<3:
            self.db.execute('DROP VIEW IF EXISTS financial_facts')
            start=SCHEMA.index('CREATE VIEW IF NOT EXISTS financial_facts')
            self.db.executescript(SCHEMA[start:SCHEMA.index(';',start)+1])
            with self.db:self.db.execute('INSERT OR IGNORE INTO schema_version VALUES(3)')
        if self.db.execute('SELECT MAX(version) FROM schema_version').fetchone()[0]<4:
            start=SCHEMA.index('CREATE VIEW IF NOT EXISTS active_observations')
            with self.db:
                self.db.execute('DROP VIEW IF EXISTS active_observations')
                self.db.execute(SCHEMA[start:SCHEMA.index(';',start)+1])
                self.db.execute('INSERT OR IGNORE INTO schema_version VALUES(4)')
        if self.db.execute('SELECT MAX(version) FROM schema_version').fetchone()[0]<5:
            start=SCHEMA.index('CREATE VIEW IF NOT EXISTS correspondence')
            with self.db:
                self.db.execute('DROP VIEW IF EXISTS correspondence')
                self.db.execute(SCHEMA[start:SCHEMA.index(';',start)+1])
                self.db.execute('INSERT OR IGNORE INTO schema_version VALUES(5)')

    def close(self):
        self.db.close()

    def entity(self, value):
        c = cik(value.get("cik"))
        if not c:
            raise ValueError("Invalid entity CIK")
        address = value.get("addresses", {}).get("business", {})
        self.db.execute("""INSERT INTO entities VALUES(?,?,?,?,?,?,?,?)
         ON CONFLICT(cik) DO UPDATE SET name=excluded.name,entity_type=excluded.entity_type,
         sic=excluded.sic,incorporation=excluded.incorporation,business_country=excluded.business_country,
         metadata=excluded.metadata,observed_at=excluded.observed_at""", (
            c, value.get("name"), value.get("entityType"), value.get("sic"),
            value.get("stateOfIncorporation"), address.get("stateOrCountry"),
            dumps({k: value.get(k) for k in ("formerNames", "fiscalYearEnd", "category", "exchanges")}), utcnow()))
        return c

    def filing(self, value, entity_cik=None, role="catalog_subject", evidence="submissions"):
        acc = accession(value.get("accession"))
        if not acc or not value.get("form"):
            raise ValueError("Filing needs valid accession and form")
        existing = self.db.execute("SELECT * FROM filings WHERE accession=?", (acc,)).fetchone()
        if existing and existing["form"] != value["form"]:
            raise ValueError("Conflicting form for accession " + acc)
        self.db.execute("""INSERT INTO filings VALUES(?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(accession) DO UPDATE SET
          filing_date=COALESCE(filings.filing_date,excluded.filing_date),
          report_date=COALESCE(filings.report_date,excluded.report_date),
          accepted_at=COALESCE(filings.accepted_at,excluded.accepted_at),
          primary_document=COALESCE(filings.primary_document,excluded.primary_document),
          archive_path=COALESCE(filings.archive_path,excluded.archive_path),
          items=COALESCE(filings.items,excluded.items)""", (
            acc, value["form"], value.get("filing_date"), value.get("report_date"),
            value.get("accepted_at"), value.get("primary_document"), value.get("archive_path"),
            value.get("items"), dumps(value.get("metadata", {})), utcnow()))
        c = cik(entity_cik)
        if c:
            self.db.execute("INSERT OR IGNORE INTO filing_entities VALUES(?,?,?,?)", (acc,c,role,evidence))
        return acc

    def coverage(self, dataset, scope, state, **details):
        self.db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?)", (dataset,scope,state,dumps(details),utcnow()))

    def filings_many(self, values, entity_cik=None, role='catalog_subject', evidence='submissions'):
        """Bulk metadata write inside the caller transaction, with form checks.

        Validate the entire batch before mutation. A joint filing keeps all
        catalog associations; its accession is still one filing.
        """
        rows=[];forms={};now=utcnow()
        for value in values:
            acc=accession(value.get('accession'));form=value.get('form')
            if not acc or not form:raise ValueError('Filing needs valid accession and form')
            if acc in forms and forms[acc]!=form:raise ValueError('Conflicting form within batch: '+acc)
            forms[acc]=form
            rows.append((acc,form,value.get('filing_date'),value.get('report_date'),value.get('accepted_at'),
                         value.get('primary_document'),value.get('archive_path'),value.get('items'),dumps(value.get('metadata',{})),now))
        keys=list(forms)
        for start in range(0,len(keys),800):
            chunk=keys[start:start+800]
            for old in self.db.execute('SELECT accession,form FROM filings WHERE accession IN ('+','.join('?' for _ in chunk)+')',chunk):
                if forms[old['accession']]!=old['form']:raise ValueError('Conflicting form for accession '+old['accession'])
        self.db.executemany('''INSERT INTO filings VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(accession) DO UPDATE SET
          filing_date=COALESCE(filings.filing_date,excluded.filing_date),report_date=COALESCE(filings.report_date,excluded.report_date),
          accepted_at=COALESCE(filings.accepted_at,excluded.accepted_at),primary_document=COALESCE(filings.primary_document,excluded.primary_document),
          archive_path=COALESCE(filings.archive_path,excluded.archive_path),items=COALESCE(filings.items,excluded.items)
          WHERE (filings.filing_date IS NULL AND excluded.filing_date IS NOT NULL)
             OR (filings.report_date IS NULL AND excluded.report_date IS NOT NULL)
             OR (filings.accepted_at IS NULL AND excluded.accepted_at IS NOT NULL)
             OR (filings.primary_document IS NULL AND excluded.primary_document IS NOT NULL)
             OR (filings.archive_path IS NULL AND excluded.archive_path IS NOT NULL)
             OR (filings.items IS NULL AND excluded.items IS NOT NULL)''',rows)
        c=cik(entity_cik)
        if c:self.db.executemany('INSERT OR IGNORE INTO filing_entities VALUES(?,?,?,?)',((acc,c,role,evidence) for acc in forms))
        return len(rows)

    def catalog_filings_many(self,values,entity_cik,evidence,role='catalog_subject'):
        """Keep conflicting source catalog forms without discarding good rows.

        The first materialized form is not promoted to verified truth. Conflicted
        accessions are excluded from automatic document planning pending review.
        """
        grouped={}
        for value in values:
            acc=accession(value.get('accession'))
            if not acc or not value.get('form'):raise ValueError('Invalid catalog accession/form')
            grouped.setdefault(acc,[]).append(value)
        existing={};keys=list(grouped)
        for start in range(0,len(keys),800):
            chunk=keys[start:start+800]
            existing.update({r['accession']:dict(r) for r in self.db.execute('SELECT * FROM filings WHERE accession IN ('+','.join('?' for _ in chunk)+')',chunk)})
        good=[]
        for acc,claims in grouped.items():
            forms={v['form'] for v in claims};prior=existing.get(acc)
            if prior:forms.add(prior['form'])
            if len(forms)==1:good.extend(claims);continue
            if not prior:self.filing(claims[0],entity_cik,role=role,evidence=evidence)
            self.db.execute("INSERT OR IGNORE INTO filing_catalog_conflicts VALUES(?,?,'unresolved',?)",
               (acc,'catalog_forms_differ_requires_source_header_review',utcnow()))
            if prior:self.db.execute('INSERT OR IGNORE INTO filing_catalog_form_claims VALUES(?,?,?,?,?,?)',
                (acc,'',prior['form'],'prior_materialized_filings_row','derived_prior_record_not_independent_source_claim',dumps(prior)))
            for claim in claims:
                self.db.execute('INSERT OR IGNORE INTO filing_catalog_form_claims VALUES(?,?,?,?,?,?)',
                    (acc,cik(entity_cik) or '',claim['form'],evidence,'source_catalog_claim',dumps(claim)))
            self.db.execute('INSERT OR IGNORE INTO filing_entities VALUES(?,?,?,?)',(acc,cik(entity_cik),role,evidence))
        self.filings_many(good,entity_cik,role=role,evidence=evidence)
        return len(values)

    def ingest(self, body, uri, filing, result, package_sha256=None, member=None):
        """result = parser/version/observations/issues/status, validated before writes."""
        for row in result["observations"]:
            if not row.get("kind") or not row.get("locator"):
                raise ValueError("Every observation needs kind and evidence locator")
            if row.get("value") is not None and not isinstance(row["value"], str):
                raise ValueError("Numeric values must be exact decimal text")
        with self.db:
            acc = self.filing(filing) if filing else None
            sha = digest(body)
            self.db.execute("""INSERT OR IGNORE INTO sources(accession,uri,sha256,byte_length,fetched_at,
             package_sha256,member_name,document_type) VALUES(?,?,?,?,?,?,?,?)""", (
                acc,uri,sha,len(body),utcnow(),package_sha256,member,filing.get("form") if filing else None))
            sid = self.db.execute("SELECT id FROM sources WHERE uri=? AND sha256=?", (uri,sha)).fetchone()[0]
            old = self.db.execute("SELECT id,status FROM parses WHERE source_id=? AND parser=? AND version=?",
                                 (sid,result["parser"],result["version"])).fetchone()
            if old:
                return {"source_id":sid,"parse_id":old[0],"status":old[1],"cached":True}
            pid = self.db.execute("INSERT INTO parses(source_id,parser,version,status,parsed_at) VALUES(?,?,?,?,?)",
                                 (sid,result["parser"],result["version"],result["status"],utcnow())).lastrowid
            for seq,row in enumerate(result["observations"]):
                if acc and cik(row.get("issuer_cik")):
                    self.db.execute("INSERT OR IGNORE INTO filing_entities VALUES(?,?,?,?)",(acc,cik(row["issuer_cik"]),"document_issuer",sha))
                if acc and cik(row.get('owner_cik')) and row['kind'] in {'reporting_owner','beneficial','npx_cover'}:
                    self.db.execute('INSERT OR IGNORE INTO filing_entities VALUES(?,?,?,?)',(acc,cik(row['owner_cik']),'npx_filer' if row['kind']=='npx_cover' else 'reporting_owner',sha))
                self.db.execute("""INSERT INTO observations(parse_id,row_key,kind,issuer_cik,owner_cik,event_date,
                  period_start,period_end,concept,value,unit,dimensions,quality,locator,quote,data)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    pid,str(row.get("row_key",seq)),row["kind"],cik(row.get("issuer_cik")),cik(row.get("owner_cik")),
                    row.get("event_date"),row.get("period_start"),row.get("period_end"),row.get("concept"),
                    row.get("value"),row.get("unit"),dumps(row.get("dimensions",{})),row.get("quality","reported"),
                    row["locator"],row.get("quote"),dumps(row.get("data",{}))))
            for issue in result["issues"]:
                self.db.execute("INSERT INTO issues(parse_id,category,locator,details) VALUES(?,?,?,?)",
                                (pid,issue["category"],issue.get("locator"),dumps(issue)))
        return {"source_id":sid,"parse_id":pid,"status":result["status"],"cached":False,"rows":len(result["observations"]),"issues":len(result["issues"])}

    def enqueue(self, key, kind, uri, payload):
        self.db.execute("INSERT OR IGNORE INTO jobs(key,kind,uri,payload,updated_at) VALUES(?,?,?,?,?)",
                        (key,kind,uri,dumps(payload),utcnow()))

    def status(self):
        return {"counts": {t:self.db.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in
                           ("entities","securities","filings","sources","observations","issues")},
                'active_counts':{'observations':self.db.execute('SELECT count(*) FROM active_observations').fetchone()[0],
                    'latest_parser_issues':self.db.execute('''SELECT count(*) FROM issues i JOIN parses p ON p.id=i.parse_id
                      WHERE p.id=(SELECT q.id FROM parses q WHERE q.source_id=p.source_id AND q.parser=p.parser ORDER BY q.id DESC LIMIT 1)''').fetchone()[0],
                    'unmapped_financial_table_fields':self.db.execute("SELECT count(*) FROM active_observations WHERE kind='financial_table_unmapped'").fetchone()[0]},
                "parsers":[dict(r) for r in self.db.execute("SELECT parser,version,status,count(*) n FROM parses GROUP BY 1,2,3")],
                "jobs":[dict(r) for r in self.db.execute("SELECT kind,state,count(*) n FROM jobs GROUP BY 1,2")],
                "coverage":[dict(r) for r in self.db.execute("SELECT * FROM coverage")],
                "complete_market_history_confirmed":False}
