"""Reported subsidiary lists, not a complete or inferred legal-entity graph."""
import json
import re
from datetime import datetime
from decimal import Decimal
from lxml import etree
from .common import base_form,cik,number
from .financial_tables import grid
from .xmlparse import result

VERSION='1'
MAX_ROWS=10000


def text(node):return ' '.join(''.join(node.itertext()).replace('\u00a0',' ').split())


def role(value):
    value=re.sub(r'[^a-z]','',value.lower())
    if 'jurisdiction' in value or value in {'stateofincorporation','countryofincorporation','placeofincorporation','countryofregistration','stateofincorporationorganization'}:return 'jurisdiction'
    if value in {'subsidiary','subsidiaries','nameofsubsidiary','nameofsubsidiaries','companyname','name','nameofcompany','nameofentity'}:return 'name'
    if any(v in value for v in ['percentageofownership','percentownership','ownershippercentage','equityinterest','votinginterest','votingpower','percentageowned','percentowned']):return 'ownership'
    if value in {'parent','parentcompany','directowner','heldby','ownedby'}:return 'owner'
    return None


def ownership(value,header):
    matches=list(re.finditer(r'(?<![\d.,])([+-]?[0-9]+(?:\.[0-9]+)?)\s*%',value))
    exact=number(matches[0][1]) if len(matches)==1 else None
    problems=[]
    # Inequalities, ranges, approximations and footnote qualifications remain raw.
    if exact is not None and not (Decimal(0)<=Decimal(exact)<=Decimal(100)):exact=None
    if matches and (len(matches)!=1 or re.search(r'(?:less|more|over|under|approximately|about|up to|at least|[<>≤≥~])',value,re.I)):
        exact=None
    if value.strip() and exact is None:problems.append('ownership_not_single_explicit_percentage')
    parent=re.search(r'\b(?:owned|held)\s+by\s+(.+)$',value,re.I)
    return {'header':header,'reported':value,'percentage':exact,'unit':'percent',
        'direct_owner_reported':parent[1].strip() if parent else None,
        'basis':'voting' if re.search('voting',header,re.I) else 'equity' if re.search('equity',header,re.I) else 'reported_ownership_basis_unspecified',
        'qualification_requires_review':bool(re.search(r'\([^)]*\)|[*†‡]',value)),
        'effective_parent_ownership_not_computed':True,'issues':problems}


def _tables(root):
    for table in root.xpath('//table[not(.//table)]'):
        yield table.getroottree().getpath(table),grid(table)
    for pre in root.xpath('//pre'):
        rows=[];path=pre.getroottree().getpath(pre)
        for i,line in enumerate(''.join(pre.itertext()).splitlines(),1):
            parts=re.split(r'\t+| {2,}',line.strip())
            if len(parts)<2:continue
            entries=[{'text':v.strip(),'path':path+'/line['+str(i)+']/column['+str(c+1)+']','col':c,'span':1,'row':i} for c,v in enumerate(parts)]
            rows.append({'origins':entries,'mapped':{e['col']:e for e in entries},'path':path+'/line['+str(i)+']'})
        if rows:yield path,rows


