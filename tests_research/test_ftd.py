import tempfile
import unittest
import zipfile
import json
from unittest.mock import patch
from pathlib import Path
from sec_research.ftd import import_zip,history,HEADER,backfill,status
from sec_research.store import Store

URL='https://www.sec.gov/files/data/fails-deliver-data/example.zip'


class FTD(unittest.TestCase):
    def package(self,path,rows,extra=None):
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('data.txt',('|'.join(HEADER)+'\r\n'+rows).encode('utf-8'))
            if extra:z.writestr(*extra)

    def test_exact_balances_and_missing_price_never_zero(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'source.zip';self.package(p,'20080915|037833100|AAPL|10000|APPLE|.\r\n20080916|037833100|AAPL|123456789012345678901234567890|APPLE|0.12345678901234567890\r\n')
            s=Store(Path(d)/'db');report=import_zip(s,p,URL)
            self.assertEqual(report['state'],'imported')
            rows=history(s,cusip='037833100')['rows']
            self.assertIsNone(rows[0]['price']);self.assertEqual(rows[0]['price_reported'],'.')
            self.assertEqual(rows[1]['quantity'],'123456789012345678901234567890')
            self.assertEqual(rows[1]['price'],'0.12345678901234567890')
            self.assertEqual([r['reporting_minimum_shares'] for r in rows],[10000,1])
            self.assertIsNone(rows[1]['issuer_cik']);self.assertIsNone(rows[1]['price_currency']);s.close()

    def test_duplicate_keys_are_source_rows_not_merged_balances(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1.00\n20261015|037833100|AAPL|200|APPLE|1.00\n')
            s=Store(Path(d)/'db');import_zip(s,p,URL)
            rows=history(s,symbol='AAPL')['rows'];self.assertEqual([r['quantity'] for r in rows],['100','200'])
            self.assertEqual([r['row_number'] for r in rows],[2,3]);s.close()

    def test_unknown_header_rolls_back_whole_member(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip'
            with zipfile.ZipFile(p,'w') as z:z.writestr('data.txt','WRONG|HEADER\n20261015|037833100|AAPL|1|APPLE|1\n')
            s=Store(Path(d)/'db');r=import_zip(s,p,URL)
            self.assertEqual(r['state'],'partial');self.assertTrue(r['failed_members'])
            self.assertEqual(s.db.execute('select count(*) from ftd_rows').fetchone()[0],0);s.close()

    def test_bad_rows_and_source_anomalies_retained_as_review(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20080915|037833100|AAPL|10|APPLE|1\n20260230|000000000|X|-1|BAD|oops\nwrong|columns\n')
            s=Store(Path(d)/'db');r=import_zip(s,p,URL)
            self.assertEqual(r['state'],'review');self.assertEqual(r['members'][0]['rows'],3)
            rows=history(s,symbol='X')['rows'];self.assertIsNone(rows[0]['settlement_date']);self.assertIsNone(rows[0]['quantity']);self.assertIsNone(rows[0]['price'])
            self.assertEqual(s.db.execute('select count(*) from ftd_row_issues').fetchone()[0],1)
            self.assertTrue(history(s,symbol='AAPL')['rows'][0]['details']['quantity_below_documented_reporting_minimum']);s.close()

    def test_cached_import_hashes_structured_rows_and_rejects_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\n')
            s=Store(Path(d)/'db');import_zip(s,p,URL);r=import_zip(s,p,URL)
            self.assertEqual(r['rows_imported_now'],0);self.assertTrue(r['members'][0]['cached'])
            with s.db:s.db.execute("update ftd_rows set quantity='999'")
            self.assertRaises(ValueError,import_zip,s,p,URL);s.close()

    def test_cp1252_description_is_losslessly_decoded(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip'
            with zipfile.ZipFile(p,'w') as z:z.writestr('data.txt',('|'.join(HEADER)+'\n').encode()+b'20261015|037833100|X|100|Caf\xe9|1\n')
            s=Store(Path(d)/'db');import_zip(s,p,URL);row=history(s,symbol='X')['rows'][0]
            self.assertEqual(row['description'],'Café');self.assertEqual(row['details']['source_encoding'],'cp1252');s.close()

    def test_publication_not_settlement_and_member_known_time(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\n')
            s=Store(Path(d)/'db');import_zip(s,p,URL)
            with s.db:s.db.execute("update ftd_members set imported_at='2026-11-26T10:00:00Z'")
            self.assertEqual(history(s,symbol='AAPL',as_of='2026-11-26T11:00:00Z')['rows'],[])
            self.assertEqual(history(s,symbol='AAPL',known_at='2026-11-26T09:59:59Z')['rows'],[])
            self.assertEqual(len(history(s,symbol='AAPL',known_at='2026-11-26T10:00:00Z')['rows']),1)
            self.assertRaises(ValueError,history,s,symbol='AAPL',known_at='2026-11-26');s.close()

    def test_multiple_members_resume_and_pagination(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';row='20261015|037833100|AAPL|100|APPLE|1\n'
            self.package(p,row,('other.txt','|'.join(HEADER)+'\n'+row))
            s=Store(Path(d)/'db');r=import_zip(s,p,URL);self.assertEqual(r['package_members'],2)
            page=history(s,symbol='AAPL',limit=1);self.assertTrue(page['has_more'])
            self.assertEqual(len(history(s,symbol='AAPL',after_id=page['next_after_id'])['rows']),1)
            self.assertEqual(import_zip(s,p,URL)['rows_imported_now'],0);s.close()

    def test_official_trailer_count_and_sum_are_controls_not_data(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|12345678901234567890|APPLE|1\nTrailer record count 1\nTrailer total quantity of shares 12345678901234567890\n')
            s=Store(Path(d)/'db');r=import_zip(s,p,URL)
            self.assertEqual(r['state'],'imported');self.assertEqual(r['rows_imported_now'],1)
            self.assertTrue(all(c['matched'] for c in r['members'][0]['trailer_checks']))
            self.assertEqual(s.db.execute('select count(*) from ftd_row_issues').fetchone()[0],0)
            self.assertEqual(import_zip(s,p,URL)['rows_imported_now'],0);s.close()

    def test_bad_trailer_is_review_and_duplicate_trailer_rolls_back(self):
        for trailer,expected in [('Trailer record count 2\nTrailer total quantity of shares 999\n','review'),
                                 ('Trailer record count 1\nTrailer record count 1\n','partial')]:
            with tempfile.TemporaryDirectory() as d:
                p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\n'+trailer)
                s=Store(Path(d)/'db');r=import_zip(s,p,URL);self.assertEqual(r['state'],expected)
                if expected=='review':self.assertTrue(any(not c['matched'] for c in r['members'][0]['trailer_checks']))
                else:self.assertEqual(s.db.execute('select count(*) from ftd_rows').fetchone()[0],0)
                s.close()

    def test_explicit_zero_trailer_proves_empty_file_but_absence_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'Trailer record count 0\nTrailer total quantity of shares 0\n')
            s=Store(Path(d)/'db');r=import_zip(s,p,URL);self.assertEqual(r['state'],'imported');self.assertEqual(r['rows_imported_now'],0);s.close()

    def test_backfill_cursor_moves_through_cached_windows_and_catalog_has_gaps(self):
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d);a=directory/'a.zip';b=directory/'b.zip'
            self.package(a,'20261015|037833100|AAPL|100|APPLE|1\n');self.package(b,'20261015|037833100|AAPL|200|APPLE|1\n')
            urls=[URL.replace('example','new'),URL.replace('example','old')]
            catalog=directory/'catalog.json';catalog.write_text(json.dumps([{'url':u} for u in urls]))
            s=Store(directory/'db')
            def downloaded(client,url,path,**kwargs):return {'artifact':'a.zip' if url==urls[1] else 'b.zip','cached':True}
            with patch('sec_research.bulk.download',side_effect=downloaded):
                first=backfill(s,object(),catalog,directory,max_packages=1)
                self.assertEqual(first['next_index'],1)
                state=status(s,catalog);self.assertEqual(state['imported_catalog_urls'],1);self.assertEqual(len(state['missing_catalog_urls']),1)
                second=backfill(s,object(),catalog,directory,start_index=first['next_index'],max_packages=1)
                self.assertTrue(second['catalog_window_finished'])
                again=backfill(s,object(),catalog,directory,max_packages=1)
                self.assertEqual(again['next_index'],1);self.assertEqual(again['results'][0]['import']['rows_imported_now'],0)
            self.assertTrue(status(s,catalog)['catalog_snapshot_complete'])
            self.assertFalse(status(s,catalog)['full_historical_coverage_confirmed']);s.close()

    def test_deferred_backfill_keeps_cursor_without_retry_loop(self):
        from sec_research.http import DeferredRequest
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d);catalog=directory/'catalog.json';catalog.write_text(json.dumps({'packages':[{'url':URL}]}))
            s=Store(directory/'db')
            with patch('sec_research.bulk.download',side_effect=DeferredRequest('cooldown',123)) as mocked:
                result=backfill(s,object(),catalog,directory)
                self.assertEqual(result['next_index'],0);self.assertEqual(result['stopped_reason'],'request_deferred');self.assertEqual(mocked.call_count,1)
            s.close()

    def test_historical_unescaped_description_pipe_recovered_against_fixed_edges(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20040901|059361105|BFUN|84455|BAM| ENTMT INC|.\nTrailer record count 1\nTrailer total quantity of shares 84455\n')
            s=Store(Path(d)/'db');r=import_zip(s,p,URL);self.assertEqual(r['state'],'imported')
            row=history(s,symbol='BFUN')['rows'][0];self.assertEqual(row['description'],'BAM| ENTMT INC')
            self.assertEqual(row['details']['description_embedded_delimiters'],1)
            self.assertTrue(all(x['matched'] for x in r['members'][0]['trailer_checks']));s.close()

    def test_clean_v2_promotion_shares_rows_and_keeps_proof(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\n')
            s=Store(Path(d)/'db');import_zip(s,p,URL)
            with s.db:s.db.execute("update ftd_members set parser='ftd-pipe-v2'")
            row_id=s.db.execute('select id from ftd_rows').fetchone()[0]
            r=import_zip(s,p,URL);self.assertEqual(r['members'][0]['promoted_from'],'ftd-pipe-v2')
            self.assertEqual(s.db.execute('select count(*) from ftd_rows').fetchone()[0],1)
            self.assertEqual(history(s,symbol='AAPL')['rows'][0]['id'],row_id)
            self.assertEqual(s.db.execute('select count(*) from ftd_parser_promotions').fetchone()[0],1);s.close()

    def test_low_space_backfill_leaves_current_cursor(self):
        from sec_research.space import LowSpace
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d);catalog=directory/'catalog.json';catalog.write_text(json.dumps([{'url':URL}]))
            s=Store(directory/'db')
            with patch('sec_research.bulk.download',side_effect=LowSpace('floor reached')):
                r=backfill(s,object(),catalog,directory)
                self.assertEqual(r['stopped_reason'],'low_space');self.assertEqual(r['next_index'],0)
            s.close()

    def test_independent_source_verifier_detects_field_corruption(self):
        from sec_research.ftd_verify import verify
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d);p=directory/'s.zip';self.package(p,'20040901|059361105|BFUN|84455|BAM| ENTMT INC|.\nTrailer record count 1\nTrailer total quantity of shares 84455\n')
            s=Store(directory/'db');imported=import_zip(s,p,URL)
            (directory/(imported['package_sha256']+'.zip')).write_bytes(p.read_bytes())
            result=verify(s,directory);self.assertTrue(result['all_selected_packages_matched']);self.assertEqual(result['rows_matched'],1)
            with s.db:s.db.execute("update ftd_rows set quantity='84454'")
            self.assertFalse(verify(s,directory)['all_selected_packages_matched']);s.close()

    def test_terminal_ctrl_z_preserved_as_control_and_trailing_data_rejected(self):
        from sec_research.ftd_verify import verify
        for suffix,expected in [('\x1a','imported'),('\x1a\r\n \t\r\n','imported'),('\x1a\n20261016|037833100|AAPL|2|APPLE|1\n','partial')]:
            with tempfile.TemporaryDirectory() as d:
                p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\nTrailer record count 1\nTrailer total quantity of shares 100\n'+suffix)
                s=Store(Path(d)/'db');r=import_zip(s,p,URL);self.assertEqual(r['state'],expected)
                if expected=='imported':
                    self.assertEqual(r['members'][0]['terminal_ctrl_z_markers'],1)
                    (Path(d)/(r['package_sha256']+'.zip')).write_bytes(p.read_bytes())
                    self.assertTrue(verify(s,d)['all_selected_packages_matched'])
                else:self.assertEqual(s.db.execute('select count(*) from ftd_rows').fetchone()[0],0)
                s.close()

    def test_independent_verifier_checks_stored_control_provenance(self):
        from sec_research.ftd_verify import verify
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\nTrailer record count 1\n')
            s=Store(Path(d)/'db');r=import_zip(s,p,URL);(Path(d)/(r['package_sha256']+'.zip')).write_bytes(p.read_bytes())
            with s.db:s.db.execute("update ftd_controls set value='2'")
            result=verify(s,d);self.assertFalse(result['all_selected_packages_matched']);self.assertIn('control-field provenance',result['packages'][0]['error']);s.close()

    def test_read_helpers_cannot_commit_callers_pending_mutation(self):
        from sec_research.ftd_verify import verify
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'s.zip';self.package(p,'20261015|037833100|AAPL|100|APPLE|1\n')
            s=Store(Path(d)/'db');import_zip(s,p,URL)
            s.db.execute("update ftd_rows set quantity='999'")
            self.assertRaises(ValueError,history,s,symbol='AAPL')
            self.assertRaises(ValueError,status,s)
            self.assertRaises(ValueError,verify,s,d)
            self.assertTrue(s.db.in_transaction);s.db.rollback()
            self.assertEqual(history(s,symbol='AAPL')['rows'][0]['quantity'],'100');s.close()
