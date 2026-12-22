import tempfile
import unittest
import zipfile
from pathlib import Path
from sec_research.taxonomy_network import evaluate,network
from sec_research.taxonomy import LINK
from sec_research.store import Store
from sec_research.pipeline import ingest_document
from sec_research.taxonomy_packages import import_package


def arc(key,priority='0',use='optional',role='urn:role',attrs=None):
 d={'link_qname':'{'+LINK+'}presentationLink','arc_qname':'{'+LINK+'}presentationArc','link_role':role,
   'arcrole':'http://www.xbrl.org/2003/arcrole/parent-child','priority':priority,'use':use,'attributes':attrs or {},
   'from_endpoint':{'fragment_identity':['urn:doc','a','sha'],'resolved_concept':'{urn:test}A'},
   'to_endpoint':{'fragment_identity':['urn:doc','b','sha'],'resolved_concept':'{urn:test}B'}}
 return {'key':key,'data':d,'source_uri':'urn:doc','source_sha256':'sha'}

class Network(unittest.TestCase):
 def states(self,rows,complete=True):return {r['key']:r['state'] for r in evaluate(rows,complete)['decisions']}
 def test_highest_prohibition_excludes_all_equivalent_optional_arcs(self):
  self.assertEqual(self.states([arc('a','0'),arc('b','2','prohibited'),arc('c','1')]),{'a':'prohibited','b':'prohibiting','c':'prohibited'})
 def test_higher_optional_overrides_lower_prohibitor_and_negative_priorities(self):
  self.assertEqual(self.states([arc('a','-1','prohibited'),arc('b','0'),arc('c','-2')]),{'a':'prohibiting','b':'effective','c':'overridden'})
 def test_equal_top_priorities_have_deterministic_one_winner(self):
  self.assertEqual(self.states([arc('b'),arc('a')]),{'a':'effective','b':'equivalent_duplicate'})
  self.assertEqual(self.states([arc('a','2'),arc('b','2','prohibited')]),{'a':'prohibited','b':'prohibiting'})
 def test_base_roles_and_nonexempt_attributes_do_not_collapse(self):
  rows=[arc('a','0',role='urn:one'),arc('b','5','prohibited',role='urn:two'),arc('c','0',attrs={'order':'2'})]
  self.assertEqual(self.states(rows),{'a':'effective','b':'prohibiting','c':'effective'})
  rows=[arc('a','0',attrs={'preferredLabel':'urn:one'}),arc('b','1','prohibited',attrs={'preferredLabel':'urn:two'})]
  self.assertEqual(self.states(rows)['a'],'effective')
 def test_decimal_equivalence_is_exact_and_default_order_is_one(self):
  self.assertEqual(self.states([arc('a','0',attrs={'order':'1.000'}),arc('b','1')])['a'],'overridden')
  self.assertEqual(self.states([arc('a',attrs={'order':'1.00000000000000001'}),arc('b',attrs={'order':'1.00000000000000002'})]),{'a':'effective','b':'effective'})
 def test_unknown_psvi_type_or_missing_endpoint_blocks_entire_base_set(self):
  rows=[arc('a'),arc('b','2',attrs={'{urn:custom}weight':'1'})]
  self.assertTrue(all(v=='unresolved_base_set' for v in self.states(rows).values()))
  bad=arc('b');bad['data']['to_endpoint']=None
  self.assertTrue(all(v=='unresolved_base_set' for v in self.states([arc('a'),bad]).values()))
 def test_incomplete_closure_never_labels_candidates_effective(self):
  self.assertEqual(self.states([arc('a')],False),{'a':'provisional_effective'})
  self.assertFalse(evaluate([arc('a')],False)['supported_networks_complete'])
  result=evaluate([arc('a'),arc('b','2','prohibited')],False)
  self.assertTrue(all(not r['decision_final_in_discovered_closure'] for r in result['decisions']))
 def test_identical_qnames_in_different_xml_fragments_are_distinct(self):
  a=arc('a');b=arc('b','3','prohibited');b['data']['from_endpoint']['fragment_identity'][0]='urn:other'
  self.assertEqual(self.states([a,b])['a'],'effective')
 def test_missing_calculation_weight_and_invalid_use_are_gaps(self):
  a=arc('a');a['data']['arc_qname']='{'+LINK+'}calculationArc'
  a['data']['link_qname']='{'+LINK+'}calculationLink'
  self.assertEqual(self.states([a])['a'],'unresolved_base_set')
  self.assertEqual(self.states([arc('b',use='unknown')])['b'],'unresolved_base_set')
 def test_dimensional_boolean_defaults_normalize_without_merging_false(self):
  rows=[arc('a'),arc('b','2',attrs={'{http://xbrl.org/2005/xbrldt}usable':'1'})]
  for row in rows:
   row['data'].update(arc_qname='{'+LINK+'}definitionArc',link_qname='{'+LINK+'}definitionLink',arcrole='http://xbrl.org/int/dim/arcrole/domain-member')
  self.assertEqual(self.states(rows)['a'],'overridden')
  rows[1]['data']['attributes']['{http://xbrl.org/2005/xbrldt}usable']='false'
  self.assertEqual(self.states(rows)['a'],'effective')
 def test_xbrl_specification_example_six_a_through_f(self):
  rows=[arc('A','1'),arc('B','2','prohibited')]
  self.assertEqual(self.states(rows)['A'],'prohibited')
  rows.append(arc('C','3','prohibited'));self.assertEqual(self.states(rows)['A'],'prohibited')
  rows.append(arc('D','4'));self.assertEqual(self.states(rows)['D'],'effective')
  rows.append(arc('E','4'));self.assertEqual(self.states(rows)['E'],'equivalent_duplicate')
  rows.append(arc('F','4','prohibited'))
  self.assertTrue(all(self.states(rows)[k]=='prohibited' for k in ['A','D','E']))
 def test_weight_and_link_type_are_noninterchangeable_and_xlink_title_exempt(self):
  a=arc('a',attrs={'weight':'1'});b=arc('b','1','prohibited',attrs={'weight':'-1'})
  self.assertEqual(self.states([a,b])['a'],'effective')
  b=arc('b','1','prohibited',attrs={'{http://www.w3.org/1999/xlink}title':'different'})
  self.assertEqual(self.states([arc('a'),b])['a'],'prohibited')
  b['data']['link_qname']='{'+LINK+'}otherLink'
  self.assertEqual(self.states([arc('a'),b])['a'],'effective')
 def test_only_reachable_library_documents_enter_the_network(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);lib=Store(root/'library.sqlite');meta=Store(root/'meta.sqlite');p=root/'package.zip'
   uri='https://xbrl.fasb.org/us-gaap/2024/'
   schema='<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:test"><xs:element id="a" name="A"/><xs:element id="b" name="B"/></xs:schema>'
   link='''<l:linkbase xmlns:l="http://www.xbrl.org/2003/linkbase" xmlns:x="http://www.w3.org/1999/xlink"><l:presentationLink x:type="extended" x:role="urn:role"><l:loc x:type="locator" x:label="a" x:href="'''+uri+'''used.xsd#a"/><l:loc x:type="locator" x:label="b" x:href="'''+uri+'''used.xsd#b"/><l:presentationArc x:type="arc" x:from="a" x:to="b" x:arcrole="http://www.xbrl.org/2003/arcrole/parent-child"/></l:presentationLink></l:linkbase>'''
   with zipfile.ZipFile(p,'w') as z:
    z.writestr('pkg/META-INF/catalog.xml','<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog"><rewriteURI uriStartString="'+uri+'" rewritePrefix="../"/></catalog>')
    z.writestr('pkg/used.xsd',schema);z.writestr('pkg/unrelated.xml',link.replace('<l:presentationArc ','<l:presentationArc use="prohibited" priority="9" '))
   import_package(lib,p,uri+'test.zip')
   f={'accession':'0000000001-24-000001','form':'10-K'}
   ingest_document(meta,link.encode(),'https://www.sec.gov/local_pre.xml',f,document_type='EX-101.PRE')
   r=network(meta,f['accession'],catalogs=[lib.path]);self.assertTrue(r['dependency_closure_complete'])
   self.assertEqual(r['counts'],{'effective':1});self.assertEqual(len(r['documents']),2)
   self.assertFalse(r['schema_validation_complete']);meta.close();lib.close()
 def test_local_dependency_closure_resolves_cycles_and_budgets(self):
  with tempfile.TemporaryDirectory() as d:
   s=Store(Path(d)/'meta.sqlite');f={'accession':'0000000001-24-000001','form':'10-K'}
   schema=b'''<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:l="http://www.xbrl.org/2003/linkbase" xmlns:x="http://www.w3.org/1999/xlink" targetNamespace="urn:test"><xs:annotation><xs:appinfo><l:linkbaseRef x:type="simple" x:href="test_pre.xml"/></xs:appinfo></xs:annotation><xs:element name="A" id="a"/><xs:element name="B" id="b"/></xs:schema>'''
   link=b'''<l:linkbase xmlns:l="http://www.xbrl.org/2003/linkbase" xmlns:x="http://www.w3.org/1999/xlink"><l:presentationLink x:type="extended" x:role="urn:role"><l:loc x:type="locator" x:label="a" x:href="test.xsd#a"/><l:loc x:type="locator" x:label="b" x:href="test.xsd#element(b)"/><l:presentationArc x:type="arc" x:from="a" x:to="b" x:arcrole="http://www.xbrl.org/2003/arcrole/parent-child"/></l:presentationLink></l:linkbase>'''
   ingest_document(s,schema,'https://www.sec.gov/test.xsd',f,document_type='EX-101.SCH')
   incomplete=network(s,f['accession']);self.assertFalse(incomplete['dependency_closure_complete'])
   ingest_document(s,link,'https://www.sec.gov/test_pre.xml',f,document_type='EX-101.PRE')
   r=network(s,f['accession']);self.assertTrue(r['dependency_closure_complete']);self.assertEqual(r['counts'],{'effective':1})
   self.assertEqual(len(r['documents']),2);self.assertTrue(r['supported_networks_complete'])
   limited=network(s,f['accession'],max_documents=1);self.assertFalse(limited['dependency_closure_complete'])
   self.assertEqual(limited['stopped_reason'],'document_budget');s.close()
 def test_empty_filing_cannot_prove_complete_network(self):
  with tempfile.TemporaryDirectory() as d:
   s=Store(Path(d)/'db.sqlite');r=network(s,'0000000001-24-000001')
   self.assertFalse(r['supported_networks_complete']);self.assertTrue(r['issues']);s.close()

if __name__=='__main__':unittest.main()
