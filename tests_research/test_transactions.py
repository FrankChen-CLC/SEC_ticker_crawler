import tempfile
import unittest
from pathlib import Path
from sec_research.transactions import parse,history,deadline_times
from sec_research.submission_identity import inspect
from sec_research.pipeline import ingest_document
from sec_research.store import Store


class Transactions(unittest.TestCase):
    def rows(self,text,form='SC TO-T/A'):
        return parse(('<html><head><meta charset="utf-8"></head><body><p>'+text+'</p></body></html>').encode(),{'form':form},'1383395')['observations']

    def test_foreign_prices_keep_security_basis_and_exact_currency(self):
        rows=self.rows('The tender offer covers ordinary shares, nominal value €0.01 per share, at U.S.$0.7575 per Ordinary Share and U.S.$3.03 per ADS.')
        prices=[r for r in rows if r['concept'].endswith('price_per_security')]
        self.assertEqual([(r['value'],r['unit'],r['data']['security_basis'].lower()) for r in prices],
                         [('0.7575','USD','ordinary share'),('3.03','USD','ads')])

    def test_fixed_and_contingent_prices_are_not_summed(self):
        rows=self.rows('In the merger, each share receives $11.45 in cash (the “Per Share Cash Consideration”) and one divested asset proceed right. Each right may pay up to $3.00 per share.')
        self.assertEqual([r['value'] for r in rows if r['concept']=='contingent_right'],['1'])
        prices=[r for r in rows if r['concept'].endswith('price_per_security')]
        self.assertEqual([r['value'] for r in prices],['11.45','3.00'])
        self.assertIsNone(prices[0]['unit']);self.assertEqual(prices[1]['data']['amount_role'],'maximum_not_guaranteed')

    def test_future_and_negative_events_are_not_completed(self):
        for text in ['The merger will be completed on April 8, 2024.',
                     'If Parent completed the acquisition, it would pay cash.',
                     'Parent has not completed the acquisition.',
                     'The merger is expected to be consummated promptly after the expiration date.']:
            self.assertFalse(any(r['kind']=='transaction_event' for r in self.rows(text)),text)

    def test_acceptance_does_not_become_payment_or_future_merger(self):
        rows=self.rows('Purchaser irrevocably accepted for payment all shares and expects to pay promptly. On April 8, 2024, Parent completed the acquisition by consummating the merger.')
        events=[r for r in rows if r['kind']=='transaction_event']
        self.assertEqual([r['concept'] for r in events],['accepted_for_payment','merger_completed'])
        self.assertEqual(events[1]['data']['explicit_event_date'],'2024-04-08')

    def test_tender_percent_not_converted_into_implied_share_count(self):
        row=next(r for r in self.rows('A total of 116,077,972 Ordinary Shares were validly tendered, representing 41.8% including shares issuable upon warrants.') if r['concept']=='shares_tendered')
        self.assertEqual(row['value'],'116077972');self.assertEqual(row['data']['reported_percentage'],'41.8')
        self.assertTrue(row['data']['denominator_not_normalized']);self.assertNotIn('implied_outstanding',row['data'])

    def test_deadline_source_year_preserved_and_no_midnight_guess(self):
        row=next(r for r in self.rows('The expiration date was previously January 22, 2023, and is now one minute after 11:59 p.m., New York City time, on February 5, 2024.') if r['kind']=='transaction_deadline')
        self.assertEqual([d['date'] for d in row['data']['date_candidates']],['2023-01-22','2024-02-05'])
        self.assertIsNone(row['data']['normalized_timestamp'])

    def test_conditions_satisfied_or_waived_not_all_satisfied(self):
        row=next(r for r in self.rows('All conditions to the tender offer have been satisfied or waived.') if r['kind']=='transaction_condition')
        self.assertEqual(row['data']['reported_state'],'satisfied_or_waived')

    def test_real_cash_word_order_and_prior_negative_does_not_taint_acceptance(self):
        rows=self.rows('Each share in the merger will be converted into cash in an amount equal to $11.45, without interest thereon and subject to all applicable withholding (the “Per Share Cash Consideration”), and one divested asset proceed right.')
        self.assertEqual(next(r['value'] for r in rows if r['concept'].endswith('price_per_security')),'11.45')
        rows=self.rows('Shares were validly tendered and not withdrawn. All conditions to the Offer were satisfied or waived, and Purchaser irrevocably accepted for payment and expects to promptly pay for all Shares.')
        self.assertEqual([r['concept'] for r in rows if r['kind']=='transaction_event'],['accepted_for_payment'])

    def test_expiration_rollover_and_ambiguous_time(self):
        d=deadline_times('one minute following 11:59 p.m., Eastern Time, on April 5, 2024')[0]
        self.assertEqual(d['normalized_timestamp'],'2024-04-06T00:00:00-04:00')
        d=deadline_times('1:30 a.m., New York City time, on November 3, 2024')[0]
        self.assertIsNone(d['normalized_timestamp'])
        d=deadline_times('2:30 a.m., Eastern Time, on March 10, 2024')[0]
        self.assertIsNone(d['normalized_timestamp'])

    def test_registrant_is_not_automatically_target(self):
        row=self.rows('The merger exchange ratio is 2.3234.','S-4')[0]
        self.assertIsNone(row['data']['deal_target_cik']);self.assertEqual(row['value'],'2.3234')

    def test_mixed_stock_cash_and_conditional_fee_not_completed_payment(self):
        rows=self.rows('In the merger, each outstanding share will be converted into $2.00 per share in cash and 0.75 shares of Parent common stock. If the merger agreement is terminated, Company may owe a termination fee of USD 25 million.')
        ratio=next(r for r in rows if r['concept']=='stock_per_target_share')
        self.assertEqual(ratio['value'],'0.75');self.assertIsNone(ratio['data']['receiving_security_cik'])
        fee=next(r for r in rows if r['concept']=='termination_fee')
        self.assertEqual((fee['value'],fee['unit']),('25000000','USD'))
        self.assertTrue(fee['data']['payment_completed_not_inferred'])
        self.assertFalse(any(r['kind']=='transaction_event' for r in rows))

    def test_percentage_fee_does_not_capture_later_transaction_value(self):
        rows=self.rows('The merger termination fee is 3% of the transaction value of USD 2 billion.')
        self.assertFalse(any(r['concept']=='termination_fee' for r in rows))

    def test_market_price_and_eps_not_offer_consideration(self):
        for text in ['The historical price was $4.50 per share.',
                     'The closing price was $4.50 per share.',
                     'The book value was $4.50 per share.',
                     'The earnings were $4.50 per share.']:
            self.assertFalse(any(r['kind']=='transaction_consideration' for r in self.rows(text)),text)

    def test_foreign_named_shares_and_glossary_ratio(self):
        rows=self.rows('Under the merger agreement, at the effective time, each share of Gatos common stock will be automatically converted into the right to receive 2.55 validly issued, fully paid and non-assessable First Majestic common shares.','F-4/A')
        stock=next(r for r in rows if r['concept']=='stock_per_target_share')
        self.assertEqual(stock['value'],'2.55')
        self.assertEqual(stock['data']['receiving_security_reference_raw'],'First Majestic common shares')
        self.assertEqual(stock['data']['term_posture'],'agreement_terms_not_executed')
        self.assertFalse(any(r['kind']=='transaction_event' for r in rows))
        row=self.rows('“exchange ratio” means 2.55 First Majestic common shares for each share of Gatos common stock.','F-4/A')[0]
        self.assertEqual((row['concept'],row['value']),('exchange_ratio','2.55'))

    def test_valuation_and_negotiation_history_do_not_become_final_cash_terms(self):
        rows=self.rows('On May 7, 2024, First Majestic delivered a non-binding indication of interest for a fixed exchange ratio of 1.789 shares. The proposal implied a price of $12.25 per share.','F-4')
        ratio=next(r for r in rows if r['concept']=='exchange_ratio')
        self.assertEqual(ratio['data']['term_posture'],'proposal_or_negotiation_history')
        self.assertEqual(ratio['data']['explicit_date_references'][0]['date'],'2024-05-07')
        val=next(r for r in rows if r['kind']=='transaction_valuation')
        self.assertEqual(val['concept'],'implied_transaction_value')
        self.assertFalse(any(r['concept']=='cash_price_per_security' for r in rows))

    def test_complex_fairness_prices_remain_references(self):
        examples=[('Using selected inputs, GenCap calculated a Model NAV for Gatos of $8.07 per share through the DCF.','valuation_or_earnings_reference'),
          ('Historical closing prices for the 52-week period were $4.50 to $14.11 per share.','market_price_reference'),
          ('Equity research analyst price targets ranged from $10.48 to $17.14 per share.','analyst_price_reference'),
          ('The notes have an initial conversion price of approximately $16.56 per share.','conversion_or_exercise_price')]
        for text,concept in examples:
            rows=self.rows(text,'F-4')
            self.assertFalse(any(r['kind']=='transaction_consideration' for r in rows))
            self.assertTrue(any(r['concept']==concept for r in rows),text)

    def test_termination_payment_alias_distinguishes_two_conditional_fees(self):
        rows=self.rows('If the merger agreement is terminated under specified circumstances, Gatos may be required to pay First Majestic a termination payment of $28.0 million or First Majestic may be required to pay Gatos a termination payment of $46.0 million.','F-4')
        fees=[r for r in rows if r['concept']=='termination_fee']
        self.assertEqual([r['value'] for r in fees],['28000000.0','46000000.0'])
        self.assertTrue(all(r['data']['payer_cik'] is None and r['data']['payment_completed_not_inferred'] for r in fees))
        self.assertFalse(any(r['kind']=='transaction_event' for r in rows))

    def test_negated_and_conditional_satisfaction_not_reported_as_satisfied(self):
        for text in ['The conditions to the merger have not been satisfied or waived.',
                     'If all conditions to the merger are satisfied or waived, the parties will close.']:
            row=next(r for r in self.rows(text) if r['kind']=='transaction_condition')
            self.assertNotEqual(row['data']['reported_state'],'satisfied_or_waived')

    def test_superior_proposal_exit_clause_is_not_negotiation_history(self):
        rows=self.rows('Under the merger agreement, Gatos will pay a termination fee of $28 million if it accepts a superior proposal.','F-4')
        fee=next(r for r in rows if r['concept']=='termination_fee')
        self.assertEqual(fee['data']['term_posture'],'agreement_terms_not_executed')

    def test_outside_date_and_possible_extension_not_actual_extension(self):
        rows=self.rows('The merger End Date is October 10, 2024 and may be extended to April 10, 2025 if conditions are not satisfied.','8-K')
        row=next(r for r in rows if r['kind']=='transaction_deadline')
        self.assertEqual([d['date'] for d in row['data']['date_candidates']],['2024-10-10','2025-04-10'])
        self.assertTrue(row['data']['extension_is_conditional'])
        self.assertFalse(any(r['concept']=='offer_extended' for r in rows))

    def test_target_header_not_bidder_and_missing_target_remains_unknown(self):
        for form in ['SC TO-T/A','SC 13E3','SC 14D9']:
            body=('<SEC-HEADER>\nFILER:\n COMPANY CONFORMED NAME: Bidder\n CENTRAL INDEX KEY: 0000000001\nSUBJECT COMPANY:\n COMPANY CONFORMED NAME: Target\n CENTRAL INDEX KEY: 0000000002\n</SEC-HEADER>').encode()
            self.assertEqual(inspect(body,{'form':form})[0],'2')
            missing=body.split(b'SUBJECT COMPANY:')[0]+b'</SEC-HEADER>'
            issuer,parsed=inspect(missing,{'form':form})
            self.assertIsNone(issuer);self.assertTrue(parsed['issues'])

    def test_pipeline_query_time_and_pagination(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'db.sqlite')
            body=b'<html><p>On April 8, 2024, Parent completed the acquisition. The tender offer price is $1.10 per Share.</p></html>'
            filing={'accession':'0000000001-24-000001','form':'SC TO-T/A','filing_date':'2024-04-08','accepted_at':'2024-04-08T12:00:00Z'}
            ingest_document(store,body,'https://www.sec.gov/example.htm',filing,verified_issuer='2')
            first=history(store,'2',1);self.assertTrue(first['has_more'])
            self.assertEqual(len(history(store,'2',1,first['next_after_id'])['rows']),1)
            self.assertFalse(history(store,'2',as_of='2024-04-08T11:59:59Z')['rows'])
            self.assertEqual(len(history(store,'2',as_of='2024-04-08T12:00:00Z')['rows']),2)
            self.assertRaises(ValueError,history,store,'2',as_of='2024-04-08')
            store.close()

    def test_empty_upgrade_retires_false_positive_without_deleting_old_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'db.sqlite')
            body=b'<html><p>Ordinary operating expenses were unchanged.</p></html>'
            filing={'accession':'0000000001-24-000002','form':'8-K'}
            uri='https://www.sec.gov/empty-upgrade.htm'
            store.ingest(body,uri,filing,{'parser':'transactions','version':'3','status':'parsed','issues':[],
                'observations':[{'kind':'transaction_consideration','concept':'cash_price_per_security',
                'issuer_cik':'2','locator':'old/error','value':'99','data':{}}]})
            self.assertEqual(len(history(store,'2')['rows']),1)
            ingest_document(store,body,uri,filing,verified_issuer='2')
            self.assertEqual(history(store,'2')['rows'],[])
            self.assertEqual(store.db.execute("select count(*) from observations where kind='transaction_consideration'").fetchone()[0],1)
            store.close()
