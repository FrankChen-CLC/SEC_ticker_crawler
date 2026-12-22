import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch,MagicMock
from sec_research.refresh import Scheduler,load_configuration
from sec_research.refresh_adapters import handle,KINDS,_package
from sec_research.store import Store
from sec_research.http import DeferredRequest
from sec_research.discovery import import_submissions
from sec_research.bulk import import_tables


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.s=Scheduler(self.root/'refresh.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def config(self,**kw):return dict(project_root=str(self.root),db='data.sqlite',user_agent='Research test@example.com',interval_seconds=60,**kw)
    def test_failure_isolated_and_cooldown_persists_restart(self):
        self.s.register('a','test',self.config());self.s.register('b','test',self.config())
        def f(s,j):
            if j['name']=='a':raise DeferredRequest('SEC cooldown',1000)
            return {'state':'ok','checkpoint':{'n':1}}
        result=self.s.run_once(f,2,now=100);self.assertEqual([r['outcome'] for r in result],['deferred','ok'])
        self.s.close();self.s=Scheduler(self.root/'refresh.sqlite')
        a=self.s.db.execute("select next_at from refresh_branches where name='a'").fetchone()[0];self.assertGreaterEqual(a,1000)
        self.assertEqual(json.loads(self.s.db.execute("select checkpoint from refresh_branches where name='b'").fetchone()[0]),{'n':1})
    def test_expired_lease_and_stale_worker_cannot_overwrite(self):
        self.s.register('a','test',self.config());old=self.s.claim(100,lease_seconds=10);new=self.s.claim(111)
        self.assertEqual(self.s.finish(new,{'state':'ok','checkpoint':{'n':2}},111),'ok')
        self.assertEqual(self.s.finish(old,{'state':'ok','checkpoint':{'n':1}},112),'lease_lost')
        self.assertEqual(self.s.status()['branches'][0]['checkpoint'],{'n':2})
    def test_same_configuration_keeps_checkpoint_changed_one_revokes_lease(self):
        c=self.config();self.s.register('a','test',c);old=self.s.claim(100)
        self.s.save_checkpoint(old,{'n':1});self.s.register('a','test',c)
        self.assertEqual(self.s.status()['branches'][0]['checkpoint'],{'n':1})
        self.s.register('a','test',dict(c,max_jobs=2));self.assertEqual(self.s.finish(old,{'state':'ok'},101),'lease_lost')
    def test_backoff_uses_consecutive_failures_not_lifetime_attempts(self):
        self.s.register('a','test',self.config())
        self.s.run_once(lambda s,j:(_ for _ in ()).throw(ValueError('x')),now=100)
        self.assertEqual(self.s.status()['branches'][0]['next_at'],160)
        self.s.run_once(lambda s,j:(_ for _ in ()).throw(ValueError('x')),now=160)
        self.assertEqual(self.s.status()['branches'][0]['next_at'],280)
        self.s.run_once(lambda s,j:{'state':'progress'},now=280)
        self.s.run_once(lambda s,j:(_ for _ in ()).throw(ValueError('x')),now=285)
        self.assertEqual(self.s.status()['branches'][0]['next_at'],345)
    def test_removed_branches_disabled_and_unknown_adapter_rejected(self):
        p=self.root/'config.json';self.s.register('old','submissions',self.config())
        p.write_text(json.dumps({'project_root':str(self.root),'branches':[]}));load_configuration(self.s,p)
        self.assertFalse(self.s.status()['branches'][0]['enabled'])
        p.write_text(json.dumps({'project_root':str(self.root),'branches':[{'name':'x','kind':'missing','config':{}}]}))
        with self.assertRaisesRegex(ValueError,'adapter missing'):load_configuration(self.s,p)
    def profile(self,c):
        return {'cik':c,'name':'Issuer','tickers':[],'exchanges':[],'filings':{'recent':{'accessionNumber':[str(c).zfill(10)+'-26-000001'],'form':['10-K'],'filingDate':['2026-01-01']},'files':[]}}
    def test_unchanged_snapshot_member_reuses_prior_rows(self):
        a=self.root/'a.zip';b=self.root/'b.zip'
        with zipfile.ZipFile(a,'w') as z:z.writestr('CIK0000000001.json',json.dumps(self.profile(1)))
        with zipfile.ZipFile(b,'w') as z:
            z.writestr('CIK0000000001.json',json.dumps(self.profile(1)));z.writestr('CIK0000000002.json',json.dumps(self.profile(2)))
        store=Store(self.root/'market.sqlite')
        try:
            import_submissions(store,a);r=import_submissions(store,b)
            self.assertEqual(r['reused_unchanged_members'],1)
            self.assertEqual(store.db.execute("select count(*) from filing_entities where role='catalog_subject'").fetchone()[0],2)
            self.assertEqual(store.db.execute('select count(*) from submissions_member_receipts where reused_from_package is not null').fetchone()[0],1)
        finally:store.close()
    def test_offline_seed_checkpoint_without_user_or_network(self):
        a=self.root/'seed.zip'
        with zipfile.ZipFile(a,'w') as z:
            for c in [1,2]:z.writestr('CIK'+str(c).zfill(10)+'.json',json.dumps(self.profile(c)))
        self.s.register('submissions','submissions',self.config(seed_path=str(a),max_members=1))
        with patch('sec_research.refresh_adapters._client',side_effect=AssertionError('Unexpected network')):
            first=self.s.run_once(handle,now=100)[0];self.assertEqual(first['outcome'],'progress')
            second=self.s.run_once(handle,now=105)[0];self.assertEqual(second['outcome'],'progress')
        self.assertTrue(self.s.status()['branches'][0]['checkpoint']['seed_completed'])
    def test_zip_catalog_reorder_new_urls_do_not_lose_old_items(self):
        config=self.config(dataset='ftd',importer='ftd',directory='packages');self.s.register('ftd','catalog_zip',config)
        from sec_research.refresh_adapters import _discover
        j=self.s.claim(100);c=MagicMock();c.get.return_value={'body':b'<html><a href="https://www.sec.gov/a.zip">A</a><a href="https://www.sec.gov/b.zip">B</a></html>'}
        _discover(self.s,j,c);self.s.finish(j,{'state':'progress','checkpoint':{}},100)
        j=self.s.claim(105);c.get.return_value={'body':b'<html><a href="https://www.sec.gov/c.zip">C</a><a href="https://www.sec.gov/a.zip">A</a></html>'}
        _discover(self.s,j,c)
        self.assertEqual({r[0] for r in self.s.db.execute('select uri from refresh_items')},{'https://www.sec.gov/a.zip','https://www.sec.gov/b.zip','https://www.sec.gov/c.zip'})
    def test_broken_source_does_not_starve_other_packages(self):
        from sec_research.refresh_adapters import _zip_branch
        cfg=self.config(dataset='form_c',importer='form_c',directory='packages');self.s.register('c','catalog_zip',cfg);j=self.s.claim(100)
        j['checkpoint']={'catalog_next_at':10**12,'latest_urls':[]}
        with self.s.db:
            self.s.db.execute("insert into refresh_items(branch,uri) values('c','https://www.sec.gov/a.zip')")
            self.s.db.execute("insert into refresh_items(branch,uri) values('c','https://www.sec.gov/b.zip')")
        store=Store(self.root/'data.sqlite')
        try:
            with patch('sec_research.refresh_adapters._package',side_effect=ValueError('Malformed source')):
                report=_zip_branch(self.s,j,MagicMock(),store)
            self.assertEqual(report['state'],'review')
            self.assertEqual(self.s.db.execute("select stage from refresh_items where uri like '%a.zip'").fetchone()[0],'retry')
            row=self.s.db.execute("select uri from refresh_items where next_at<=? order by case when stage='importing' then 0 else 1 end,next_at,id limit 1",(10**10,)).fetchone()
            self.assertTrue(row[0].endswith('b.zip'))
        finally:store.close()
    def test_conditional_zip_check_shared_across_branches(self):
        directory=self.root/'packages'
        with patch('sec_research.refresh_adapters.download',return_value={'artifact':'x.zip','sha256':'x','cached':True,'not_modified':True}) as download:
            _package(self.s,object(),'https://www.sec.gov/a.zip',directory,refresh=True)
            _package(self.s,object(),'https://www.sec.gov/a.zip',directory,refresh=True)
        self.assertTrue(download.call_args_list[0].kwargs['refresh']);self.assertFalse(download.call_args_list[1].kwargs['refresh'])
    def test_unpinned_partial_restarted_without_touching_complete_cache(self):
        with patch('sec_research.refresh_adapters.download',side_effect=[ValueError('Partial download has no stable validator'),{'artifact':'x.zip','sha256':'x'}]) as download:
            _package(self.s,object(),'https://www.sec.gov/a.zip',self.root/'packages')
        self.assertTrue(download.call_args_list[1].kwargs['restart_partial'])
    def test_table_budget_resumes_without_early_full_receipt(self):
        p=self.root/'tables.zip'
        with zipfile.ZipFile(p,'w') as z:z.writestr('a.tsv','adsh\tvalue\n0000000001-26-000001\t1\n');z.writestr('b.tsv','adsh\tvalue\n0000000001-26-000001\t2\n')
        store=Store(self.root/'tables.sqlite')
        try:
            self.assertFalse(import_tables(store,p,'fixture',max_members=1)['complete'])
            self.assertTrue(import_tables(store,p,'fixture',max_members=1)['complete'])
            self.assertEqual(store.db.execute('select count(*) from bulk_rows').fetchone()[0],2)
        finally:store.close()
    def test_profile_covers_every_existing_adapter_kind(self):
        from sec_research.refresh_profile import default_profile
        profile=default_profile(self.root,'Research test@example.com')
        self.assertEqual({b['kind'] for b in profile['branches']},KINDS)
        self.assertNotIn('13F-HR',str(profile));self.assertNotIn('NPORT-P',str(profile))
    def test_all_catalog_zip_importers_execute_their_actual_interfaces(self):
        cases=[('ftd','ftd','sec_research.ftd.import_zip',{'state':'imported'}),
               ('form_c','form_c','sec_research.crowdfunding.ingest',{'rows':1}),
               ('insider_345','plan_bulk','sec_research.plan_bulk.ingest',{'rows':1}),
               ('form_d','tables','sec_research.refresh_adapters.import_tables',{'complete':True}),
               ('notes','taxonomy','sec_research.taxonomy_packages.import_package',{'complete':True})]
        for n,(dataset,mode,target,report) in enumerate(cases):
            self.s.register('source'+str(n),'catalog_zip',self.config(dataset=dataset,importer=mode,directory='packages'))
            j=self.s.claim();client=MagicMock();client.get.return_value={'body':b'<a href="https://www.sec.gov/a.zip">A</a>'}
            with patch('sec_research.refresh_adapters._client',return_value=client),patch('sec_research.refresh_adapters._package',return_value={'artifact':'source.zip','sha256':'0'*64}),patch(target,return_value=report) as importer:
                r=handle(self.s,j)
            self.assertTrue(r['report']['complete']);self.assertTrue(importer.called)
            self.s.finish(j,r)
    def test_companyfacts_offline_snapshot_uses_compact_importer(self):
        (self.root/'seed.zip').write_bytes(b'fixture')
        self.s.register('facts','companyfacts',self.config(seed_path=str(self.root/'seed.zip')));j=self.s.claim()
        with patch('sec_research.compact_facts.import_compact',return_value={'selection_completed':True}),patch('sec_research.refresh_adapters._client',side_effect=AssertionError('Unnecessary HTTP')):
            result=handle(self.s,j)
        self.assertEqual(result['state'],'progress')
    def test_nonzip_adapters_dispatch_and_ticker_fields(self):
        cases=[('enforcement_catalog',{'source_url':'https://www.sec.gov/releases','source_kind':'litigation_catalog'},'sec_research.enforcement.fetch',{'rows':1}),
               ('enforcement_pages',{},'sec_research.enforcement.catalog_backfill',{'discovered_pages_remaining':0}),
               ('filing_worker',{},'sec_research.jobs.run',[]),
               ('filing_planner',{},'sec_research.jobs.plan_filings',{'next_after_accession':None})]
        for n,(kind,extra,target,report) in enumerate(cases):
            self.s.register('adapter'+str(n),kind,self.config(**extra));j=self.s.claim()
            with patch('sec_research.refresh_adapters._client',return_value=MagicMock()),patch(target,return_value=report) as implementation:r=handle(self.s,j)
            self.assertTrue(implementation.called);self.s.finish(j,r)
        self.s.register('ticker','exchange_tickers',self.config(source_url='https://www.sec.gov/tickers'));j=self.s.claim();client=MagicMock()
        client.get.return_value={'body':json.dumps({'fields':['cik','name','ticker','exchange'],'data':[[1,'Issuer','ABC','NYSE']]}).encode()}
        with patch('sec_research.refresh_adapters._client',return_value=client):r=handle(self.s,j)
        self.assertEqual(r['report']['rows'],1)
    def test_taxonomy_and_enforcement_detail_work_items(self):
        from sec_research.enforcement import init as init_enforcement
        from sec_research.refresh_adapters import _enforcement_details,_taxonomy
        store=Store(self.root/'data.sqlite');init_enforcement(store)
        try:
            with store.db:
                sid=store.db.execute("INSERT INTO en_sources(uri,sha256,bytes,parser,source_kind,fetched_at,status,issues,row_count,structured_sha256) VALUES('https://www.sec.gov/catalog','x',1,'x','litigation_catalog','now','parsed','[]',1,'x')").lastrowid
                store.db.execute('INSERT INTO en_rows(source_id,kind,locator,data) VALUES(?,?,?,?)',(sid,'catalog_entry','/row',json.dumps({'links':[{'url':'https://www.sec.gov/release'}]})))
            self.s.register('details','enforcement_details',self.config());j=self.s.claim()
            with patch('sec_research.enforcement.fetch',return_value={'status':'parsed'}) as fetch:r=_enforcement_details(self.s,j,MagicMock(),store)
            self.assertEqual(r['state'],'progress');self.assertTrue(fetch.called);self.s.finish(j,r)
            self.s.register('xsd','taxonomy_documents',self.config(urls=['https://www.sec.gov/test.xsd']));j=self.s.claim()
            with patch('sec_research.taxonomy_documents.fetch',return_value={'state':'parsed'}) as fetch:r=_taxonomy(self.s,j,MagicMock(),store)
            self.assertTrue(fetch.called);self.s.finish(j,r)
            self.s.register('taxzip','taxonomy_packages',self.config(urls=['https://www.sec.gov/test.zip']));j=self.s.claim()
            with patch('sec_research.refresh_adapters._package',return_value={'artifact':'x.zip','sha256':'x'}),patch('sec_research.taxonomy_packages.import_package',return_value={'complete':True}) as importer,patch('sec_research.schema_components.import_package',return_value={'complete':True}):r=_taxonomy(self.s,j,MagicMock(),store)
            self.assertTrue(importer.called)
        finally:store.close()
    def test_quarterly_index_refreshes_current_quarter_after_history_queue(self):
        self.s.register('index','quarterly_indexes',self.config());j=self.s.claim();client=MagicMock()
        client.get.return_value={'body':b'CIK|Company Name|Form Type|Date Filed|Filename\n1|Issuer|10-K|2026-01-01|edgar/data/1/0000000001-26-000001.txt\n'}
        with patch('sec_research.refresh_adapters._client',return_value=client),patch('sec_research.discovery.plan_indexes'),patch('sec_research.jobs.run',return_value=[]):r=handle(self.s,j)
        self.assertEqual(r['report'][0]['current_quarter_rows'],1);self.assertIn('current_index_next_at',r['checkpoint'])


if __name__=='__main__':unittest.main()
