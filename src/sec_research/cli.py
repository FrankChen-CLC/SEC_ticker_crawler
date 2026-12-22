import argparse
import json
import os
import sys
from pathlib import Path
from .bulk import CATALOGS,SNAPSHOTS,catalog,download,import_companyfacts,import_tables
from .common import dumps
from .discovery import import_index,import_submissions,plan_indexes
from .http import Client
from .pipeline import ingest_document
from .store import Store
from .jobs import plan_filings,run
from .queries import facts,conflicts,currency_audit
from .projections import install as install_projections
from .notes_analysis import analyze as analyze_notes
from .identity import import_exchange_tickers
from .space import prune_package
from .financing import form_d_chains
from .availability import rebuild_companyfacts_receipts
from .verification import verify_samples
from .correspondence import threads
from .identifiers import map_votes
from .ownership import history as ownership_history
from .financing_details import history as financing_history
from .transactions import history as transaction_history
from .contracts import history as contract_history,links as contract_links
from .depositary import history as depositary_history
from .market import import_legacy,audit as market_audit


def main(argv=None):
    p=argparse.ArgumentParser(description="Independent Mac-only structured SEC research; explicit acquisition only")
    p.add_argument("--db",default="runtime/research.sqlite")
    sub=p.add_subparsers(dest="command",required=True)
    c=sub.add_parser('refresh-init');c.add_argument('--config',default='runtime/refresh.json');c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''))
    for command in ['refresh-once','refresh-loop','refresh-status']:
        c=sub.add_parser(command);c.add_argument('--config',default='runtime/refresh.json');c.add_argument('--state-db',default='runtime/refresh.sqlite')
        if command!='refresh-status':c.add_argument('--max-branches',type=int,default=1)
        if command=='refresh-once':c.add_argument('--branch',action='append',help='Optional due-branch filter for diagnosis; does not bypass cooldown')
        if command=='refresh-loop':c.add_argument('--max-cycles',type=int,default=0);c.add_argument('--poll-seconds',type=float,default=5)
    sub.add_parser("init");sub.add_parser("status")
    sub.add_parser("install-projections")
    sub.add_parser('rebuild-bulk-availability')
    c=sub.add_parser('verify-samples');c.add_argument('--out')
    c=sub.add_parser('prune-package');c.add_argument('--sha256',required=True);c.add_argument('--directory',default='runtime/packages');c.add_argument('--apply',action='store_true')
    c=sub.add_parser('form-d-chains');c.add_argument('--cik')
    c=sub.add_parser('currency-audit');c.add_argument('--cik',required=True);c.add_argument('--concept')
    c=sub.add_parser('correspondence-threads');c.add_argument('--cik');c.add_argument('--as-of')
    c=sub.add_parser('map-npx-votes');c.add_argument('--cik')
    c=sub.add_parser('ownership-history');c.add_argument('--cik');c.add_argument('--owner-cik')
    c.add_argument('--start');c.add_argument('--end');c.add_argument('--as-of');c.add_argument('--known-at')
    c.add_argument('--limit',type=int,default=500);c.add_argument('--after-id',type=int,default=0)
    c=sub.add_parser('financing-details');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    c=sub.add_parser('transactions');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    for command in ['contracts','contract-links']:
        c=sub.add_parser(command);c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
        c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    c=sub.add_parser('depositary-ratios');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    c=sub.add_parser('subsidiaries');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    c=sub.add_parser('repurchases');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    c=sub.add_parser('trading-plans');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--as-of');c.add_argument('--known-at')
    c=sub.add_parser('import-plan-bulk');c.add_argument('zip');c.add_argument('--source-url',required=True)
    c=sub.add_parser('plan-bulk');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100);c.add_argument('--after-id',type=int,default=0);c.add_argument('--known-at')
    c=sub.add_parser('verify-plan-bulk');c.add_argument('--directory',default='runtime/insider345_packages');c.add_argument('--out')
    c=sub.add_parser('plan-bulk-backfill');c.add_argument('--catalog',required=True);c.add_argument('--directory',default='runtime/insider345_packages')
    c.add_argument('--start-index',type=int,default=0);c.add_argument('--max-packages',type=int,default=5);c.add_argument('--time-budget',type=float,default=180)
    c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''));c.add_argument('--rate',type=float,default=1);c.add_argument('--out')
    c=sub.add_parser('import-enforcement-legacy');c.add_argument('sqlite')
    for command in ['enforcement','enforcement-legacy']:
        c=sub.add_parser(command);c.add_argument('--release');c.add_argument('--limit',type=int,default=100);c.add_argument('--after-id',type=int,default=0)
        if command=='enforcement':c.add_argument('--admin-file');c.add_argument('--known-at')
        else:c.add_argument('--snapshot')
    for command in ['parse-enforcement','fetch-enforcement']:
        c=sub.add_parser(command);c.add_argument('file' if command=='parse-enforcement' else 'url')
        c.add_argument('--kind',required=True,choices=['litigation_catalog','aaer_catalog','administrative_catalog','release','order_pdf'])
        if command=='parse-enforcement':c.add_argument('--source-url',required=True)
        else:
            c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''));c.add_argument('--rate',type=float,default=1);c.add_argument('--refresh',action='store_true')
    c=sub.add_parser('enforcement-catalog-backfill');c.add_argument('--max-pages',type=int,default=5);c.add_argument('--time-budget',type=float,default=60)
    c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''));c.add_argument('--rate',type=float,default=1);c.add_argument('--out')
    c=sub.add_parser('import-form-c');c.add_argument('zip');c.add_argument('--source-url',required=True)
    c=sub.add_parser('verify-form-c');c.add_argument('--directory',default='runtime/form_c_packages');c.add_argument('--out')
    c=sub.add_parser('form-c-history');c.add_argument('--cik',required=True);c.add_argument('--limit',type=int,default=100)
    c.add_argument('--after-id',type=int,default=0);c.add_argument('--known-at')
    c=sub.add_parser('form-c-backfill');c.add_argument('--catalog',required=True);c.add_argument('--directory',default='runtime/form_c_packages')
    c.add_argument('--start-index',type=int,default=0);c.add_argument('--max-packages',type=int,default=10);c.add_argument('--time-budget',type=float,default=180)
    c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''));c.add_argument('--rate',type=float,default=1);c.add_argument('--out')
    c=sub.add_parser('market-audit');c.add_argument('--out')
    c=sub.add_parser('import-ftd');c.add_argument('zip');c.add_argument('--source-url',required=True)
    c.add_argument('--time-budget',type=float,default=180)
    c=sub.add_parser('ftd');c.add_argument('--cusip');c.add_argument('--symbol');c.add_argument('--start');c.add_argument('--end')
    c.add_argument('--limit',type=int,default=100);c.add_argument('--after-id',type=int,default=0)
    c.add_argument('--known-at');c.add_argument('--as-of')
    c=sub.add_parser('ftd-status');c.add_argument('--catalog')
    c=sub.add_parser('ftd-series');c.add_argument('--cusip',required=True);c.add_argument('--start');c.add_argument('--end')
    c.add_argument('--limit',type=int,default=100);c.add_argument('--after-date');c.add_argument('--known-at');c.add_argument('--as-of');c.add_argument('--snapshot')
    c=sub.add_parser('verify-ftd');c.add_argument('--directory',default='runtime/ftd_packages');c.add_argument('--max-packages',type=int,default=20)
    c.add_argument('--after-sha',default='');c.add_argument('--time-budget',type=float,default=180);c.add_argument('--out')
    c=sub.add_parser('ftd-backfill');c.add_argument('--catalog',required=True);c.add_argument('--directory',default='runtime/ftd_packages')
    c.add_argument('--start-index',type=int,default=0);c.add_argument('--max-packages',type=int,default=10);c.add_argument('--time-budget',type=float,default=180)
    c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''));c.add_argument('--rate',type=float,default=1);c.add_argument('--out')
    c=sub.add_parser('import-legacy-identity');c.add_argument('file');c.add_argument('--kind',required=True,choices=['entity_claims','ticker_claims'])
    c=sub.add_parser('import-companyfacts-compact');c.add_argument('zip');c.add_argument('--cik',action='append');c.add_argument('--directory')
    c.add_argument('--max-members',type=int);c.add_argument('--time-budget',type=float);c.add_argument('--max-storage-gib',type=float,default=8)
    sub.add_parser('compact-status')
    c=sub.add_parser('verify-compact');c.add_argument('zip');c.add_argument('--cik',action='append')
    c.add_argument('--max-members',type=int);c.add_argument('--time-budget',type=float);c.add_argument('--out')
    c=sub.add_parser('compact-facts');c.add_argument('--cik',required=True);c.add_argument('--concept');c.add_argument('--unit');c.add_argument('--package-sha256')
    c.add_argument('--as-of');c.add_argument('--known-at');c.add_argument('--metadata-db');c.add_argument('--limit',type=int,default=1000);c.add_argument('--offset',type=int,default=0)
    c=sub.add_parser("import-tickers");c.add_argument("file");c.add_argument("--source-url",default="https://www.sec.gov/files/company_tickers_exchange.json")
    c=sub.add_parser("analyze-notes");c.add_argument("--accession",required=True);c.add_argument("--package")
    c=sub.add_parser('taxonomy-graph');c.add_argument('--accession',required=True);c.add_argument('--kind');c.add_argument('--role')
    c.add_argument('--limit',type=int,default=500);c.add_argument('--after-id',type=int,default=0)
    c.add_argument('--taxonomy-catalog',action='append')
    c=sub.add_parser('import-taxonomy-package');c.add_argument('zip');c.add_argument('--source-url',required=True)
    c.add_argument('--max-members',type=int);c.add_argument('--time-budget',type=float,default=180)
    c=sub.add_parser('fetch-taxonomy-document');c.add_argument('url');c.add_argument('--refresh',action='store_true')
    c.add_argument('--user-agent',default=os.environ.get('SEC_RESEARCH_UA',''));c.add_argument('--rate',type=float,default=1)
    c=sub.add_parser('import-schema-components');c.add_argument('zip');c.add_argument('--source-url',required=True)
    c.add_argument('--max-members',type=int);c.add_argument('--time-budget',type=float,default=180)
    c=sub.add_parser('schema-components');c.add_argument('--uri');c.add_argument('--concept')
    c.add_argument('--limit',type=int,default=500);c.add_argument('--after-id',type=int,default=0)
    c=sub.add_parser('taxonomy-network');c.add_argument('--accession',required=True);c.add_argument('--taxonomy-catalog',action='append')
    c.add_argument('--role');c.add_argument('--limit',type=int,default=500);c.add_argument('--after-key')
    c.add_argument('--max-documents',type=int,default=2000);c.add_argument('--max-arcs',type=int,default=200000)
    c.add_argument('--time-budget',type=float,default=60)
    c=sub.add_parser('dimension-rules');c.add_argument('--accession',required=True);c.add_argument('--taxonomy-catalog',action='append')
    c.add_argument('--primary');c.add_argument('--limit',type=int,default=100)
    c=sub.add_parser('dimension-audit');c.add_argument('--accession',required=True);c.add_argument('--taxonomy-catalog',action='append')
    c.add_argument('--limit',type=int,default=1000);c.add_argument('--after-id',type=int,default=0)
    c=sub.add_parser("facts");c.add_argument("--cik",required=True);c.add_argument("--concept");c.add_argument("--as-of");c.add_argument("--known-at")
    c=sub.add_parser("conflicts");c.add_argument("--cik",required=True)
    c=sub.add_parser("plan-filings");c.add_argument("--form",action="append")
    c.add_argument('--bulk-catalog',action='append');c.add_argument('--cik',action='append');c.add_argument('--accession',action='append')
    c.add_argument('--max-filings',type=int,default=1000);c.add_argument('--time-budget',type=float,default=60)
    c.add_argument('--after-accession');c.add_argument('--dry-run',action='store_true')
    c.add_argument('--purpose',default='auto',choices=['auto','full_document','standard_entity_facts','note_facts','face_financial_facts','private_offering_fields','ownership_fields','beneficial_fields','proxy_vote_fields'])
    c=sub.add_parser("run-jobs");c.add_argument("--max-jobs",type=int,default=1);c.add_argument("--time-budget",type=float,default=60)
    c.add_argument("--max-document-bytes",type=int,default=64*1024*1024);c.add_argument("--user-agent",default=os.environ.get("SEC_RESEARCH_UA",""));c.add_argument("--rate",type=float,default=1)
    c.add_argument('--ocr',action='store_true')
    for command in ("import-submissions","import-companyfacts"):
        c=sub.add_parser(command);c.add_argument("zip");c.add_argument("--cik",action="append",help="Explicit sample filter; omit for all members")
        if command=='import-submissions':
            c.add_argument('--max-members',type=int);c.add_argument('--time-budget',type=float)
            c.add_argument('--max-db-gib',type=float);c.add_argument('--commit-members',type=int,default=100)
    c=sub.add_parser("import-tables");c.add_argument("zip");c.add_argument("--dataset",required=True);c.add_argument("--source-url")
    c.add_argument("--accession",action="append",help="Explicit sample; keeps dependent DIM/TAG rows for Notes")
    c=sub.add_parser("import-index");c.add_argument("file");c.add_argument("--source-url",required=True)
    c=sub.add_parser("plan-history");c.add_argument("--start-year",type=int,default=1993);c.add_argument("--end-year",type=int)
    c=sub.add_parser("parse-file");c.add_argument("file");c.add_argument("--form",required=True);c.add_argument("--accession",required=True)
    c.add_argument("--source-url",required=True);c.add_argument("--filing-date");c.add_argument("--accepted-at");c.add_argument("--items")
    c.add_argument("--verified-issuer",help="Explicit verified issuer CIK, never accession prefix/owner CIK")
    c.add_argument('--document-type',help='Actual attachment type from SEC inventory, e.g. EX-21.1 or EX-8.1; never guessed from filename')
    c.add_argument('--ocr',action='store_true')
    c.add_argument('--contexts-only',action='store_true',help='Store dimension contexts/bindings without adding numeric facts')
    for command in ("catalog","download"):
        c=sub.add_parser(command);c.add_argument("dataset" if command=="catalog" else "url")
        c.add_argument("--user-agent",default=os.environ.get("SEC_RESEARCH_UA",""));c.add_argument("--rate",type=float,default=1)
        if command=="download":
            c.add_argument("--directory",default="runtime/packages");c.add_argument("--max-bytes",type=int,default=3*1024**3)
            c.add_argument('--min-free-gib',type=float,default=10);c.add_argument('--refresh',action='store_true')
            c.add_argument('--restart-partial',action='store_true')
            c.add_argument('--taxonomy-publishers',action='store_true',help='Permit explicitly requested FASB/IFRS taxonomy package paths')
    a=p.parse_args(argv)
    if a.command.startswith('refresh-'):
        root=Path(__file__).resolve().parents[1]
        if a.command=='refresh-init':
            from .refresh_profile import write_profile
            value=write_profile(a.config,root,a.user_agent)
        else:
            from .refresh import Scheduler,load_configuration,loop
            from .refresh_adapters import handle
            scheduler=Scheduler(a.state_db)
            try:
                if a.command=='refresh-status':value=scheduler.status()
                else:
                    load_configuration(scheduler,a.config)
                    if a.command=='refresh-once':value=scheduler.run_once(handle,a.max_branches,names=a.branch)
                    else:value=loop(scheduler,handle,a.max_cycles,a.poll_seconds,a.max_branches,before_cycle=lambda:load_configuration(scheduler,a.config))
            finally:scheduler.close()
        print(json.dumps(value,ensure_ascii=False,indent=2));return 0
    store=Store(a.db)
    try:
        if a.command in {"init","status"}:value=store.status()
        elif a.command=="install-projections":value=install_projections(store)
        elif a.command=='rebuild-bulk-availability':value=rebuild_companyfacts_receipts(store)
        elif a.command=='verify-samples':
            value=verify_samples(store)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='prune-package':value=prune_package(store,a.directory,a.sha256,a.apply)
        elif a.command=='form-d-chains':value=form_d_chains(store,a.cik)
        elif a.command=='import-form-c':
            from .crowdfunding import ingest
            value=ingest(store,a.zip,a.source_url)
        elif a.command=='verify-form-c':
            from .crowdfunding_verify import verify
            value=verify(store,a.directory)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='form-c-history':
            from .crowdfunding import history
            value=history(store,a.cik,a.limit,a.after_id,a.known_at)
        elif a.command=='form-c-backfill':
            from .crowdfunding import backfill
            value=backfill(store,Client(store.path.parent/'network.sqlite',a.user_agent,a.rate),a.catalog,a.directory,a.start_index,a.max_packages,a.time_budget)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='currency-audit':value=currency_audit(store,a.cik,a.concept)
        elif a.command=='correspondence-threads':value=threads(store,a.cik,a.as_of)
        elif a.command=='map-npx-votes':value=map_votes(store,a.cik)
        elif a.command=='ownership-history':value=ownership_history(store,a.cik,a.owner_cik,a.start,a.end,a.as_of,a.known_at,a.limit,a.after_id)
        elif a.command=='financing-details':value=financing_history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='transactions':value=transaction_history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='contracts':value=contract_history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='contract-links':value=contract_links(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='depositary-ratios':value=depositary_history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='subsidiaries':
            from .subsidiaries import history
            value=history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='repurchases':
            from .repurchases import history
            value=history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='trading-plans':
            from .trading_plans import history
            value=history(store,a.cik,a.limit,a.after_id,a.as_of,a.known_at)
        elif a.command=='import-plan-bulk':
            from .plan_bulk import ingest
            value=ingest(store,a.zip,a.source_url)
        elif a.command=='plan-bulk':
            from .plan_bulk import history
            value=history(store,a.cik,a.limit,a.after_id,a.known_at)
        elif a.command=='verify-plan-bulk':
            from .plan_bulk_verify import verify
            value=verify(store,a.directory)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='plan-bulk-backfill':
            from .plan_bulk import backfill
            value=backfill(store,Client(store.path.parent/'network.sqlite',a.user_agent,a.rate),a.catalog,a.directory,a.start_index,a.max_packages,a.time_budget)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='import-enforcement-legacy':
            from .enforcement import import_legacy
            value=import_legacy(store,a.sqlite)
        elif a.command=='enforcement':
            from .enforcement import history
            value=history(store,a.release,a.admin_file,a.limit,a.after_id,a.known_at)
        elif a.command=='enforcement-legacy':
            from .enforcement import legacy_history
            value=legacy_history(store,a.release,a.limit,a.after_id,a.snapshot)
        elif a.command=='parse-enforcement':
            from .enforcement import ingest
            value=ingest(store,Path(a.file).read_bytes(),a.source_url,a.kind)
        elif a.command=='fetch-enforcement':
            from .enforcement import fetch
            value=fetch(store,Client(store.path.parent/'network.sqlite',a.user_agent,a.rate),a.url,a.kind,a.refresh)
        elif a.command=='enforcement-catalog-backfill':
            from .enforcement import catalog_backfill
            value=catalog_backfill(store,Client(store.path.parent/'network.sqlite',a.user_agent,a.rate),a.max_pages,a.time_budget)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='import-legacy-identity':value=import_legacy(store,a.file,a.kind)
        elif a.command=='market-audit':
            value=market_audit(store)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='import-ftd':
            from .ftd import import_zip
            value=import_zip(store,a.zip,a.source_url,a.time_budget)
        elif a.command=='ftd':
            from .ftd import history as ftd_history
            value=ftd_history(store,a.cusip,a.symbol,a.start,a.end,a.limit,a.after_id,a.known_at,a.as_of)
        elif a.command=='ftd-status':
            from .ftd import status as ftd_status
            value=ftd_status(store,a.catalog)
        elif a.command=='ftd-series':
            from .ftd_series import series as ftd_series
            value=ftd_series(store,a.cusip,a.start,a.end,a.limit,a.after_date,a.known_at,a.as_of,a.snapshot)
        elif a.command=='verify-ftd':
            from .ftd_verify import verify as verify_ftd
            value=verify_ftd(store,a.directory,a.max_packages,a.after_sha,a.time_budget)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='ftd-backfill':
            from .ftd import backfill
            value=backfill(store,Client(store.path.parent/'network.sqlite',a.user_agent,a.rate),a.catalog,a.directory,a.start_index,a.max_packages,a.time_budget)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='import-companyfacts-compact':
            from .compact_facts import import_compact
            value=import_compact(store,a.zip,a.cik,a.directory,a.max_members,a.time_budget,int(a.max_storage_gib*1024**3))
        elif a.command=='compact-status':
            from .compact_facts import status
            value=status(store)
        elif a.command=='verify-compact':
            from .compact_verify import verify_source
            value=verify_source(store,a.zip,a.cik,a.max_members,a.time_budget)
            if a.out:Path(a.out).write_text(json.dumps(value,ensure_ascii=False,indent=2))
        elif a.command=='compact-facts':
            from .compact_facts import query
            value=query(store,a.cik,a.concept,a.unit,a.package_sha256,a.as_of,a.known_at,a.metadata_db,a.limit,a.offset)
        elif a.command=="import-tickers":value=import_exchange_tickers(store,Path(a.file).read_bytes(),a.source_url)
        elif a.command=="analyze-notes":value=analyze_notes(store,a.accession,a.package)
        elif a.command=='taxonomy-graph':
            from .taxonomy import graph
            value=graph(store,a.accession,a.kind,a.role,a.limit,a.after_id,a.taxonomy_catalog)
        elif a.command=='import-taxonomy-package':
            from .taxonomy_packages import import_package
            value=import_package(store,a.zip,a.source_url,a.max_members,a.time_budget)
        elif a.command=='fetch-taxonomy-document':
            from .taxonomy_documents import fetch
            client=Client(Path(a.db).parent/'network.sqlite',a.user_agent,a.rate,taxonomy_publishers=True)
            value=fetch(store,client,a.url,a.refresh)
        elif a.command=='import-schema-components':
            from .schema_components import import_package
            value=import_package(store,a.zip,a.source_url,a.max_members,a.time_budget)
        elif a.command=='schema-components':
            from .schema_components import query
            value=query(store,a.uri,a.concept,a.limit,a.after_id)
        elif a.command=='taxonomy-network':
            from .taxonomy_network import network
            value=network(store,a.accession,a.taxonomy_catalog,a.role,a.limit,a.after_key,a.max_documents,a.max_arcs,a.time_budget)
        elif a.command=='dimension-rules':
            from .dimensions import report
            value=report(store,a.accession,a.taxonomy_catalog,a.primary,a.limit)
        elif a.command=='dimension-audit':
            from .dimensions import audit_facts
            value=audit_facts(store,a.accession,a.taxonomy_catalog,a.limit,a.after_id)
        elif a.command=="facts":value=facts(store,a.cik,a.concept,a.as_of,a.known_at)
        elif a.command=="conflicts":value=conflicts(store,a.cik)
        elif a.command=="plan-filings":value=plan_filings(store,a.form,a.purpose,a.bulk_catalog,a.max_filings,a.time_budget,
            a.cik,a.accession,a.after_accession,a.dry_run,True)
        elif a.command=="run-jobs":
            client=Client(Path(a.db).parent/"network.sqlite",a.user_agent,a.rate)
            value=run(store,client,a.max_jobs,a.time_budget,a.max_document_bytes,a.ocr)
        elif a.command=="import-submissions":value=import_submissions(store,a.zip,a.cik,a.max_members,a.time_budget,
            int(a.max_db_gib*1024**3) if a.max_db_gib is not None else None,a.commit_members)
        elif a.command=="import-companyfacts":value=import_companyfacts(store,a.zip,a.cik)
        elif a.command=="import-tables":value=import_tables(store,a.zip,a.dataset,a.source_url,a.accession)
        elif a.command=="import-index":value={"rows":import_index(store,Path(a.file).read_bytes(),a.source_url)}
        elif a.command=="plan-history":
            plan_indexes(store,a.start_year,a.end_year);value=store.status()
        elif a.command=="parse-file":
            filing={"accession":a.accession,"form":a.form,"filing_date":a.filing_date,"accepted_at":a.accepted_at,"items":a.items}
            if a.contexts_only:
                from .inline_contexts import ingest
                value=ingest(store,Path(a.file).read_bytes(),a.source_url,filing)
            else:value=ingest_document(store,Path(a.file).read_bytes(),a.source_url,filing,a.verified_issuer,document_type=a.document_type,allow_ocr=a.ocr)
        else:
            client=Client(Path(a.db).parent/"network.sqlite",a.user_agent,a.rate,taxonomy_publishers=getattr(a,'taxonomy_publishers',False))
            if a.command=="catalog":
                if a.dataset in SNAPSHOTS:value=[{"url":SNAPSHOTS[a.dataset]}]
                else:
                    url=CATALOGS[a.dataset];r=client.get(url,max_bytes=4*1024*1024);value=catalog(r["body"],url)
            else:value=download(client,a.url,a.directory,a.max_bytes,int(a.min_free_gib*1024**3),a.refresh,a.restart_partial)
        print(json.dumps(value,ensure_ascii=False,indent=2))
        return 0
    finally:store.close()


if __name__=="__main__":sys.exit(main())
