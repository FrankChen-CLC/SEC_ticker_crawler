import tempfile
import unittest
from pathlib import Path

from sec_research.legacy_ownership import parse_legacy,legacy_date
from sec_research.pipeline import ingest_document,parse_document
from sec_research.store import Store
from sec_research.submission_identity import inspect
from sec_research.xmlparse import parse_ownership
from sec_research.xmlparse import load,parse
from sec_research.xmlparse import result
from sec_research.ownership import history


HEADER='''<tr><th rowspan="2">1. Title of Security</th><th rowspan="2">2. Transaction Date</th>
<th colspan="2">3. Transaction Code</th><th colspan="3">4. Securities Acquired (A) or Disposed of (D)</th>
<th rowspan="2">5. Amount of Securities Beneficially Owned Following Transactions</th>
<th rowspan="2">6. Ownership Form: Direct or Indirect</th><th rowspan="2">7. Nature of Indirect Beneficial Ownership</th></tr>
<tr><th>Code</th><th>V</th><th>Amount</th><th>(A) or (D)</th><th>Price</th></tr>'''


def document(rows):
    return ('<html><table>'+HEADER+''.join('<tr>'+''.join('<td>'+v+'</td>' for v in row)+'</tr>' for row in rows)+'</table></html>').encode()


class LegacyOwnership(unittest.TestCase):
    def test_transactions_holdings_precision_and_no_carry_forward(self):
        b=document([['Common Stock','11/21/02','S(1)','','9,007,199,254,740,993','D','$16.3738','','D',''],
                    ['Common Stock','','','','','','','78,000','I',"Children's Trust"]])
        r=parse_legacy(b,{'form':'4','filing_date':'2002-11-22'},'1045810')
        trades=[x for x in r['observations'] if x['kind']=='insider_transaction'];holdings=[x for x in r['observations'] if x['kind']=='insider_holding']
        self.assertEqual(len(trades),1);self.assertEqual(trades[0]['value'],'9007199254740993')
        self.assertEqual(trades[0]['data']['price'],'16.3738');self.assertIsNone(trades[0]['data']['currency'])
        self.assertEqual(trades[0]['event_date'],'2002-11-21');self.assertIsNone(trades[0]['data']['post_balance'])
        self.assertEqual(holdings[0]['value'],'78000');self.assertEqual(trades[0]['data']['footnote_ids'],['1'])

    def test_two_digit_year_is_not_pythons_century_pivot(self):
        self.assertEqual(legacy_date('12/06/08','2002-11-22')[0],'2008-12-06')
        self.assertEqual(legacy_date('01/01/68','1969-01-01')[0],'1968-01-01')
        self.assertIsNone(legacy_date('01/01/52','2002-01-01')[0])
        self.assertIsNone(legacy_date('11/21/02')[0])

    def test_partial_row_geometry_is_retained_as_gap(self):
        b=document([['Common Stock','11/21/02','S','','100','D','$1','50','D']])
        r=parse_legacy(b,{'form':'4','filing_date':'2002-11-22'},'1')
        self.assertFalse(any(x['kind']=='insider_transaction' for x in r['observations']))
        self.assertTrue(any(x['category']=='LEGACY_OWNERSHIP_ROW_GEOMETRY_UNRESOLVED' for x in r['issues']))

    def test_no_transaction_fanout_for_two_reporting_owners(self):
        b=document([['Common Stock','11/21/02','S','','100','D','$1','50','D','']])
        owners=[{'cik':'2','names':['A']},{'cik':'3','names':['B']}]
        r=parse_legacy(b,{'form':'4','filing_date':'2002-11-22','_verified_reporting_owners':owners},'1')
        rows=[x for x in r['observations'] if x['kind']=='insider_transaction']
        self.assertEqual(len(rows),1);self.assertEqual(len(rows[0]['data']['owners']),2);self.assertIsNone(rows[0].get('owner_cik'))

    def test_legacy_header_tag_role_and_subject_company_do_not_become_owner(self):
        b=b'''<SEC-HEADER>
CONFORMED SUBMISSION TYPE: 3
SUBJECT COMPANY:
 COMPANY CONFORMED NAME: Example Issuer
 CENTRAL INDEX KEY: 1
<REPORTING-OWNER>
 COMPANY CONFORMED NAME: Reporting Owner
 CENTRAL INDEX KEY: 2
</REPORTING-OWNER>
</SEC-HEADER>'''
        issuer,r=inspect(b,{'form':'3'});self.assertEqual(issuer,'1')
        self.assertTrue(any(x['data'].get('role')=='REPORTING-OWNER' and x['data']['cik']=='2' for x in r['observations']))
        b=b.replace(b'<REPORTING-OWNER>',b'ISSUER:')
        issuer,r=inspect(b,{'form':'3'});self.assertIsNone(issuer)
        self.assertTrue(any(x['category']=='OWNERSHIP_HEADER_ISSUER_CONFLICT' for x in r['issues']))

    def test_ascii_form3_scopes_each_owner_without_copying_designated_filer(self):
        def page(name,amount):
            return '''<TABLE>
1. Name and Address of Reporting Person     2. Date of Event
'''+name.ljust(45)+'''October 31, 1996
</TABLE><TABLE>
1. Title of Security               2. Amount of Securities          3. Ownership         4. Nature of Indirect
   (Instr. 4)                         Beneficially Owned               Form
'''+('Issuer').ljust(35)+(amount+' Class A Common Stock').ljust(33)+'''D
</TABLE>'''
        b=(page('Alpha Inc.','976,017')+page('Beta Inc.','17,882')).encode()
        r=parse_legacy(b,{'form':'3','filing_date':'1996-11-12','_verified_reporting_owners':[{'cik':'2','names':['ALPHA INC']} ]},'1')
        rows=[x for x in r['observations'] if x['kind']=='insider_holding']
        self.assertEqual([x['value'] for x in rows],['976017','17882'])
        self.assertEqual(rows[0]['data']['owners'][0]['cik'],'2');self.assertIsNone(rows[1]['data']['owners'][0]['cik'])
        self.assertEqual(rows[1]['event_date'],'1996-10-31')

    def test_plain_table_markup_dispatches_legacy_not_xml(self):
        b=document([['Common Stock','11/21/02','S','','100','D','$1','50','D','']])
        b=b.replace(b'<html>',b'').replace(b'</html>',b'')
        parsers=parse_document(b,{'form':'4','filing_date':'2002-11-22'},verified_issuer='1')
        self.assertEqual(parsers[0]['parser'],'legacy_ownership')

    def test_attachment_not_counted_as_second_transaction_form(self):
        parsers=parse_document(b'<html>Power of attorney</html>',{'form':'4'},'EX-24','1')
        self.assertEqual(parsers[0]['parser'],'ownership_attachment')

    def derivative_document(self,a,d,exercise):
        header='''<tr><th rowspan="2">1. Title of Derivative Security</th><th rowspan="2">2. Conversion or Exercise Price of Derivative Security</th>
        <th rowspan="2">3. Transaction Date</th><th rowspan="2">4. Transaction Code</th>
        <th colspan="2">5. Number of Derivative Securities Acquired (A) or Disposed of (D)</th>
        <th colspan="2">6. Date Exercisable and Expiration Date</th><th colspan="2">7. Title and Amount of Underlying Securities</th>
        <th rowspan="2">8. Price of Derivative Security</th><th rowspan="2">9. Number of Derivative Securities Beneficially Owned at End of Year</th>
        <th rowspan="2">10. Ownership Form</th><th rowspan="2">11. Nature of Indirect Ownership</th></tr>
        <tr><th>(A)</th><th>(D)</th><th>Date Exercisable</th><th>Expiration Date</th><th>Title</th><th>Amount or Number of Shares</th></tr>'''
        values=['Stock Unit',exercise,'4/30/02','A',a,d,'6/26/04','6/26/04','Common Stock','20,000','','20,000','D','']
        return ('<html><table>'+header+'<tr>'+''.join('<td>'+v+'</td>' for v in values)+'</tr></table></html>').encode()

    def test_derivative_ratio_is_not_price_and_underlying_not_transaction_quantity(self):
        r=parse_legacy(self.derivative_document('20,000','','1 for 1'),{'form':'5','filing_date':'2003-02-13'},'1')
        row=next(x for x in r['observations'] if x['kind']=='insider_transaction')
        self.assertEqual(row['unit'],'derivative_units');self.assertEqual(row['value'],'20000')
        self.assertIsNone(row['data']['exercise_price']);self.assertEqual(row['data']['conversion_ratio']['numerator'],'1')
        self.assertEqual(row['data']['underlying_quantity'],'20000');self.assertEqual(row['data']['dates']['expiration_date']['date'],'2004-06-26')
        self.assertFalse(r['issues'])

    def test_both_derivative_directions_do_not_net_or_choose_first(self):
        r=parse_legacy(self.derivative_document('20,000','1','$1'),{'form':'4','filing_date':'2003-02-13'},'1')
        row=next(x for x in r['observations'] if x['kind']=='insider_transaction')
        self.assertIsNone(row['value']);self.assertIsNone(row['data']['acquired_disposed'])
        self.assertTrue(any(x['category']=='LEGACY_DERIVATIVE_BOTH_ACQUIRED_AND_DISPOSED' for x in r['issues']))

    def test_xml_derivative_units_are_separate_from_underlying_shares(self):
        b=b'''<ownershipDocument><documentType>4</documentType><issuer><issuerCik>1</issuerCik></issuer><derivativeTable>
        <derivativeTransaction><securityTitle><value>Convertible Note</value></securityTitle>
        <conversionOrExercisePrice><value>13.375</value></conversionOrExercisePrice>
        <transactionDate><value>2003-04-30</value></transactionDate><transactionAmounts><transactionShares><value>10</value></transactionShares></transactionAmounts>
        <underlyingSecurity><underlyingSecurityTitle><value>Common Stock</value></underlyingSecurityTitle>
        <underlyingSecurityShares><value>9007199254740993</value></underlyingSecurityShares></underlyingSecurity>
        <expirationDate><value>2004-06-26</value></expirationDate></derivativeTransaction></derivativeTable></ownershipDocument>'''
        row=next(x for x in parse_ownership(b)['observations'] if x['kind']=='insider_transaction')
        self.assertEqual(row['value'],'10');self.assertEqual(row['unit'],'derivative_units')
        self.assertEqual(row['data']['underlying_security_shares'],'9007199254740993')
        self.assertEqual(row['data']['exercise_price'],'13.375');self.assertEqual(row['data']['expiration_date'],'2004-06-26')

    def test_early_edgar_xml_envelope_is_strictly_unwrapped(self):
        b=b'<XML>\n<?xml version="1.0"?><ownershipDocument><noSecuritiesOwned>1</noSecuritiesOwned><issuer><issuerCik>1</issuerCik></issuer></ownershipDocument>\n</XML>'
        r=parse(b,{'form':'3'});self.assertEqual(r['parser'],'ownership');self.assertFalse(r['issues'])
        with self.assertRaises(ValueError):load(b'<XML><!DOCTYPE x><ownershipDocument/></XML>')
        self.assertEqual(parse(b.replace(b'</XML>',b''),{'form':'3'})['status'],'unsupported')

    def test_x0101_form3_security_tags_are_holdings_not_transactions(self):
        b=b'''<ownershipDocument><schemaVersion>X0101</schemaVersion><documentType>3</documentType>
        <periodOfReport>2003-07-07</periodOfReport><issuer><issuerCik>1</issuerCik></issuer>
        <nonDerivativeSecurity><securityTitle><value>Common Stock</value></securityTitle><transactionAmounts>
        <transactionShares><value>3819</value></transactionShares></transactionAmounts></nonDerivativeSecurity>
        <derivativeSecurity><securityTitle><value>Option</value></securityTitle><underlyingSecurity>
        <underlyingSecurityShares><value>648</value></underlyingSecurityShares></underlyingSecurity></derivativeSecurity></ownershipDocument>'''
        r=parse_ownership(b);rows=[x for x in r['observations'] if x['kind']=='insider_holding']
        self.assertEqual(len(rows),2);self.assertEqual(rows[0]['value'],'3819');self.assertIsNone(rows[1]['value'])
        self.assertEqual(rows[1]['data']['underlying_security_shares'],'648');self.assertEqual(rows[1]['data']['quantity_basis'],'not_reported_in_legacy_schema')
        self.assertFalse(any(x['kind']=='insider_transaction' for x in r['observations']));self.assertFalse(r['issues'])

    def test_unrecognized_xml_security_layout_does_not_silently_pass_empty(self):
        r=parse_ownership(b'<ownershipDocument><issuer><issuerCik>1</issuerCik></issuer><securitiesV999/></ownershipDocument>')
        self.assertTrue(any(x['category']=='OWNERSHIP_NO_SECURITY_ROWS_OR_EXPLICIT_NONE' for x in r['issues']))

    def test_history_keeps_amendment_and_group_rows_without_counting_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'test.sqlite')
            for i,form in enumerate(['4','4/A','4']):
                f={'accession':'0000000001-02-00000'+str(i+1),'form':form,'accepted_at':'2002-11-22T14:00:00Z' if i<2 else None}
                row={'kind':'insider_transaction','issuer_cik':'1','event_date':'2002-11-21','value':'100','locator':'/trade',
                     'data':{'owners':[{'cik':'2'},{'cik':'3'}]}}
                s.ingest(str(i).encode(),'https://www.sec.gov/'+str(i),f,result('ownership',[row]))
            first=history(s,owner='2',limit=1);self.assertTrue(first['has_more']);self.assertEqual(len(first['rows']),1)
            second=history(s,owner='2',limit=2,after_id=first['next_after_id']);self.assertEqual(len(second['rows']),2)
            at=history(s,issuer='1',as_of='2002-11-22T14:00:00Z');self.assertEqual(len(at['rows']),2)
            self.assertEqual([r['is_amendment'] for r in at['rows']],[False,True])
            self.assertFalse(history(s,owner='9')['rows']);self.assertFalse(at['current_positions_inferred']);s.close()

    def test_history_rejects_ambiguous_times_and_invalid_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'test.sqlite')
            for kwargs in ({},{'issuer':'0'},{'issuer':'1','as_of':'2002-01-01'},
                           {'issuer':'1','start':'2002-12-01','end':'2002-01-01'},{'issuer':'1','limit':0}):
                with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):history(s,**kwargs)
            s.close()


if __name__=='__main__':unittest.main()
