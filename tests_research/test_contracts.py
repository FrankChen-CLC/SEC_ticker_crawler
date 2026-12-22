import tempfile
import unittest
from pathlib import Path
from sec_research.contracts import parse,history,links,canonical_document
from sec_research.pipeline import ingest_document,parse_document
from sec_research.store import Store

BASE='https://www.sec.gov/Archives/edgar/data/1/000000000125000001/main.htm'
TARGET='https://www.sec.gov/Archives/edgar/data/2/000000000224000002/ex101.htm'


class Contracts(unittest.TestCase):
    def parse(self,text):
        return parse(('<html><head><meta charset="utf-8"></head><body>'+text+'</body></html>').encode(),{'form':'8-K'},'1',BASE)

    def test_two_agreements_with_dates_are_references_not_merged_identity(self):
        rows=self.parse('<p>The Credit Agreement, dated as of January 2, 2024, and the Security Agreement, dated February 3, 2025, are separate.</p>')['observations']
        refs=[r for r in rows if r['kind']=='contract_reference']
        self.assertEqual([(r['data']['agreement_title_key'],r['data']['adjacent_date']) for r in refs],
                         [('credit agreement','2024-01-02'),('security agreement','2025-02-03')])
        self.assertTrue(all(not r['data']['contract_identity_confirmed'] for r in refs))

    def test_adjacent_amendment_date_not_assigned_as_base_effective_date(self):
        refs=[r for r in self.parse('<p>First Amendment to Credit Agreement, dated as of March 1, 2025.</p>')['observations'] if r['kind']=='contract_reference']
        self.assertTrue(refs[0]['data']['amendment_reference_nearby'])
        self.assertEqual(refs[0]['data']['date_role'],'adjacent_date_requires_role_review')
        self.assertNotIn('effective_date',refs[0]['data'])

    def test_ordinal_restatements_and_supplemental_titles_preserved(self):
        for title in ['Fourth Amended and Restated Credit Agreement','Twelfth Amended and Restated Credit Agreement','First Supplemental Indenture']:
            ref=next(r for r in self.parse('<p>'+title+', dated November 5, 2025.</p>')['observations'] if r['kind']=='contract_reference')
            self.assertEqual(ref['data']['agreement_title_raw'],title)

    def test_conditional_effectiveness_not_reported_effective(self):
        rows=self.parse('<p>Effectiveness of the First Amendment is conditioned upon issuing tangible equity units by December 31, 2025.</p>')['observations']
        revision=next(r for r in rows if r['kind']=='contract_revision_statement')
        self.assertEqual(revision['data']['effectiveness_status'],'conditional_effectiveness')
        self.assertIsNone(revision['data']['reported_effective_date'])

    def test_explicit_reported_effective_date_and_negation(self):
        for text,expected in [('The Amendment became effective on March 3, 2025.','2025-03-03'),
                              ('If the Amendment became effective on March 3, 2025, the parties would fund.',None),
                              ('The Amendment has not become effective on March 3, 2025.',None)]:
            row=next(r for r in self.parse('<p>'+text+'</p>')['observations'] if r['kind']=='contract_revision_statement')
            self.assertEqual(row['data']['reported_effective_date'],expected)

    def test_expected_future_copy_is_not_current_attachment(self):
        rows=self.parse('<p>The Amendment modifies the Credit Agreement, a copy of which is expected to be filed as an exhibit to the Company’s Annual Report on Form 20-F for the year ending December 31, 2025.</p>')['observations']
        row=next(r for r in rows if r['kind']=='contract_revision_statement')
        self.assertTrue(row['data']['future_copy_expected'])
        self.assertEqual(row['data']['expected_future_filing_form'],'20-F')
        self.assertFalse(any(r['kind']=='contract_document_reference' for r in rows))

    def test_single_large_block_cannot_overrun_observation_budget(self):
        result=self.parse('<p>'+('Credit Agreement; '*5001)+'</p>')
        self.assertEqual(len(result['observations']),5000)
        self.assertEqual(result['status'],'review')
        self.assertTrue(result['issues'])

    def test_current_previous_stepup_ratios_not_guessed_as_single_threshold(self):
        row=next(r for r in self.parse('<p>The Amendment increases the maximum leverage ratio to 3.75:1.00, with a step-up to 4.25:1.00, from prior ratios of 3.50:1.00 and 4.00:1.00.</p>')['observations'] if r['kind']=='contract_covenant_reference')
        self.assertEqual([r['numerator'] for r in row['data']['ratio_candidates']],['3.75','4.25','3.50','4.00'])
        self.assertTrue(row['data']['threshold_roles_not_normalized']);self.assertTrue(row['data']['compliance_not_inferred'])

    def test_exhibit_row_links_and_invalid_urls(self):
        body='<table><tr><td><a href="'+TARGET+'">10.1</a></td><td>Credit Agreement, incorporated herein by reference.</td></tr></table>'
        row=next(r for r in self.parse(body)['observations'] if r['kind']=='contract_document_reference')
        self.assertEqual(row['data']['target']['accession'],'0000000002-24-000002')
        self.assertTrue(row['data']['incorporation_by_reference_stated'])
        for href in ['https://evil.example/agreement.htm','javascript:alert(1)','https://www.sec.gov:bad/x','http://[broken']:
            self.assertFalse(any(r['kind']=='contract_document_reference' for r in self.parse('<p>Credit Agreement <a href="'+href+'">link</a></p>')['observations']))

    def test_canonical_sgml_child_and_unsafe_paths(self):
        uri=TARGET.rsplit('/',1)[0]+'/submission.txt#document=1&filename=ex101.htm'
        self.assertEqual(canonical_document(uri)['uri'],TARGET)
        for uri in [TARGET.replace('/ex101.htm','/../ex101.htm'),TARGET+'?download=1',TARGET+'#document=1&filename=..%2Fevil.htm']:
            self.assertIsNone(canonical_document(uri))

    def test_supporting_beneficial_attachment_is_not_early_returned_away(self):
        results=parse_document(b'<html><p>Registration Rights Agreement, dated January 2, 2024.</p></html>',
                              {'form':'SC 13D'},'EX-10.1','1',source_uri=BASE)
        self.assertTrue(any(r['parser']=='contracts' and r['observations'] for r in results))

    def setup_sources(self,store,target_date='2024-01-01T00:00:00Z'):
        filing={'accession':'0000000001-25-000001','form':'8-K','accepted_at':'2025-01-01T00:00:00Z'}
        target={'accession':'0000000002-24-000002','form':'8-K','accepted_at':target_date}
        body=('<html><p>Credit Agreement incorporated by reference: <a href="'+TARGET+'">Credit Agreement</a></p></html>').encode()
        ingest_document(store,body,BASE,filing,verified_issuer='1')
        ingest_document(store,b'<html><p>Credit Agreement, dated January 1, 2024.</p></html>',TARGET,target,verified_issuer='2')
        return target

    def test_exact_source_resolution_and_ambiguous_body_versions(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'db.sqlite');target=self.setup_sources(store)
            rows=links(store,'1')['rows'];self.assertEqual(rows[0]['resolution'],'resolved_document_reference')
            self.assertFalse(rows[0]['contract_identity_confirmed'])
            ingest_document(store,b'<html><p>Credit Agreement, changed version.</p></html>',TARGET,target,verified_issuer='2')
            self.assertEqual(links(store,'1')['rows'][0]['resolution'],'ambiguous_source_versions')
            self.assertEqual(len(links(store,'1')['rows'][0]['target_sources']),2)
            store.close()

    def test_targets_not_visible_at_query_time_and_missing_dates(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'db.sqlite');self.setup_sources(store,'2025-02-01T00:00:00Z')
            self.assertEqual(links(store,'1',as_of='2025-01-01T00:00:00Z')['rows'][0]['resolution'],'target_not_locally_available')
            self.assertEqual(history(store,'1',as_of='2024-12-31T23:59:59Z')['rows'],[])
            self.assertRaises(ValueError,history,store,'1',as_of='2025-01-01')
            page=history(store,'1',limit=1);self.assertTrue(page['has_more'])
            self.assertTrue(history(store,'1',after_id=page['next_after_id'])['rows'])
            store.close()

    def test_inventory_proves_envelope_payload_not_different_contract_version(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'db.sqlite');target=self.setup_sources(store)
            payload=b'<html><p>Credit Agreement, dated January 1, 2024.</p></html>'
            envelope=b'<DOCUMENT>\n<TYPE>EX-10.1\n<FILENAME>ex101.htm\n<TEXT>'+payload+b'</TEXT></DOCUMENT>'
            ingest_document(store,envelope,TARGET,target,verified_issuer='2')
            row=links(store,'1')['rows'][0]
            self.assertEqual(row['resolution'],'resolved_document_reference')
            self.assertEqual(len(row['source_envelopes']),1)
            self.assertEqual(len({s['sha256'] for s in row['target_sources']}),1)
            self.assertFalse(row['contract_identity_confirmed'])
            store.close()
