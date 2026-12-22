import json
import tempfile
import unittest
from pathlib import Path
from sec_research.taxonomy import parse,graph
from sec_research.pipeline import ingest_document
from sec_research.store import Store

HEADER='''<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xbrldt="http://xbrl.org/2005/xbrldt">'''
LOC='''<link:loc xlink:type="locator" xlink:label="a" xlink:href="issuer.xsd#Unusual_ID"/><link:loc xlink:type="locator" xlink:label="b" xlink:href="other.xsd#Member"/>'''
ARC='''<link:definitionArc xlink:type="arc" xlink:from="a" xlink:to="b" xlink:arcrole="http://xbrl.org/int/dim/arcrole/domain-member" xbrldt:targetRole="urn:next" xbrldt:usable="false" use="prohibited" priority="2" order="1.0000000000000001"/>'''
F={'accession':'0000000001-24-000001','form':'10-K'}
URI='https://www.sec.gov/Archives/edgar/data/1/1/issuer_def.xml'

def link(content=LOC+ARC,role='urn:role'):
 return '<link:definitionLink xlink:type="extended" xlink:role="'+role+'">'+content+'</link:definitionLink>'

class Taxonomy(unittest.TestCase):
 def test_arcs_retain_dimension_flags_exact_order_and_prohibition(self):
  p=parse((HEADER+link()+'</link:linkbase>').encode(),F,'1',URI)
  self.assertEqual(p['status'],'parsed');a=next(r['data'] for r in p['observations'] if r['kind']=='taxonomy_arc')
  self.assertEqual(a['order'],'1.0000000000000001');self.assertEqual(a['use'],'prohibited')
  self.assertEqual(a['priority'],'2');self.assertEqual(a['usable'],'false');self.assertEqual(a['target_role'],'urn:next')
  self.assertFalse(a['effective_network_evaluated']);self.assertTrue(a['from_endpoint']['resolved_href'].endswith('/issuer.xsd#Unusual_ID'))
 def test_labels_are_scoped_per_extended_link_and_duplicates_expand(self):
  first=link(LOC+LOC.split('/>')[0]+'/>'+ARC)
  second=link(ARC,'urn:other')
  p=parse((HEADER+first+second+'</link:linkbase>').encode(),F,document_uri=URI)
  arcs=[r for r in p['observations'] if r['kind']=='taxonomy_arc']
  self.assertEqual(len(arcs),3);self.assertIsNone(arcs[-1]['data']['from_endpoint'])
  self.assertEqual([i['category'] for i in p['issues']],['TAXONOMY_ARC_ENDPOINT_UNRESOLVED'])
 def test_resource_text_language_and_reference_parts(self):
  resource='''<link:label xlink:type="resource" xlink:label="b" xml:lang="zh" xlink:role="urn:label">中文标签</link:label>'''
  p=parse((HEADER+link(LOC.split('/>')[0]+'/>'+resource+ARC)+'</link:linkbase>').encode(),F)
  a=next(r['data'] for r in p['observations'] if r['kind']=='taxonomy_arc')
  self.assertEqual(a['to_endpoint']['text'],'中文标签');self.assertEqual(a['to_endpoint']['language'],'zh')
 def test_schema_qnames_use_namespace_and_do_not_guess_fragment_names(self):
  body=b'''<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:p="urn:issuer" xmlns:xbrli="http://www.xbrl.org/2003/instance" targetNamespace="urn:issuer"><xs:import namespace="urn:external" schemaLocation="external.xsd"/><xs:element name="Revenue" id="Unusual_ID" type="xs:decimal" substitutionGroup="xbrli:item"/></xs:schema>'''
  p=parse(body,F,document_uri=URI);r=next(r for r in p['observations'] if r['kind']=='taxonomy_concept')
  self.assertEqual(r['concept'],'{urn:issuer}Revenue');self.assertEqual(r['data']['id'],'Unusual_ID')
  self.assertEqual(r['data']['type_qname'],'{http://www.w3.org/2001/XMLSchema}decimal')
  self.assertFalse(next(r['data']['fetched'] for r in p['observations'] if r['kind']=='taxonomy_dependency'))
 def test_xml_base_and_expansion_budget_leave_explicit_gap(self):
  body=(HEADER+link(LOC+ARC).replace('xlink:type="extended"','xml:base="../taxonomy/" xlink:type="extended"')+'</link:linkbase>').encode()
  p=parse(body,F,document_uri=URI,max_relationships=0)
  endpoint=next(r['data'] for r in p['observations'] if r['kind']=='taxonomy_endpoint')
  self.assertIn('/data/1/taxonomy/issuer.xsd#',endpoint['resolved_href'])
  self.assertTrue(any(i['category']=='TAXONOMY_RELATIONSHIP_BUDGET' for i in p['issues']))
 def test_dtd_and_wrong_namespace_rejected(self):
  for body in [b'<!DOCTYPE schema [<!ENTITY x "boom">]><schema/>',b'<schema xmlns="urn:impostor"/>',b'<link:linkbase>']:
   self.assertEqual(parse(body,F)['status'],'unsupported')
 def test_invalid_decimal_and_fractional_priority_are_explicit_issues(self):
  body=(HEADER+link(LOC+ARC.replace('priority="2"','priority="1.5"').replace('1.0000000000000001','1e3'))+'</link:linkbase>').encode()
  p=parse(body,F)
  self.assertEqual(p['status'],'review')
  self.assertEqual({i['attribute'] for i in p['issues']},{'priority','order'})
 def test_negative_integer_priority_is_valid(self):
  body=(HEADER+link(LOC+ARC.replace('priority="2"','priority="-1"'))+'</link:linkbase>').encode()
  p=parse(body,F);self.assertFalse(p['issues'])
  self.assertEqual(next(r['data']['priority'] for r in p['observations'] if r['kind']=='taxonomy_arc'),'-1')
 def test_sgml_dispatch_stores_graph_without_unparsed_inventory_issue(self):
  body=('<DOCUMENT>\n<TYPE>EX-101.DEF\n<FILENAME>issuer_def.xml\n<TEXT>\n'+HEADER+link()+'</link:linkbase>\n</TEXT>\n</DOCUMENT>').encode()
  with tempfile.TemporaryDirectory() as d:
   s=Store(Path(d)/'db.sqlite');ingest_document(s,body,URI,F,verified_issuer='1')
   r=graph(s,F['accession'],kind='taxonomy_arc',limit=1)
   self.assertEqual(len(r['rows']),1);self.assertFalse(r['effective_DTS_network_complete'])
   self.assertEqual(s.db.execute("SELECT count(*) FROM issues WHERE category='DOCUMENT_NOT_STRUCTURALLY_PARSED'").fetchone()[0],0)
   s.close()
 def test_graph_resolves_only_exact_schema_uri_and_id(self):
  schema=b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:issuer"><xs:element name="Revenue" id="Unusual_ID"/></xs:schema>'
  body=(HEADER+link()+'</link:linkbase>').encode()
  with tempfile.TemporaryDirectory() as d:
   s=Store(Path(d)/'db.sqlite')
   ingest_document(s,schema,URI.replace('_def.xml','.xsd'),F,document_type='EX-101.SCH')
   ingest_document(s,body,URI,F,document_type='EX-101.DEF')
   a=graph(s,F['accession'],kind='taxonomy_arc')['rows'][0]['data']
   self.assertEqual(a['from_endpoint']['resolved_concept'],'{urn:issuer}Revenue')
   self.assertIsNone(a['to_endpoint']['resolved_concept']);s.close()

if __name__=='__main__':unittest.main()
