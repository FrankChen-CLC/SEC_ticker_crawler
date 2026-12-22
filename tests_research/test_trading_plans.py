import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from sec_research.store import Store
from sec_research.trading_plans import parse,reference
from sec_research.plan_bulk import ingest,history,backfill
from sec_research.plan_bulk_verify import verify

ACC='0000000009-26-000001'
URI='https://www.sec.gov/files/fixture_form345.zip'


def xml(flag='1',duplicate=False):
    return ('<ownershipDocument><issuer><issuerCik>1</issuerCik></issuer><aff10b5One>'+flag+'</aff10b5One>'
      '<reportingOwner><reportingOwnerId><rptOwnerCik>2</rptOwnerCik><rptOwnerName>Person</rptOwnerName></reportingOwnerId></reportingOwner>'
      '<nonDerivativeTable><nonDerivativeTransaction><transactionShares><value>10</value><footnoteId id="F1"/></transactionShares></nonDerivativeTransaction>'
      '<nonDerivativeTransaction><transactionShares><value>20</value></transactionShares></nonDerivativeTransaction></nonDerivativeTable>'
      '<footnotes><footnote id="F1">This transaction was pursuant to a Rule 10b5-1 plan adopted by the reporting person on May 5, 2026.</footnote>'+
      ('<footnote id="F1">Another 10b5-1 reference.</footnote>' if duplicate else '')+'</footnotes></ownershipDocument>').encode()


class TradingPlansTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name);self.store=Store(self.path/'db.sqlite')
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def package(self,flag='1',change=None):
        tables={
          'SUBMISSION.tsv':[['ACCESSION_NUMBER','ISSUERCIK','DOCUMENT_TYPE','AFF10B5ONE'],[[ACC,'1','4',flag]]],
          'REPORTINGOWNER.tsv':[['ACCESSION_NUMBER','RPTOWNERCIK','RPTOWNERNAME','RPTOWNER_RELATIONSHIP'],[[ACC,'2','Person','Officer']]],
          'FOOTNOTES.tsv':[['ACCESSION_NUMBER','FOOTNOTE_ID','FOOTNOTE_TXT'],[[ACC,'F1','Rule 10b5-1 plan adopted on May 5, 2026.'],[ACC,'F2','Weighted average sale price.']]],
          'NONDERIV_TRANS.tsv':[['ACCESSION_NUMBER','TRANS_DATE','TRANS_CODE','TRANS_SHARES','TRANS_SHARES_FN'],[[ACC,'01-JUL-2026','S','10','F1'],[ACC,'01-JUL-2026','A','20','F2']]],
          'DERIV_TRANS.tsv':[['ACCESSION_NUMBER','TRANS_DATE','TRANS_CODE'],[]]}
        if change:change(tables)
        p=self.path/'source.zip'
        with zipfile.ZipFile(p,'w') as z:
            for name,(columns,rows) in tables.items():z.writestr(name,'\t'.join(columns)+'\n'+''.join('\t'.join(v)+'\n' for v in rows))
        return p
    def test_xml_cover_flag_not_every_transaction(self):
        r=parse(xml(),{'form':'4'},'1');cover=r['observations'][0]
        self.assertTrue(cover['data']['flag']);self.assertTrue(cover['data']['flag_not_assigned_to_every_transaction'])
        note=r['observations'][1];self.assertEqual(len(note['data']['linked_transactions']),1)
        self.assertEqual(note['data']['action_date_references'][0]['date'],'2026-05-05')
    def test_duplicate_xml_note_does_not_create_links(self):
        r=parse(xml(duplicate=True),{'form':'4'});self.assertTrue(r['issues'])
        self.assertTrue(all(not row['data']['linked_transactions'] for row in r['observations'][1:]))
    def test_flag_absent_is_unknown_and_false_is_explicit(self):
        body=xml().replace(b'<aff10b5One>1</aff10b5One>',b'')
        self.assertIsNone(parse(body,{'form':'4'})['observations'][0]['data']['flag'])
        self.assertFalse(parse(xml('0'),{'form':'4'})['observations'][0]['data']['flag'])
    def test_narrative_negative_and_repurchase_not_person_plan(self):
        b=b'<html><p>None of our directors adopted or terminated a Rule 10b5-1 plan.</p><p>The share repurchase plan was adopted on May 5, 2026 under Rule 10b5-1.</p></html>'
        r=parse(b,{'form':'10-Q'},'1')['observations'];self.assertTrue(r[0]['data']['negative_scope_reported'])
        self.assertEqual(r[1]['data']['subject_scope'],'issuer_repurchase_reference')
    def test_plan_quantity_not_execution_quantity(self):
        r=reference('The 10b5-1 plan permits up to 12,000 shares.');self.assertEqual(r['quantity_candidates'][0]['value'],'12000')
        self.assertTrue(r['quantity_candidates'][0]['not_actual_execution_quantity'])
    def test_bulk_selection_and_source_roles(self):
        r=ingest(self.store,self.package(),URI);self.assertEqual(r['rows'],4)
        data=history(self.store,'1')['rows'];self.assertEqual(len(data),4);self.assertFalse(history(self.store,'9')['rows'])
        transactions=[x for x in data if x['member']=='NONDERIV_TRANS.tsv'];self.assertEqual(len(transactions),1)
        self.assertEqual(transactions[0]['data']['fields']['TRANS_SHARES'],'10');self.assertIsNone(transactions[0]['flag'])
    def test_old_package_flag_column_absent(self):
        def change(t):t['SUBMISSION.tsv'][0].pop();t['SUBMISSION.tsv'][1][0].pop()
        ingest(self.store,self.package(change=change),URI)
        cover=next(r for r in history(self.store,'1')['rows'] if r['member']=='SUBMISSION.tsv');self.assertIsNone(cover['flag'])
        self.assertTrue(cover['data']['flag_missing_is_not_false'])
    def test_independent_verifier_detects_identity_damage(self):
        p=self.package();r=ingest(self.store,p,URI);p.rename(self.path/(r['package_sha256']+'.zip'))
        self.assertTrue(verify(self.store,self.path)['all_imported_projections_source_matched'])
        with self.store.db:self.store.db.execute("UPDATE pb_rows SET issuer_cik='9' WHERE member='SUBMISSION.tsv'")
        self.assertFalse(verify(self.store,self.path)['all_imported_projections_source_matched'])
        with self.assertRaisesRegex(ValueError,'cache damaged'):ingest(self.store,self.path/(r['package_sha256']+'.zip'),URI)
    def test_duplicate_note_rolls_back_whole_package(self):
        def change(t):t['FOOTNOTES.tsv'][1].append(t['FOOTNOTES.tsv'][1][0])
        with self.assertRaisesRegex(ValueError,'Duplicate accession/footnote'):ingest(self.store,self.package(change=change),URI)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM pb_packages').fetchone()[0],0)
    def test_unpublished_rows_excluded_and_no_implicit_commit(self):
        ingest(self.store,self.package(),URI)
        with self.store.db:self.store.db.execute('DELETE FROM pb_available')
        self.assertFalse(history(self.store,'1',known_at='2099-01-01T00:00:00Z')['rows'])
        self.store.db.execute("UPDATE pb_rows SET issuer_cik='9'")
        with self.assertRaisesRegex(ValueError,'transaction'):history(self.store,'1')
        self.assertTrue(self.store.db.in_transaction);self.store.db.rollback()
    def test_unicode_nonbreaking_hyphen(self):
        p=self.package(change=lambda t:t['FOOTNOTES.tsv'][1][0].__setitem__(2,'Rule 10b5\u20111 plan adopted on May 5, 2026.'))
        r=ingest(self.store,p,URI);self.assertEqual(r['rows'],4)
    def test_xml_reference_budget_is_explicit_review(self):
        from unittest.mock import patch
        with patch('sec_research.trading_plans.MAX_REFERENCES',1):r=parse(xml(duplicate=True),{'form':'4'})
        self.assertEqual(r['status'],'review');self.assertTrue(any(i['category']=='TRADING_PLAN_REFERENCE_BUDGET' for i in r['issues']))
    def test_missing_xml_issuer_not_replaced_by_caller_or_accession(self):
        r=parse(xml().replace(b'<issuerCik>1</issuerCik>',b''),{'form':'4'},'9')
        self.assertEqual(r['status'],'review');self.assertIsNone(r['observations'][0]['issuer_cik'])
    def test_catalog_command_list_is_accepted(self):
        from unittest.mock import patch
        p=self.package();catalog=self.path/'catalog.json';catalog.write_text(json.dumps([{'url':URI}]))
        with patch('sec_research.plan_bulk.download',return_value={'artifact':p.name}):
            r=backfill(self.store,object(),catalog,self.path,0,1,30)
        self.assertEqual(r['next_index'],1);self.assertTrue(r['catalog_window_finished']);self.assertFalse(r['full_ownership_history_confirmed'])


if __name__=='__main__':unittest.main()
