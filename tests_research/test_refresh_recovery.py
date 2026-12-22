import json
import os
import signal
import tempfile
import time
import unittest
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import MagicMock,patch
from sec_research.refresh import Scheduler,loop,load_configuration
from sec_research.refresh_adapters import handle,_taxonomy
from sec_research.store import Store
from sec_research.jobs import claim,run


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.s=Scheduler(self.root/'refresh.sqlite');self.store=Store(self.root/'data.sqlite')
    def tearDown(self):self.store.close();self.s.close();self.tmp.cleanup()
    def config(self,**values):return dict(project_root=str(self.root),db='data.sqlite',user_agent='Research test@example.com',**values)
    def test_recent_history_cadence_survives_restart_and_isolates_job_kinds(self):
        today=datetime.now(timezone.utc).date().isoformat()
        with self.store.db:
            self.store.enqueue('index','master_index','https://www.sec.gov/index',{})
            for n in range(5):self.store.enqueue('recent'+str(n),'filing','https://www.sec.gov/new',{'filing_date':today})
            self.store.enqueue('old','filing','https://www.sec.gov/old',{'filing_date':'2000-01-01'})
        claimed=[]
        for n in range(4):
            claimed.append(claim(self.store,kinds=['filing'],recent_days=14)['key'])
            self.store.close();self.store=Store(self.root/'data.sqlite')
        self.assertEqual(claimed,['recent0','recent1','recent2','old'])
        self.assertEqual(self.store.db.execute("select state from jobs where key='index'").fetchone()[0],'pending')
    def test_missing_managed_snapshot_initializes_client_for_repair(self):
        self.s.register('facts','companyfacts',self.config());j=self.s.claim()
        j['checkpoint']={'artifact_path':str(self.root/'gone.zip'),'is_seed':False}
        (self.root/'replacement.zip').write_bytes(b'fixture');client=MagicMock()
        with patch('sec_research.refresh_adapters._client',return_value=client),patch('sec_research.refresh_adapters._package',return_value={'artifact':'replacement.zip','sha256':'a'}) as package,patch('sec_research.compact_facts.import_compact',return_value={'selection_completed':True}):
            j['config']['directory']=str(self.root);r=handle(self.s,j)
        self.assertIs(package.call_args.args[1],client);self.assertEqual(r['state'],'ok')
    def test_missing_seed_schedules_official_snapshot_without_touching_parent(self):
        self.s.register('facts','companyfacts',self.config(seed_path=str(self.root/'missing.zip')))
        with patch('sec_research.refresh_adapters._client',side_effect=AssertionError('First turn is offline')):
            r=self.s.run_once(handle,now=100)[0]
        self.assertEqual(r['outcome'],'review');self.assertTrue(r['result']['checkpoint']['seed_completed'])
        self.assertEqual(self.s.status()['branches'][0]['next_at'],105)
    def test_bad_hot_reload_keeps_running_last_valid_configuration(self):
        self.s.register('a','test',self.config())
        def reload():raise ValueError('broken edit')
        r=loop(self.s,lambda s,j:{'state':'ok'},max_cycles=1,before_cycle=reload)
        self.assertEqual(r['last_results'][0]['outcome'],'ok');self.assertEqual(self.s.status()['events'][0]['occurrences'],1)
    def test_invalid_later_branch_does_not_partially_replace_configuration(self):
        self.s.register('a','submissions',self.config());before=self.s.db.execute("select config_sha from refresh_branches where name='a'").fetchone()[0]
        p=self.root/'bad.json';p.write_text(json.dumps({'project_root':str(self.root),'branches':[
            {'name':'a','kind':'submissions','config':{'db':'changed.sqlite'}},{'name':'b','kind':'submissions','config':{}}]}))
        with self.assertRaises(ValueError):load_configuration(self.s,p)
        self.assertEqual(self.s.db.execute("select config_sha from refresh_branches where name='a'").fetchone()[0],before)
    def test_sigterm_finishes_current_branch_and_starts_no_more(self):
        for name in ['a','b']:self.s.register(name,'test',self.config())
        def handler(s,j):os.kill(os.getpid(),signal.SIGTERM);return {'state':'ok'}
        r=loop(self.s,handler,max_cycles=3,max_branches=2)
        self.assertTrue(r['stopped_by_signal']);self.assertEqual(len(r['last_results']),1)
        self.assertEqual(self.s.status()['branches'][1]['attempts'],0)
    def test_long_turn_renews_lease_and_stale_token_cannot_renew(self):
        self.s.register('a','test',self.config());j=self.s.claim(now=1,lease_seconds=1)
        with self.s.heartbeat(j,interval=.01):
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                row=self.s.db.execute("select lease_until from refresh_branches").fetchone()
                if row[0]>time.time():break
                time.sleep(.01)
            self.assertGreater(row[0],time.time())
        self.s.register('a','test',self.config(interval_seconds=20));self.assertIsNotNone(self.s.claim())
        self.assertEqual(self.s.db.execute('select outcome from refresh_runs where token=?',(j['token'],)).fetchone()[0],'configuration_replaced')
    def test_failed_taxonomy_member_yields_to_other_packages(self):
        self.s.register('tax','taxonomy_packages',self.config(urls=['https://xbrl.sec.gov/2026.zip','https://xbrl.sec.gov/2025.zip']));j=self.s.claim()
        with patch('sec_research.refresh_adapters._package',return_value={'artifact':'x.zip','sha256':'x'}),patch('sec_research.taxonomy_packages.import_package',return_value={'complete':False,'failed_documents':[{'member':'bad'}],'processed_documents':0}):
            r=_taxonomy(self.s,j,MagicMock(),self.store)
        self.assertEqual(r['state'],'review');self.assertTrue(r['report']['other_sources_continue'])
        self.assertEqual([r[0] for r in self.s.db.execute('select stage from refresh_items order by id')],['retry','pending'])
    def test_taxonomy_catalog_discovers_new_year_without_hardcoding_it(self):
        self.s.register('tax','taxonomy_packages',self.config(catalog_urls=['https://www.sec.gov/catalog']));j=self.s.claim();client=MagicMock()
        client.get.return_value={'body':b'<a href="https://xbrl.sec.gov/2028.zip">New</a><a href="https://xbrl.sec.gov/2028-draft.zip">Draft</a><a href="https://evil.invalid/x.zip">Foreign</a>'}
        with patch('sec_research.refresh_adapters._package',return_value={'artifact':'x.zip','sha256':'x'}),patch('sec_research.taxonomy_packages.import_package',return_value={'complete':False,'stopped_reason':'member_budget'}):
            _taxonomy(self.s,j,client,self.store)
        self.assertEqual([r[0] for r in self.s.db.execute('select uri from refresh_items')],['https://xbrl.sec.gov/2028.zip'])
    def test_not_applicable_parsers_do_not_turn_success_into_gap(self):
        with self.store.db:self.store.enqueue('x','filing','https://www.sec.gov/x',{'accession':'0000000001-26-000001','form':'10-K'})
        client=MagicMock();client.get.return_value={'body':b'fixture'}
        with patch('sec_research.jobs.ingest_document',return_value=[{'status':'parsed'},{'status':'not_applicable'}]):r=run(self.store,client)
        self.assertEqual(r[0]['state'],'done')
    def test_recent_zip_gets_priority_and_history_retains_a_turn(self):
        self.s.register('zip','catalog_zip',self.config(dataset='form_d',importer='tables'))
        with self.s.db:
            self.s.db.execute("update refresh_branches set checkpoint=?",(json.dumps({'catalog_next_at':10000,'latest_urls':['https://www.sec.gov/new.zip']}),))
            for uri in ['https://www.sec.gov/old.zip','https://www.sec.gov/new.zip']:
                self.s.db.execute('insert into refresh_items(branch,uri) values(?,?)',('zip',uri))
        results=[]
        for n in range(4):
            with patch('sec_research.refresh_adapters.time.time',return_value=100+n*6),patch('sec_research.refresh_adapters._client',return_value=MagicMock()),patch('sec_research.refresh_adapters._package',return_value={'artifact':'x.zip','sha256':'x'}),patch('sec_research.refresh_adapters.import_tables',return_value={'complete':False}):
                r=self.s.run_once(handle,now=100+n*6)[0]
            results.append(r['result']['report']['uri'])
        self.assertEqual(results,['https://www.sec.gov/new.zip']*3+['https://www.sec.gov/old.zip'])
    def test_service_definition_is_self_contained_and_not_installed(self):
        import plistlib
        from sec_research.refresh_service import generate
        (self.root/'config.json').write_text('{}')
        r=generate(self.root,'config.json','runtime/state.sqlite','runtime/service.plist')
        self.assertFalse(r['installed']);self.assertFalse(r['started'])
        with (self.root/'runtime/service.plist').open('rb') as f:d=plistlib.load(f)
        self.assertTrue(d['KeepAlive']);self.assertEqual(d['WorkingDirectory'],str(self.root.resolve()))
        self.assertIn(str((self.root/'config.json').resolve()),d['ProgramArguments'])
        with self.assertRaises(ValueError):generate(self.root,'config.json','runtime/state.sqlite','runtime/service.plist')
    def test_index_form_conflict_keeps_claims_and_does_not_stop_refresh(self):
        from sec_research.discovery import import_index
        acc='0000000001-26-000001'
        with self.store.db:self.store.filing({'accession':acc,'form':'4'},'1')
        body=b'CIK|Company Name|Form Type|Date Filed|Filename\n1|Issuer|4/A|2026-01-01|edgar/data/1/0000000001-26-000001.txt\n2|Other|20-F|2026-01-02|edgar/data/2/0000000002-26-000001.txt\n'
        self.assertEqual(import_index(self.store,body,'https://www.sec.gov/master.gz'),2)
        self.assertEqual(self.store.db.execute('select count(*) from filing_catalog_conflicts').fetchone()[0],1)
        self.assertEqual({r[0] for r in self.store.db.execute('select form from filing_catalog_form_claims')},{'4','4/A'})
        self.assertEqual(self.store.db.execute("select count(*) from filing_entities where role='index_filer'").fetchone()[0],2)
        self.assertEqual(self.store.db.execute("select form from filings where accession=?",(acc,)).fetchone()[0],'4')
    def test_due_branch_filter_preserves_other_branches_and_backoff(self):
        for name in ['a','b']:self.s.register(name,'test',self.config())
        r=self.s.run_once(lambda s,j:{'state':'ok','delay_seconds':60},names=['b'],now=100)
        self.assertEqual(r[0]['branch'],'b');self.assertEqual(self.s.status()['branches'][0]['attempts'],0)
        self.assertEqual(self.s.run_once(lambda s,j:{'state':'ok'},names=['b'],now=101),[])
        with self.assertRaisesRegex(ValueError,'Unknown'):self.s.run_once(None,names=['missing'])
    def test_newest_zip_precedes_previous_quarter_even_with_larger_item_id(self):
        self.s.register('zip','catalog_zip',self.config(dataset='form_d',importer='tables'))
        with self.s.db:
            self.s.db.execute("update refresh_branches set checkpoint=?",(json.dumps({'catalog_next_at':10000,'latest_urls':['https://www.sec.gov/q3.zip','https://www.sec.gov/q2.zip']}),))
            for uri in ['https://www.sec.gov/q2.zip','https://www.sec.gov/q3.zip']:self.s.db.execute('insert into refresh_items(branch,uri) values(?,?)',('zip',uri))
        with patch('sec_research.refresh_adapters.time.time',return_value=100),patch('sec_research.refresh_adapters._client',return_value=MagicMock()),patch('sec_research.refresh_adapters._package',return_value={'artifact':'x.zip','sha256':'x'}),patch('sec_research.refresh_adapters.import_tables',return_value={'complete':False}):
            r=self.s.run_once(handle,now=100)[0]
        self.assertEqual(r['result']['report']['uri'],'https://www.sec.gov/q3.zip')
    def test_corrupt_partial_restarts_once_instead_of_repeating_bad_range(self):
        from sec_research.refresh_adapters import _package
        for error in ['Invalid Range completion response','ZIP CRC failed: member','Official response was not complete ZIP']:
            with patch('sec_research.refresh_adapters.download',side_effect=[ValueError(error),{'cached':False,'artifact':'good.zip'}]) as download:
                _package(self.s,MagicMock(),'https://www.sec.gov/repair.zip',self.root)
            self.assertEqual(download.call_count,2);self.assertTrue(download.call_args.kwargs['restart_partial'])
    def test_corrupt_cache_metadata_is_quarantined_without_deleting_artifacts(self):
        from sec_research.refresh_adapters import _package
        from sec_research.common import digest
        uri='https://www.sec.gov/repair.zip';key=digest(uri.encode())
        (self.root/(key+'.json')).write_text('{');(self.root/'previous.zip').write_bytes(b'keep')
        with patch('sec_research.refresh_adapters.download',side_effect=[json.JSONDecodeError('bad','{',1),{'cached':False,'artifact':'good.zip'}]) as download:
            _package(self.s,MagicMock(),uri,self.root)
        self.assertTrue(download.call_args.kwargs['restart_partial']);self.assertEqual((self.root/'previous.zip').read_bytes(),b'keep')
        self.assertEqual(len(list(self.root.glob(key+'.json.quarantine-*'))),1)
