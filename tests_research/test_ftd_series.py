import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from sec_research.ftd import import_zip,HEADER
from sec_research.ftd_series import series
from sec_research.store import Store


class FTDSeries(unittest.TestCase):
    def add(self,store,directory,name,rows):
        path=Path(directory)/(name+'.zip')
        with zipfile.ZipFile(path,'w') as z:
            # Distinct official archive vintages can contain identical data rows.
            z.comment=name.encode();z.writestr('data.txt','|'.join(HEADER)+'\n'+rows)
        return import_zip(store,path,'https://www.sec.gov/files/data/fails-deliver-data/'+name+'.zip')

    def test_overlapping_sources_are_not_summed_and_evidence_remains(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db');row='20040401|000375204|ABB|534157|ABB LTD ADS|.\n'
            self.add(s,d,'q1',row);self.add(s,d,'q2',row)
            result=series(s,'000375204');self.assertEqual(len(result['rows']),1)
            point=result['rows'][0];self.assertEqual(point['quantity'],'534157');self.assertEqual(point['observation_count'],2)
            self.assertEqual(point['price_status'],'not_reported');self.assertEqual(len(point['sources']),2)
            self.assertEqual(len({r['package_sha256'] for r in point['sources']}),2)
            self.assertIsNone(point['issuer_cik']);s.close()

    def test_quantity_and_price_conflicts_never_choose_latest(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db')
            self.add(s,d,'one','20261015|037833100|AAPL|100|APPLE|1.01\n')
            self.add(s,d,'two','20261015|037833100|AAPL|200|APPLE|1.02\n')
            point=series(s,'037833100')['rows'][0]
            self.assertEqual(point['resolution'],'conflicting_measures');self.assertIsNone(point['quantity']);self.assertIsNone(point['price'])
            self.assertEqual(point['quantity_candidates'],['100','200']);self.assertTrue(point['has_measure_conflict']);s.close()

    def test_price_scale_equivalence_and_missing_price_not_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db')
            for name,price in [('one','1.00'),('two','1.0'),('three','.')]:
                self.add(s,d,name,'20261015|037833100|AAPL|100|APPLE|'+price+'\n')
            point=series(s,'037833100')['rows'][0]
            self.assertEqual(point['price'],'1');self.assertEqual(point['price_status'],'partially_reported')
            self.assertFalse(point['has_measure_conflict']);self.assertEqual(point['missing_price_observations'],1)
            self.assertEqual(sorted(r['price_reported'] for r in point['sources']),['.','1.0','1.00']);s.close()

    def test_precision_not_rounded_by_decimal_context(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db');price='0.'+'1234567890'*8
            self.add(s,d,'one','20261015|037833100|AAPL|123456789012345678901234567890|APPLE|'+price+'\n')
            point=series(s,'037833100')['rows'][0]
            self.assertEqual(point['quantity'],'123456789012345678901234567890')
            self.assertEqual(point['price'],price.rstrip('0'));s.close()

    def test_identity_text_changes_not_mapped_or_turned_into_measure_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db')
            self.add(s,d,'one','20261015|037833100|OLD|100|OLD NAME|1\n')
            self.add(s,d,'two','20261015|037833100|NEW|100|NEW NAME|1\n')
            point=series(s,'037833100')['rows'][0]
            self.assertTrue(point['identity_texts_differ']);self.assertFalse(point['identity_mapping_confirmed'])
            self.assertEqual(point['quantity'],'100');self.assertEqual(point['resolution'],'consistent_measures');s.close()

    def test_time_filters_and_immutable_pagination_fingerprint(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db')
            self.add(s,d,'one','20261015|037833100|AAPL|100|APPLE|1\n20261016|037833100|AAPL|200|APPLE|1\n')
            first=series(s,'037833100',limit=1);self.assertTrue(first['has_more'])
            second=series(s,'037833100',after_date=first['next_after_date'],snapshot=first['snapshot'])
            self.assertEqual(second['rows'][0]['quantity'],'200')
            self.assertFalse(series(s,'037833100',as_of='2026-11-26T00:00:00Z')['rows'])
            self.assertFalse(series(s,'037833100',known_at='2000-01-01T00:00:00Z')['rows'])
            self.add(s,d,'two','20261015|037833100|AAPL|101|APPLE|1\n')
            self.assertRaises(ValueError,series,s,'037833100',after_date=first['next_after_date'],snapshot=first['snapshot'])
            self.assertFalse(s.db.in_transaction);s.close()

    def test_source_budget_stops_false_consensus_and_anomalies_are_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db')
            self.add(s,d,'many','20261015|037833100|AAPL|100|APPLE|1\n'*101)
            point=series(s,'037833100')['rows'][0]
            self.assertEqual(point['resolution'],'review_source_budget');self.assertEqual(point['observation_count'],101)
            self.assertIsNone(point['quantity']);self.assertEqual(len(point['sources']),100)
            self.assertIsNone(point['has_measure_conflict']);self.assertIsNone(point['price_candidates'])
            self.add(s,d,'anomaly','20080915|000375204|ABB|10|ABB|1\n')
            point=series(s,'000375204')['rows'][0]
            self.assertEqual(point['resolution'],'review_source_anomaly');s.close()

    def test_validation_and_query_do_not_commit_callers_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db');self.add(s,d,'one','20261015|037833100|AAPL|100|APPLE|1\n')
            self.assertRaises(ValueError,series,s,'037833100',start='2026-10-16',end='2026-10-15')
            self.assertRaises(ValueError,series,s,'037833100',known_at='2026-11-26')
            self.assertRaises(ValueError,series,s,'037833100',limit=501)
            self.assertRaises(ValueError,series,s,'037833100',after_date='2026-10-15')
            s.db.execute("update ftd_rows set description='PENDING'")
            self.assertRaises(ValueError,series,s,'037833100');self.assertTrue(s.db.in_transaction)
            s.db.rollback();self.assertEqual(series(s,'037833100')['rows'][0]['sources'][0]['description'],'APPLE');s.close()

    def test_known_at_keeps_pagination_stable_when_later_sources_arrive(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db');self.add(s,d,'one','20261015|037833100|AAPL|100|APPLE|1\n20261016|037833100|AAPL|200|APPLE|1\n')
            with s.db:s.db.execute("update ftd_members set imported_at='2026-11-01T00:00:00Z'")
            cutoff='2026-11-15T00:00:00Z';first=series(s,'037833100',limit=1,known_at=cutoff)
            self.add(s,d,'two','20261015|037833100|AAPL|101|APPLE|1\n')
            with s.db:s.db.execute("update ftd_members set imported_at='2026-11-16T00:00:00Z' where id=(select max(id) from ftd_members)")
            second=series(s,'037833100',after_date=first['next_after_date'],known_at=cutoff,snapshot=first['snapshot'])
            self.assertEqual(second['rows'][0]['quantity'],'200')
            self.assertEqual(first['snapshot'],second['snapshot'])
            self.assertFalse(series(s,'037833100')['rows'][0]['quantity']);s.close()
