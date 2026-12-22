import json
import tempfile
import unittest
from pathlib import Path
from sec_research.financing import parse_financing,form_d_chains
from sec_research.store import Store
from sec_research.bulk import TABLE_SCHEMA
from sec_research.common import dumps,utcnow


class Financing(unittest.TestCase):
    def rows(self,text,form='8-K',issuer='1'):
        body=('<html><p>'+text+'</p></html>').encode()
        return parse_financing(body,{'form':form,'filing_date':'2026-04-02'},issuer)['observations']

    def test_registration_capacity_is_not_completed_equity(self):
        r=self.rows('We may sell up to USD 100 million of common stock under a shelf registration.','S-3')
        self.assertEqual(r[0]['concept'],'registration_filed')
        self.assertEqual(r[1]['concept'],'capacity_or_proposed')
        self.assertTrue(all(x['data']['not_new_capital_total'] for x in r))

    def test_completed_primary_and_priced_are_separate_stages(self):
        rows=self.rows('On April 1, 2026, the Company completed its public offering of 2.5 million ordinary shares for gross proceeds of USD 25 million. We announced the pricing of an offering of common stock at USD 10 per share.')
        self.assertEqual([r['concept'] for r in rows],['reported_completed','priced'])
        actual=rows[0];self.assertEqual(actual['event_date'],'2026-04-01')
        self.assertEqual(actual['value'],'25000000');self.assertEqual(actual['unit'],'USD')
        self.assertEqual(actual['data']['security_quantities'][0]['quantity'],'2500000.0')
        self.assertEqual(actual['data']['economic_flow'],'issuer_primary_reported')
        self.assertEqual(rows[1]['data']['amounts'][0]['role'],'price_per_security')

    def test_future_conditional_negation_and_other_company_are_not_completed(self):
        for sentence in ['We will complete the offering of ordinary shares tomorrow.',
                         'We have not completed our offering of common stock.',
                         'If we completed the offering of common stock, we would receive proceeds.',
                         'A competitor announced the pricing of common stock.',
                         'A competitor completed an offering of common stock.']:
            rows=self.rows(sentence)
            self.assertFalse(any(r['concept'] in {'reported_completed','priced'} for r in rows),sentence)
        self.assertEqual(self.rows('The Company issued a press release announcing a partnership.'),[])

    def test_structured_notes_linked_to_stock_do_not_create_issuer_dilution(self):
        rows=self.rows('We issued USD 20 million of market-linked notes linked to the common stock of XYZ.','424B2')
        self.assertEqual(rows[0]['concept'],'structured_note_disclosure')
        self.assertEqual(rows[0]['data']['instrument'],'structured_note')
        self.assertNotEqual(rows[0]['data']['economic_flow'],'issuer_primary_reported')

    def test_resale_and_bare_dollar_remain_separate_from_primary_cash(self):
        rows=self.rows('The Company completed the registration for resale by selling stockholders of 1,000 ordinary shares for gross proceeds of $10,000.')
        self.assertEqual(rows[0]['data']['economic_flow'],'secondary_or_resale')
        self.assertIsNone(rows[0]['value']);self.assertIsNone(rows[0]['data']['amounts'][0]['currency'])

    def test_unknown_issuer_and_multiple_dates_do_not_get_invented_identity_or_day(self):
        row=self.rows('The Company completed the offering of ordinary shares on March 2, 2026 pursuant to an agreement dated February 28, 2026.',issuer=None)[0]
        self.assertIsNone(row['issuer_cik']);self.assertIsNone(row['event_date']);self.assertEqual(row['quality'],'candidate_only')

    def test_verified_legal_name_alias_and_underwriting_agreement(self):
        body='<html><p>On June 14, 2021, NVIDIA Corporation, or the Company, entered into an underwriting agreement to issue and sell USD 5.0 billion aggregate principal amount of unsecured notes.</p></html>'.encode()
        r=parse_financing(body,{'form':'8-K'},'1045810','NVIDIA CORP')['observations'][0]
        self.assertEqual(r['concept'],'underwriting_agreement');self.assertEqual(r['event_date'],'2021-06-14')
        self.assertEqual(r['data']['amounts'][0]['role'],'principal_amount')
        self.assertNotEqual(r['concept'],'reported_completed')

    def test_form_d_explicit_chain_difference_is_not_new_funding(self):
        with tempfile.TemporaryDirectory() as directory:
            s=Store(Path(directory)/'db.sqlite');s.db.executescript(TABLE_SCHEMA)
            package='a'*64;s.db.execute('INSERT INTO bulk_packages VALUES(?,?,?,?,?)',(package,'form_d','https://www.sec.gov/x.zip',100,utcnow()))
            for seq,sold,prev,form in [(1,'100','','D'),(2,'150','0000000001-26-000001','D/A'),(3,'125','0000000001-26-000002','D/A')]:
                acc='0000000001-26-00000'+str(seq)
                tables={'ISSUERS.tsv':{'ACCESSIONNUMBER':acc,'CIK':'1','ENTITYNAME':'Issuer','IS_PRIMARYISSUER_FLAG':'YES'},
                  'FORMDSUBMISSION.tsv':{'ACCESSIONNUMBER':acc,'SUBMISSIONTYPE':form,'FILING_DATE':'2026-01-0'+str(seq)},
                  'OFFERING.tsv':{'ACCESSIONNUMBER':acc,'TOTALAMOUNTSOLD':sold,'TOTALOFFERINGAMOUNT':'Indefinite',
                                  'PREVIOUSACCESSIONNUMBER':prev,'ISAMENDMENT':'false' if seq==1 else 'true'}}
                for member,data in tables.items():
                    s.db.execute('INSERT INTO bulk_rows VALUES(?,?,?,?,?,?,?,?,?)',(package,member,seq+1,acc,'1',None,None,None,dumps(data)))
            s.db.commit();out=form_d_chains(s,'1');s.close()
            reports={r['accession']:r for r in out['reports']}
            last=reports['0000000001-26-000003']
            self.assertEqual(last['root_accession'],'0000000001-26-000001')
            self.assertEqual(last['reported_total_change'],'-25')
            self.assertFalse(last['change_is_verified_cashflow']);self.assertIsNone(last['offering'])


if __name__=='__main__':unittest.main()
