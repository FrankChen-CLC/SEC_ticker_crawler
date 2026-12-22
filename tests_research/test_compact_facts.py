import json
import tempfile
import unittest
import zipfile
import fcntl
from pathlib import Path
from unittest.mock import patch
from sec_research.compact_facts import import_compact,query,flatten,status
from sec_research.compact_verify import verify_source
from sec_research.store import Store


RAW='''{"cik":1,"entityName":"Foreign & US-compatible issuer","facts":{"us-gaap":{"Revenue":{"label":"Revenue","description":"Reported revenue", "units":{"USD":[
{"val":9007199254740993.1234567,"accn":"0000000001-24-000001","start":"2024-01-01","end":"2024-03-31","filed":"2024-05-01","form":"10-Q","fy":2024,"fp":"Q1"},
{"val":0,"accn":"0000000001-24-000002","start":"2024-01-01","end":"2024-03-31","filed":"2024-05-02","form":"10-Q/A","fy":2024,"fp":"Q1"}],
"CAD/shares":[{"val":0.0000001,"accn":"0000000001-24-000001","end":"2024-03-31","filed":"2024-05-01","form":"40-F"}]}}}}}'''


class CompactFacts(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.s=Store(self.root/'compact.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def archive(self,name='facts.zip',members=None):
        p=self.root/name
        with zipfile.ZipFile(p,'w') as z:
            for key,value in (members or {'CIK0000000001.json':RAW}).items():z.writestr(key,value)
        return p

    def test_exact_decimals_zero_versions_currencies_and_pointer(self):
        r=import_compact(self.s,self.archive());self.assertTrue(r['selection_completed']);self.assertEqual(r['facts'],3)
        data=query(self.s,'1')['rows'];self.assertEqual({x['value'] for x in data},{'9007199254740993.1234567','0','0.0000001'})
        self.assertEqual({x['form'] for x in data},{'10-Q','10-Q/A','40-F'})
        self.assertEqual({x['unit'] for x in data},{'USD','CAD/shares'})
        self.assertTrue(any('CAD~1shares' in x['locator'] for x in data))
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM observations').fetchone()[0],0)
        self.assertEqual(list((self.root/'companyfacts_parts').glob('*.json')),[])

    def test_checkpoint_resume_and_shared_source_reuse(self):
        p=self.archive();first=import_compact(self.s,p);self.assertEqual(first['members'],1)
        self.assertEqual(import_compact(self.s,p)['members'],0)
        second=self.archive('second.zip',{'CIK0000000001.json':RAW,'CIK0000000002.json':'{}'})
        r=import_compact(self.s,second);self.assertEqual(r['reused_parts'],1)
        self.assertEqual(status(self.s)['parts'],1)
        with self.assertRaises(ValueError):query(self.s,'1')
        self.assertEqual(len(query(self.s,'1',package_sha256=r['package_sha256'])['rows']),3)

    def test_corrupt_or_missing_part_is_repaired_without_duplicate_rows(self):
        p=self.archive();import_compact(self.s,p)
        part=self.s.db.execute('SELECT filename FROM cf_parts').fetchone()[0];file=self.root/'companyfacts_parts'/part
        file.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):query(self.s,'1')
        r=import_compact(self.s,p);self.assertEqual(r['repaired_parts'],1);self.assertTrue(r['selection_completed'])
        self.assertEqual(len(query(self.s,'1')['rows']),3)
        file=self.root/'companyfacts_parts'/self.s.db.execute('SELECT filename FROM cf_parts').fetchone()[0];file.unlink()
        self.assertEqual(import_compact(self.s,p)['repaired_parts'],1)

    def test_budget_does_not_leave_uncommitted_part_or_false_checkpoint(self):
        r=import_compact(self.s,self.archive(),max_storage_bytes=1)
        self.assertEqual(r['stopped_reason'],'artifact_budget');self.assertFalse(r['selection_completed'])
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM cf_members').fetchone()[0],0)
        self.assertEqual(list((self.root/'companyfacts_parts').glob('*.parquet')),[])
        self.assertEqual(list((self.root/'companyfacts_parts').glob('.pending-*')),[])

    def test_invalid_numeric_and_dates_are_not_zero_or_available(self):
        body=RAW.replace('9007199254740993.1234567','null').replace('2024-03-31','invalid',1)
        r=import_compact(self.s,self.archive(members={'CIK0000000001.json':body}))
        self.assertEqual(r['issue_rows_total'],1)
        row=next(x for x in query(self.s,'1')['rows'] if x['value'] is None)
        self.assertEqual(row['value_state'],'missing_or_invalid_numeric');self.assertIn('missing_or_invalid_end',row['row_issues'])
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM structured_availability').fetchone()[0],0)

    def test_empty_object_is_unavailable_and_null_is_schema_failure(self):
        p=self.archive(members={'CIK0000000001.json':'{}','CIK0000000002.json':'null'})
        r=import_compact(self.s,p);self.assertFalse(r['selection_completed']);self.assertEqual(r['unavailable_members_total'],1)
        self.assertEqual(r['failed_members'][0]['member'],'CIK0000000002.json')
        self.assertFalse(query(self.s,'1')['rows'])

    def test_asof_requires_actual_acceptance_and_known_at_uses_import_time(self):
        import_compact(self.s,self.archive());metadata=Store(self.root/'metadata.sqlite')
        with metadata.db:
            metadata.filing({'accession':'0000000001-24-000001','form':'10-Q','accepted_at':'2024-05-01T21:00:00Z'})
            metadata.filing({'accession':'0000000001-24-000002','form':'10-Q/A','accepted_at':None})
        with self.assertRaises(ValueError):query(self.s,'1',as_of='2024-05-01T21:00:00Z')
        visible=query(self.s,'1',as_of='2024-05-01T21:00:00Z',metadata_db=metadata.path)
        self.assertEqual(len(visible['rows']),2);self.assertTrue(all(x['accession']=='0000000001-24-000001' for x in visible['rows']))
        self.assertFalse(query(self.s,'1',known_at='1900-01-01T00:00:00Z')['rows']);metadata.close()

    def test_failure_before_publication_has_no_checkpoint_and_can_resume(self):
        p=self.archive()
        with patch('sec_research.compact_facts._publish',side_effect=ValueError('write failure')):
            r=import_compact(self.s,p)
        self.assertEqual(len(r['failed_members']),1);self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM cf_members').fetchone()[0],0)
        self.assertTrue(import_compact(self.s,p)['selection_completed'])

    def test_member_budget_resumes_empty_and_nonempty_members(self):
        p=self.archive(members={'CIK0000000001.json':RAW,'CIK0000000002.json':'{}'})
        r=import_compact(self.s,p,max_members=1);self.assertFalse(r['selection_completed']);self.assertEqual(r['completed_members_total'],1)
        r=import_compact(self.s,p,max_members=1);self.assertTrue(r['selection_completed']);self.assertEqual(r['completed_members_total'],2)

    def test_wrong_cik_and_nonfinite_json_never_generate_parts(self):
        for text in [RAW.replace('"cik":1','"cik":2'),RAW.replace('9007199254740993.1234567','NaN')]:
            with self.assertRaises(ValueError):flatten(text.encode(),'1')

    def test_invalidated_part_receipt_is_not_reused_when_budget_blocks_repair(self):
        p=self.archive();import_compact(self.s,p)
        part=self.root/'companyfacts_parts'/self.s.db.execute('SELECT filename FROM cf_parts').fetchone()[0];part.unlink()
        r=import_compact(self.s,p,max_storage_bytes=1);self.assertFalse(r['selection_completed'])
        self.assertEqual(r['invalid_members_total'],1)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM structured_availability WHERE state='available'").fetchone()[0],0)

    def test_independent_source_verification_and_resume(self):
        p=self.archive();import_compact(self.s,p)
        r=verify_source(self.s,p);self.assertTrue(r['complete_selection_verified']);self.assertEqual(r['checked_rows'],3)
        r=verify_source(self.s,p);self.assertEqual(r['cached_members'],1)
        self.assertEqual(r['cached_rows'],3);self.assertEqual(r['source_rows_compared_total'],3)
        self.assertTrue(r['complete_selection_compared']);self.assertTrue(r['complete_selection_source_matched'])

    def test_verifier_does_not_claim_pending_or_corrupt_source_complete(self):
        p=self.archive(members={'CIK0000000001.json':RAW,'CIK0000000002.json':'{}'});import_compact(self.s,p,max_members=1)
        r=verify_source(self.s,p);self.assertFalse(r['complete_selection_verified']);self.assertEqual(r['pending_members'],1)
        part=self.root/'companyfacts_parts'/self.s.db.execute('SELECT filename FROM cf_parts').fetchone()[0];part.write_bytes(b'broken')
        r=verify_source(self.s,p);self.assertFalse(r['complete_selection_verified']);self.assertTrue(r['failed_members'])
        self.assertFalse(r['complete_selection_compared'])

    def test_verifier_leaves_source_anomalies_for_review(self):
        p=self.archive(members={'CIK0000000001.json':RAW.replace('9007199254740993.1234567','null')});import_compact(self.s,p)
        r=verify_source(self.s,p);self.assertFalse(r['complete_selection_verified']);self.assertTrue(r['failed_members'])

    def test_missing_payload_cik_is_distinct_from_contradicting_cik(self):
        p=self.archive(members={'CIK0000000001.json':RAW.replace('"cik":1,','')});r=import_compact(self.s,p)
        self.assertTrue(r['selection_completed']);self.assertEqual(r['issue_rows_total'],3)
        rows=query(self.s,'1')['rows'];self.assertEqual(len(rows),3)
        self.assertTrue(all(r['issuer_identity_basis']=='source_filename_only_requires_review' for r in rows))
        self.assertTrue(all(r['cik'] is None and r['catalog_cik']=='1' for r in rows))
        self.assertTrue(all('issuer_cik_absent_in_payload' in r['row_issues'] for r in rows))
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM structured_availability').fetchone()[0],0)
        proof=verify_source(self.s,p)
        self.assertTrue(proof['complete_selection_compared']);self.assertTrue(proof['complete_selection_source_matched'])
        self.assertFalse(proof['complete_selection_verified']);self.assertEqual(proof['review_members'],1)
        self.assertEqual(proof['source_rows_compared_total'],3)

    def test_same_root_import_lock_prevents_concurrent_writers(self):
        from sec_research.compact_facts import install
        root=install(self.s);p=self.archive()
        with (root/'.import.lock').open('a+b') as lock:
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(RuntimeError):import_compact(self.s,p)
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM cf_members').fetchone()[0],0)

    def test_checkpoint_counts_are_revalidated_against_artifact(self):
        p=self.archive();import_compact(self.s,p)
        with self.s.db:self.s.db.execute('UPDATE cf_members SET rows=999')
        self.assertEqual(import_compact(self.s,p)['members'],1)
        self.assertEqual(self.s.db.execute('SELECT rows FROM cf_members').fetchone()[0],3)

    def test_verification_member_budget_does_not_count_cached_receipts(self):
        second=RAW.replace('"cik":1','"cik":2')
        p=self.archive(members={'CIK0000000001.json':RAW,'CIK0000000002.json':second});import_compact(self.s,p)
        first=verify_source(self.s,p,max_members=1);self.assertFalse(first['complete_selection_verified'])
        second=verify_source(self.s,p,max_members=1);self.assertTrue(second['complete_selection_verified']);self.assertEqual(second['cached_members'],1)

    def test_selected_import_and_verification_keep_full_snapshot_coverage(self):
        p=self.archive(members={'CIK0000000001.json':RAW,'CIK0000000002.json':RAW.replace('"cik":1','"cik":2')})
        full=import_compact(self.s,p);verify_source(self.s,p)
        selected=import_compact(self.s,p,selected_ciks=['1']);verify_source(self.s,p,selected_ciks=['1'])
        self.assertNotEqual(full['coverage_scope'],selected['coverage_scope'])
        for dataset in ['companyfacts_compact','companyfacts_compact_verification']:
            rows=[json.loads(r[0]) for r in self.s.db.execute('SELECT details FROM coverage WHERE dataset=?',(dataset,))]
            self.assertEqual(len(rows),2)
            self.assertEqual(next(r for r in rows if not r['sample'])['matched_members'],2)
            self.assertEqual(next(r for r in rows if r['sample'])['matched_members'],1)

    def test_identical_missing_cik_payloads_do_not_share_an_invented_issuer(self):
        missing=RAW.replace('"cik":1,','');p=self.archive(members={'CIK0000000001.json':missing,'CIK0000000002.json':missing})
        r=import_compact(self.s,p);self.assertEqual(r['reused_parts'],1)
        for c in ['1','2']:
            rows=query(self.s,c)['rows'];self.assertEqual(len(rows),3)
            self.assertTrue(all(row['cik'] is None and row['catalog_cik']==c for row in rows))

    def test_empty_facts_are_not_zero_and_do_not_rebuild_forever(self):
        p=self.archive(members={'CIK0000000001.json':'{"entityName":"Unknown issuer","facts":{}}'})
        first=import_compact(self.s,p);self.assertEqual(first['facts'],0);self.assertTrue(first['selection_completed'])
        self.assertEqual(import_compact(self.s,p)['members'],0);self.assertFalse(query(self.s,'1')['rows'])

    def test_old_provisional_filename_binding_is_rebuilt_as_null(self):
        from sec_research.compact_facts import _publish,PARSER
        import pyarrow.parquet as pq
        p=self.archive(members={'CIK0000000001.json':RAW.replace('"cik":1,','')});import_compact(self.s,p)
        part=dict(self.s.db.execute('SELECT * FROM cf_parts').fetchone());root=self.root/'companyfacts_parts'
        cols=pq.read_table(root/part['filename']).to_pydict();cols['cik']=['1']*len(cols['cik'])
        legacy=_publish(root,cols,part['source_sha256'],part['issue_rows'],1024**2)
        with self.s.db:self.s.db.execute('UPDATE cf_parts SET filename=?,sha256=?,bytes=?',
                                        (legacy['filename'],legacy['sha256'],legacy['bytes']))
        (root/part['filename']).unlink()
        with self.assertRaises(ValueError):query(self.s,'1')
        self.assertEqual(import_compact(self.s,p)['repaired_parts'],1)
        self.assertTrue(all(r['cik'] is None for r in query(self.s,'1')['rows']))
