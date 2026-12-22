"""Original taxonomy declarations and XLink relationships, without fetching a DTS.

Store as-reported arcs, including prohibitions and overrides. A document graph
is not an effective DTS network and must not be used to sum segments directly.
Expanded QNames use namespaces, never a guessed split of an XML fragment ID.
"""
import json
import re
from collections import defaultdict
from decimal import Decimal,InvalidOperation
from urllib.parse import urljoin,urldefrag,unquote
from lxml import etree
from .common import accession,cik
from .xmlparse import load,result

XS='http://www.w3.org/2001/XMLSchema'
LINK='http://www.xbrl.org/2003/linkbase'
XLINK='http://www.w3.org/1999/xlink'
XDT='http://xbrl.org/2005/xbrldt'
XML='http://www.w3.org/XML/1998/namespace'
VERSION='original-taxonomy-v2'


def _q(ns,name):return '{'+ns+'}'+name
def _at(node,name):return node.get(_q(XLINK,name))
def _path(node):return node.getroottree().getpath(node)
def _text(node):return ''.join(node.itertext()).strip()
def _base(node,document_uri):
    ancestors=list(node.iterancestors());base=document_uri or ''
    for n in reversed(ancestors):base=urljoin(base,n.get(_q(XML,'base')) or '')
    return urljoin(base,node.get(_q(XML,'base')) or '')
def _href(node,document_uri):
    href=_at(node,'href')
    return {'href':href,'resolved_href':urljoin(_base(node,document_uri),href)} if href is not None else {'href':None,'resolved_href':None}


