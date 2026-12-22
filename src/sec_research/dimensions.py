"""Local explicit-dimensional DRS compilation and three-valued context checks.

No segment summation, no inferred QName/container, and no claim of typed-value
PSVI validation. Input relationships must be evaluated before compilation.
"""
import re
from collections import defaultdict,Counter
from urllib.parse import urldefrag,unquote
from .taxonomy import XDT,LINK
from .taxonomy_network import discover,evaluate
from .common import digest,dumps

DIM='http://xbrl.org/int/dim/arcrole/'
ITEM='{http://www.xbrl.org/2003/instance}item'
CUBE='{'+XDT+'}hypercubeItem'
AXIS='{'+XDT+'}dimensionItem'
VALIDATOR_VERSION='explicit-dimensions-v1'


def _boolean(value,default=False):
    return default if value is None else str(value).strip() in {'true','1'}


def _linkbase_path(locator):
    matches=list(re.finditer(r'/(?:[^/:\[]+:)?linkbase(?:\[\d+\])?(?=/|$)',locator or ''))
    return locator[:matches[-1].end()] if matches else None


class Model:
    def __init__(self,arcs,declarations,closure_complete=True,roles=None,dependencies=None,max_steps=100000):
        self.issues=[];self.steps=0;self.max_steps=max_steps;self.closed=closure_complete
        self.by_qname=defaultdict(list);self.by_identity={};self.out=defaultdict(list);self.cubes=[]
        self.defaults=defaultdict(set);self.symbols={};self._domains={}
        for decl in declarations:
            self.by_qname[decl['concept']].append(decl)
            ident=decl['data'].get('id')
            if ident:self.by_identity[(decl['source_uri'],ident,decl['source_sha256'])]=decl
        self.roles=defaultdict(list);self.refs=defaultdict(list)
        for row in roles or []:
            if row['data'].get('role_type')=='roleType':self.roles[(row['source_uri'],row['data']['attributes'].get('id'))].append(row)
        for row in dependencies or []:
            if row['data'].get('dependency_type')=='roleRef':
                self.refs[(row['source_uri'],_linkbase_path(row['locator']),row['data'].get('attributes',{}).get('roleURI'))].append(row)
        evaluated=evaluate(arcs,closure_complete)
        self.relationships_complete=evaluated['supported_networks_complete']
        self.decision_counts=evaluated['counts']
        effective=[r for r in evaluated['decisions'] if r['state'] in {'effective','provisional_effective'} and r['data'].get('arcrole','').startswith(DIM)]
        for row in effective:
            d=row['data'];source=self.node(row,'from_endpoint');target=self.node(row,'to_endpoint')
            if source is None or target is None:self.issue('DIMENSION_ENDPOINT_UNKNOWN',row);continue
            self.out[(source,d['link_role'],d['arcrole'][len(DIM):])].append(row)
            if d.get('target_role'):self.check_target_role(row)
            role=d['arcrole'][len(DIM):];sc=self.category(source);tc=self.category(target)
            expected={'all':('item','cube'),'notAll':('item','cube'),'hypercube-dimension':('cube','axis'),
                      'dimension-domain':('explicit_axis','item'),'domain-member':('item','item'),'dimension-default':('explicit_axis','item')}
            if role in expected:
                a,b=expected[role]
                if not self.matches(source,sc,a) or not self.matches(target,tc,b):self.issue('DIMENSION_ARC_DECLARATION_TYPE',row,source_category=sc,target_category=tc)
            if role=='dimension-default':self.defaults[self.qname(source)].add(self.qname(target))
        for axis,members in self.defaults.items():
            if len(members)>1:self.issues.append({'category':'MULTIPLE_DIMENSION_DEFAULTS','axis':axis,'members':sorted(members)})
        for row in effective:
            if row['data']['arcrole'] not in {DIM+'all',DIM+'notAll'}:continue
            self.cubes.append(self.cube(row))
        self.complete=self.closed and self.relationships_complete and not self.issues

    def issue(self,category,arc=None,**details):
        self.issues.append(dict(category=category,**({'arc':arc['key'],'source_uri':arc['source_uri'],'locator':arc['locator']} if arc else {}),**details))

    def node(self,row,side):
        endpoint=row['data'].get(side)
        return tuple(endpoint['fragment_identity']) if endpoint and endpoint.get('fragment_identity') else None

    def qname(self,node):
        return self.by_identity.get(node,{}).get('concept')

    def declaration(self,node):return self.by_identity.get(node)

    def category(self,node):
        decl=self.declaration(node)
        if not decl:return 'unknown'
        return self.category_qname(decl['concept'])

    def category_qname(self,q):
        seen=set()
        while q not in seen:
            seen.add(q)
            if q==CUBE:return 'cube'
            if q==AXIS:return 'axis'
            if q==ITEM:return 'item'
            choices=self.by_qname.get(q,[])
            if len(choices)!=1:return 'unknown'
            q=choices[0]['data'].get('substitution_group_qname')
            if not q:return 'other'
        return 'unknown'

    def typed(self,node):
        decl=self.declaration(node)
        return bool(decl and '{'+XDT+'}typedDomainRef' in decl['data'].get('attributes',{}))

    def matches(self,node,actual,expected):
        if expected=='explicit_axis':return actual=='axis' and not self.typed(node)
        return actual==expected

    def check_target_role(self,row):
        role=row['data']['target_role']
        if role=='http://www.xbrl.org/2003/role/link':return
        refs=self.refs.get((row['source_uri'],_linkbase_path(row['locator']),role),[])
        found=False
        for ref in refs:
            uri,ident=urldefrag(ref['data'].get('resolved_href') or '')
            ident=unquote(ident);m=re.fullmatch(r'element\(([^/()\s]+)\)',ident)
            if m:ident=m[1]
            declarations=self.roles.get((uri,ident),[])
            if len(declarations)==1 and declarations[0]['data']['attributes'].get('roleURI')==role and '{'+LINK+'}definitionLink' in declarations[0]['data'].get('used_on',[]):found=True
        if not found:self.issue('TARGET_ROLE_NOT_RESOLVED_IN_LINKBASE',row,target_role=role)

    def next_role(self,row):return row['data'].get('target_role') or row['data']['link_role']

    def edges(self,node,role,kind):return self.out.get((node,role,kind),[])

    def walk(self,start,role):
        """Domain-member traversal: unusable parents do not exclude children."""
        states={};stack=[(start,role,False)];seen_nodes=[]
        while stack:
            node,current,exit_node=stack.pop();key=(node,current)
            if exit_node:states[key]=2;continue
            if states.get(key)==1:self.issue('DIMENSION_DIRECTED_CYCLE',node=self.qname(node),role=current);continue
            if states.get(key)==2:continue
            self.steps+=1
            if self.steps>self.max_steps:self.issue('DIMENSION_WALK_BUDGET');break
            states[key]=1;stack.append((node,current,True));seen_nodes.append(node)
            for edge in reversed(self.edges(node,current,'domain-member')):
                target=self.node(edge,'to_endpoint');seen_nodes.append((target,edge))
                stack.append((target,self.next_role(edge),False))
        return seen_nodes

    def domain(self,node,role):
        cache=(node,role)
        if cache in self._domains:return self._domains[cache]
        members=defaultdict(set);proof=defaultdict(set);start_issues=len(self.issues)
        for edge in self.edges(node,role,'dimension-domain'):
            root=self.node(edge,'to_endpoint');members[self.qname(root)].add(_boolean(edge['data'].get('usable'),True))
            proof[self.qname(root)].add(edge['key'])
            for item in self.walk(root,self.next_role(edge)):
                if isinstance(item,tuple) and len(item)==2 and isinstance(item[1],dict):
                    target,arc=item;name=self.qname(target)
                    members[name].add(_boolean(arc['data'].get('usable'),True));proof[name].add(arc['key'])
        result={'axis':self.qname(node),'typed':self.typed(node),'role':role,
          'members':[{'concept':q,'usable':True in flags and False not in flags,'source_arcs':sorted(proof[q])} for q,flags in sorted(members.items(),key=lambda x:x[0] or '')],
          'default_members':sorted(self.defaults.get(self.qname(node),set())),
          'issues':self.issues[start_issues:]}
        if self.typed(node):result['typed_domain_ref']=self.declaration(node)['data']['attributes']['{'+XDT+'}typedDomainRef']
        self._domains[cache]=result;return result

    def cube(self,row):
        d=row['data'];primary=self.node(row,'from_endpoint');cube=self.node(row,'to_endpoint');start_issues=len(self.issues)
        if d.get('context_element') not in {'segment','scenario'}:self.issue('HYPERCUBE_CONTEXT_ELEMENT_MISSING_OR_INVALID',row)
        for node in [cube]:
            decl=self.declaration(node)
            if not decl or not _boolean(decl['data']['attributes'].get('abstract')):self.issue('HYPERCUBE_NOT_ABSTRACT',row)
        axes=[]
        for edge in self.edges(cube,self.next_role(row),'hypercube-dimension'):
            axis=self.node(edge,'to_endpoint');decl=self.declaration(axis)
            if not decl or not _boolean(decl['data']['attributes'].get('abstract')):self.issue('DIMENSION_NOT_ABSTRACT',edge)
            axes.append(self.domain(axis,self.next_role(edge)))
        applies={self.qname(primary)}
        for item in self.walk(primary,d['link_role']):
            if isinstance(item,tuple) and len(item)==2 and isinstance(item[1],dict):applies.add(self.qname(item[0]))
        return {'primary_item':self.qname(primary),'hypercube':self.qname(cube),'role':d['link_role'],
          'operator':d['arcrole'][len(DIM):],'context_element':d.get('context_element'),
          'closed':_boolean(d.get('closed')),'axes':axes,'applies_to':sorted(q for q in applies if q),
          'source_arc':row['key'],'issues':self.issues[start_issues:]}

    def check(self,primary,context):
        errors=[];gaps=[];members=context.get('dimensions',[]);by_axis={};groups=defaultdict(list)
        if len(self.by_qname.get(primary,[]))!=1:gaps.append('PRIMARY_ITEM_DECLARATION_UNKNOWN')
        elif self.category_qname(primary)!='item':errors.append('FACT_CONCEPT_NOT_PRIMARY_ITEM')
        for m in members:
            axis=m.get('axis_expanded');value=m.get('member_expanded')
            if not axis or m.get('container') not in {'segment','scenario'}:gaps.append('DIMENSION_QNAME_OR_CONTAINER_UNKNOWN');continue
            if axis in by_axis:errors.append('REPEATED_DIMENSION_IN_CONTEXT')
            by_axis[axis]=m
            if m.get('typed'):gaps.append('TYPED_VALUE_REQUIRES_SCHEMA_VALIDATION')
            elif not value:gaps.append('MEMBER_QNAME_UNKNOWN')
            elif not self.by_qname.get(value):errors.append('MEMBER_QNAME_NOT_DECLARED')
            elif self.category_qname(value)!='item':errors.append('MEMBER_NOT_PRIMARY_ITEM')
            if not m.get('typed') and value in self.defaults.get(axis,set()):errors.append('DEFAULT_MEMBER_REPORTED_EXPLICITLY')
            decls=self.by_qname.get(axis,[])
            if len(decls)!=1:gaps.append('DIMENSION_DECLARATION_UNKNOWN');continue
            decl=decls[0];ident=(decl['source_uri'],decl['data'].get('id'),decl['source_sha256'])
            if self.category(ident)!='axis':errors.append('CONTEXT_AXIS_NOT_DIMENSION')
            elif bool(m.get('typed'))!=self.typed(ident):errors.append('TYPED_EXPLICIT_DIMENSION_MISMATCH')
        if context.get('dimension_issues'):gaps.extend(context['dimension_issues'])
        non_dimensional=context.get('non_dimensional_containers')
        if context.get('non_dimensional_content') and non_dimensional is None:gaps.append('NON_DIMENSIONAL_CONTEXT_CONTAINER_UNKNOWN')
        for cube in self.cubes:
            if primary not in cube['applies_to']:continue
            failures=[];unknown=[];container=cube['context_element'];expected={a['axis'] for a in cube['axes']}
            if cube['closed'] and non_dimensional and container in non_dimensional:failures.append('CLOSED_HYPERCUBE_NON_DIMENSIONAL_CONTENT')
            if cube['closed'] and any(m.get('container')==container and m.get('axis_expanded') not in expected for m in members):failures.append('CLOSED_HYPERCUBE_UNEXPECTED_DIMENSION')
            for axis in cube['axes']:
                m=by_axis.get(axis['axis']);allowed={v['concept'] for v in axis['members'] if v['usable']}
                if m is None:
                    defaults=axis['default_members']
                    if len(defaults)!=1 or defaults[0] not in allowed:failures.append('REQUIRED_DIMENSION_MISSING')
                elif m.get('container')!=container:failures.append('DIMENSION_IN_WRONG_CONTAINER')
                elif axis['typed']:unknown.append('TYPED_VALUE_REQUIRES_SCHEMA_VALIDATION')
                elif not m.get('member_expanded'):unknown.append('MEMBER_QNAME_UNKNOWN')
                elif m['member_expanded'] not in allowed:failures.append('DIMENSION_MEMBER_NOT_USABLE')
            if cube['issues']:unknown.append('HYPERCUBE_RULES_INCOMPLETE')
            valid=False if failures else None if unknown else True
            condition=None if valid is None else valid if cube['operator']=='all' else not valid
            groups[cube['role']].append({'hypercube':cube['hypercube'],'operator':cube['operator'],'condition':condition,'failures':failures,'gaps':unknown})
        alternatives=[]
        for role,cubes in groups.items():
            value=False if any(c['condition'] is False for c in cubes) else None if any(c['condition'] is None for c in cubes) else True
            alternatives.append({'role':role,'valid':value,'hypercubes':cubes})
        if not self.complete:gaps.append('DIMENSION_RULES_INCOMPLETE')
        if 'REPEATED_DIMENSION_IN_CONTEXT' in errors:state='invalid'
        elif not self.complete:state='review'
        elif errors:state='invalid'
        elif gaps:state='review'
        elif not alternatives or any(g['valid'] is True for g in alternatives):state='valid_explicit_dimension_rules'
        elif all(g['valid'] is False for g in alternatives):state='invalid'
        else:state='review'
        return {'state':state,'primary_item':primary,'errors':sorted(set(errors)),'gaps':sorted(set(gaps)),
          'validator_version':VALIDATOR_VERSION,
          'alternatives':alternatives,'explicit_rules_complete':self.complete,'full_schema_validation_complete':False,'business_segment_additivity_proven':False}


