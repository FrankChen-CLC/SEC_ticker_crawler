"""One-time local configuration; refresh turns need no human-provided cursors."""
import json
import os
import sqlite3
from pathlib import Path


def default_profile(root,user_agent):
    root=Path(root).resolve()
    if '@' not in user_agent:raise ValueError('A research contact User-Agent is required once during setup')
    branches=[]
    def add(name,kind,db,**config):
        settings=dict(db=db,user_agent=user_agent,rate=1,interval_seconds=86400);settings.update(config)
        branches.append({'name':name,'kind':kind,'enabled':True,'config':settings})
    seed_sub=root.parent/'submissions.zip';seed_facts=root.parent/'companyfacts.zip'
    add('submissions','submissions','runtime/market.sqlite',**({'seed_path':str(seed_sub)} if seed_sub.exists() else {}))
    add('companyfacts','companyfacts','runtime/compact.sqlite',**({'seed_path':str(seed_facts)} if seed_facts.exists() else {}))
    for name,dataset,importer,db,directory in [
        ('ftd','ftd','ftd','runtime/ftd.sqlite','runtime/ftd_packages'),
        ('plan_disclosures','insider_345','plan_bulk','runtime/plan_bulk.sqlite','runtime/insider345_packages'),
        ('ownership_tables','insider_345','tables','runtime/ownership_bulk.sqlite','runtime/insider345_packages'),
        ('form_c','form_c','form_c','runtime/form_c.sqlite','runtime/form_c_packages'),
        ('form_d','form_d','tables','runtime/offering_bulk.sqlite','runtime/form_d_packages'),
        ('notes','notes','tables','runtime/notes_bulk.sqlite','runtime/notes_packages'),
        ('face_financials','financial_statements','tables','runtime/face_bulk.sqlite','runtime/face_packages')]:
        add(name,'catalog_zip',db,dataset=dataset,importer=importer,directory=directory,time_budget=90,max_members=2)
    add('exchange_tickers','exchange_tickers','runtime/market.sqlite',source_url='https://www.sec.gov/files/company_tickers_exchange.json')
    for kind,slug in [('litigation','litigation-releases'),('aaer','accounting-auditing-enforcement-releases'),('administrative','administrative-proceedings')]:
        add('enforcement_'+kind,'enforcement_catalog','runtime/enforcement.sqlite',source_url='https://www.sec.gov/enforcement-litigation/'+slug,source_kind=kind+'_catalog')
    add('enforcement_pages','enforcement_pages','runtime/enforcement.sqlite',max_pages=1,time_budget=60)
    add('enforcement_details','enforcement_details','runtime/enforcement.sqlite')
    add('quarterly_indexes','quarterly_indexes','runtime/market.sqlite',max_jobs=1,time_budget=60)
    catalogs=['runtime/compact.sqlite','runtime/notes_bulk.sqlite','runtime/face_bulk.sqlite','runtime/offering_bulk.sqlite','runtime/ownership_bulk.sqlite']
    # Each source family is explicit. Full reports drive contracts, transactions,
    # repurchases, ADR, entity lists, risks, plan tables and financial parsers.
    from .discovery import CORE_FORMS
    auto={'3','4','5','D','144','SC 13D','SC 13G','SCHEDULE 13D','SCHEDULE 13G','N-PX','N-PX CTR'}
    full=set(CORE_FORMS)-auto
    periodic=sorted(full|{f+'/A' for f in full});others=sorted(auto|{f+'/A' for f in auto})
    add('filings_periodic','filing_planner','runtime/market.sqlite',forms=periodic,purpose='full_document',bulk_catalogs=catalogs,max_filings=200)
    add('filings_structured','filing_planner','runtime/market.sqlite',forms=others,purpose='auto',bulk_catalogs=catalogs,max_filings=200)
    add('filings_recent_full','filing_planner','runtime/market.sqlite',forms=periodic,purpose='full_document',bulk_catalogs=catalogs,max_filings=500,recent_days=14,interval_seconds=300)
    add('filings_recent_structured','filing_planner','runtime/market.sqlite',forms=others,purpose='auto',bulk_catalogs=catalogs,max_filings=500,recent_days=14,interval_seconds=300)
    add('filing_worker','filing_worker','runtime/market.sqlite',max_jobs=20,time_budget=90,interval_seconds=5)
    tax_urls=[];xsd_urls=[];tax=root/'runtime/taxonomy.sqlite'
    if tax.exists():
        c=sqlite3.connect(tax.as_uri()+'?mode=ro',uri=True)
        try:
            names={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'taxonomy_packages' in names:tax_urls=[r[0] for r in c.execute('SELECT DISTINCT source_uri FROM taxonomy_packages')]
            if 'taxonomy_single_documents' in names:xsd_urls=[r[0] for r in c.execute('SELECT DISTINCT document_uri FROM taxonomy_single_documents')]
        finally:c.close()
    add('taxonomy_packages','taxonomy_packages','runtime/taxonomy.sqlite',urls=tax_urls,taxonomy_publishers=True,time_budget=90,
        catalog_urls=['https://www.sec.gov/data-research/structured-data/taxonomies-schemas/taxonomy-files-annual-updates',
                      'https://www.sec.gov/data-research/structured-data/taxonomies-schemas/standard-taxonomies/operating-companies'])
    add('taxonomy_documents','taxonomy_documents','runtime/taxonomy.sqlite',urls=xsd_urls,taxonomy_publishers=True)
    return {'version':1,'project_root':str(root),'timezone':'Europe/Dublin','branches':branches}


def write_profile(path,root,user_agent):
    root=Path(root).resolve();path=Path(path);path=path if path.is_absolute() else root/path
    path.resolve().relative_to(root)
    if path.exists():raise ValueError('Refresh profile already exists; preserving local settings')
    path.parent.mkdir(parents=True,exist_ok=True)
    profile=default_profile(root,user_agent)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(profile,f,ensure_ascii=False,indent=2)
    return {'profile':str(path),'branch_count':len(profile['branches']),'timezone':profile['timezone'],'auto_started':False}
