import unittest
from sec_research.dimensions import Model,ITEM,AXIS,CUBE,DIM
from sec_research.taxonomy import LINK,XDT
from sec_research.filingparse import parse_ix

URI='https://www.sec.gov/test.xsd';DOC='https://www.sec.gov/test_def.xml'
def q(name):return '{urn:test}'+name

def decl(name,kind=ITEM,typed=False):
 attrs={'abstract':'true' if kind in {AXIS,CUBE} else 'false'}
 if typed:attrs['{'+XDT+'}typedDomainRef']=URI+'#Text'
 return {'concept':q(name),'source_uri':URI,'source_sha256':'sha','locator':'schema/'+name,
   'data':{'id':name,'attributes':attrs,'substitution_group_qname':kind}}

def arc(key,kind,source,target,role='urn:role',target_role=None,usable=None,closed=None):
 attrs={};d={'link_qname':'{'+LINK+'}definitionLink','arc_qname':'{'+LINK+'}definitionArc','link_role':role,'arcrole':DIM+kind,
  'priority':'0','use':'optional','attributes':attrs,'target_role':target_role,'usable':usable,'closed':closed,'context_element':'segment' if kind in {'all','notAll'} else None}
 for side,name in [('from_endpoint',source),('to_endpoint',target)]:d[side]={'endpoint_type':'locator','fragment_identity':[URI,name,'sha'],'resolved_concept':q(name)}
 for name,value in [('targetRole',target_role),('usable',usable),('closed',closed)]:
  if value is not None:attrs['{'+XDT+'}'+name]=value
 if d['context_element']:attrs['{'+XDT+'}contextElement']=d['context_element']
 return {'key':key,'data':d,'source_uri':DOC,'source_sha256':'defsha','locator':'/link:linkbase/link:definitionLink/link:definitionArc['+str(key)+']'}

def fixture(operator='all',closed=None,typed=False):
 declarations=[decl(n) for n in ['P','Child','Domain','US','UK','City','Other']]+[decl('C',CUBE),decl('Axis',AXIS,typed),decl('Extra',AXIS)]
 arcs=[arc('1',operator,'P','C',closed=closed),arc('2','hypercube-dimension','C','Axis')]
 if not typed:arcs.extend([arc('3','dimension-domain','Axis','Domain'),arc('4','domain-member','Domain','US'),arc('5','domain-member','Domain','UK'),arc('6','dimension-default','Axis','Domain')])
 return declarations,arcs

def context(member='US',axis='Axis',container='segment',typed=False):
 return {'dimensions':[{'axis_expanded':q(axis),'member_expanded':q(member),'container':container,'typed':typed}], 'dimension_issues':[]}

