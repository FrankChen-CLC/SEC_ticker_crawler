"""Exact-accession, purpose-specific bulk availability. Metadata is not content.

CompanyFacts covers standard entity-level facts, not custom/segment/notes/event
content. A bulk Notes receipt cannot suppress a request for a financing contract.
"""
import json
from .common import accession,dumps,utcnow

SCHEMA='''
CREATE TABLE IF NOT EXISTS structured_availability(
 accession TEXT NOT NULL,capability TEXT NOT NULL,package_sha256 TEXT NOT NULL,
 state TEXT NOT NULL,details TEXT NOT NULL,updated_at TEXT NOT NULL,
 PRIMARY KEY(accession,capability,package_sha256));
CREATE INDEX IF NOT EXISTS availability_accession ON structured_availability(accession,capability,state);
'''


def install(store):store.db.executescript(SCHEMA)


def record(store,acc,capability,package,state='available',**details):
    acc=accession(acc)
    if not acc:raise ValueError('Availability must identify an actual accession')
    store.db.execute('INSERT OR REPLACE INTO structured_availability VALUES(?,?,?,?,?,?)',
                     (acc,capability,package,state,dumps(details),utcnow()))


def available(store,acc,purpose):
    exists=store.db.execute("SELECT 1 FROM sqlite_master WHERE name='structured_availability'").fetchone()
    if not exists:return []
    return [dict(r) for r in store.db.execute("SELECT * FROM structured_availability WHERE accession=? AND capability=? AND state='available'",(acc,purpose))]


def purpose_for(form):
    from .common import base_form
    form=base_form(form)
    if form=='D':return 'private_offering_fields'
    if form in {'10-K','10-Q','20-F','40-F','10-K405','10-KSB','10-QSB'}:return 'note_facts'
    if form in {'3','4','5'}:return 'ownership_fields'
    if form in {'SC 13D','SC 13G','SCHEDULE 13D','SCHEDULE 13G'}:return 'beneficial_fields'
    if form in {'N-PX','N-PX CTR'}:return 'proxy_vote_fields'
    return 'full_document'


def rebuild_companyfacts_receipts(store):
    """Upgrade previously imported structured snapshots without rereading ZIPs."""
    install(store);count=0
    rows=store.db.execute("""SELECT DISTINCT json_extract(o.data,'$.accession') accession,s.package_sha256,o.issuer_cik
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
      WHERE p.parser='companyfacts' AND p.status='parsed' AND s.package_sha256 IS NOT NULL""")
    with store.db:
        for row in rows:
            if not accession(row['accession']):continue
            record(store,row['accession'],'standard_entity_facts',row['package_sha256'],issuer_cik=row['issuer_cik'],source='previously_verified_structured_snapshot')
            count+=1
    return {'receipts':count,'network_requests':0,'limitation':'Standard consolidated facts only; no note, segment, attachment or narrative guarantee'}


REQUIRED_TABLES={
 'insider_345':{'submission.tsv','reportingowner.tsv','footnotes.tsv','nonderiv_trans.tsv','deriv_trans.tsv','nonderiv_holding.tsv','deriv_holding.tsv','owner_signature.tsv'},
 'notes':{'sub.tsv','num.tsv','txt.tsv','ren.tsv','pre.tsv','cal.tsv','dim.tsv','tag.tsv'},
 'financial_statements':{'sub.txt','num.txt','pre.txt','tag.txt'},
 'form_d':{'formdsubmission.tsv','issuers.tsv','offering.tsv','relatedpersons.tsv','recipients.tsv','signatures.tsv'},
}
REQUIRED_COLUMNS={
 'insider_345':{'submission.tsv':{'accession_number','issuercik','document_type'},'reportingowner.tsv':{'accession_number','rptownercik'},
                'footnotes.tsv':{'accession_number','footnote_id','footnote_txt'},'nonderiv_trans.tsv':{'accession_number','trans_date','trans_shares','trans_code'},
                'deriv_trans.tsv':{'accession_number','trans_date','trans_shares','trans_code'},'nonderiv_holding.tsv':{'accession_number'},
                'deriv_holding.tsv':{'accession_number'},'owner_signature.tsv':{'accession_number'}},
 'notes':{'sub.tsv':{'adsh','cik','form'},'num.tsv':{'adsh','tag','version','ddate','qtrs','uom','dimh','value'},
          'dim.tsv':{'dimhash','segments','segt'},'tag.tsv':{'tag','version'},'txt.tsv':{'adsh','tag','value'},
          'pre.tsv':{'adsh','tag','version'},'cal.tsv':{'adsh','ptag','pversion','ctag','cversion','negative'},'ren.tsv':{'adsh','report'}},
 'form_d':{'formdsubmission.tsv':{'accessionnumber','submissiontype','filing_date'},
           'issuers.tsv':{'accessionnumber','cik','is_primaryissuer_flag'},
           'offering.tsv':{'accessionnumber','totalamountsold','totalofferingamount','isamendment'},
           'relatedpersons.tsv':{'accessionnumber'},'recipients.tsv':{'accessionnumber'},'signatures.tsv':{'accessionnumber'}},
 'financial_statements':{'sub.txt':{'adsh','cik','form'},'num.txt':{'adsh','tag','version','value','uom'},'pre.txt':{'adsh','tag'},'tag.txt':{'tag','version'}}
}


def table_receipts(store,package,dataset,members,selected=None):
    required=REQUIRED_TABLES.get(dataset)
    names={m.rsplit('/',1)[-1].lower() for m in members}
    missing=sorted(required-names) if required is not None else None
    if missing is None or missing:return {'schema_verified':False,'missing_required_tables':missing}
    schema_issues=[]
    for member in members:
        basename=member.rsplit('/',1)[-1].lower()
        expected=REQUIRED_COLUMNS.get(dataset,{}).get(basename,set())
        schema=store.db.execute('SELECT columns FROM bulk_table_schemas WHERE package_sha256=? AND member=?',(package,member)).fetchone()
        columns={k.lower() for k in json.loads(schema[0])} if schema else set()
        if expected-columns:schema_issues.append({'member':member,'missing_columns':sorted(expected-columns)})
    if schema_issues:return {'schema_verified':False,'missing_required_tables':[],'schema_issues':schema_issues}
    cap={'notes':'note_facts','financial_statements':'face_financial_facts','form_d':'private_offering_fields','insider_345':'ownership_fields'}[dataset]
    source={'notes':'sub.tsv','financial_statements':'sub.txt','form_d':'formdsubmission.tsv','insider_345':'submission.tsv'}[dataset]
    install(store)
    args=[package];where=''
    if selected:
        where=' AND accession IN ('+','.join('?' for _ in selected)+')';args.extend(sorted(selected))
    rows=store.db.execute('SELECT DISTINCT accession FROM bulk_rows WHERE package_sha256=? AND lower(member) LIKE ?'+where,
                           [package,'%'+source]+args[1:])
    count=0
    with store.db:
        for row in rows:
            if not row[0]:continue
            record(store,row[0],cap,package,source='official_structured_tables',
                   limitation='As-filed structured availability; does not establish complete original-document or semantic coverage')
            count+=1
    return {'schema_verified':True,'missing_required_tables':[],'capability':cap,'accessions':count}
