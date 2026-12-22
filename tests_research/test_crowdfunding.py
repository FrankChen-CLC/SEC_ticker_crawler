import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from sec_research.store import Store
from sec_research.crowdfunding import TABLES,ingest,history,init
from sec_research.crowdfunding_verify import verify

ACC='0000000999-26-000001'
URL='https://www.sec.gov/files/example-form-c.zip'


class CrowdfundingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name);self.store=Store(self.path/'db.sqlite')
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def package(self,change=None):
        tables={name:[sorted(cols),[]] for name,cols in TABLES.items()}
        def add(name,**data):
            columns=tables[name][0]
            for k in data:
                if k not in columns:columns.append(k)
            tables[name][1].append(data)
        add('FORM_C_SUBMISSION.tsv',ACCESSION_NUMBER=ACC,SUBMISSION_TYPE='C/A',FILING_DATE='20260102',CIK='0000000123')
        add('FORM_C_ISSUER_INFORMATION.tsv',ACCESSION_NUMBER=ACC,NAMEOFISSUER='Foreign Name',COMMISSIONCIK='0000000999')
        add('FORM_C_DISCLOSURE.tsv',ACCESSION_NUMBER=ACC,OFFERINGAMOUNT='9007199254740993.0100',MAXIMUMOFFERINGAMOUNT='',PRICE='bad')
        add('FORM_C_COISSUER_INFORMATION.tsv',ACCESSION_NUMBER=ACC,ID='1',COISSUERCIK='0000000456')
        if change:change(tables)
        meta={'tables':[]};p=self.path/'source.zip'
        with zipfile.ZipFile(p,'w') as z:
            for name,(cols,rows) in tables.items():
                z.writestr('q/'+name,'\t'.join(cols)+'\n'+''.join('\t'.join(r.get(c,'') for c in cols)+'\n' for r in rows))
                # Exercise metadata column order and id case differences.
                meta['tables'].append({'url':name,'tableSchema':{'primaryKey':['ACCESSION_NUMBER','ID'] if 'ID' in cols else 'ACCESSION_NUMBER',
                    'columns':[{'name':c.lower() if c=='ID' else c} for c in reversed(cols)]}})
            z.writestr('q/cf_metadata.json',json.dumps(meta))
        return p
    def test_roles_exact_decimal_missing_and_amendment(self):
        ingest(self.store,self.package(),URL)
        r=history(self.store,'123')['records'][0]
        self.assertEqual(r['matched_role'],'issuer');self.assertIsNone(r['accepted_at'])
        d=next(o for o in r['observations'] if o['member'].endswith('DISCLOSURE.tsv'))
        self.assertEqual(d['normalized']['OFFERINGAMOUNT'],'9007199254740993.0100')
        self.assertIsNone(d['normalized']['MAXIMUMOFFERINGAMOUNT']);self.assertIsNone(d['normalized']['PRICE']);self.assertTrue(d['issues'])
        self.assertEqual(history(self.store,'999')['records'],[])
        self.assertEqual(history(self.store,'456')['records'][0]['matched_role'],'coissuer')
        s=next(o for o in r['observations'] if o['member'].endswith('SUBMISSION.tsv'))
        self.assertEqual(s['fields']['SUBMISSION_TYPE'],'C/A')
    def test_source_verifier_and_cached_corruption(self):
        p=self.package();report=ingest(self.store,p,URL)
        p.rename(self.path/(report['package_sha256']+'.zip'))
        self.assertTrue(verify(self.store,self.path)['all_imported_packages_source_matched'])
        with self.store.db:self.store.db.execute("UPDATE fc_rows SET issuer_cik='999' WHERE issuer_cik='123'")
        self.assertFalse(verify(self.store,self.path)['all_imported_packages_source_matched'])
        with self.assertRaisesRegex(ValueError,'issuer index mismatch'):ingest(self.store,self.path/(report['package_sha256']+'.zip'),URL)
    def test_cache_refuses_data_hash_damage(self):
        p=self.package();ingest(self.store,p,URL)
        with self.store.db:self.store.db.execute("UPDATE fc_rows SET data='{}' WHERE issuer_cik='123'")
        with self.assertRaisesRegex(ValueError,'fields/index mismatch'):ingest(self.store,p,URL)
    def test_duplicate_primary_key_rolls_back_whole_package(self):
        def change(t):t['FORM_C_SUBMISSION.tsv'][1]*=2
        with self.assertRaisesRegex(ValueError,'Duplicate metadata primary'):ingest(self.store,self.package(change),URL)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM fc_packages').fetchone()[0],0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM fc_rows').fetchone()[0],0)
    def test_orphan_rows_rejected(self):
        def change(t):t['FORM_C_DISCLOSURE.tsv'][1][0]['ACCESSION_NUMBER']='0000000999-26-000002'
        with self.assertRaisesRegex(ValueError,'without submission'):ingest(self.store,self.package(change),URL)
    def test_bad_row_width_rejected_without_truncation(self):
        def change(t):t['FORM_C_DISCLOSURE.tsv'][1][0]['OFFERINGAMOUNT']='1\t2'
        with self.assertRaisesRegex(ValueError,'Malformed'):ingest(self.store,self.package(change),URL)
    def test_known_at_normalizes_offset_and_no_implicit_commit(self):
        ingest(self.store,self.package(),URL)
        self.assertEqual(history(self.store,'123',known_at='2000-01-01T00:00:00Z')['records'],[])
        with self.store.db:self.store.db.execute("UPDATE fc_publications SET available_at='2026-01-02T00:00:00+00:00'")
        self.assertEqual(len(history(self.store,'123',known_at='2026-01-01T20:00:00-05:00')['records']),1)
        self.store.db.execute("UPDATE fc_packages SET imported_at='2026-01-01T00:00:00+00:00'")
        with self.assertRaisesRegex(ValueError,'transaction'):init(self.store)
        self.assertTrue(self.store.db.in_transaction);self.store.db.rollback()
    def test_source_hash_and_row_number_damage_detected(self):
        p=self.package();r=ingest(self.store,p,URL);p.rename(self.path/(r['package_sha256']+'.zip'))
        with self.store.db:self.store.db.execute('UPDATE fc_rows SET row_number=10 WHERE issuer_cik=?',('123',))
        self.assertFalse(verify(self.store,self.path)['all_imported_packages_source_matched'])
    def test_unpublished_commit_excluded_from_known_at(self):
        ingest(self.store,self.package(),URL)
        with self.store.db:self.store.db.execute('DELETE FROM fc_publications')
        self.assertEqual(history(self.store,'123',known_at='2099-01-01T00:00:00Z')['records'],[])
        self.assertIsNone(history(self.store,'123')['records'][0]['known_at'])
        ingest(self.store,self.path/'source.zip',URL)
        self.assertEqual(len(history(self.store,'123',known_at='2099-01-01T00:00:00Z')['records']),1)
    def test_unknown_coissuer_identity_kept_without_inference(self):
        def change(t):t['FORM_C_COISSUER_INFORMATION.tsv'][1][0]['COISSUERCIK']=''
        ingest(self.store,self.package(change),URL)
        rows=history(self.store,'123')['records'][0]['observations']
        co=next(r for r in rows if r['member'].endswith('COISSUER_INFORMATION.tsv'))
        self.assertEqual(co['fields']['COISSUERCIK'],'')
        self.assertEqual(history(self.store,'456')['records'],[])


if __name__=='__main__':unittest.main()