def parse(body,filing,issuer=None,document_uri=None,max_relationships=200000):
    rows=[];issues=[];paths={}
    def path(node):
        if node not in paths:paths[node]=_path(node)
        return paths[node]
    def issue(category,node,**kw):issues.append(dict(category=category,locator=path(node),**kw))
    def emit(kind,node,data,concept=None):
        rows.append({'kind':kind,'issuer_cik':cik(issuer),'concept':concept,'locator':path(node),
                     'quality':'reported_structure','data':dict(data,document_uri=document_uri)})
    try:root=load(body)
    except (ValueError,etree.XMLSyntaxError) as exc:
        parsed=result('taxonomy',[],[{'category':'INVALID_TAXONOMY_XML','error':str(exc)}],'unsupported');parsed['version']=VERSION;return parsed
    if root.tag not in {_q(XS,'schema'),_q(LINK,'linkbase')}:
        parsed=result('taxonomy',[],[{'category':'UNSUPPORTED_TAXONOMY_ROOT','root':str(root.tag)}],'unsupported');parsed['version']=VERSION;return parsed
    target=root.get('targetNamespace');ids=set()
    def expanded(node,value):
        if not value:return None
        if ':' in value:prefix,local=value.split(':',1);ns=node.nsmap.get(prefix)
        else:local=value;ns=node.nsmap.get(None)
        if ns is None:
            issue('UNRESOLVED_TAXONOMY_QNAME',node,value=value);return None
        return _q(ns,local)
    for node in root.iter():
        if not isinstance(node.tag,str):continue
        if node.tag==_q(XS,'element') and node.getparent() is root:
            name=node.get('name');ident=node.get('id')
            if ident in ids:issue('DUPLICATE_TAXONOMY_ELEMENT_ID',node,id=ident)
            if ident:ids.add(ident)
            emit('taxonomy_concept',node,{'name':name,'namespace':target,'id':ident,
                 'schema_uri':urldefrag(document_uri or '')[0],
                 'type_qname':expanded(node,node.get('type')),'substitution_group_qname':expanded(node,node.get('substitutionGroup')),
                 'attributes':dict(node.attrib)},_q(target,name) if target and name else None)
        elif node.tag in {_q(XS,'import'),_q(XS,'include'),_q(XS,'redefine')}:
            location=node.get('schemaLocation')
            emit('taxonomy_dependency',node,{'dependency_type':etree.QName(node).localname,'namespace':node.get('namespace'),
                 'href':location,'resolved_href':urljoin(_base(node,document_uri),location) if location is not None else None,'fetched':False})
        elif node.tag in {_q(LINK,'linkbaseRef'),_q(LINK,'roleRef'),_q(LINK,'arcroleRef')}:
            emit('taxonomy_dependency',node,dict(_href(node,document_uri),dependency_type=etree.QName(node).localname,
                 attributes=dict(node.attrib),fetched=False))
        elif node.tag in {_q(LINK,'roleType'),_q(LINK,'arcroleType')}:
            emit('taxonomy_role',node,{'role_type':etree.QName(node).localname,'attributes':dict(node.attrib),
                 'definition':[_text(n) for n in node if n.tag==_q(LINK,'definition')],
                 'used_on':[expanded(n,_text(n)) for n in node if n.tag==_q(LINK,'usedOn')]})
    relationships=0
    for link in root.iter():
        if not isinstance(link.tag,str) or _at(link,'type')!='extended':continue
        endpoints=defaultdict(list);role=_at(link,'role')
        if not role:issue('TAXONOMY_EXTENDED_LINK_ROLE_MISSING',link)
        for child in link:
            if not isinstance(child.tag,str):continue
            typ=_at(child,'type');label=_at(child,'label')
            if typ not in {'locator','resource'}:continue
            data={'endpoint_type':typ,'label':label,'link_role':role,'link_locator':path(link),
                  'element_qname':child.tag,'attributes':dict(child.attrib)}
            if typ=='locator':
                data.update(_href(child,document_uri))
                if data['href'] is None:issue('TAXONOMY_LOCATOR_HREF_MISSING',child)
            else:
                data.update(text=_text(child),language=child.get(_q(XML,'lang')),
                  resource_role=_at(child,'role'),parts=[{'qname':n.tag,'text':_text(n),'attributes':dict(n.attrib)} for n in child if isinstance(n.tag,str)])
            emit('taxonomy_endpoint',child,data)
            if label is None:issue('TAXONOMY_ENDPOINT_LABEL_MISSING',child)
            else:endpoints[label].append(dict(data,locator=path(child)))
        for arc in link:
            if not isinstance(arc.tag,str) or _at(arc,'type')!='arc':continue
            source=endpoints.get(_at(arc,'from'),[]);dest=endpoints.get(_at(arc,'to'),[])
            data={'link_qname':link.tag,'arc_qname':arc.tag,'link_role':role,'arcrole':_at(arc,'arcrole'),
                 'from_label':_at(arc,'from'),'to_label':_at(arc,'to'),'attributes':dict(arc.attrib),
                 'effective_network_evaluated':False,'order':arc.get('order','1'),'priority':arc.get('priority','0'),
                 'use':arc.get('use','optional'),'weight':arc.get('weight'),'preferred_label':arc.get('preferredLabel'),
                 'target_role':arc.get(_q(XDT,'targetRole')),'usable':arc.get(_q(XDT,'usable')),
                 'closed':arc.get(_q(XDT,'closed')),'context_element':arc.get(_q(XDT,'contextElement'))}
            for name in ['order','priority','weight']:
                value=data[name]
                if value is None:continue
                try:
                    dec=Decimal(value)
                    lexical=r'[+-]?\d+' if name=='priority' else r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)'
                    if not re.fullmatch(lexical,value.strip()) or not dec.is_finite():raise InvalidOperation
                except InvalidOperation:issue('INVALID_TAXONOMY_ARC_NUMBER',arc,attribute=name,value=value)
            if not data['arcrole']:issue('TAXONOMY_ARCROLE_MISSING',arc)
            if not source or not dest:
                issue('TAXONOMY_ARC_ENDPOINT_UNRESOLVED',arc,from_label=data['from_label'],to_label=data['to_label'])
                emit('taxonomy_arc',arc,dict(data,from_endpoint=None,to_endpoint=None));continue
            if relationships+len(source)*len(dest)>max_relationships:
                issue('TAXONOMY_RELATIONSHIP_BUDGET',arc,omitted_relationships=len(source)*len(dest))
                emit('taxonomy_arc',arc,dict(data,from_endpoint=None,to_endpoint=None,expansion_omitted=True));continue
            for a in source:
                for b in dest:
                    emit('taxonomy_arc',arc,dict(data,from_endpoint=a,to_endpoint=b));relationships+=1
    parsed=result('taxonomy',rows,issues);parsed['version']=VERSION;return parsed


