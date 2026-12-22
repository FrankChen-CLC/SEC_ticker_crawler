import json
import tempfile
import unittest
import io
from contextlib import redirect_stdout
from pathlib import Path
from sec_research.store import Store
from sec_research.filingparse import parse_ix
from sec_research.inline_contexts import ingest
from sec_research.queries import facts
from sec_research.dimensions import audit_facts

BODY=b'''<html xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:t="urn:test"><body><!--old--><xbrli:context id="c"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:instant>2024-12-31</xbrli:instant></xbrli:period></xbrli:context><xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit><ix:nonFraction name="t:P" contextRef="c" unitRef="u">1</ix:nonFraction></body></html>'''
F={'accession':'0000000001-24-000001','form':'10-K','accepted_at':'2024-05-01T00:00:00Z'}
URI='https://www.sec.gov/test.htm'

class ContextVersions(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite')
  old=parse_ix(BODY,F);old['version']='4'
  for r in old['observations']:
   r['data'].pop('concept_expanded',None);r['data']['context'].pop('dimension_issues',None);r['data']['context'].pop('non_dimensional_content',None)
  self.original=self.s.ingest(BODY,URI,F,old)
  with self.s.db:self.s.db.execute("UPDATE sources SET fetched_at='2024-05-02T00:00:00Z'")
 def tearDown(self):self.s.close();self.tmp.cleanup()
 def test_changed_bytes_equal_values_add_contexts_without_duplicate_numeric_facts(self):
  r=ingest(self.s,BODY.replace(b'old',b'new'),URI,F)
  self.assertTrue(r['stored_legacy_multiset_equal']);self.assertEqual(r['uniquely_matched_legacy_facts'],1)
  self.assertEqual(r['unique_contexts'],1);self.assertEqual(r['numeric_observations_added'],0)
  self.assertEqual(len(facts(self.s,'1')),1)
  self.assertEqual(len(facts(self.s,'1',known_at='2024-05-03T00:00:00Z')),1)
  self.assertEqual(self.s.db.execute("SELECT count(*) FROM sources WHERE uri=?",(URI,)).fetchone()[0],2)
 def test_value_changes_stay_unmatched_and_do_not_overwrite_prior_value(self):
  r=ingest(self.s,BODY.replace(b'old',b'new').replace(b'>1</ix:',b'>2</ix:'),URI,F)
  self.assertFalse(r['stored_legacy_multiset_equal']);self.assertEqual(r['unmatched_current_facts'],1)
  self.assertEqual(facts(self.s,'1')[0]['value'],'1')
  data=json.loads(self.s.db.execute("SELECT data FROM active_observations WHERE kind='dimension_fact_binding'").fetchone()[0])
  self.assertEqual(data['reported_value'],'2')
 def test_binding_pagination_never_falls_back_to_legacy_facts_after_last_page(self):
  ingest(self.s,BODY.replace(b'old',b'new'),URI,F)
  first=audit_facts(self.s,F['accession'],limit=1)
  self.assertEqual(len(first['rows']),1)
  last=audit_facts(self.s,F['accession'],limit=1,after_id=first['rows'][0]['id'])
  self.assertFalse(last['rows']);self.assertIsNone(last['next_after_id'])
  self.assertEqual(first['snapshot_fingerprint'],last['snapshot_fingerprint']);self.assertFalse(self.s.db.in_transaction)
 def test_one_context_is_shared_by_multiple_fact_bindings(self):
  two=BODY.replace(b'</body>',b'<ix:nonFraction name="t:Q" contextRef="c" unitRef="u">3</ix:nonFraction></body>')
  r=ingest(self.s,two,URI,F)
  self.assertEqual(r['financial_fact_bindings'],2);self.assertEqual(r['unique_contexts'],1)
 def test_cli_contexts_only_does_not_route_through_numeric_ingestion(self):
  from sec_research.cli import main
  path=Path(self.tmp.name)/'test.htm';path.write_bytes(BODY.replace(b'old',b'new'))
  output=io.StringIO()
  with redirect_stdout(output):
   main(['--db',str(self.s.path),'parse-file',str(path),'--form','10-K','--accession',F['accession'],'--source-url',URI,'--contexts-only'])
  self.assertEqual(json.loads(output.getvalue())['numeric_observations_added'],0)
  self.assertEqual(len(facts(self.s,'1')),1)
 def test_conflicting_context_id_is_preserved_as_a_dimension_review_gap(self):
  changed=BODY.replace(b'</xbrli:context>',b'</xbrli:context><xbrli:context id="c"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">2</xbrli:identifier></xbrli:entity></xbrli:context>')
  r=parse_ix(changed,F)
  self.assertIn('CONFLICTING_CONTEXT_ID',r['observations'][0]['data']['context']['dimension_issues'])

if __name__=='__main__':unittest.main()
