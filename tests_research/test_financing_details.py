import unittest
import tempfile
from pathlib import Path
from sec_research.financing_details import parse_details
from sec_research.financing import parse_financing
from sec_research.filingparse import parse_narrative
from sec_research.financing_details import history
from sec_research.store import Store
from sec_research.xmlparse import result


class FinancingDetails(unittest.TestCase):
    def parse(self,text,issuer='1'):
        return parse_details(('<html><p>'+text+'</p></html>').encode(),{'form':'8-K'},issuer)

    def test_atm_sales_period_remaining_and_new_capacity_are_separate(self):
        text='At-the-Market Equity Offering Program: During the three months ended September 30, 2024, the Company issued and sold 8,048,449 shares of its class A common stock for aggregate net proceeds of approximately $1.1 billion. As of September 30, 2024, approximately $891.3 million remained available for sale under our at-the-market equity offering program.'
        r=self.parse(text);sales=[x for x in r['observations'] if x['kind']=='atm_activity'];capacity=[x for x in r['observations'] if x['kind']=='atm_program_capacity']
        self.assertEqual(len(sales),1);self.assertEqual(len(capacity),1)
        self.assertEqual((sales[0]['period_start'],sales[0]['period_end']),('2024-07-01','2024-09-30'))
        self.assertEqual(sales[0]['data']['security_quantities'][0]['quantity'],'8048449')
        self.assertEqual(sales[0]['data']['proceeds'][0]['value'],'1100000000.0');self.assertIsNone(sales[0]['data']['proceeds'][0]['currency'])
        self.assertEqual(capacity[0]['concept'],'remaining_capacity');self.assertIsNone(sales[0].get('event_date'))

    def test_atm_proposals_negation_and_other_company_do_not_create_sales(self):
        for text in ['Under our at-the-market program, we may sell 100 shares for net proceeds of USD 1 million.',
                     'If we sold 100 shares under our at-the-market program for net proceeds of USD 1 million, we would invest the proceeds.',
                     'We have not sold shares under our at-the-market program.',
                     'A competitor sold 100 shares for net proceeds of USD 1 million under an at-the-market program.']:
            self.assertFalse(any(r['kind']=='atm_activity' for r in self.parse(text)['observations']),text)

    def test_future_tranche_in_same_clause_not_added_to_actual_sales(self):
        r=self.parse('Under our at-the-market program, we sold 100 shares for net proceeds of USD 1 million, and we will sell 200 shares for net proceeds of USD 2 million.')
        rows=[r for r in r['observations'] if r['kind']=='atm_activity'];self.assertEqual(len(rows),1)
        self.assertEqual([x['quantity'] for x in rows[0]['data']['security_quantities']],['100'])
        self.assertEqual([x['value'] for x in rows[0]['data']['proceeds']],['1000000'])

    def test_no_program_context_no_atm_classification(self):
        self.assertFalse(any(r['kind']=='atm_activity' for r in self.parse('We sold 100 shares for net proceeds of USD 1 million.')['observations']))

    def test_ambiguous_multiple_sales_keep_gap(self):
        r=self.parse('Under our at-the-market program, we sold 100 shares and 200 ordinary shares for net proceeds of USD 1 million.')
        self.assertFalse(any(x['kind']=='atm_activity' for x in r['observations']));self.assertTrue(r['issues'])

    def test_warrant_currency_and_security_scope_not_propagated_between_classes(self):
        r=self.parse('Each common warrant has an exercise price of US$0.375 per share. Each pre-funded warrant has a remaining exercise price of CAD$0.001.')
        rows=[x for x in r['observations'] if x['concept']=='exercise_price']
        self.assertEqual([(x['value'],x['unit']) for x in rows],[('0.375','USD'),('0.001','CAD')])
        self.assertEqual([x['data']['security_reference_raw'].lower() for x in rows],['common warrant','pre-funded warrant'])
        self.assertTrue(all(not x['data']['instrument_link_confirmed'] for x in rows))

    def test_duration_is_not_invented_expiration_date(self):
        row=self.parse('Each common warrant will expire five years from the date of issuance.')['observations'][0]
        self.assertEqual(row['concept'],'warrant_duration');self.assertIsNone(row['data']['expiration_date'])
        r=self.parse('The Placement Agent’s Warrants are exercisable commencing December 19, 2025 and expiring December 17, 2030.')
        expiry=next(x for x in r['observations'] if x['concept']=='expiration_date')
        self.assertEqual(expiry['data']['explicit_dates'][0]['date'],'2030-12-17')

    def test_conversion_basis_and_price_do_not_create_issued_shares(self):
        text='The notes are convertible into common stock at an initial conversion rate of 0.6677 shares per $1,000 principal amount of notes (equivalent to an initial conversion price of approximately $1,497.68 per share).'
        rows=self.parse(text)['observations'];rate=next(x for x in rows if x['concept']=='conversion_rate');price=next(x for x in rows if x['concept']=='conversion_price')
        self.assertEqual(rate['value'],'0.6677');self.assertEqual(rate['data']['principal_basis']['value'],'1000')
        self.assertIsNone(rate['data']['principal_basis']['currency']);self.assertEqual(price['value'],'1497.68')
        self.assertTrue(price['data']['approximate']);self.assertTrue(rate['data']['rate_is_not_number_of_shares_issued'])

    def test_ownership_blocker_alternatives_not_actual_ownership(self):
        text='A holder of warrants may not exercise if it would beneficially own in excess of 4.99% (or at its election 9.99%) of outstanding common shares.'
        row=next(x for x in self.parse(text)['observations'] if x['concept']=='beneficial_ownership_blocker')
        self.assertEqual(row['data']['reported_percentages'],['4.99%','9.99%']);self.assertIsNone(row['value'])

    def test_annual_interest_maturity_and_redemption_right_are_different(self):
        r=self.parse('The notes bear interest at a rate of 0.625% per year. The notes will mature on March 15, 2030, unless earlier converted. The Company may redeem the notes on March 22, 2027 if conditions are satisfied.')
        concepts={x['concept']:x for x in r['observations']}
        self.assertEqual(concepts['annual_interest_percent']['value'],'0.625')
        self.assertEqual(concepts['maturity_date']['data']['explicit_dates'][0]['date'],'2030-03-15')
        self.assertTrue(concepts['redemption_or_repurchase_right']['data']['right_is_not_executed_cash_flow'])

    def test_bare_price_and_kpi_are_not_warrant_terms(self):
        self.assertFalse(self.parse('Assumed diluted shares do not take into account the exercise price of stock option awards.')['observations'])
        row=parse_financing(b'<html><p>We may sell warrants for CAD$1 million.</p></html>',{'form':'F-3'},'1')['observations'][1]
        self.assertEqual(row['data']['amounts'][0]['currency'],'CAD')

    def test_unknown_issuer_does_not_gain_confirmed_identity(self):
        r=self.parse('Each warrant has an exercise price of US$0.375 per share.',None)
        self.assertTrue(all(x['issuer_cik'] is None and x['quality']=='candidate_only' for x in r['observations']))

    def test_negative_redemption_is_not_a_positive_right(self):
        row=self.parse('Prior to March 22, 2027, the Company may not redeem the notes.')['observations'][0]
        self.assertEqual(row['data']['posture'],'prohibited_or_restricted')

    def test_exhibit_does_not_duplicate_parent_8k_items(self):
        filing={'form':'8-K','items':'1.01,2.03'}
        main=parse_narrative(b'<html>Agreement</html>',filing,'8-K')
        exhibit=parse_narrative(b'<html>Agreement</html>',filing,'EX-99.1')
        self.assertEqual(len([r for r in main['observations'] if r['kind']=='risk_event']),2)
        self.assertFalse(any(r['kind']=='risk_event' for r in exhibit['observations']));self.assertFalse(exhibit['issues'])

    def test_press_release_is_not_an_issued_security(self):
        r=parse_financing(b'<html><p>The Company issued a press release announcing the closing of the notes offering.</p></html>',{'form':'8-K'},'1')
        self.assertFalse(any(x['concept']=='reported_completed' for x in r['observations']))

    def test_named_foreign_issuer_closing_with_alias_and_description(self):
        text='Vision Marine Technologies Inc. (the "Company", "we", "us") (Nasdaq: VMAR), a leader in marine propulsion, today announced the closing of its previously announced best-efforts public offering of common shares for gross proceeds of $9,600,000.'
        r=parse_financing(('<html><p>'+text+'</p></html>').encode(),{'form':'6-K'},'1813783','VISION MARINE TECHNOLOGIES INC.')
        self.assertEqual(r['observations'][0]['concept'],'reported_completed');self.assertIsNone(r['observations'][0]['value'])

    def test_bundle_unit_issuance_is_not_all_common_shares(self):
        text='Vision Marine Technologies Inc. (Nasdaq: VMAR) today announced the closing of its public offering of 32,000,000 units for gross proceeds of $9,600,000.'
        r=parse_financing(('<html><p>'+text+'</p></html>').encode(),{'form':'6-K'},'1813783','Vision Marine Technologies Inc.')
        row=r['observations'][0];self.assertEqual(row['concept'],'reported_completed')
        self.assertEqual(row['data']['security_quantities'][0]['security_title'],'units')
        self.assertEqual(row['data']['security_quantities'][0]['quantity'],'32000000')

    def test_query_filters_issuer_and_asof_and_keeps_kinds_distinct(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db.sqlite')
            rows=[{'kind':k,'issuer_cik':c,'locator':'/'+str(i),'data':{}} for i,(k,c) in enumerate(
                 [('atm_activity','1'),('atm_program_capacity','1'),('financing_term','1'),('financing_event','2')])]
            f={'form':'8-K','accession':'0000000001-24-000001','accepted_at':'2024-10-30T21:00:00Z'}
            s.ingest(b'source','https://www.sec.gov/x',f,result('test',rows))
            page=history(s,'1',limit=2);self.assertTrue(page['has_more']);self.assertEqual(len(page['rows']),2)
            self.assertEqual(len(history(s,'1',after_id=page['next_after_id'])['rows']),1)
            self.assertFalse(history(s,'1',as_of='2024-10-30T20:00:00Z')['rows'])
            self.assertFalse(page['totals_computed']);self.assertEqual(s.db.execute('SELECT COUNT(*) FROM atm_activity').fetchone()[0],2)
            with self.assertRaises(ValueError):history(s,'1',as_of='2024-10-30')
            s.close()
