import json
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from sec_research.store import Store
from sec_research.compact_facts import install,import_compact
from sec_research.compact_verify import verify_source
from sec_research.bulk_catalog import BulkCatalogs
from sec_research.jobs import plan_filings,run

ACC='0000000001-24-000001'
FILING={'accession':ACC,'form':'10-K','filing_date':'2024-05-01'}


class NoHTTP:
    def __init__(self):self.calls=0
    def get(self,*args,**kwargs):self.calls+=1;raise AssertionError('Unexpected HTTP')


class BulkCatalog(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.meta=Store(self.root/'meta.sqlite');self.compact=Store(self.root/'compact.sqlite');install(self.compact)
        self.zip=self.root/'facts.zip'
        obj={'cik':1,'facts':{'us-gaap':{'Assets':{'label':'Assets','units':{'USD':[
          {'val':100,'accn':ACC,'end':'2024-03-31','filed':'2024-05-01','form':'10-K'}]}}}}}
        with zipfile.ZipFile(self.zip,'w') as z:z.writestr('CIK0000000001.json',json.dumps(obj))
        with self.meta.db:self.meta.filing(FILING,'1')
    def tearDown(self):self.meta.close();self.compact.close();self.tmp.cleanup()
    def load(self,verify=True):
        import_compact(self.compact,self.zip)
        if verify:verify_source(self.compact,self.zip)
    def plan(self,**kwargs):
        return plan_filings(self.meta,purpose=kwargs.pop('purpose','standard_entity_facts'),
            bulk_catalogs=[self.compact.path],return_report=True,**kwargs)

    def test_verified_cross_catalog_skips_only_exact_purpose_and_issuer(self):
        self.load()
        with BulkCatalogs(self.meta,[self.compact.path]) as catalogs:
            self.assertEqual(catalogs.lookup(ACC,'standard_entity_facts',['1'])['state'],'covered')
            for acc,purpose,scope in [(ACC,'note_facts',['1']),(ACC,'full_document',['1']),
                    (ACC,'standard_entity_facts',['2']),(ACC,'standard_entity_facts',['1','2']),
                    ('0000000001-24-000002','standard_entity_facts',['1'])]:
                self.assertEqual(catalogs.lookup(acc,purpose,scope)['state'],'missing')
        self.assertEqual(self.plan()['bulk_skipped'],1)
        self.assertEqual(self.plan(purpose='note_facts')['new_jobs'],1)

    def test_pending_or_failed_source_verification_defers_instead_of_fetching(self):
        self.load(False);r=self.plan();self.assertEqual(r['bulk_deferred'],1);self.assertEqual(r['new_jobs'],0)
        self.assertEqual(self.meta.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],0)
        verify_source(self.compact,self.zip)
        with self.compact.db:self.compact.db.execute("UPDATE cf_verifications SET state='needs_review'")
        self.assertEqual(self.plan()['bulk_deferred'],1)

    def test_artifact_change_invalidates_in_memory_integrity_cache(self):
        self.load();part=self.compact.db.execute('SELECT filename FROM cf_parts').fetchone()[0]
        with BulkCatalogs(self.meta,[self.compact.path]) as catalogs:
            self.assertEqual(catalogs.lookup(ACC,'standard_entity_facts',['1'])['state'],'covered')
            (self.root/'companyfacts_parts'/part).write_bytes(b'corrupt')
            self.assertEqual(catalogs.lookup(ACC,'standard_entity_facts',['1'])['state'],'bulk_local_repair')
        self.assertEqual(self.plan()['bulk_deferred'],1)

    def test_invalidated_receipt_still_requests_local_repair_not_http(self):
        self.load();part=self.compact.db.execute('SELECT filename FROM cf_parts').fetchone()[0]
        (self.root/'companyfacts_parts'/part).unlink();import_compact(self.compact,self.zip,max_storage_bytes=1)
        r=self.plan();self.assertEqual(r['bulk_deferred'],1);self.assertEqual(r['new_jobs'],0)

    def test_external_connection_is_read_only_and_dry_run_has_no_mutations(self):
        self.load();before=self.meta.db.total_changes;r=self.plan(dry_run=True)
        self.assertEqual(r['bulk_skipped'],1);self.assertEqual(self.meta.db.total_changes,before)
        with BulkCatalogs(self.meta,[self.compact.path]) as catalogs:
            with self.assertRaises(sqlite3.OperationalError):catalogs.sources[1][1].execute('DELETE FROM cf_members')

    def test_worker_rechecks_bulk_and_never_contacts_sec(self):
        self.assertEqual(self.plan()['new_jobs'],1)
        self.load(False);client=NoHTTP();first=run(self.meta,client)
        self.assertEqual(first[0]['state'],'waiting_for_bulk');self.assertEqual(client.calls,0)
        verify_source(self.compact,self.zip)
        future=time.time()+120
        with patch('sec_research.jobs.time.time',return_value=future):second=run(self.meta,client)
        self.assertEqual(second[0]['state'],'satisfied_by_bulk');self.assertEqual(client.calls,0)
        outcomes=[dict(r) for r in self.meta.db.execute('SELECT * FROM job_outcomes ORDER BY attempt')]
        self.assertEqual([r['state'] for r in outcomes],['waiting_for_bulk','satisfied_by_bulk'])
        receipt=json.loads(outcomes[-1]['result'])['bulk_checks'][0]['receipts'][0]
        self.assertEqual(len(receipt['artifact_sha256']),64)

    def test_coalesced_full_document_request_cannot_be_satisfied_by_facts(self):
        self.assertEqual(self.plan()['new_jobs'],1)
        self.assertEqual(self.plan(purpose='full_document')['coalesced_jobs'],1)
        self.load();client=NoHTTP();r=run(self.meta,client)
        self.assertEqual(client.calls,1);self.assertEqual(r[0]['state'],'retry')
        payload=json.loads(self.meta.db.execute('SELECT payload FROM jobs').fetchone()[0])
        self.assertEqual(set(payload['requested_purposes']),{'standard_entity_facts','full_document'})

    def test_completed_other_purpose_does_not_block_new_task(self):
        self.assertEqual(self.plan()['new_jobs'],1)
        with self.meta.db:self.meta.db.execute("UPDATE jobs SET state='satisfied_by_bulk'")
        self.assertEqual(self.plan(purpose='full_document')['new_jobs'],1)

    def test_bounded_preview_cursor_does_not_repeat_first_page(self):
        with self.meta.db:self.meta.filing({'accession':'0000000001-24-000002','form':'10-K'},'1')
        first=self.plan(max_filings=1,dry_run=True);self.assertEqual(first['next_after_accession'],ACC)
        second=self.plan(max_filings=1,dry_run=True,after_accession=first['next_after_accession'])
        self.assertEqual(second['examined_filings'],1);self.assertIsNone(second['next_after_accession'])
        self.assertEqual(self.meta.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],0)

    def test_missing_external_catalog_fails_before_queue_writes(self):
        with self.assertRaises(sqlite3.OperationalError):
            plan_filings(self.meta,bulk_catalogs=[self.root/'absent.sqlite'])
        self.assertEqual(self.meta.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],0)

    def test_expired_worker_cannot_overwrite_a_newer_lease(self):
        self.plan(purpose='full_document');store=self.meta
        class NewerWorkerDuringHTTP:
            def get(self,*args,**kwargs):
                with store.db:store.db.execute("UPDATE jobs SET attempts=attempts+1,state='running'")
                return {'body':b'<html><p>Annual report</p></html>'}
        r=run(self.meta,NewerWorkerDuringHTTP())
        self.assertEqual(r[0]['state'],'lease_lost')
        self.assertEqual(self.meta.db.execute('SELECT state FROM jobs').fetchone()[0],'running')
        self.assertEqual(self.meta.db.execute('SELECT state FROM job_outcomes').fetchone()[0],'lease_lost')
