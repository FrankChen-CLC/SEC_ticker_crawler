import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from sec_research.store import Store
from sec_research.enforcement import ingest,history,fetch,parse_catalog,parse_release,parse_order,DETAIL_VERSION,import_legacy,legacy_history

URI='https://www.sec.gov/enforcement-litigation/litigation-releases'


def catalog():
    return b'''<html><a href="/lr-99999">Unrelated navigation</a><table>
    <tr><td><time datetime="2026-11-25T01:42:27Z">Nov. 24, 2026</time></td><td>
    <div class="release-view__respondents"><a href="/lr-1">First Person</a></div>
    <div class="view-table_subfield"><span class="subfield_label">Release No.</span><span class="subfield_value">LR-100, AAER-20</span></div>
    <div class="view-table_subfield"><span class="subfield_label">File Number:</span><span class="subfield_value">3-12345</span></div></td></tr>
    <tr><td><time datetime="2026-11-23T00:00:00Z">Nov. 23, 2026</time></td><td>
    <div class="release-view__respondents"><a href="/lr-2">Second Person</a></div>
    <div class="view-table_subfield"><span class="subfield_label">Release No.</span><span class="subfield_value">LR-99</span></div></td></tr>
    </table><a href="?page=1">Next</a></html>'''


def release():
    return b'''<html><nav>$999 million final judgment</nav><h1>Person, LLC</h1>
    <div class="field--name-body"><h2>Litigation Release No. 100 / November 24, 2026</h2>
    <p>The complaint alleges losses of more than $15 million. The SEC seeks civil penalties.</p>
    <p>The prior case involved a final judgment of US$1,234.50, deemed satisfied by forfeiture.</p></div>
    <ul class="field--name-field-see-also"><li><a href="/files/complaint.pdf">SEC Complaint</a></li></ul></html>'''


class EnforcementTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_catalog_binds_row_not_global_regex_positions(self):
        rows,issues,meta=parse_catalog(catalog(),URI,'litigation_catalog');self.assertFalse(issues)
        self.assertEqual([r['data']['respondents_caption'] for r in rows],['First Person','Second Person'])
        self.assertEqual(rows[0]['data']['release_ids'],['LR-100','AAER-20'])
        self.assertEqual(rows[1]['data']['release_ids'],['LR-99'])
        self.assertNotIn('99999',str(rows));self.assertEqual(len(meta['pagination']),1)
    def test_date_display_not_utc_timestamp_day(self):
        rows,_,_=parse_catalog(catalog(),URI,'litigation_catalog')
        self.assertEqual(rows[0]['data']['release_date_reported'],'2026-11-24')
        self.assertTrue(rows[0]['data']['catalog_datetime_reported'].startswith('2026-11-25'))
    def test_catalog_release_hyphen_spacing_preserves_raw(self):
        body=catalog().replace(b'LR-100, AAER-20',b'LR- 100, AAER - 20')
        rows,issues,_=parse_catalog(body,URI,'litigation_catalog');self.assertFalse(issues)
        self.assertEqual(rows[0]['data']['release_ids'],['LR-100','AAER-20'])
        self.assertEqual(rows[0]['data']['release_number_reported'],'LR- 100, AAER - 20')
    def test_release_boundary_amount_precision_and_relief_not_outcome(self):
        rows,issues,_=parse_release(release(),URI+'/lr-100');self.assertFalse(issues)
        amounts=[r['data'] for r in rows if r['kind']=='monetary_reference']
        self.assertEqual([r['value'] for r in amounts],['15000000','1234.50'])
        self.assertIsNone(amounts[0]['currency']);self.assertEqual(amounts[1]['currency'],'USD')
        self.assertEqual(amounts[0]['qualifier_reported'],'more than')
        self.assertTrue(all(r['not_an_additive_case_total'] and r['paid_or_collectible_not_inferred'] for r in amounts))
        refs=[r['data'] for r in rows if r['kind']=='legal_stage_reference']
        self.assertTrue(all(not r['current_case_outcome_confirmed'] for r in refs))
    def test_resource_links_in_sibling_field_and_no_navigation(self):
        rows,_,_=parse_release(release(),URI+'/lr-100')
        links=[r for r in rows if r['kind']=='document_link'];self.assertEqual(len(links),1)
        self.assertEqual(links[0]['data']['document_role'],'complaint');self.assertTrue(links[0]['data']['target_not_yet_parsed'])
    def test_amount_punctuation_not_part_of_number(self):
        body=release().replace(b'more than $15 million',b'$25,000, and $1,000.50')
        rows,_,_=parse_release(body,URI+'/lr-100')
        values=[r['data']['value'] for r in rows if r['kind']=='monetary_reference']
        self.assertEqual(values,['25000','1000.50','1234.50'])
    def test_currency_spacing_and_broken_thousands_not_truncated(self):
        body=release().replace(b'more than $15 million',b'$ 25,000, and $1, 000')
        rows,_,_=parse_release(body,URI+'/lr-100')
        self.assertEqual([r['data']['value'] for r in rows if r['kind']=='monetary_reference'],['25000','1234.50'])
    def test_query_by_release_includes_body_observations(self):
        ingest(self.s,release(),URI+'/lr-100','release');r=history(self.s,'LR-100')
        self.assertEqual(len([x for x in r['rows'] if x['kind']=='monetary_reference']),2)
        self.assertTrue(all(x['parser']==DETAIL_VERSION for x in r['rows']))
        self.assertEqual(history(self.s,'LR-100',known_at='2000-01-01T00:00:00Z')['rows'],[])
    def test_catalog_aliases_and_admin_file_are_source_scoped(self):
        ingest(self.s,catalog(),URI,'aaer_catalog')
        self.assertEqual(len(history(self.s,'AAER-20')['rows']),1)
        self.assertEqual(len(history(self.s,admin_file='3-12345')['rows']),1)
        self.assertFalse(history(self.s,'LR-99999')['rows'])
    def test_cache_integrity_and_no_automatic_network_fallback(self):
        ingest(self.s,release(),URI+'/lr-100','release')
        class NoHTTP:
            def get(self,*a,**k):raise AssertionError('Unnecessary network')
        self.assertEqual(fetch(self.s,NoHTTP(),URI+'/lr-100','release')['network_requests'],0)
        with self.s.db:self.s.db.execute("UPDATE en_rows SET data='{}' WHERE kind='release_cover'")
        with self.assertRaisesRegex(ValueError,'cache damaged'):fetch(self.s,NoHTTP(),URI+'/lr-100','release')
    def test_unknown_kind_rejected_before_request(self):
        class NoHTTP:
            def get(self,*a,**k):raise AssertionError('Network before validation')
        with self.assertRaises(ValueError):fetch(self.s,NoHTTP(),URI,'unknown')
    def test_pdf_aliases_dates_and_sanctions_references(self):
        blocks=[('pdf/page[1]/block[1]','SECURITIES EXCHANGE ACT OF 1934 Release No. 123 / November 24, 2026','native_text'),
                ('pdf/page[1]/block[2]','ACCOUNTING AND AUDITING ENFORCEMENT Release No. 456 / November 24, 2026 ADMINISTRATIVE PROCEEDING File No. 3-12345','native_text'),
                ('pdf/page[2]/block[1]','Respondent is suspended. After five years, Respondent may request reinstatement.','native_text')]
        with patch('sec_research.pdftext.extract',return_value={'blocks':blocks,'issues':[],'pages':[],'native_only':True,'text_complete':True}):
            rows,issues,_=parse_order(b'%PDF');self.assertFalse(issues)
        self.assertEqual(rows[0]['data']['release_ids'],['34-123','AAER-456'])
        self.assertEqual(rows[0]['data']['administrative_file_ids'],['3-12345'])
        self.assertTrue(rows[1]['data']['eligibility_not_automatic_reinstatement'])
        self.assertIn('sanction_or_eligibility_reference',rows[1]['data']['reference_types'])
    def test_missing_main_boundary_explicit_review(self):
        r=ingest(self.s,b'<html><p>new layout</p></html>',URI+'/lr-100','release')
        self.assertEqual(r['status'],'review');self.assertEqual(r['rows'],0)
    def test_old_parser_remains_audit_only(self):
        ingest(self.s,release(),URI+'/lr-100','release')
        with self.s.db:self.s.db.execute("UPDATE en_sources SET parser='enforcement-v1'")
        self.assertEqual(history(self.s,'LR-100')['rows'],[])
        ingest(self.s,release(),URI+'/lr-100','release')
        self.assertEqual(self.s.db.execute('SELECT count(*) FROM en_sources').fetchone()[0],2)
        self.assertTrue(history(self.s,'LR-100')['rows'])
    def test_legacy_migration_read_only_claims_and_snapshots(self):
        import sqlite3,hashlib
        p=Path(self.tmp.name)/'old.sqlite';c=sqlite3.connect(p)
        c.execute('CREATE TABLE enforcement_actions(id INTEGER PRIMARY KEY,source_id TEXT,title TEXT,action_date TEXT)')
        c.execute("INSERT INTO enforcement_actions VALUES(1,'LR-100','Old caption','2026-11-25T01:42:27Z')");c.commit();c.close()
        before=hashlib.sha256(p.read_bytes()).hexdigest();r=import_legacy(self.s,p)
        self.assertEqual(before,hashlib.sha256(p.read_bytes()).hexdigest())
        self.assertEqual(legacy_history(self.s,'LR-100')['rows'][0]['data']['verification_state'],'legacy_claim_not_source_verified')
        self.assertFalse(history(self.s,'LR-100')['rows'])
        c=sqlite3.connect(p);c.execute("UPDATE enforcement_actions SET title='Revised legacy claim'");c.commit();c.close();import_legacy(self.s,p)
        with self.assertRaisesRegex(ValueError,'Multiple legacy snapshots'):legacy_history(self.s)
        self.assertEqual(len(legacy_history(self.s,snapshot=r['snapshot_sha256'])['rows']),1)
    def test_legacy_corruption_refuses_cached_success(self):
        import sqlite3
        p=Path(self.tmp.name)/'old.sqlite';c=sqlite3.connect(p)
        c.execute('CREATE TABLE enforcement_actions(id INTEGER PRIMARY KEY,source_id TEXT)');c.execute("INSERT INTO enforcement_actions VALUES(1,'LR-100')");c.commit();c.close();import_legacy(self.s,p)
        with self.s.db:self.s.db.execute("UPDATE en_legacy_claims SET data='{}'")
        with self.assertRaisesRegex(ValueError,'claim damaged'):import_legacy(self.s,p)


if __name__=='__main__':unittest.main()
