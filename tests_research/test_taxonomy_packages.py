import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from sec_research.store import Store
from sec_research.taxonomy_packages import import_package,mappings
from sec_research.pipeline import ingest_document
from sec_research.taxonomy import graph
from sec_research.http import validate_url

CAT='urn:oasis:names:tc:entity:xmlns:xml:catalog'
ROOT='https://xbrl.fasb.org/us-gaap/2024/'
SOURCE=ROOT+'us-gaap-2024.zip'
SCHEMA='<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:test"><xs:element id="odd_id" name="Assets"/></xs:schema>'

class Packages(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.s=Store(self.root/'lib.sqlite')
 def tearDown(self):self.s.close();self.tmp.cleanup()
 def package(self,body=SCHEMA,prefix='../',extra=None):
  p=self.root/'lib.zip'
  with zipfile.ZipFile(p,'w') as z:
   z.writestr('tax/META-INF/catalog.xml','<catalog xmlns="'+CAT+'"><rewriteURI uriStartString="'+ROOT+'" rewritePrefix="'+prefix+'"/></catalog>')
   z.writestr('tax/elts/test.xsd',body)
   for k,v in (extra or {}).items():z.writestr(k,v)
  return p
 def test_package_import_resumes_without_duplicate_structured_rows(self):
  p=self.package(extra={'tax/elts/two.xsd':SCHEMA.replace('odd_id','other_id')})
  r=import_package(self.s,p,SOURCE,max_members=1);self.assertFalse(r['complete'])
  r=import_package(self.s,p,SOURCE);self.assertTrue(r['complete_without_review_gaps']);self.assertEqual(r['cached_documents'],1)
  before=self.s.db.execute('SELECT count(*) FROM observations').fetchone()[0]
  self.assertEqual(import_package(self.s,p,SOURCE)['cached_documents'],2)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM observations').fetchone()[0],before)
 def test_intact_v1_documents_promote_without_duplicate_rows(self):
  p=self.package();import_package(self.s,p,SOURCE)
  with self.s.db:
   self.s.db.execute("UPDATE taxonomy_package_documents SET parser='original-taxonomy-v1'")
   self.s.db.execute("UPDATE parses SET version='original-taxonomy-v1' WHERE parser='taxonomy'")
  before=self.s.db.execute('SELECT count(*) FROM observations').fetchone()[0]
  r=import_package(self.s,p,SOURCE)
  self.assertEqual(r['promoted_compatible_documents'],1);self.assertEqual(r['processed_documents'],0)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM observations').fetchone()[0],before)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM taxonomy_package_promotions').fetchone()[0],1)
 def test_damaged_checkpoint_rebuilds_from_zip_and_keeps_parse_history(self):
  p=self.package();import_package(self.s,p,SOURCE)
  with self.s.db:self.s.db.execute('DELETE FROM observations')
  r=import_package(self.s,p,SOURCE);self.assertEqual(r['repaired_documents'],1)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM active_observations').fetchone()[0],1)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM parses').fetchone()[0],2)
  self.assertEqual(import_package(self.s,p,SOURCE)['cached_documents'],1)
 def test_external_readonly_catalog_resolves_exact_uri_and_proves_source(self):
  p=self.package();import_package(self.s,p,SOURCE)
  meta=Store(self.root/'meta.sqlite');f={'accession':'0000000001-24-000001','form':'10-K'}
  link=('''<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink"><link:definitionLink xlink:type="extended" xlink:role="urn:role"><link:loc xlink:type="locator" xlink:label="a" xlink:href="'''+ROOT+'''elts/test.xsd#odd_id"/><link:definitionArc xlink:type="arc" xlink:from="a" xlink:to="a" xlink:arcrole="urn:role"/></link:definitionLink></link:linkbase>''').encode()
  ingest_document(meta,link,'https://www.sec.gov/test_def.xml',f,document_type='EX-101.DEF')
  self.assertIsNone(graph(meta,f['accession'],kind='taxonomy_arc')['rows'][0]['data']['from_endpoint']['resolved_concept'])
  d=graph(meta,f['accession'],kind='taxonomy_arc',catalogs=[self.s.path])['rows'][0]['data']['from_endpoint']
  self.assertEqual(d['resolved_concept'],'{urn:test}Assets');self.assertEqual(d['concept_evidence'][0]['scope'],'taxonomy_package')
  self.assertEqual(len(d['concept_evidence'][0]['package_sha256']),64);meta.close()
 def test_conflicting_same_uri_versions_remain_ambiguous(self):
  p=self.package();import_package(self.s,p,SOURCE)
  p=self.package(body=SCHEMA.replace('urn:test','urn:changed'));import_package(self.s,p,SOURCE)
  from sec_research.taxonomy_packages import concept_candidates
  rows=concept_candidates(self.s.db,[ROOT+'elts/test.xsd'])
  self.assertEqual({r[2] for r in rows},{'{urn:test}Assets','{urn:changed}Assets'})
  meta=Store(self.root/'meta.sqlite');f={'accession':'0000000001-24-000001','form':'10-K'}
  body=('''<l:linkbase xmlns:l="http://www.xbrl.org/2003/linkbase" xmlns:x="http://www.w3.org/1999/xlink"><l:definitionLink x:type="extended" x:role="urn:role"><l:loc x:type="locator" x:label="a" x:href="'''+ROOT+'''elts/test.xsd#odd_id"/></l:definitionLink></l:linkbase>''').encode()
  ingest_document(meta,body,'https://www.sec.gov/test_def.xml',f,document_type='EX-101.DEF')
  endpoint=graph(meta,f['accession'],kind='taxonomy_endpoint',catalogs=[self.s.path])['rows'][0]['data']
  self.assertIsNone(endpoint['resolved_concept']);self.assertEqual(endpoint['concept_resolution'],'ambiguous_schema_identity');meta.close()
 def test_external_catalog_dtd_never_loads_network_and_entities_rejected(self):
  p=self.package()
  with zipfile.ZipFile(p,'w') as z:
   z.writestr('META-INF/catalog.xml','<!DOCTYPE catalog SYSTEM "https://evil.invalid/catalog.dtd"><catalog xmlns="'+CAT+'"><rewriteURI uriStartString="'+ROOT+'" rewritePrefix="../"/></catalog>')
   z.writestr('test.xsd',SCHEMA)
  self.assertTrue(import_package(self.s,p,SOURCE)['complete'])
  with zipfile.ZipFile(p,'w') as z:
   z.writestr('META-INF/catalog.xml','<!DOCTYPE catalog [<!ENTITY bad "boom">]><catalog/>')
  with self.assertRaises(ValueError):import_package(self.s,p,SOURCE)
 def test_unsafe_member_and_external_remapping_rejected(self):
  for kwargs in [{'prefix':'https://evil.invalid/'},{'extra':{'../evil.xsd':SCHEMA}}]:
   p=self.package(**kwargs)
   with self.assertRaises(ValueError):import_package(self.s,p,SOURCE)
 def test_sec_mirror_rule_requires_sec_publisher_and_preserves_exact_path(self):
  p=self.root/'sec.zip'
  with zipfile.ZipFile(p,'w') as z:z.writestr('2025/xbrl.sec.gov/dei/2025/dei-2025.xsd',SCHEMA)
  with zipfile.ZipFile(p) as z:
   docs,_=mappings(z,'https://xbrl.sec.gov/2025.zip');self.assertEqual(docs[0][1],'https://xbrl.sec.gov/dei/2025/dei-2025.xsd')
   with self.assertRaises(ValueError):mappings(z,SOURCE)
 def test_taxonomy_network_paths_require_explicit_opt_in(self):
  with self.assertRaises(ValueError):validate_url(SOURCE)
  self.assertEqual(validate_url(SOURCE,taxonomy_publishers=True),SOURCE)
  for u in ['https://xbrl.fasb.org.evil.invalid/us-gaap/a','http://xbrl.fasb.org/us-gaap/a','https://www.ifrs.org/random/a','https://xbrl.fasb.org:444/us-gaap/a','https://xbrl.fasb.org/us-gaap/%2e%2e/evil']:
   with self.assertRaises(ValueError):validate_url(u,taxonomy_publishers=True)

if __name__=='__main__':unittest.main()
