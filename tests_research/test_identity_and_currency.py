import json
import tempfile
import unittest
from pathlib import Path
from sec_research.identity import import_exchange_tickers
from sec_research.store import Store
from sec_research.queries import currency_audit,facts
from sec_research.xmlparse import result
from sec_research.pipeline import ingest_document


class IdentityCurrency(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.store=Store(self.root/'db.sqlite')
    def tearDown(self):self.store.close();self.tmp.cleanup()

    def test_unknown_exchange_is_retained_without_asserting_us_common_stock(self):
        b=json.dumps({'fields':['cik','name','ticker','exchange'],'data':[[1,'Foreign Ltd.','FADR','Nasdaq'],[2,'Unknown','XYZ',None]]}).encode()
        r=import_exchange_tickers(self.store,b,'https://www.sec.gov/files/company_tickers_exchange.json')
        self.assertEqual(r['unknown_exchange_rows'],1)
        row=self.store.db.execute("SELECT security_type,exchange FROM listing_observations WHERE symbol='XYZ'").fetchone()
        self.assertEqual(tuple(row),('unknown',''))

    def test_currency_switch_same_period_never_overwrites_or_converts(self):
        filing={'accession':'0000000001-26-000001','form':'20-F'}
        rows=[{'kind':'financial_fact','issuer_cik':'1','concept':'ifrs-full:Revenue','value':'100.00000001','unit':unit,
               'period_start':'2025-01-01','period_end':'2025-12-31','locator':'/facts/'+unit} for unit in ['CAD','USD']]
        self.store.ingest(b'facts','https://www.sec.gov/facts',filing,result('fixture',rows))
        audit=currency_audit(self.store,'1','ifrs-full:Revenue')
        self.assertEqual(audit['series'][0]['status'],'requires_reporting_basis_selection')
        self.assertEqual(audit['same_interval_with_multiple_currencies'][0]['currencies'],['CAD','USD'])
        self.assertEqual(len(facts(self.store,'1')),2)

    def test_submission_graphics_are_inventory_gaps_not_silent_text_success(self):
        b=b'''<SEC-HEADER>abc\nCONFORMED SUBMISSION TYPE: 6-K\nPUBLIC DOCUMENT COUNT: 2\nFILER:\n CENTRAL INDEX KEY: 1\n</SEC-HEADER>
        <DOCUMENT>\n<TYPE>6-K\n<FILENAME>a.htm\n<TEXT><html><p>Report</p></html></TEXT></DOCUMENT>
        <DOCUMENT>\n<TYPE>GRAPHIC\n<FILENAME>statement.jpg\n<TEXT>encoded</TEXT></DOCUMENT>'''
        out=ingest_document(self.store,b,'https://www.sec.gov/bundle.txt',{'accession':'0000000001-26-000001','form':'6-K'})
        self.assertTrue(any(r['status']=='review' for r in out))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM issues WHERE category='DOCUMENT_NOT_STRUCTURALLY_PARSED'").fetchone()[0],1)
        data=json.loads(self.store.db.execute("SELECT data FROM observations WHERE kind='foreign_current_report'").fetchone()[0])
        self.assertEqual(data['issuer_basis'],'SEC_header_filer')


if __name__=='__main__':unittest.main()
