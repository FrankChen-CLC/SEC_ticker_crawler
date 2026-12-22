"""Contract evidence and explicit document links, without name-based merging.

A document reference proves a reference to a document, not contract identity,
effectiveness, supersession, payment, or a complete chain of amendments.
"""
import json
import re
from datetime import datetime
from urllib.parse import urljoin,urlsplit,urlunsplit,parse_qs,unquote
from lxml import etree
from .common import cik,accession
from .financing import DATE_RE,_dates
from .textblocks import blocks
from .xmlparse import result

ORDINAL=r'(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|thirteenth|fourteenth|fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|twentieth)'
AGREEMENT=re.compile(r'\b(?:(?:(?:'+ORDINAL+r'\s+)?(?:amended and restated|supplemental)|revolving|term loan|senior secured|senior unsecured)\s+){0,3}(?:agreement and plan of merger|credit(?: and guaranty)? agreement|loan(?: and security)? agreement|security agreement|guaranty agreement|purchase agreement|registration rights agreement|underwriting agreement|sales agreement|equity distribution agreement|deposit(?:ary)? agreement|warrant agreement|indenture)\b',re.I)
CONTRACT_WORDS=re.compile(r'\b(?:agreement|indenture|amendment|waiver|covenant)\b',re.I)


def canonical_document(uri):
    """Exact SEC archive document key; no issuer inferred from archive CIK."""
    if not uri:return None
    try:
        p=urlsplit(uri)
        if p.scheme!='https' or p.hostname not in {'www.sec.gov','sec.gov'} or p.username or p.password or p.port not in (None,443):return None
    except ValueError:return None
    path=unquote(p.path)
    if '\\' in path or any(s in {'.','..'} for s in path.split('/')):return None
    if p.fragment.startswith('document='):
        fields=parse_qs(p.fragment)
        names=fields.get('filename',[])
        if len(names)!=1 or not names[0] or '/' in names[0] or '\\' in names[0] or names[0] in {'.','..'}:return None
        path=path.rsplit('/',1)[0]+'/'+names[0]
    m=re.fullmatch(r'/Archives/edgar/data/(\d+)/(\d{18})/([^/]+)',path,re.I)
    if not m or p.query:return None
    a=accession(m[2][:10]+'-'+m[2][10:12]+'-'+m[2][12:])
    if not a:return None
    return {'uri':urlunsplit(('https','www.sec.gov',path,'','')),'accession':a,
            'document':m[3],'archive_cik':m[1],'archive_cik_is_not_issuer_evidence':True}