def compile_model(store,acc,catalogs=None):
    dts=discover(store,acc,catalogs,include_declarations=True)
    model=Model(dts['arcs'],dts['declarations'],dts['dependency_closure_complete'],dts.get('roles'),dts.get('dependency_refs'))
    return model,dts


def report(store,acc,catalogs=None,primary=None,limit=100):
    if not 1<=limit<=1000:raise ValueError('Bounded dimension rule report required')
    model,dts=compile_model(store,acc,catalogs)
    cubes=[c for c in model.cubes if not primary or primary in c['applies_to']]
    return {'accession':acc,'validator_version':VALIDATOR_VERSION,'dependency_closure_complete':dts['dependency_closure_complete'],'explicit_rules_complete':model.complete,
      'hypercubes_total':len(model.cubes),'hypercubes_matched':len(cubes),'hypercubes':cubes[:limit],'truncated':len(cubes)>limit,
      'issues':model.issues,'dependency_issues':dts['issues'],'dimension_value_type_validation_complete':False,
      'business_segment_additivity_proven':False}


def audit_facts(store,acc,catalogs=None,limit=1000,after_id=0):
    own=not store.db.in_transaction
    if own:store.db.execute('BEGIN')
    try:
        fact_snapshot=[tuple(r) for r in store.db.execute('''SELECT s.uri,s.sha256,p.id,p.version FROM sources s JOIN parses p ON p.source_id=s.id
          WHERE s.accession=? AND p.parser IN ('inline_xbrl','inline_contexts') AND p.id=(SELECT max(q.id) FROM parses q
          WHERE q.source_id=s.id AND q.parser=p.parser AND q.status IN ('parsed','review','not_applicable')) ORDER BY s.uri,s.sha256,p.id''',(acc,))]
        result=_audit_facts(store,acc,catalogs,limit,after_id)
        result['snapshot_fingerprint']=digest(dumps([VALIDATOR_VERSION,result.pop('_model_fingerprint'),fact_snapshot]).encode())
        result['validator_version']=VALIDATOR_VERSION
        result['pagination_note']='Restart pagination if the fingerprint changes; the fact and issuer-schema read is pinned for this call.'
        return result
    finally:
        if own:store.db.rollback()


