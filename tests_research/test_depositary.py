import tempfile
import unittest
from pathlib import Path
from sec_research.depositary import parse,history
from sec_research.discovery import relevant
from sec_research.submission_identity import inspect
from sec_research.pipeline import ingest_document
from sec_research.store import Store
from sec_research.financing import parse_financing


class Depositary(unittest.TestCase):
    def parse(self,text):
        return parse(('<html><head><meta charset="utf-8"></head><body><p>'+text+'</p></body></html>').encode(),{'form':'6-K'},'1')

    def ratios(self,text):return [r for r in self.parse(text)['observations'] if r['kind']=='depositary_ratio']

    def test_each_ads_represents_words_digits_and_share_class(self):
        row=self.ratios('Each American Depositary Share (“ADS”) represents four (4) Class A ordinary shares, par value US$0.01 per share.')[0]
        self.assertEqual(row['value'],'4');self.assertEqual(row['unit'],'underlying_shares_per_ADS')
        self.assertEqual(row['data']['underlying_security_title_raw'],'Class A ordinary shares')
        self.assertFalse(row['data']['auto_conversion_applied'])

    def test_fraction_exact_and_nonterminating_not_rounded(self):
        rows=self.ratios('Each ADS represents one-eighth (1/8th) of one (1) ordinary share. Each ADS represents one-third of one ordinary share.')
        self.assertEqual(len(rows),2);self.assertEqual(rows[0]['value'],'0.125')
        self.assertEqual(rows[1]['data']['ratio'],{'numerator':'1','denominator':'3','decimal':None})
        self.assertIsNone(rows[1]['value'])

    def test_multiple_ads_basis_and_adr_not_silently_equated_to_ads(self):
        row=self.ratios('Two (2) ADSs represent three (3) ordinary shares.')[0]
        self.assertEqual(row['data']['ratio']['decimal'],'1.5')
        row=self.ratios('Each ADR represents five ordinary shares.')[0]
        self.assertEqual(row['unit'],'underlying_shares_per_ADR');self.assertEqual(row['data']['depositary_unit'],'ADR')

    def test_words_digit_disagreement_retained_as_issue(self):
        p=self.parse('Each ADS represents four (5) ordinary shares.')
        self.assertTrue(p['issues']);self.assertFalse(p['observations'])
        p=self.parse('Each ADS represents one-eight (1/8) of one ordinary share.')
        self.assertEqual(p['observations'][0]['value'],'0.125');self.assertEqual(p['status'],'review')

    def test_realistic_change_old_new_effective_date_and_factor(self):
        text='Effective April 11, 2025, we changed the ratio from one ADS representing one ordinary share to one ADS representing twenty (20) ordinary shares.'
        p=self.parse(text);ratios=[r for r in p['observations'] if r['kind']=='depositary_ratio'];event=next(r for r in p['observations'] if r['kind']=='depositary_ratio_change')
        self.assertEqual([r['data']['ratio_role'] for r in ratios],['old','new'])
        self.assertEqual(event['event_date'],'2025-04-11');self.assertEqual(event['data']['ratio_change_factor']['decimal'],'20')

    def test_expected_or_approximate_date_is_not_exact_actual_event(self):
        for text,precision in [
          ('On March 17, 2026, the Company announced a change from one ADS representing 2,000 ordinary shares to one ADS representing 80,000 ordinary shares. The change is expected to be effective on or after March 31, 2026.','on_or_after'),
          ('Effective on or about August 29, 2025, we changed the ratio from one ADS to 240 Class A ordinary shares to one ADS representing 4,800 Class A ordinary shares.','on_or_about')]:
            event=next(r for r in self.parse(text)['observations'] if r['kind']=='depositary_ratio_change')
            self.assertIsNone(event['event_date']);self.assertEqual(event['data']['effective_date_precision'],precision)

    def test_two_historical_changes_do_not_reuse_first_date(self):
        text='We effected an ADS ratio change from one ADS to ten (10) ordinary shares to a new ratio of one ADS to one hundred (100) ordinary shares on October 28, 2024, and subsequently effected a second ADS ratio change from one ADS to one hundred (100) ordinary shares to one ADS to five hundred (500) ordinary shares on April 17, 2025.'
        events=[r for r in self.parse(text)['observations'] if r['kind']=='depositary_ratio_change']
        self.assertEqual([r['event_date'] for r in events],['2024-10-28','2025-04-17'])
        self.assertEqual([r['data']['ratio_change_factor']['decimal'] for r in events],['10','5'])

    def test_hypothetical_does_not_become_actual_change(self):
        event=next(r for r in self.parse('If we effected a change from one ADS representing one ordinary share to one ADS representing ten ordinary shares on April 11, 2025, the price would change.')['observations'] if r['kind']=='depositary_ratio_change')
        self.assertIsNone(event['event_date']);self.assertEqual(event['data']['stage'],'conditional_or_negated_statement')

    def test_following_nasdaq_notification_date_not_ratio_effective_date(self):
        text='We had until November 18, 2024, to regain compliance. On October 28, 2024, we effected a ratio change from one ADS to ten (10) ordinary shares to one ADS to one hundred (100) ordinary shares. On November 12, 2024, we received a Nasdaq compliance notification.'
        event=next(r for r in self.parse(text)['observations'] if r['kind']=='depositary_ratio_change')
        self.assertEqual(event['event_date'],'2024-10-28')

    def test_chess_intermediate_not_direct_ordinary_ratio(self):
        p=self.parse('American Depositary Shares, each representing one CHESS Units of Foreign Securities representing ordinary shares of James Hardie Industries plc.')
        self.assertFalse(any(r['kind']=='depositary_ratio' for r in p['observations']))
        self.assertTrue(any(r['kind']=='depositary_ratio_gap' for r in p['observations']));self.assertTrue(p['issues'])
        row=next(r for r in p['observations'] if r['kind']=='depositary_intermediate_ratio')
        self.assertEqual(row['value'],'1');self.assertFalse(row['data']['direct_ordinary_share_ratio'])
        p=self.parse('Each American Depositary Share shall represent the right to receive five CUFS.')
        self.assertEqual(p['observations'][0]['unit'],'CUFS_per_ADS');self.assertEqual(p['observations'][0]['value'],'5')

    def test_fees_par_and_warrant_ratios_not_ads_ratios(self):
        for text in ['The depositary charges $0.05 per ADS.','Each warrant represents one ordinary share.','Each ADS has a par value of US$0.01.']:
            self.assertFalse(self.ratios(text))
        body=b'<html><p>We issued 50,000,000 ADSs at $0.05 per ADS, estimated solely to calculate registration fees.</p></html>'
        for form in ['F-6','F-6EF','F-6 POS']:
            parsed=parse_financing(body,{'form':form},'1')
            self.assertEqual(parsed['observations'],[]);self.assertEqual(parsed['status'],'not_applicable')

    def test_changed_share_class_does_not_get_simple_ratio_factor(self):
        event=next(r for r in self.parse('We changed from one ADS representing two Class A ordinary shares to one ADS representing ten Class B ordinary shares.')['observations'] if r['kind']=='depositary_ratio_change')
        self.assertFalse(event['data']['underlying_titles_match']);self.assertIsNone(event['data']['ratio_change_factor'])

    def test_f6_subject_company_not_filed_by_depositary(self):
        header=b'<SEC-HEADER>\nSUBJECT COMPANY:\n COMPANY CONFORMED NAME: Foreign issuer\n CENTRAL INDEX KEY: 0000000001\nFILED BY:\n COMPANY CONFORMED NAME: Depositary\n CENTRAL INDEX KEY: 0000000002\n</SEC-HEADER>'
        for form in ['F-6','F-6EF','F-6 POS','F-6/A']:
            self.assertTrue(relevant(form));issuer,parsed=inspect(header,{'form':form})
            self.assertEqual(issuer,'1');self.assertEqual(parsed['issuer_identity_basis'],'SEC_header_subject_company')
            issuer,parsed=inspect(header.replace(b'SUBJECT COMPANY:',b'OTHER:'),{'form':form})
            self.assertIsNone(issuer);self.assertTrue(parsed['issues'])

    def test_pipeline_query_and_public_acceptance(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db');body=b'<html><p>Each ADS represents two ordinary shares.</p></html>'
            filing={'accession':'0000000001-25-000001','form':'6-K','accepted_at':'2025-01-01T12:00:00Z'}
            ingest_document(s,body,'https://www.sec.gov/test.htm',filing,verified_issuer='1')
            rows=history(s,'1')['rows'];self.assertEqual(len(rows),1);self.assertEqual(rows[0]['value'],'2')
            self.assertFalse(history(s,'1',as_of='2025-01-01T11:59:59Z')['rows'])
            self.assertRaises(ValueError,history,s,'1',as_of='2025-01-01');s.close()

    def test_single_large_block_observation_budget(self):
        p=self.parse('Each ADS represents one ordinary share. '*10001)
        self.assertEqual(len(p['observations']),10000)
        self.assertTrue(any(i['category']=='DEPOSITARY_OBSERVATION_BUDGET_EXHAUSTED' for i in p['issues']))

    def test_conflicting_caller_depositary_cik_cannot_override_subject(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db')
            body=b'<SEC-HEADER>\nSUBJECT COMPANY:\n COMPANY CONFORMED NAME: Foreign issuer\n CENTRAL INDEX KEY: 0000000001\nFILED BY:\n COMPANY CONFORMED NAME: Bank\n CENTRAL INDEX KEY: 0000000002\n</SEC-HEADER>\n<html><p>Each ADS represents two ordinary shares.</p></html>'
            self.assertRaises(ValueError,ingest_document,s,body,'https://www.sec.gov/test.htm',{'form':'F-6EF','accession':'0000000002-25-000001'},verified_issuer='2')
            self.assertEqual(s.db.execute('select count(*) from sources').fetchone()[0],0);s.close()

    def test_preference_share_ratio_and_legacy_physical_line_range(self):
        body=b'    Each American Depositary Share\n    represents one-tenth (1/10) of one\n    preference share of the Company\n\n    RECEIPT\n'
        p=parse(body,{'form':'F-6EF'},'1');row=next(r for r in p['observations'] if r['kind']=='depositary_ratio')
        self.assertEqual(row['value'],'0.1');self.assertEqual(row['data']['underlying_security_title_raw'],'preference share')
        self.assertTrue(row['data']['direct_share_ratio']);self.assertFalse(row['data']['direct_ordinary_share_ratio'])
        self.assertIn('lines[1-3]',row['locator'])

    def test_preferred_series_and_paragraph_break_not_stitched(self):
        row=self.ratios('Each ADS represents two Series A non-voting preferred shares.')[0]
        self.assertEqual(row['value'],'2');self.assertFalse(row['data']['direct_ordinary_share_ratio'])
        p=parse(b'Each ADS represents one\n\nordinary share.\n',{'form':'F-6EF'},'1')
        self.assertFalse(any(r['kind']=='depositary_ratio' for r in p['observations']));self.assertTrue(p['issues'])

    def test_legacy_adr_program_requires_exact_primary_cover_name(self):
        header=b'<SEC-HEADER>\nFILER:\n COMPANY CONFORMED NAME: Porsche Automobil Holding SE / ADR\n CENTRAL INDEX KEY: 0000000001\n</SEC-HEADER>\n'
        primary=b'<DOCUMENT>\n<TYPE>F-6EF\n<TEXT>\nPORSCHE AUTOMOBIL HOLDING SE\n(Exact name of issuer of deposited securities as specified in its charter)\n</TEXT>\n</DOCUMENT>'
        issuer,parsed=inspect(header+primary,{'form':'F-6EF'})
        self.assertEqual(issuer,'1');self.assertEqual(parsed['issuer_identity_basis'],'SEC_header_filer_ADR_program_cover_exact')
        self.assertTrue(any(i['category']=='F6_ADR_PROGRAM_CONTEXT_ONLY' for i in parsed['issues']))
        issuer,parsed=inspect(header.replace(b'Porsche Automobil Holding SE / ADR',b'Depositary Bank / ADR')+primary,{'form':'F-6EF'})
        self.assertIsNone(issuer);self.assertTrue(parsed['issues'])
