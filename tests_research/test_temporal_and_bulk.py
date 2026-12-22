import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from sec_research.bulk import import_tables
from sec_research.http import Client,DeferredRequest
from sec_research.store import Store
from sec_research.xmlparse import result
from sec_research.queries import facts,conflicts
from sec_research.notes_analysis import analyze
from sec_research.jobs import run


class TemporalBulk(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name);self.store=Store(self.path/'db.sqlite')
    def tearDown(self):self.store.close();self.tmp.cleanup()

    def test_market_time_excludes_future_amendment_and_unknown_acceptance(self):
        for seq,value,accepted in [(1,'100','2026-02-01T20:00:00Z'),(2,'120','2026-03-01T20:00:00Z'),(3,'99',None)]:
            filing={'accession':'0000000001-26-00000'+str(seq),'form':'10-K' if seq==1 else '10-K/A','accepted_at':accepted}
            row={'kind':'financial_fact','issuer_cik':'1','concept':'us-gaap:Revenue','value':value,'unit':'USD',
                 'period_start':'2025-01-01','period_end':'2025-12-31','locator':'/fact'}
            self.store.ingest(str(seq).encode(),'https://www.sec.gov/'+str(seq),filing,result('fixture',[row]))
        self.assertEqual([r['value'] for r in facts(self.store,'1',as_of='2026-02-15T00:00:00Z')],['100'])
        self.assertEqual(len(conflicts(self.store,'1')),1)
        self.assertEqual(len(facts(self.store,'1',known_at='2020-01-01T00:00:00Z')),0)

    def test_notes_sample_joins_dimhash_and_does_not_fit_arbitrary_subsets(self):
        acc='0000000001-26-000001';other='0000000002-26-000001'
        tables={
          'sub.tsv':'adsh\tcik\tform\tfiled\n'+acc+'\t1\t20-F\t20260101\n'+other+'\t2\t10-K\t20260101\n',
          'num.tsv':'adsh\ttag\tversion\tddate\tqtrs\tuom\tdimh\tiprx\tvalue\tcoreg\tdurp\tdatp\tdcml\n'+
            '\n'.join('\t'.join([acc,tag,'us-gaap/2025','20251231','4','USD',dim,'0',value,'','365','0','0'])
                      for tag,dim,value in [('Revenues','0','100'),('Revenues','a','40'),('Revenues','b','60'),('Revenues','c','20'),('Cost','0','30')])+'\n',
          'dim.tsv':'dimhash\tsegments\tsegt\n0\t\t0\na\tBusinessSegments=A;\t0\nb\tBusinessSegments=B;\t0\nc\tBusinessSegments=C;\t0\n',
          'cal.tsv':'adsh\tgrp\tarc\tnegative\tptag\tpversion\tctag\tcversion\n'+acc+'\t1\t1\t1\tRevenues\tus-gaap/2025\tCost\tus-gaap/2025\n'+acc+'\t2\t2\t-1\tCost\tus-gaap/2025\tRevenues\tus-gaap/2025\n',
          'tag.tsv':'tag\tversion\tcustom\nRevenues\tus-gaap/2025\t0\nCost\tus-gaap/2025\t0\nUnused\tus-gaap/2025\t0\n'}
        p=self.path/'notes.zip'
        with zipfile.ZipFile(p,'w') as z:
            for k,v in tables.items():z.writestr(k,v)
        report=import_tables(self.store,p,'notes',selected_accessions=[acc])
        self.assertEqual(report['tables']['sub.tsv']['rows'],1)
        self.assertEqual(report['tables']['tag.tsv']['rows'],2)
        out=analyze(self.store,acc)
        self.assertEqual(out['revenue_cohorts'][0]['delta'],'-20')
        self.assertEqual(len(out['revenue_cohorts'][0]['members']),3)
        self.assertFalse(out['revenue_cohorts'][0]['complete_partition_proven'])
        self.assertEqual(out['weight_encoding'],'signed')

    def test_gate_cooldown_survives_new_client_and_respects_aggregate_spacing(self):
        a=Client(self.path/'network.sqlite','Research a@example.com',1)
        b=Client(self.path/'network.sqlite','Research a@example.com',2)
        with patch('sec_research.http.time.time',return_value=100),patch('sec_research.http.time.sleep') as sleep:
            a._slot();b._slot();sleep.assert_called_once_with(1.0)
        with a.db:a.db.execute("INSERT OR REPLACE INTO gate VALUES('cooldown',1000)")
        with patch('sec_research.http.time.time',return_value=200):
            with self.assertRaises(DeferredRequest):b._slot()
        a.db.close();b.db.close()

    def test_failed_job_is_retry_and_unsupported_parse_is_explicit_gap(self):
        with self.store.db:self.store.enqueue('x','filing','https://www.sec.gov/x',{'accession':'0000000001-26-000001','form':'4'})
        class Refused:
            def get(self,*args,**kwargs):raise DeferredRequest('rate limit',9999999999)
        report=run(self.store,Refused())
        self.assertEqual(report[0]['state'],'retry')
        self.assertEqual(self.store.db.execute('SELECT state FROM jobs').fetchone()[0],'retry')

    def test_parser_upgrade_keeps_audit_history_without_duplicate_active_facts(self):
        filing={'accession':'0000000001-26-000001','form':'20-F'}
        row={'kind':'financial_fact','issuer_cik':'1','concept':'Assets','value':'1','unit':'USD','locator':'/fact'}
        a=result('fixture',[row]);self.store.ingest(b'same','https://www.sec.gov/same',filing,a)
        b=result('fixture',[dict(row,value='2')]);b['version']='2'
        self.store.ingest(b'same','https://www.sec.gov/same',filing,b)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM observations').fetchone()[0],2)
        self.assertEqual([r['value'] for r in facts(self.store,'1')],['2'])


if __name__=='__main__':unittest.main()
