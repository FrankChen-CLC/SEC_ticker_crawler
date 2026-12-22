import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from sec_research.discovery import import_submissions
from sec_research.store import Store
from sec_research.space import LowSpace
from sec_research.market import import_legacy,audit


def profile(c,form='10-K',acc=None):
    return {'cik':c,'name':'Issuer '+str(c),'entityType':'operating','tickers':['T'+str(c)],'exchanges':['NYSE'],
       'filings':{'recent':{'accessionNumber':[acc or str(c).zfill(10)+'-26-000001'],'form':[form],
           'filingDate':['2026-01-01'],'acceptanceDateTime':['2026-01-01T21:00:00Z']},'files':[]}}


class MarketBulk(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.s=Store(self.root/'db.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def archive(self,objects):
        p=self.root/'submissions.zip'
        with zipfile.ZipFile(p,'w') as z:
            for name,obj in objects.items():z.writestr(name,json.dumps(obj))
        return p

    def test_bounded_import_resumes_and_only_full_selection_can_complete(self):
        p=self.archive({'CIK'+str(c).zfill(10)+'.json':profile(c,'40-F' if c==3 else '10-K') for c in [1,2,3]})
        first=import_submissions(self.s,p,max_members=1);self.assertFalse(first['selection_completed'])
        self.assertEqual(first['completed_members_total'],1);self.assertEqual(first['matched_members'],3)
        second=import_submissions(self.s,p,max_members=3);self.assertEqual(second['members'],2)
        self.assertTrue(second['selection_completed']);self.assertEqual(second['completed_members_total'],3)
        self.assertEqual(second['catalog_rows_completed_total'],3)
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM filings').fetchone()[0],3)
        self.assertEqual(json.loads(self.s.db.execute("SELECT details FROM coverage WHERE dataset='submissions'").fetchone()[0])['sample'],False)

    def test_malformed_member_rolls_back_only_it_and_failure_never_completes(self):
        bad=profile(2);bad['filings']['recent']['form'].append('8-K')
        p=self.archive({'CIK0000000001.json':profile(1),'CIK0000000002.json':bad,'CIK0000000003.json':profile(3)})
        r=import_submissions(self.s,p,commit_members=3)
        self.assertEqual(r['completed_members_total'],2);self.assertFalse(r['selection_completed'])
        self.assertEqual(len(r['failed_members']),1);self.assertIsNone(self.s.db.execute("SELECT 1 FROM entities WHERE cik='2'").fetchone())
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM bulk_checkpoints').fetchone()[0],2)

    def test_focused_coverage_does_not_overwrite_full_package_progress(self):
        p=self.archive({'CIK0000000001.json':profile(1),'CIK0000000002.json':profile(2)})
        full=import_submissions(self.s,p,max_members=1)
        focused=import_submissions(self.s,p,selected_ciks=['2'])
        self.assertNotEqual(full['coverage_scope'],focused['coverage_scope'])
        rows=[json.loads(r[0]) for r in self.s.db.execute("SELECT details FROM coverage WHERE dataset='submissions'")]
        self.assertEqual(len(rows),2)
        self.assertEqual(next(r for r in rows if not r['sample'])['completed_members_total'],1)
        self.assertTrue(next(r for r in rows if r['sample'])['selection_completed'])

    def test_form_conflict_is_quarantined_without_discarding_member(self):
        with self.s.db:self.s.filing({'accession':'0000000001-26-000001','form':'8-K'})
        p=self.archive({'CIK0000000001.json':profile(1)})
        r=import_submissions(self.s,p);self.assertTrue(r['selection_completed'])
        self.assertEqual(self.s.db.execute('SELECT form FROM filings').fetchone()[0],'8-K')
        self.assertIsNotNone(self.s.db.execute('SELECT 1 FROM entities').fetchone())
        self.assertEqual(r['catalog_form_conflicts_total'],1)
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM filing_catalog_form_claims').fetchone()[0],2)
        from sec_research.jobs import plan_filings
        self.assertEqual(plan_filings(self.s),0)

    def test_unknown_exchange_does_not_discard_profile(self):
        j=profile(1);j['exchanges']=[None];r=import_submissions(self.s,self.archive({'CIK0000000001.json':j}))
        self.assertTrue(r['selection_completed']);self.assertEqual(self.s.db.execute('SELECT exchange FROM securities').fetchone()[0],'')

    def test_catalog_keeps_unknown_and_retired_forms_without_planning_bodies(self):
        p=self.archive({'CIK0000000001.json':profile(1,'13F-HR'),'CIK0000000002.json':profile(2,'UNRECOGNIZED-FORM')})
        r=import_submissions(self.s,p);self.assertTrue(r['selection_completed'])
        self.assertEqual({r[0] for r in self.s.db.execute('SELECT form FROM filings')},{'13F-HR','UNRECOGNIZED-FORM'})
        from sec_research.jobs import plan_filings
        self.assertEqual(plan_filings(self.s),0)

    def test_form_batch_rejects_conflicting_records_without_partial_mutation(self):
        records=[{'accession':'0000000001-26-000001','form':'10-K'},{'accession':'0000000001-26-000001','form':'8-K'}]
        with self.assertRaises(ValueError):self.s.filings_many(records,'1')
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM filings').fetchone()[0],0)

    def test_upgrade_promotes_only_v1_members_with_all_original_forms(self):
        from sec_research.bulk import file_sha
        j=profile(2,'13F-HR')
        p=self.archive({'CIK0000000001.json':profile(1),'CIK0000000002.json':j})
        sha=file_sha(p)
        with self.s.db:
            self.s.entity(profile(1));self.s.filing({'accession':'0000000001-26-000001','form':'10-K'},'1')
            self.s.db.execute('INSERT INTO bulk_checkpoints VALUES(?,?,?,?,?)',(sha,'CIK0000000001.json','submissions-v1',1,'2026-01-01'))
            self.s.db.execute('INSERT INTO bulk_checkpoints VALUES(?,?,?,?,?)',(sha,'CIK0000000002.json','submissions-v1',0,'2026-01-01'))
        r=import_submissions(self.s,p);self.assertTrue(r['selection_completed']);self.assertEqual(r['promoted_complete_v1_members'],1)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM filings WHERE form='13F-HR'").fetchone()[0],1)

    def test_database_budget_stops_without_claiming_all_members(self):
        p=self.archive({'CIK0000000001.json':profile(1)})
        r=import_submissions(self.s,p,max_db_bytes=1);self.assertEqual(r['stopped_reason'],'database_budget')
        self.assertEqual(r['completed_members_total'],0);self.assertFalse(r['selection_completed'])

    def test_low_space_commits_completed_members_and_can_resume(self):
        p=self.archive({'CIK0000000001.json':profile(1),'CIK0000000002.json':profile(2)})
        with patch('sec_research.space.require_space',side_effect=[100,100,LowSpace('floor')]):
            r=import_submissions(self.s,p,commit_members=10)
        self.assertEqual(r['stopped_reason'],'free_space_floor');self.assertEqual(r['completed_members_total'],1)
        self.assertTrue(import_submissions(self.s,p)['selection_completed'])

    def test_cross_cik_history_reference_rolls_back_entity(self):
        obj=profile(1);obj['filings']['files']=[{'name':'CIK0000000002-submissions-001.json'}]
        p=self.archive({'CIK0000000001.json':obj});r=import_submissions(self.s,p)
        self.assertFalse(r['selection_completed']);self.assertIsNone(self.s.db.execute('SELECT 1 FROM entities').fetchone())
        self.assertIsNone(self.s.db.execute('SELECT 1 FROM jobs').fetchone())

    def test_legacy_candidates_never_overwrite_confirmed_identity(self):
        p=self.root/'legacy.csv';p.write_text('cik,ticker,first_seen,last_seen\n1,ABC,2008-01-01,2010-01-01\n2,ABC,2012-01-01,2015-01-01\n')
        r=import_legacy(self.s,p,'ticker_claims');self.assertEqual(r['rows'],2)
        self.assertTrue(import_legacy(self.s,p,'ticker_claims')['cached'])
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM securities').fetchone()[0],0)
        a=audit(self.s);self.assertEqual(a['legacy_candidates']['candidate_entities'],2)
        self.assertEqual(a['legacy_candidates']['ticker_ambiguities'][0]['candidate_ciks'],2)
        self.assertFalse(a['verified_complete_stock_universe'])

    def test_invalid_legacy_row_rolls_back_whole_source(self):
        p=self.root/'legacy.csv';p.write_text('cik,name\n1,Valid\ninvalid,Bad\n')
        with self.assertRaises(ValueError):import_legacy(self.s,p,'entity_claims')
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM legacy_identity_claims').fetchone()[0],0)
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM legacy_identity_sources').fetchone()[0],0)
