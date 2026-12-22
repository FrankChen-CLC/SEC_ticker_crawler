"""Store one structured inline context plus fact bindings, separately from values.

This permits a richer dimension parse of a changed public response without
overwriting the prior numeric source vintage or counting the values twice.
"""
import json
from collections import defaultdict,Counter
from .filingparse import parse_ix
from .common import dumps,digest
from .xmlparse import result


def legacy_signature(row,data):
    context=data.get('context',{})
    dimensions=[{k:d.get(k) for k in ['axis','member','typed']} for d in context.get('dimensions',[])]
    return dumps([row.get('concept'),row.get('value'),row.get('period_start'),row.get('period_end'),row.get('unit'),
      data.get('context_id'),{k:context.get(k) for k in ['issuer_cik','entity_identifier','identifier_scheme','start','end']},dimensions,
      data.get('unit'),data.get('reported_text'),data.get('scale'),data.get('decimals'),data.get('format'),data.get('nil')])


def ingest(store,body,uri,filing):
    parsed=parse_ix(body,filing);baseline=defaultdict(list);old_parse_ids=[]
    for row in store.db.execute('''SELECT o.*,p.id old_parse_id FROM active_observations o JOIN parses p ON p.id=o.parse_id
      JOIN sources s ON s.id=p.source_id WHERE s.uri=? AND p.parser='inline_xbrl' AND o.kind='financial_fact' ''',(uri,)):
        data=json.loads(row['data']);baseline[legacy_signature(dict(row),data)].append(row['id']);old_parse_ids.append(row['old_parse_id'])
    rows=[];contexts={};matched=0;ambiguous=0;unmatched=0;new_signatures=Counter()
    for fact in parsed['observations']:
        if fact['kind']!='financial_fact':continue
        data=fact['data'];ident=data['context_id'];contexts[ident]=data['context'];signature=legacy_signature(fact,data)
        new_signatures[signature]+=1;candidates=baseline.get(signature,[])
        if len(candidates)==1:matched+=1
        elif candidates:ambiguous+=1
        else:unmatched+=1
        rows.append({'kind':'dimension_fact_binding','issuer_cik':fact.get('issuer_cik'),'concept':fact.get('concept'),
          'period_start':fact.get('period_start'),'period_end':fact.get('period_end'),'locator':fact['locator'],
          'quality':'reported_context_binding','data':{'context_id':ident,'concept_expanded':data.get('concept_expanded'),
             'reported_value':fact.get('value'),'reported_unit':data.get('unit'),
             'matching_legacy_observation_ids':candidates,'legacy_match_scope':'stored_lexical_values_period_units_and_context_fields_not_full_namespace_equivalence'}})
    for ident,context in contexts.items():
        rows.append({'kind':'dimension_context','issuer_cik':context.get('issuer_cik'),'locator':'context/'+ident,
          'quality':'reported_structure','data':{'context_id':ident,'context':context}})
    output=result('inline_contexts',rows,parsed['issues']);output['version']='1-from-inline-v5'
    saved=store.ingest(body,uri,filing,output)
    versions=[dict(r) for r in store.db.execute('''SELECT DISTINCT s.uri,s.sha256,s.fetched_at FROM sources s
      JOIN parses p ON p.source_id=s.id WHERE p.id IN ('''+','.join('?' for _ in set(old_parse_ids))+')',sorted(set(old_parse_ids)))] if old_parse_ids else []
    return {'stored':saved,'financial_fact_bindings':matched+ambiguous+unmatched,'unique_contexts':len(contexts),
      'current_source_uri':uri,'current_source_sha256':digest(body),'legacy_source_versions':versions,
      'uniquely_matched_legacy_facts':matched,'ambiguous_legacy_matches':ambiguous,'unmatched_current_facts':unmatched,
      'legacy_parse_ids':sorted(set(old_parse_ids)),
      'stored_legacy_multiset_equal':Counter({k:len(v) for k,v in baseline.items()})==new_signatures,
      'numeric_source_vintages_modified':False,'numeric_observations_added':0,'issues':parsed['issues']}
