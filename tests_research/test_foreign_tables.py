import unittest
from sec_research.financial_tables import parse_tables,column_period,units
from sec_research.submission_identity import inspect


class ForeignTables(unittest.TestCase):
    def test_quarter_ytd_comparatives_scale_and_per_share_are_independent(self):
        body=b'''<html><table><tr><td colspan="5">CONSOLIDATED STATEMENTS OF PROFIT OR LOSS</td></tr>
        <tr><td colspan="5">U.S. dollars in thousands (except per share data)</td></tr>
        <tr><td></td><td colspan="2">For the three months ended September 30,</td><td colspan="2">For the nine months ended September 30,</td></tr>
        <tr><td></td><td>2026</td><td>2025</td><td>2026</td><td>2025</td></tr>
        <tr><td>Revenues</td><td>18,146</td><td>13,512</td><td>50,784</td><td>37,680</td></tr>
        <tr><td>Diluted net income per share</td><td>0.05</td><td>0.04</td><td>0.17</td><td>0.11</td></tr></table></html>'''
        rows=parse_tables(body,{'form':'6-K'},'1')['observations']
        revenue=[r for r in rows if r.get('concept')=='reported_table:revenue']
        self.assertEqual([(r['period_start'],r['period_end'],r['value']) for r in revenue],
                         [('2026-07-01','2026-09-30','18146000'),('2025-07-01','2025-09-30','13512000'),
                          ('2026-01-01','2026-09-30','50784000'),('2025-01-01','2025-09-30','37680000')])
        eps=[r for r in rows if r.get('concept')=='reported_table:eps_diluted']
        self.assertEqual(eps[0]['value'],'0.05');self.assertEqual(eps[0]['unit'],'USD/reported_share')

    def test_non_gaap_and_ambiguous_week_end_or_currency_are_not_published(self):
        self.assertIsNone(column_period('Three months ended September 28, 2026','income'))
        self.assertIsNone(column_period('Three months ended September 30, 2026 and 2025','income'))
        self.assertIsNone(column_period('Three and nine months ended September 30, 2026','income'))
        self.assertIsNone(units('Canadian dollars and U.S. dollars in thousands')[0])
        self.assertIsNone(units('U.S. dollars, amounts shown as thousands')[1])
        b=b'''<html><table><tr><td>Adjusted EBITDA reconciliation to net income</td></tr>
        <tr><td>U.S. dollars in thousands</td></tr><tr><td>Net income</td><td>1000</td></tr></table></html>'''
        self.assertEqual(parse_tables(b,{'form':'6-K'},'1')['observations'],[])

    def test_untagged_dash_is_not_silently_zero(self):
        b=b'''<html><table><tr><td colspan="2">CONSOLIDATED STATEMENTS OF CASH FLOWS</td></tr>
        <tr><td colspan="2">U.S. dollars in thousands</td></tr><tr><td></td><td>Three months ended September 30, 2026</td></tr>
        <tr><td>Net cash used in operating activities</td><td>-</td></tr></table></html>'''
        r=parse_tables(b,{'form':'6-K'},'1')
        self.assertTrue(r['issues']);self.assertFalse(any(x['kind']=='financial_table_fact' for x in r['observations']))

    def test_sec_header_filer_is_issuer_only_for_registrant_forms(self):
        header=b'''<SEC-HEADER>abc\nCONFORMED SUBMISSION TYPE: 6-K\nFILER:\n\n COMPANY DATA:\n COMPANY CONFORMED NAME: Foreign Ltd.\n CENTRAL INDEX KEY: 0001505065\n</SEC-HEADER>'''
        self.assertEqual(inspect(header,{'form':'6-K'})[0],'1505065')
        ownership=header.replace(b'6-K',b'4')
        self.assertIsNone(inspect(ownership,{'form':'4'})[0])
        with self.assertRaises(ValueError):inspect(header,{'form':'8-K'})


if __name__=='__main__':unittest.main()