class Dimensions(unittest.TestCase):
 def test_explicit_members_implicit_default_and_reported_default(self):
  ds,ars=fixture();m=Model(ars,ds);self.assertTrue(m.complete)
  self.assertEqual(m.check(q('P'),context())['state'],'valid_explicit_dimension_rules')
  self.assertEqual(m.check(q('P'),{'dimensions':[]})['state'],'valid_explicit_dimension_rules')
  r=m.check(q('P'),context('Domain'));self.assertEqual(r['state'],'invalid');self.assertIn('DEFAULT_MEMBER_REPORTED_EXPLICITLY',r['errors'])
 def test_unusable_parent_does_not_exclude_child_and_false_path_wins(self):
  ds,ars=fixture();ars[2]=arc('3','dimension-domain','Axis','Domain',usable='false')
  m=Model(ars,ds);self.assertEqual(m.check(q('P'),context('US'))['state'],'valid_explicit_dimension_rules')
  ars.append(arc('7','domain-member','UK','US',usable='false'));m=Model(ars,ds)
  self.assertEqual(m.check(q('P'),context('US'))['state'],'invalid')
  ars.append(arc('8','domain-member','US','City'));m=Model(ars,ds)
  self.assertEqual(m.check(q('P'),context('City'))['state'],'valid_explicit_dimension_rules')
 def test_closed_cube_extra_dimensions_and_wrong_container(self):
  ds,ars=fixture(closed='true');m=Model(ars,ds);c=context();c['dimensions']+=context('UK','Extra')['dimensions']
  self.assertEqual(m.check(q('P'),c)['state'],'invalid')
  ds,ars=fixture(closed='false');self.assertEqual(Model(ars,ds).check(q('P'),c)['state'],'valid_explicit_dimension_rules')
  self.assertEqual(m.check(q('P'),context(container='scenario'))['state'],'invalid')
 def test_closed_cube_checks_non_dimensional_content_only_in_its_container(self):
  ds,ars=fixture(closed='true');m=Model(ars,ds);c=context()
  c.update(non_dimensional_content=True,non_dimensional_containers=['segment'])
  self.assertEqual(m.check(q('P'),c)['state'],'invalid')
  c['non_dimensional_containers']=['scenario']
  self.assertEqual(m.check(q('P'),c)['state'],'valid_explicit_dimension_rules')
  del c['non_dimensional_containers']
  self.assertEqual(m.check(q('P'),c)['state'],'review')
 def test_notall_excludes_valid_cube_and_accepts_outside_member(self):
  ds,ars=fixture(operator='notAll');m=Model(ars,ds)
  self.assertEqual(m.check(q('P'),context('US'))['state'],'invalid')
  self.assertEqual(m.check(q('P'),context('Other'))['state'],'valid_explicit_dimension_rules')
 def test_inherited_hypercube_and_repeated_axis(self):
  ds,ars=fixture();ars.append(arc('7','domain-member','P','Child'));m=Model(ars,ds)
  self.assertEqual(m.check(q('Child'),context())['state'],'valid_explicit_dimension_rules')
  c=context();c['dimensions']+=context('UK',container='scenario')['dimensions']
  self.assertEqual(m.check(q('P'),c)['state'],'invalid')
 def test_alternative_roles_are_or(self):
  ds,ars=fixture();ars=[a for a in ars if a['data']['arcrole']!=DIM+'dimension-default']
  ds.extend([decl('C2',CUBE),decl('Domain2')])
  ars.extend([arc('7','all','P','C2',role='urn:alternative'),arc('8','hypercube-dimension','C2','Axis',role='urn:alternative'),
    arc('9','dimension-domain','Axis','Domain2',role='urn:alternative'),arc('10','domain-member','Domain2','Other',role='urn:alternative')])
  m=Model(ars,ds);self.assertEqual(m.check(q('P'),context('Other'))['state'],'valid_explicit_dimension_rules')
  self.assertEqual(m.check(q('P'),context('US'))['state'],'valid_explicit_dimension_rules')
  self.assertEqual(m.check(q('P'),context('City'))['state'],'invalid')
 def test_hypercubes_within_one_role_are_and(self):
  ds,ars=fixture();ars=[a for a in ars if a['data']['arcrole']!=DIM+'dimension-default'];ds.extend([decl('C2',CUBE),decl('Domain2')])
  ars.extend([arc('7','all','P','C2'),arc('8','hypercube-dimension','C2','Extra'),
    arc('9','dimension-domain','Extra','Domain2'),arc('10','domain-member','Domain2','Other')])
  m=Model(ars,ds);self.assertEqual(m.check(q('P'),context('US'))['state'],'invalid')
  c=context('US');c['dimensions']+=context('Other',axis='Extra')['dimensions']
  self.assertEqual(m.check(q('P'),c)['state'],'valid_explicit_dimension_rules')
 def test_boolean_lexical_whitespace_follows_xml_schema_collapse(self):
  ds,ars=fixture();ars[2]=arc('3','dimension-domain','Axis','Domain',usable=' false ')
  next(d for d in ds if d['concept']==q('C'))['data']['attributes']['abstract']=' true '
  m=Model(ars,ds);self.assertTrue(m.complete)
  self.assertEqual(m.check(q('P'),context('US'))['state'],'valid_explicit_dimension_rules')
  self.assertEqual(m.check(q('P'),{'dimensions':[]})['state'],'invalid')
 def test_typed_values_unknown_qnames_and_incomplete_rules_stay_review(self):
  ds,ars=fixture(typed=True);m=Model(ars,ds)
  self.assertEqual(m.check(q('P'),context(typed=True))['state'],'review')
  self.assertEqual(m.check(q('Missing'),context(typed=True))['state'],'review')
  ds,ars=fixture();self.assertEqual(Model(ars,ds,False).check(q('P'),context())['state'],'review')
 def test_cycles_and_multiple_defaults_are_schema_gaps(self):
  ds,ars=fixture();ars.append(arc('7','domain-member','US','Domain'));m=Model(ars,ds)
  self.assertFalse(m.complete);self.assertTrue(any(i['category']=='DIMENSION_DIRECTED_CYCLE' for i in m.issues))
  ds,ars=fixture();ars.append(arc('7','dimension-default','Axis','US'));m=Model(ars,ds)
  self.assertFalse(m.complete);self.assertEqual(m.check(q('P'),context())['state'],'review')
 def test_target_role_requires_matching_local_ref_and_declared_definition_role(self):
  ds,ars=fixture();ars[1]=arc('2','hypercube-dimension','C','Axis',target_role='urn:members')
  for a in ars[2:5]:a['data']['link_role']='urn:members'
  m=Model(ars,ds);self.assertFalse(m.complete)
  refs=[{'source_uri':DOC,'locator':'/link:linkbase/link:roleRef','data':{'dependency_type':'roleRef','resolved_href':URI+'#members','attributes':{'roleURI':'urn:members'}}}]
  roles=[{'source_uri':URI,'data':{'role_type':'roleType','attributes':{'id':'members','roleURI':'urn:members'},'used_on':['{'+LINK+'}definitionLink']}}]
  m=Model(ars,ds,roles=roles,dependencies=refs);self.assertTrue(m.complete)
  self.assertEqual(m.check(q('P'),context())['state'],'valid_explicit_dimension_rules')
 def test_inline_metadata_preserves_expanded_names_container_and_duplicates(self):
  body=b'''<html xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:t="urn:test"><body><xbrli:context id="c"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier><xbrli:segment><xbrldi:explicitMember dimension="t:Axis">t:US</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:scenario><xbrldi:explicitMember dimension="t:Axis">t:UK</xbrldi:explicitMember></xbrli:scenario><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context><xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit><ix:nonFraction name="t:P" contextRef="c" unitRef="u">1</ix:nonFraction></body></html>'''
  p=parse_ix(body,{'form':'10-K'});r=p['observations'][0];c=r['data']['context']
  self.assertEqual(p['version'],'5');self.assertEqual(r['data']['concept_expanded'],q('P'))
  self.assertEqual(c['dimensions'][0]['member_expanded'],q('US'));self.assertEqual(c['dimensions'][1]['container'],'scenario')
  self.assertIn('REPEATED_DIMENSION_IN_CONTEXT',c['dimension_issues'])

if __name__=='__main__':unittest.main()