def graph(store,acc,kind=None,role=None,limit=500,after_id=0,catalogs=None):
    if not accession(acc) or not 1<=limit<=5000 or after_id<0:raise ValueError('Valid accession and bounded pagination required')
    kinds={'taxonomy_arc','taxonomy_concept','taxonomy_dependency','taxonomy_endpoint','taxonomy_role'}
    if kind and kind not in kinds:raise ValueError('Unknown taxonomy row kind')
    where=["s.accession=?","o.kind LIKE 'taxonomy_%'","o.id>?"];args=[accession(acc),after_id]
    if kind:where.append('o.kind=?');args.append(kind)
    if role:where.append("json_extract(o.data,'$.link_role')=?");args.append(role)
    rows=[dict(r) for r in store.db.execute('''SELECT o.id,o.kind,o.concept,o.issuer_cik,o.quality,o.locator,o.data,s.uri,s.sha256
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id WHERE '''+
      ' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    # Resolve only exact schema URI + XML ID within this accession. Imported
    # standard taxonomies remain explicitly unresolved until actually ingested.
    concepts=defaultdict(set);evidence=defaultdict(list);uris=set()
    for row in rows:
        data=json.loads(row['data'])
        for endpoint in ([data] if row['kind']=='taxonomy_endpoint' else [data.get('from_endpoint'),data.get('to_endpoint')]):
            if endpoint and endpoint.get('resolved_href'):uris.add(urldefrag(endpoint['resolved_href'])[0])
    for concept,data,sha in store.db.execute('''SELECT o.concept,o.data,s.sha256 FROM active_observations o
      JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
      WHERE s.accession=? AND o.kind='taxonomy_concept' ''',(accession(acc),)):
        data=json.loads(data)
        if data.get('schema_uri') and data.get('id') and concept:
            key=(data['schema_uri'],data['id']);concepts[key].add(concept)
            evidence[key].append({'source_sha256':sha,'scope':'filing'})
    from .taxonomy_packages import concept_candidates,library_candidates
    for uri,ident,concept,proof in concept_candidates(store.db,uris)+library_candidates(catalogs,uris):
        concepts[(uri,ident)].add(concept);evidence[(uri,ident)].append(dict(proof,scope=proof.get('scope','taxonomy_package')))
    def resolve(endpoint):
        if not endpoint or endpoint.get('endpoint_type')!='locator':return
        document,fragment=urldefrag(endpoint.get('resolved_href') or '')
        key=(document,unquote(fragment));candidates=concepts.get(key,set());proof=evidence.get(key,[])
        unique=len(candidates)==1 and len({v['source_sha256'] for v in proof})==1
        endpoint['resolved_concept']=next(iter(candidates)) if unique else None
        endpoint['concept_resolution']='exact_schema_uri_and_id' if unique else ('ambiguous_schema_identity' if candidates else 'schema_or_fragment_not_available')
        endpoint['concept_evidence']=proof
    for row in rows:
        row['data']=json.loads(row['data'])
        if row['kind']=='taxonomy_arc':
            resolve(row['data'].get('from_endpoint'));resolve(row['data'].get('to_endpoint'))
        elif row['kind']=='taxonomy_endpoint':resolve(row['data'])
    documents=[dict(r) for r in store.db.execute('''SELECT s.uri,s.sha256,p.status,p.version,
      (SELECT count(*) FROM issues i WHERE i.parse_id=p.id) issue_count FROM sources s JOIN parses p ON p.source_id=s.id
      WHERE s.accession=? AND p.parser='taxonomy' AND p.id=(SELECT max(q.id) FROM parses q WHERE q.source_id=s.id AND q.parser='taxonomy')
      ORDER BY s.id''',(accession(acc),))]
    return {'accession':accession(acc),'rows':rows,'next_after_id':rows[-1]['id'] if more else None,
            'documents':documents,
            'scope':'reported_document_structure','effective_DTS_network_complete':False,
            'pagination_note':'Restart pagination after reparse; unresolved imports and arc overrides require DTS evaluation.'}
