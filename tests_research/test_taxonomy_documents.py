import tempfile
import unittest
import zipfile
from pathlib import Path
from sec_research.store import Store
from sec_research.taxonomy_documents import fetch,transport
from sec_research.schema_components import parse
from sec_research.schema_components import import_package as import_components,query
from sec_research.taxonomy_packages import import_package as import_taxonomy
from sec_research.taxonomy_network import network
from sec_research.pipeline import ingest_document
from sec_research.http import validate_url

URI='http://www.xbrl.org/2003/example.xsd'
BODY=b'''<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:t="urn:test" targetNamespace="urn:test"><xs:complexType name="Number" id="num"><xs:simpleContent><xs:restriction base="xs:decimal"><xs:minInclusive value="0.000000000000000001"/><xs:attribute name="enabled" type="xs:boolean" default="true"/></xs:restriction></xs:simpleContent></xs:complexType><xs:element id="a" name="A" type="t:Number"/><xs:element id="b" name="B" type="t:Number"/></xs:schema>'''

class Client:
 def __init__(self,body=BODY):self.calls=[];self.body=body
 def get(self,url,**kwargs):self.calls.append(url);return {'body':self.body,'url':url,'headers':{}}

class Documents(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.s=Store(self.root/'lib.sqlite')
 def tearDown(self):self.s.close();self.tmp.cleanup()
 def test_type_tree_keeps_facets_qnames_defaults_without_raw_source(self):
  p=parse(BODY,URI);self.assertEqual(p['status'],'parsed');self.assertEqual(len(p['observations']),1)
  d=p['observations'][0]['data'];self.assertFalse(d['constraints_validated'])
  restriction=d['definition']['children'][0]['children'][0]
  self.assertEqual(restriction['resolved_qnames']['base'],'{http://www.w3.org/2001/XMLSchema}decimal')
  self.assertEqual(restriction['children'][0]['attributes']['value'],'0.000000000000000001')
  self.assertEqual(restriction['children'][1]['attributes']['default'],'true')
 def test_cached_structured_document_skips_network_and_preserves_http_identity(self):
  c=Client();r=fetch(self.s,c,URI);self.assertFalse(r['cached'])
  r=fetch(self.s,c,URI);self.assertTrue(r['cached']);self.assertEqual(c.calls,['https://www.xbrl.org/2003/example.xsd'])
  self.assertEqual(self.s.db.execute('SELECT uri FROM sources').fetchone()[0],URI)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM taxonomy_single_documents').fetchone()[0],1)
 def test_damaged_cache_never_automatically_refetches_and_explicit_repair_retains_history(self):
  c=Client();fetch(self.s,c,URI)
  with self.s.db:self.s.db.execute("UPDATE observations SET data='{}' WHERE kind='schema_component'")
  with self.assertRaises(ValueError):fetch(self.s,c,URI)
  self.assertEqual(len(c.calls),1)
  fetch(self.s,c,URI,refresh=True);self.assertEqual(len(c.calls),2)
  self.assertTrue(fetch(self.s,c,URI)['cached']);self.assertEqual(self.s.db.execute('SELECT count(*) FROM parses').fetchone()[0],4)
 def test_type_only_and_empty_schemas_are_accounted_for(self):
  c=Client(b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:simpleType name="Code"><xs:restriction base="xs:string"/></xs:simpleType></xs:schema>')
  self.assertEqual(fetch(self.s,c,URI)['state'],'parsed')
  self.assertEqual(self.s.db.execute("SELECT status FROM parses WHERE parser='taxonomy'").fetchone()[0],'not_applicable')
 def test_direct_schema_library_can_complete_document_closure_without_http_discovery(self):
  c=Client();fetch(self.s,c,URI);meta=Store(self.root/'meta.sqlite')
  f={'accession':'0000000001-24-000001','form':'10-K'}
  body=('''<l:linkbase xmlns:l="http://www.xbrl.org/2003/linkbase" xmlns:x="http://www.w3.org/1999/xlink"><l:presentationLink x:type="extended" x:role="urn:role"><l:loc x:type="locator" x:label="a" x:href="'''+URI+'''#a"/><l:loc x:type="locator" x:label="b" x:href="'''+URI+'''#b"/><l:presentationArc x:type="arc" x:from="a" x:to="b" x:arcrole="http://www.xbrl.org/2003/arcrole/parent-child"/></l:presentationLink></l:linkbase>''').encode()
  ingest_document(meta,body,'https://www.sec.gov/local_pre.xml',f,document_type='EX-101.PRE')
  r=network(meta,f['accession'],[self.s.path]);self.assertTrue(r['dependency_closure_complete'])
  self.assertEqual(r['counts'],{'effective':1});self.assertFalse(r['schema_validation_complete']);self.assertEqual(len(c.calls),1);meta.close()
 def test_multiple_source_versions_are_not_silently_selected(self):
  c=Client();fetch(self.s,c,URI);c.body=BODY.replace(b'name="A"',b'name="Changed"');fetch(self.s,c,URI,refresh=True)
  self.assertEqual(self.s.db.execute('SELECT count(*) FROM taxonomy_single_documents').fetchone()[0],2)
 def test_transport_mapping_never_changes_publisher_or_uses_http_network(self):
  self.assertEqual(transport(URI),'https://www.xbrl.org/2003/example.xsd')
  for uri in ['http://evil.invalid/2003/a.xsd','http://www.xbrl.org:80/2003/a.xsd','https://www.xbrl.org/2003/a.xsd#id','https://www.xbrl.org/other/a.xsd']:
   with self.assertRaises(ValueError):transport(uri)
  with self.assertRaises(ValueError):validate_url('https://www.w3.org/2001/xml.xsd/evil',taxonomy_publishers=True)
 def test_undefined_prefix_and_entities_are_reviewed_or_rejected(self):
  p=parse(b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:simpleType name="T"><xs:restriction base="missing:T"/></xs:simpleType></xs:schema>')
  self.assertEqual(p['status'],'review')
  self.assertEqual(parse(b'<!DOCTYPE schema [<!ENTITY a "evil">]><schema/>')['status'],'unsupported')
 def package(self):
  p=self.root/'components.zip';base='https://xbrl.fasb.org/us-gaap/2025/'
  with zipfile.ZipFile(p,'w') as z:
   z.writestr('pkg/META-INF/catalog.xml','<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog"><rewriteURI uriStartString="'+base+'" rewritePrefix="../"/></catalog>')
   z.writestr('pkg/test.xsd',BODY)
   z.writestr('pkg/empty.xsd','<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>')
  return p,base+'test.zip',base+'test.xsd'
 def test_registered_zip_suppresses_single_document_request(self):
  p,source,uri=self.package();import_taxonomy(self.s,p,source);c=Client()
  r=fetch(self.s,c,uri);self.assertEqual(r['cache_kind'],'registered_zip');self.assertFalse(c.calls)
 def test_component_package_receipts_resume_query_and_repair_corruption(self):
  p,source,uri=self.package();r=import_components(self.s,p,source)
  self.assertTrue(r['complete']);self.assertEqual(r['component_rows'],1)
  self.assertEqual(import_components(self.s,p,source)['cached_documents'],2)
  q=query(self.s,uri=uri);self.assertEqual(len(q['rows']),1);self.assertFalse(q['schema_constraints_validated'])
  with self.s.db:self.s.db.execute("UPDATE observations SET data='{}' WHERE kind='schema_component'")
  r=import_components(self.s,p,source);self.assertEqual(r['processed_documents'],1)
  self.assertEqual(query(self.s,uri=uri)['rows'][0]['data']['name'],'Number')
  self.assertEqual(import_components(self.s,p,source)['cached_documents'],2)
 def test_reserved_xml_prefix_and_no_namespace_qnames_are_preserved(self):
  p=parse(b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:attributeGroup name="G"><xs:attribute ref="xml:lang"/><xs:attribute type="LocalType"/></xs:attributeGroup></xs:schema>')
  self.assertFalse(p['issues']);children=p['observations'][0]['data']['definition']['children']
  self.assertEqual(children[0]['resolved_qnames']['ref'],'{http://www.w3.org/XML/1998/namespace}lang')
  self.assertEqual(children[1]['resolved_qnames']['type'],'LocalType')
 def test_component_import_inspects_xml_roots_instead_of_guessing_by_extension(self):
  p,source,uri=self.package()
  with zipfile.ZipFile(p,'a') as z:z.writestr('pkg/types.xml',BODY.replace(b'name="Number"',b'name="OtherNumber"'))
  r=import_components(self.s,p,source);self.assertTrue(r['complete'])
  self.assertEqual(r['mapped_documents'],3);self.assertEqual(r['component_rows'],2)
  self.assertEqual(query(self.s,uri=uri.replace('test.xsd','types.xml'))['rows'][0]['data']['name'],'OtherNumber')

if __name__=='__main__':unittest.main()