def _audit_facts(store,acc,catalogs=None,limit=1000,after_id=0):
    import json
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Bounded fact page required')
    model,dts=compile_model(store,acc,catalogs)
    model_fingerprint=digest(dumps([(d['document_uri'],d['sha256'],d['version'],d['parse_id']) for d in dts['documents']]).encode())
    bindings=[dict(r) for r in store.db.execute('''SELECT o.id,o.concept,o.locator,o.data,s.id source_id,s.uri,s.sha256,p.version
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
      WHERE s.accession=? AND p.parser='inline_contexts' AND o.kind='dimension_fact_binding' AND o.id>?
      AND s.id=(SELECT s2.id FROM sources s2 JOIN parses p2 ON p2.source_id=s2.id WHERE s2.uri=s.uri
        AND p2.parser='inline_contexts' AND p2.status IN ('parsed','review') ORDER BY p2.id DESC LIMIT 1)
      ORDER BY o.id LIMIT ?''',(acc,after_id,limit+1))]
    has_bindings=bool(bindings) or bool(store.db.execute('''SELECT 1 FROM active_observations o JOIN parses p ON p.id=o.parse_id
      JOIN sources s ON s.id=p.source_id WHERE s.accession=? AND p.parser='inline_contexts' AND o.kind='dimension_fact_binding' LIMIT 1''',(acc,)).fetchone())
    if has_bindings:
        more=len(bindings)>limit;bindings=bindings[:limit];counts=Counter();contexts={}
        for row in bindings:
            data=json.loads(row.pop('data'));key=(row['source_id'],data['context_id'])
            if key not in contexts:
                records=store.db.execute('''SELECT o.data FROM active_observations o JOIN parses p ON p.id=o.parse_id
                  WHERE p.source_id=? AND p.parser='inline_contexts' AND o.kind='dimension_context' AND json_extract(o.data,'$.context_id')=?''',key).fetchall()
                contexts[key]=json.loads(records[0][0])['context'] if len(records)==1 else None
            row['value']=data['reported_value'];row['context_id']=data['context_id']
            row['validation']=model.check(data['concept_expanded'],contexts[key]) if contexts[key] and data.get('concept_expanded') else {'state':'review','gaps':['CONTEXT_OR_CONCEPT_UNRESOLVED']}
            row['matching_legacy_observation_ids']=data['matching_legacy_observation_ids'];counts[row['validation']['state']]+=1
        return {'accession':acc,'rows':bindings,'page_counts':dict(counts),'next_after_id':bindings[-1]['id'] if more else None,
          '_model_fingerprint':model_fingerprint,
          'explicit_rules_complete':model.complete,'model_issues':model.issues,'dependency_issues':dts['issues'],
          'full_schema_validation_complete':False,'business_segment_additivity_proven':False,
          'scope':'current_context_bindings_page_numeric_source_vintages_preserved'}
    rows=[dict(r) for r in store.db.execute('''SELECT o.id,o.concept,o.value,o.locator,o.data,s.uri,s.sha256,p.version
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
      WHERE s.accession=? AND p.parser='inline_xbrl' AND o.kind='financial_fact' AND o.id>? ORDER BY o.id LIMIT ?''',(acc,after_id,limit+1))]
    more=len(rows)>limit;rows=rows[:limit];counts=Counter()
    for row in rows:
        data=json.loads(row.pop('data'));primary=data.get('concept_expanded')
        if not primary or 'dimension_issues' not in data.get('context',{}):
            result={'state':'review','gaps':['LEGACY_CONTEXT_METADATA_REQUIRES_REPARSE']}
        else:result=model.check(primary,data['context'])
        row['context_id']=data.get('context_id');row['validation']=result;counts[result['state']]+=1
    return {'accession':acc,'rows':rows,'page_counts':dict(counts),'next_after_id':rows[-1]['id'] if more else None,
      '_model_fingerprint':model_fingerprint,
      'explicit_rules_complete':model.complete,'model_issues':model.issues,'dependency_issues':dts['issues'],
      'full_schema_validation_complete':False,'business_segment_additivity_proven':False,
      'scope':'current_parsed_facts_page_not_market_history_accuracy'}
