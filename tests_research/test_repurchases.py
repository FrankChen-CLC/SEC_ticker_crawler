import tempfile
import unittest
from pathlib import Path
from sec_research.repurchases import parse,history,scale_for
from sec_research.pipeline import parse_document
from sec_research.store import Store

HEADER='<td>Periods</td><td>Total Number of Shares Purchased</td><td>Average Price Paid Per Share</td><td>Total Number of Shares Purchased as Part of Publicly Announced Plans</td><td>Approximate Dollar Value of Shares That May Yet Be Purchased</td>'


def doc(rows,intro='',header=HEADER):
    return ('<html><p>'+intro+'</p><table><tr>'+header+'</tr>'+rows+'</table></html>').encode()


class RepurchasesTests(unittest.TestCase):
    def parse(self,b):return parse(b,{'form':'10-Q'},'1')
    def periods(self,r):return [row for row in r['observations'] if row['kind']=='repurchase_period']
    def test_mixed_scales_and_price_exception(self):
        b=doc('<tr><td>July 2025</td><td>12.345</td><td>$ 10.50</td><td>10</td><td>1,200</td></tr>',
            'Share repurchase activity was as follows (in millions, except number of shares, which are reflected in thousands, and per-share amounts):')
        r=self.parse(b);f=self.periods(r)[0]['data']['fields']
        self.assertEqual(f['total_shares']['value'],'12345.000');self.assertEqual(f['average_price']['value'],'10.50')
        self.assertEqual(f['remaining_amount']['value'],'1200000000');self.assertIsNone(f['average_price']['currency'])
    def test_column_units_override_and_explicit_USD(self):
        header=HEADER.replace('Per Share','Per Share (US$)').replace('That May Yet Be Purchased','That May Yet Be Purchased (US$, in millions)')
        f=self.periods(self.parse(doc('<tr><td>July 2025</td><td>10</td><td>1.50</td><td>10</td><td>2.50</td></tr>',header=header)))[0]['data']['fields']
        self.assertEqual(f['remaining_amount']['value'],'2500000.00');self.assertEqual(f['average_price']['currency'],'USD')
    def test_parent_fiscal_period_and_total_not_added(self):
        rows='<tr><td colspan="5">June 30, 2024 to August 3, 2024:</td></tr><tr><td>Open market purchases</td><td>100</td><td>20</td><td>90</td><td></td></tr><tr><td>Total</td><td>100</td><td></td><td></td><td>500</td></tr>'
        p=self.periods(self.parse(doc(rows)))
        self.assertEqual((p[0]['period_start'],p[0]['period_end']),('2024-06-30','2024-08-03'))
        self.assertEqual(p[1]['data']['row_role'],'aggregate_total');self.assertIsNone(p[1]['period_start'])
        self.assertTrue(p[0]['data']['not_additive_with_total_rows'])
    def test_dash_and_blank_not_zero(self):
        p=self.periods(self.parse(doc('<tr><td>July 2025</td><td>-</td><td>-</td><td>0</td><td></td></tr>')))[0]
        f=p['data']['fields'];self.assertIsNone(f['total_shares']['value']);self.assertEqual(f['program_shares']['value'],'0');self.assertIsNone(f['remaining_amount']['value'])
    def test_year_not_inferred_from_filing(self):
        r=self.parse(doc('<tr><td>July</td><td>10</td><td>2</td><td>8</td><td>100</td></tr>'))
        self.assertEqual(r['status'],'review');self.assertIsNone(self.periods(r)[0]['period_start'])
    def test_split_dollar_cell_and_colspan_header(self):
        header='<td>Periods</td><td>Total Number of Shares Purchased</td><td colspan="2">Average Price Paid Per Share</td><td>Approximate Dollar Value of Shares That May Yet Be Purchased</td>'
        p=self.periods(self.parse(doc('<tr><td>July 2025</td><td>10</td><td>$</td><td>2.50</td><td>100</td></tr>',header=header)))[0]
        self.assertEqual(p['data']['fields']['average_price']['value'],'2.50')
    def test_unknown_multiplier_kept_unresolved(self):
        self.assertIsNone(scale_for('remaining_amount','Maximum amount (millions)','')[0])
    def test_unrelated_preceding_units_not_used(self):
        b=doc('<tr><td>July 2025</td><td>10</td><td>2</td><td>8</td><td>100</td></tr>','Operating income in millions was higher.')
        self.assertEqual(self.periods(self.parse(b))[0]['data']['fields']['total_shares']['value'],'10')
    def test_no_cash_flow_computed_from_rounded_average(self):
        p=self.periods(self.parse(doc('<tr><td>July 2025</td><td>10</td><td>2.99</td><td>8</td><td>100</td></tr>')))[0]
        self.assertNotIn('amount_paid',p['data']['fields']);self.assertTrue(p['data']['actual_cash_flow_not_computed_from_rounded_average_price'])
    def test_ordinary_shares_not_automatically_ADS(self):
        b=doc('<tr><td>July 2025</td><td>80</td><td>2</td><td>80</td><td>100</td></tr>')+b'<p>Each ADS represents eight Shares.</p>'
        p=self.periods(self.parse(b))[0];self.assertEqual(p['data']['fields']['total_shares']['value'],'80');self.assertFalse(p['data']['automatic_ADS_conversion'])
    def test_pipeline_and_historical_acceptance(self):
        b=doc('<tr><td>July 2025</td><td>10</td><td>2</td><td>8</td><td>100</td></tr>')
        parsed=next(p for p in parse_document(b,{'form':'10-Q'},verified_issuer='1') if p['parser']=='repurchases')
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db.sqlite')
            for n,accepted in [(1,'2025-08-01T00:00:00Z'),(2,None)]:
                s.ingest(b,'https://www.sec.gov/'+str(n),{'form':'10-Q','accession':'0000000001-25-00000'+str(n),'accepted_at':accepted},parsed)
            self.assertEqual(len(history(s,'1')['rows']),4);self.assertEqual(len(history(s,'1',as_of='2025-08-02T00:00:00Z')['rows']),2)
            self.assertEqual(history(s,'1',as_of='2020-01-01T00:00:00Z')['rows'],[])
            self.assertTrue(history(s,'1',limit=1)['has_more']);s.close()
    def test_authorization_prose_not_actual_repurchases(self):
        self.assertFalse(self.parse(b'<html><p>The Board authorized a $100 million share repurchase program.</p></html>')['observations'])
    def test_parent_period_does_not_leak_past_total(self):
        rows='<tr><td colspan="5">June 30, 2024 to August 3, 2024:</td></tr><tr><td>Open market</td><td>100</td><td>20</td><td>90</td><td></td></tr><tr><td>Total</td><td>100</td><td></td><td></td><td>500</td></tr><tr><td>Other category</td><td>2</td><td>20</td><td>0</td><td></td></tr>'
        p=self.periods(self.parse(doc(rows)));self.assertIsNone(p[-1]['period_start'])
    def test_period_column_can_follow_leading_spacer(self):
        b=doc('<tr><td></td><td>July 2025</td><td>10</td><td>2</td><td>8</td><td>100</td></tr>',header='<td></td>'+HEADER)
        p=self.periods(self.parse(b))[0];self.assertEqual(p['period_start'],'2025-07-01')


if __name__=='__main__':unittest.main()