def parse(body,filing,issuer=None,source_uri=None):
    rows=[];issues=[]
    cached_text=None;cached_omission=False
    if body.startswith(b'%PDF') or b'\x00' in body[:4096]:return dict(result('contracts',[],status='not_applicable'),version='1')
    def emit(kind,path,text,data,start=0,end=None):
        nonlocal cached_text,cached_omission
        if len(rows)>=5000:
            if not issues:issues.append({'category':'CONTRACT_OBSERVATION_BUDGET_EXHAUSTED','limit':5000})
            return
        if cached_text is not text:
            cached_text=text;cached_omission=bool(re.search(r'\b(?:omitted|redacted)\b',text,re.I))
        end=min(len(text),start+1800) if end is None else end
        qstart=max(0,start-180);qend=min(len(text),max(end,qstart+1800))
        rows.append({'kind':kind,'issuer_cik':cik(issuer),'locator':path+'/'+kind+'['+str(len(rows)+1)+']',
          'quality':'reported_reference_requires_review' if issuer else 'candidate_only','quote':text[qstart:min(qend,qstart+2500)],
          'data':dict(data,quote_start=qstart,quote_truncated=qend-qstart>2500,source_block_length=len(text),
            reference_scope='source_document_only',contract_identity_confirmed=False,effective_version_confirmed=False,
            issuer_role='filing_context_not_verified_contract_party',issuer_cik_is_not_all_contract_parties=True,
            omission_or_redaction_reference=cached_omission)})
    for path,text in blocks(body):
        if len(rows)>=5000:
            if not issues:issues.append({'category':'CONTRACT_OBSERVATION_BUDGET_EXHAUSTED','limit':5000})
            break
        if not CONTRACT_WORDS.search(text):continue
        matches=list(AGREEMENT.finditer(text))
        for i,m in enumerate(matches):
            tail=text[m.end():matches[i+1].start() if i+1<len(matches) else len(text)]
            dated=re.match(r'\s*[,]?\s*(?:dated(?:\s+as\s+of)?|as\s+of)\s+('+DATE_RE.pattern+r')',tail,re.I)
            dates=_dates(dated.group()) if dated else []
            prefix=text[max(0,m.start()-150):m.start()]
            emit('contract_reference',path,text,{'agreement_title_raw':m.group(),'agreement_title_key':' '.join(m.group().lower().split()),
                'adjacent_date':dates[0]['date'] if len(dates)==1 else None,
                'date_role':'adjacent_date_requires_role_review','reference_prefix_raw':prefix,
                'amendment_reference_nearby':bool(re.search(r'\bamendment\b',prefix,re.I)),
                'match_start':m.start(),'match_end':m.end()},m.start(),m.end())
        if re.search(r'\b(?:amend(?:s|ed|ment)?|restat(?:e|es|ed)|waiv(?:e|es|ed|er)|supersed(?:e|es|ed))\b',text,re.I):
            state='not_determined'
            if re.search(r'effectiveness.{0,60}conditioned|subject to.{0,80}effectiveness|shall become effective.{0,100}(?:when|upon)',text,re.I):state='conditional_effectiveness'
            effective=re.search(r'\bbecame effective\s+(?:on|as of)\s+('+DATE_RE.pattern+r')',text,re.I)
            if effective and not re.search(r'\b(?:if|unless|not|would|will)\b',text[:effective.start()],re.I):state='reported_became_effective'
            expected=re.search(r'expected.{0,80}filed.{0,140}\bForm\s+(20-F|10-K|6-K|8-K)\b',text,re.I)
            emit('contract_revision_statement',path,text,{'effectiveness_status':state,
                'reported_effective_date':_dates(effective.group())[0]['date'] if state=='reported_became_effective' else None,
                'date_references':_dates(text),'revision_not_automatically_executed':True,
                'all_prior_agreements_not_automatically_superseded':True,'future_copy_expected':bool(expected),
                'expected_future_filing_form':expected[1].upper() if expected else None,
                'future_copy_not_assumed_available':True})
        if re.search(r'\b(?:leverage ratio|interest coverage|fixed charge coverage|financial covenant|cross.default|negative pledge)\b',text,re.I):
            emit('contract_covenant_reference',path,text,{'ratio_candidates':[{'raw':m.group(),'numerator':m[1],'denominator':m[2],'start':m.start()} for m in re.finditer(r'\b(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)\b',text)],
                 'threshold_roles_not_normalized':True,'compliance_not_inferred':True,'date_references':_dates(text)})
    if source_uri and re.search(br'<a\s',body,re.I):
        root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True))
        for anchor in root.xpath('//a[@href]'):
            parent=anchor
            while parent.getparent() is not None and str(parent.tag).lower() not in {'tr','p','div'}:parent=parent.getparent()
            # Exhibit tables often put the link in one cell and the title in
            # another; preserve the complete row as the reference context.
            tr=next((n for n in anchor.iterancestors() if str(n.tag).lower()=='tr'),None)
            if tr is not None:parent=tr
            text=' '.join(''.join(parent.itertext()).replace('\u00a0',' ').split())
            if not CONTRACT_WORDS.search(text):continue
            href=anchor.get('href')
            try:target=canonical_document(urljoin(source_uri,href))
            except ValueError:target=None
            if not target:continue
            if len(rows)>=5000:
                if not issues:issues.append({'category':'CONTRACT_OBSERVATION_BUDGET_EXHAUSTED','limit':5000})
                break
            linktext=' '.join(''.join(anchor.itertext()).split())
            emit('contract_document_reference',anchor.getroottree().getpath(anchor),text,
                 {'href_raw':href,'target':target,'link_text':linktext[:1000],
                  'incorporation_by_reference_stated':bool(re.search(r'incorporat.{0,40}by reference',text,re.I)),
                  'assertion':'explicit_document_reference_only','no_automatic_download':True})
    return dict(result('contracts',rows,issues,status='review' if issues else 'parsed'),version='1')


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer):raise ValueError('Provide a valid issuer CIK')
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Limit must be 1..5000 and after-id nonnegative')
    where=["o.issuer_cik=?","o.id>?","o.kind IN ('contract_reference','contract_revision_statement','contract_document_reference','contract_covenant_reference')"]
    args=[cik(issuer),after_id]
    for label,value,column in [('as_of',as_of,'f.accepted_at'),('known_at',known_at,'s.fetched_at')]:
        if value:
            dt=datetime.fromisoformat(value.replace('Z','+00:00'))
            if dt.tzinfo is None:raise ValueError(label+' requires an explicit UTC offset')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,s.accession,s.uri,s.sha256,s.fetched_at,
      f.form,f.filing_date,f.accepted_at,p.version FROM active_observations o JOIN parses p ON p.id=o.parse_id
      JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession WHERE '''+
      ' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data']);row['dimensions']=json.loads(row['dimensions'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
            'contract_identity_and_effective_chain_confirmed':False}


def links(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    """Resolve exact local document targets, never names/dates or accession CIK."""
    page=history(store,issuer,limit,after_id,as_of,known_at);cache={};inventory_cache={};output=[];remaining_sources=5000
    for row in page['rows']:
        if row['kind']!='contract_document_reference':continue
        target=row['data']['target'];key=target['accession']
        if key not in cache:
            budget=min(1000,remaining_sources)
            if not budget:
                cache[key]=([],True)
                sources,truncated=cache[key]
                output.append({'reference':row,'resolution':'review_source_budget','target_sources':[],
                    'contract_identity_confirmed':False,'effective_version_confirmed':False,'no_network_requests':True})
                continue
            args=[key];where=['s.accession=?']
            for value,column in [(as_of,'f.accepted_at'),(known_at,'s.fetched_at')]:
                if value:where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
            sources=[dict(r) for r in store.db.execute('SELECT s.* FROM sources s JOIN filings f ON f.accession=s.accession WHERE '+
                 ' AND '.join(where)+' ORDER BY s.id LIMIT ?',args+[budget+1])]
            cache[key]=(sources[:budget],len(sources)>budget);remaining_sources-=min(len(sources),budget)
        sources,truncated=cache[key]
        candidates=[s for s in sources if (canonical_document(s['uri']) or {}).get('uri')==target['uri']]
        # A response envelope and its inventoried document payload have different
        # hashes by design. Collapse only this proved representation relationship;
        # actual payload versions remain ambiguous. Never compare values or names.
        envelopes=[];envelope_ids=set()
        for parent in candidates:
            if parent['id'] not in inventory_cache:
                inventory_cache[parent['id']]=[dict(r) for r in store.db.execute('''SELECT o.id,o.locator,o.data FROM active_observations o
                    JOIN parses p ON p.id=o.parse_id WHERE p.source_id=? AND o.kind='document_inventory' LIMIT 1001''',(parent['id'],))]
            inventory=inventory_cache[parent['id']]
            if len(inventory)>1000:continue
            matches=[r for r in inventory if json.loads(r['data']).get('filename')==target['document']]
            if len(matches)!=1:continue
            entry=matches[0];data=json.loads(entry['data']);index=re.fullmatch(r'submission/document\[(\d+)\]',entry['locator'])
            children=[s for s in candidates if s['sha256']==data.get('payload_sha256') and index and
                      s['uri'].startswith(parent['uri']+'#document='+index[1]+'&filename=')]
            if not children:continue
            envelope_ids.add(parent['id']);envelopes.append({'source_id':parent['id'],'uri':parent['uri'],'sha256':parent['sha256'],
                'inventory_observation_id':entry['id'],'payload_sha256':data['payload_sha256'],
                'child_source_ids':[s['id'] for s in children],'basis':'exact_source_inventory_filename_index_and_payload_SHA'})
        candidates=[s for s in candidates if s['id'] not in envelope_ids]
        hashes=sorted({s['sha256'] for s in candidates})
        output.append({'reference':row,'resolution':'review_source_budget' if truncated else 'ambiguous_source_versions' if len(hashes)>1 else 'resolved_document_reference' if hashes else 'target_not_locally_available',
            'target_sources':[{'source_id':s['id'],'uri':s['uri'],'sha256':s['sha256']} for s in candidates],
            'source_envelopes':envelopes,
            'contract_identity_confirmed':False,'effective_version_confirmed':False,'no_network_requests':True})
    return dict(page,rows=output,resolver_version='explicit-contract-documents-v1',
                resolution_scope='exact explicit SEC document targets; no inferred contract chain',source_resolution_budget=5000)
