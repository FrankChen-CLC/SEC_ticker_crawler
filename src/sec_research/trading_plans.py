"""10b5-1 disclosure evidence, separate from executions and plan identity."""
import json
import re
from datetime import datetime
from .common import boolean,cik,number,base_form
from .textblocks import blocks
from .xmlparse import load,local,nodes,first,field,text,loc,result

VERSION='2'
MAX_REFERENCES=2000
RULE=re.compile(r'\b10b5\s*[-\u2010\u2011\u2012\u2013\u2212]\s*1\b',re.I)
DATE=r'(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}'


def reference(value):
    mentions=[]
    for match in re.finditer(r'\b(adopted|modified|terminated|amended)\b([^.;]{0,240}?)\b(?:on|dated)\s+('+DATE+r')',value,re.I):
        try:day=datetime.strptime(match[3].replace(',',''),'%B %d %Y').date().isoformat()
        except ValueError:day=None
        mentions.append({'verb':match[1].lower(),'date_reported':match[3],'date':day,'offsets':[match.start(),match.end()],
                         'new_event_in_this_reporting_period_not_inferred':True})
    quantities=[]
    for match in re.finditer(r'\b(up to|maximum of)\s+([\d,]+(?:\.\d+)?)\s+(?:ordinary |common )?shares\b',value,re.I):
        quantities.append({'value':number(match[2]),'qualifier':match[1],'offsets':[match.start(),match.end()],
                           'quantity_role_unresolved':True,'not_actual_execution_quantity':True})
    return {'action_date_references':mentions,'quantity_candidates':quantities,
        'negative_or_non_rule_context':bool(re.search(r'\b(?:non[- ]?(?:rule )?10b5|not.{0,80}10b5)',value,re.I)),
        'source_plan_identity_confirmed':False,'plan_is_current_not_inferred':True,'execution_not_inferred':True}


def parse(body,filing,issuer=None):
    def out(rows,issues=None,status=None):return dict(result('trading_plans',rows,issues,status),version=VERSION)
    form=base_form(filing.get('form',''));rows=[];issues=[]
    if len(body)>32*1024**2:return out([],[{'category':'TRADING_PLAN_BODY_BUDGET'}],status='unsupported')
    if body.startswith(b'%PDF'):return out([],status='not_applicable')
    if form in {'3','4','5'} and re.search(br'<(?:\w+:)?ownershipDocument\b',body[:8192],re.I):
        root=load(body);c=cik(field(first(root,'issuer'),'issuerCik'))
        if not c:issues.append({'category':'TRADING_PLAN_ISSUER_CIK_MISSING_OR_INVALID'})
        owners=[{'cik':cik(field(n,'rptOwnerCik')),'name':field(n,'rptOwnerName')} for n in nodes(root,'reportingOwner')]
        flags=[n for n in root.iter() if local(n) in {'aff10b5One','rule10b5One'}]
        values=[boolean(text(n)) for n in flags];resolved=values[0] if values and None not in values and len(set(values))==1 else None
        if flags and resolved is None:issues.append({'category':'PLAN_XML_FLAG_INVALID_OR_CONFLICTING'})
        rows.append({'kind':'trading_plan_disclosure','issuer_cik':c,'locator':loc(root)+'/10b5-1','quality':'source_document_flag',
            'data':{'flag_reported':[{'name':local(n),'value':text(n),'locator':loc(n)} for n in flags],
                'flag':resolved,'flag_absent_is_not_false':not flags,'owners':owners,
                'flag_not_assigned_to_every_transaction':True,'plan_quantity_not_execution_quantity':True}})
        note_nodes=nodes(root,'footnote');ids={}
        for n in note_nodes:ids.setdefault(n.get('id'),[]).append(n)
        # Index each explicit transaction reference once, avoiding a complete
        # document walk for every footnote in large multi-transaction reports.
        linked_by_id={}
        for transaction in root.iter():
            if local(transaction) not in {'nonDerivativeTransaction','derivativeTransaction'}:continue
            grouped={}
            for x in nodes(transaction,'footnoteId'):grouped.setdefault(x.get('id'),[]).append(loc(x))
            for identifier,paths in grouped.items():
                linked_by_id.setdefault(identifier,[]).append({'transaction_locator':loc(transaction),'footnote_reference_locators':paths})
        for n in note_nodes:
            value=text(n) or ''
            if not RULE.search(value):continue
            identifier=n.get('id');linked=[]
            if not identifier or len(ids[identifier])!=1:issues.append({'category':'PLAN_FOOTNOTE_ID_AMBIGUOUS','id':identifier})
            else:linked=linked_by_id.get(identifier,[])
            rows.append({'kind':'trading_plan_reference','issuer_cik':c,'locator':loc(n),'quality':'explicit_source_footnote',
                'quote':value[:1600],'data':dict(reference(value),footnote_id=identifier,owners=owners,
                    linked_transactions=linked,link_basis='exact_accession_and_unique_footnote_id',quote_complete=len(value)<=1600)})
            if len(rows)-1>=MAX_REFERENCES:
                issues.append({'category':'TRADING_PLAN_REFERENCE_BUDGET','limit':MAX_REFERENCES});break
        return out(rows,issues,status='review' if issues else 'parsed')
    if form not in {'10-K','10-Q','10-KT','10-QT','20-F','40-F','8-K','6-K'} or not re.search(br'10b5',body,re.I):return out([],status='not_applicable')
    for path,value in blocks(body):
        if not RULE.search(value) or not re.search(r'\b(?:adopted|modified|terminated|amended|none of|no director)\b',value,re.I):continue
        negative=bool(re.search(r'\b(?:none of|no (?:director|officer)|did not|neither)\b',value,re.I))
        rows.append({'kind':'trading_plan_statement','issuer_cik':cik(issuer),'locator':path,'quality':'reported_statement_requires_scope_review',
            'quote':value[:1600],'data':dict(reference(value),negative_scope_reported=negative,
                subject_scope='issuer_repurchase_reference' if re.search(r'share repurchas|stock repurchas',value,re.I) else 'insider_or_unspecified',
                reporting_period_not_assumed_plan_validity=True,quote_complete=len(value)<=1600,individual_plan_and_person_identity_unresolved=True)})
        if len(rows)>=2000:issues.append({'category':'TRADING_PLAN_STATEMENT_BUDGET'});break
    return out(rows,issues,status='review' if issues else 'parsed' if rows else 'not_applicable')


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer) or not 1<=limit<=5000 or after_id<0:raise ValueError('Invalid trading-plan query window')
    where=["o.issuer_cik=?","o.id>?","o.kind IN ('trading_plan_disclosure','trading_plan_reference','trading_plan_statement')"];args=[cik(issuer),after_id]
    for name,value,column in [('as_of',as_of,'f.accepted_at'),('known_at',known_at,'s.fetched_at')]:
        if value:
            if datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError(name+' requires timezone')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,p.version,s.uri,s.sha256,s.accession,s.fetched_at,f.form,f.accepted_at
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession
      WHERE '''+' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
        'scope':'disclosure flags and references, not a verified effective plan or execution history'}