def parse(body,filing,issuer=None,document_type=None):
    typ=(document_type or '').strip().upper();form=base_form(filing.get('form',''))
    def output(rows,issues=None,status=None):return dict(result('subsidiaries',rows,issues,status),version=VERSION)
    if typ and not (re.fullmatch(r'EX-21(?:\.\d+)?',typ) or typ in {'EX-8','EX-8.1'} and form in {'20-F','20-F/A'}):
        return output([],status='not_applicable')
    if not typ and not re.search(br'\bExhibit\s+21(?:\.\d+)?\b',body[:32768],re.I):return output([],status='not_applicable')
    if body.startswith(b'%PDF'):return output([],[{'category':'SUBSIDIARY_PDF_SEMANTICS_PENDING'}],status='unsupported') if re.fullmatch(r'EX-21(?:\.\d+)?',typ) else output([],status='not_applicable')
    if re.search(br'<!\s*ENTITY\b',body,re.I):raise ValueError('Entity declarations forbidden')
    if len(body)>32*1024**2:return output([],[{'category':'SUBSIDIARY_BODY_BUDGET'}],status='unsupported')
    plain=not re.search(br'<(?:html|body|table|pre)\b',body[:32768],re.I)
    if plain:
        try:decoded=body.decode('utf-8','strict')
        except UnicodeDecodeError:return output([],[{'category':'SUBSIDIARY_TEXT_ENCODING_PENDING'}],status='unsupported')
        root=etree.Element('html');pre=etree.SubElement(root,'pre');pre.text=decoded
    else:root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True))
    for n in root.xpath('//script|//style'):n.getparent().remove(n)
    # Document title detection needs boundaries between HTML blocks; cell text
    # still preserves inline runs for the exact reported legal name.
    full=' '.join(' '.join(root.itertext()).replace('\u00a0',' ').split());title=full[:2500]
    if not re.search(r'\bsubsidiar(?:y|ies)\b',title,re.I):return output([],status='not_applicable')
    if not typ and not re.search(r'\bExhibit\s+21(?:\.\d+)?\b',title,re.I):return output([],status='not_applicable')
    # A title is required even with an explicit exhibit type; a contract clause
    # mentioning subsidiaries is not itself a list.
    if not re.search(r'(?:subsidiaries\s+of|(?:list|principal|significant|our)\s+(?:of\s+)?subsidiaries|subsidiary\s+name)',title,re.I):
        return output([],[{'category':'SUBSIDIARY_LIST_TITLE_PENDING'}],status='unsupported')
    rows=[];issues=[];scopes=[];seen=set();table_count=0
    vie_scope=bool(re.search(r'\b(?:variable interest entit(?:y|ies)|VIEs?)\b',full,re.I))
    if vie_scope:issues.append({'category':'SUBSIDIARY_VIE_RELATIONSHIP_CLASSIFICATION_PENDING'})
    for node in root.xpath('//p|//div[not(.//div)]|//pre'):
        quote=text(node)
        if re.search(r'\b(?:omit(?:ted)?|not\s+(?:listed|included)|significant subsidiar|variable interest entit|VIEs?)\b',quote,re.I):
            if len(scopes)>=100:break
            quote=quote[:1800]
            if quote not in seen:scopes.append({'locator':node.getroottree().getpath(node),'quote':quote});seen.add(quote)
    # Dates in omission footnotes may qualify omitted entities, not this list.
    # Only explicit text preceding the first table supplies the list as-of.
    heading=[]
    for element in root.iter():
        if isinstance(element.tag,str) and element.tag.lower()=='table':break
        if element.text:heading.append(element.text)
    prefix=' '.join(heading)[:2500] if not plain else '\n'.join(body.decode('utf-8').splitlines()[:6])
    dates=[]
    for match in re.finditer(r'\bAs of\s+([A-Za-z]+\s+\d{1,2},?\s+\d{4})',prefix,re.I):
        try:dates.append(datetime.strptime(match[1].replace(',',''),'%B %d %Y').date().isoformat())
        except ValueError:pass
    declared_date=dates[0] if len(set(dates))==1 else None
    rows.append({'kind':'subsidiary_disclosure','issuer_cik':cik(issuer),'locator':'document/subsidiary_list','quality':'reported_scope',
        'data':{'document_type':typ or 'explicit_exhibit_21_heading','disclosure_as_of':declared_date,
            'filing_report_period_end':filing.get('report_date'),'complete_group_registry':False,
            'omission_stated':bool(re.search(r'\bomit(?:ted)?\b',full,re.I)),'scope_evidence':scopes,
            'unlisted_entity_absence_is_not_dissolution':True}})
    try:
        for table_path,g in _tables(root):
            mapping=None;headers={};used=False
            for row in g:
                entries=[e for e in row['origins'] if e['text']]
                header={};labels={}
                for entry in entries:
                    key=role(entry['text'])
                    if key:header.setdefault(key,[]).append(entry['col']);labels[entry['col']]=entry['text']
                if 'jurisdiction' in header:
                    if len(header['jurisdiction'])!=1 or len(header.get('name',[]))>1:
                        issues.append({'category':'AMBIGUOUS_SUBSIDIARY_HEADER','locator':row['path']});mapping=None;continue
                    mapping=header;headers=labels;continue
                if not mapping or not entries:continue
                if all(re.fullmatch(r'[-_= ]+',e['text']) for e in entries):continue
                jurisdiction_col=mapping['jurisdiction'][0];juris=row['mapped'].get(jurisdiction_col)
                name_col=mapping.get('name',[0])[0];name=row['mapped'].get(name_col)
                if not name or not juris or name['path']==juris['path'] or not name['text'] or not juris['text']:
                    issues.append({'category':'SUBSIDIARY_ROW_LAYOUT_PENDING','locator':row['path'],'excerpt':' | '.join(e['text'] for e in entries)[:800]});continue
                if any(re.search(r'\b(?:Pursuant|Regulation S-K|subsidiaries.*omitted)\b',e['text'],re.I) for e in entries):continue
                # Nonempty cells outside recognized semantic columns are never
                # silently discarded (indentation and numbering need review).
                relevant={name['path'],juris['path']};owned=[];parent=None
                for col in mapping.get('ownership',[]):
                    cell=row['mapped'].get(col)
                    if cell:
                        relevant.add(cell['path']);owned.append(ownership(cell['text'],headers[col]))
                for col in mapping.get('owner',[]):
                    cell=row['mapped'].get(col)
                    if cell and cell['text']:relevant.add(cell['path']);parent=cell['text']
                extra=[e['text'] for e in entries if e['path'] not in relevant]
                if extra:issues.append({'category':'SUBSIDIARY_EXTRA_COLUMNS','locator':row['path'],'values':extra})
                for own in owned:
                    if own['issues']:issues.append({'category':'SUBSIDIARY_OWNERSHIP_REVIEW','locator':row['path'],'reported':own['reported']})
                # Parent names are source text, never resolved by fuzzy name/CIK.
                named_parents={o['direct_owner_reported'] for o in owned if o['direct_owner_reported']}
                if parent:named_parents.add(parent)
                rows.append({'kind':'subsidiary_entity','issuer_cik':cik(issuer),'locator':row['path'],'quality':'reported_table_row' if not extra else 'review',
                    'quote':' | '.join(e['text'] for e in entries)[:1600],
                    'data':{'name_reported':name['text'],'jurisdiction_reported':juris['text'],'ownership':owned,
                        'direct_owner_names_reported':sorted(named_parents),'parent_relationship_resolved':False,
                        'subsidiary_cik':None,'entity_identity_confirmed':False,'complete_group_registry':False,
                        'relationship_classification':'requires_review_subsidiary_or_VIE' if vie_scope else 'reported_subsidiary_list_entry',
                        'disclosure_as_of':declared_date,'filing_report_period_end':filing.get('report_date'),
                        'document_type':typ,'table_locator':table_path,'name_locator':name['path'],'jurisdiction_locator':juris['path'],
                        'extra_columns':extra,'footnotes_not_applied_to_ownership':True}});used=True
                if len(rows)>=MAX_ROWS:
                    issues.append({'category':'SUBSIDIARY_OBSERVATION_BUDGET','limit':MAX_ROWS});break
            table_count+=bool(used)
            if len(rows)>=MAX_ROWS:break
    except (ValueError,TypeError) as exc:issues.append({'category':'SUBSIDIARY_TABLE_GRID_PENDING','error':str(exc)})
    if table_count==0:issues.append({'category':'NO_SUPPORTED_SUBSIDIARY_TABLE'})
    return output(rows,issues,status='review' if issues else 'parsed')


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer) or not 1<=limit<=5000 or after_id<0:raise ValueError('Invalid subsidiary query window')
    where=["o.issuer_cik=?","o.id>?","o.kind IN ('subsidiary_entity','subsidiary_disclosure')"];args=[cik(issuer),after_id]
    for name,value,column in [('as_of',as_of,'f.accepted_at'),('known_at',known_at,'s.fetched_at')]:
        if value:
            if datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError(name+' needs timezone')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,p.version,s.uri,s.sha256,s.accession,s.fetched_at,f.form,f.accepted_at
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession
      WHERE '''+' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data']);row['dimensions']=json.loads(row['dimensions'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
        'scope':'reported subsidiary observations, not a complete registry, effective ownership chain, or inferred dissolution history'}
