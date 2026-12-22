"""Check-digit validated security identifiers with explicit temporal uncertainty."""
import json
import re
from collections import defaultdict
from .common import cik,date,dumps,utcnow


def cusip_valid(value):
    value=str(value or '').upper()
    if not re.fullmatch(r'[0-9A-Z*@#]{8}\d',value):return False
    total=0
    for i,ch in enumerate(value[:8]):
        n=int(ch) if ch.isdigit() else ord(ch)-55 if ch.isalpha() else {'*':36,'@':37,'#':38}[ch]
        n*=1 if i%2==0 else 2;total+=n//10+n%10
    return (10-total%10)%10==int(value[8])


def isin_valid(value):
    value=str(value or '').upper()
    if not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d',value):return False
    digits=''.join(str(ord(c)-55) if c.isalpha() else c for c in value)
    total=0
    for i,c in enumerate(reversed(digits)):
        n=int(c)*(2 if i%2 else 1);total+=n//10+n%10
    return total%10==0


def observed_identifier(scheme,value,issuer,locator,filing,security_title=None):
    value=str(value or '').strip().upper();valid=cusip_valid(value) if scheme=='CUSIP' else isin_valid(value)
    return {'kind':'security_identifier','issuer_cik':cik(issuer),'concept':scheme,'locator':locator,
            'quality':'reported_identifier' if valid else 'invalid_check_digit_or_format',
            'data':{'scheme':scheme,'identifier':value,'check_digit_valid':valid,'security_title':security_title,
                    'observed_on':filing.get('filing_date'),'valid_from':None,'valid_to':None,
                    'scope':'issuer_security_class','not_an_all_history_mapping':True}}


def map_votes(store,issuer_filter=None):
    evidence=defaultdict(list)
    for row in store.db.execute("SELECT id,issuer_cik,concept,data FROM active_observations WHERE kind='security_identifier'"):
        d=json.loads(row['data'])
        if not row['issuer_cik'] or not d.get('check_digit_valid'):continue
        evidence[(d['scheme'],d['identifier'])].append({'source_observation_id':row['id'],'issuer_cik':row['issuer_cik'],**d})
    results=[]
    for row in store.db.execute("""SELECT o.id,o.event_date,o.data,s.accession FROM active_observations o
      JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id WHERE o.kind='proxy_vote'"""):
        d=json.loads(row['data']);cs=str(d.get('cusip') or '').strip().upper();ins=str(d.get('isin') or '').strip().upper()
        invalid=[];keys=[]
        if cs:
            if not cusip_valid(cs):invalid.append('invalid_cusip')
            else:keys.append(('CUSIP',cs))
        if ins:
            if not isin_valid(ins):invalid.append('invalid_isin')
            else:keys.append(('ISIN',ins))
        if cs and ins and ins[:2] in {'US','CA'} and len(ins)==12 and ins[2:11]!=cs:
            invalid.append('cusip_isin_security_conflict')
        if ins and not cs and ins[:2] in {'US','CA'} and cusip_valid(ins[2:11]):keys.append(('CUSIP',ins[2:11]))
        candidates=[e for key in keys for e in evidence.get(key,[])]
        unique=set();explicit=[]
        for e in candidates:
            start=date(e.get('valid_from'));end=date(e.get('valid_to'));day=row['event_date']
            # Absence of an end date is not permission to carry a current CUSIP
            # assertion into every historical vote or corporate reorganization.
            if day and start and end and start<=day<=end:explicit.append(e)
            if not (day and start and end) or start<=day<=end:unique.add(e['issuer_cik'])
        resolved={e['issuer_cik'] for e in explicit}
        state='identifier_invalid_or_conflicting' if invalid else 'ambiguous_issuer' if len(unique)>1 else 'resolved_explicit_interval' if len(resolved)==1 else 'candidate_requires_temporal_review' if unique else 'outside_verified_identifier_intervals' if candidates else 'unresolved_identifier'
        issuer=next(iter(resolved)) if state=='resolved_explicit_interval' else None
        if issuer_filter and cik(issuer_filter) not in unique and issuer!=cik(issuer_filter):continue
        covers=[]
        def values(obj,key):
            out=[]
            if isinstance(obj,dict):
                for k,v in obj.items():
                    if k==key:out.extend(v if isinstance(v,list) else [v])
                    else:out.extend(values(v,key))
            elif isinstance(obj,list):
                for v in obj:out.extend(values(v,key))
            return out
        series_ids={v for v in values(d.get('series',[]),'seriesId')+values(d.get('series',[]),'idOfSeries') if isinstance(v,str)}
        series_ids.update(v for v in d.get('series',[]) if isinstance(v,str) and re.fullmatch(r'S\d{9}',v))
        manager_serials={str(v) for v in values(d.get('managers',[]),'otherManager') if isinstance(v,(str,int))}
        for cover in store.db.execute("""SELECT o.id,o.data FROM active_observations o JOIN parses p ON p.id=o.parse_id
          JOIN sources s ON s.id=p.source_id WHERE o.kind='npx_cover' AND s.accession=?""",(row['accession'],)):
            data=json.loads(cover['data']);person=data.get('reporting_person') or {};name=(person.get('name') or [None])[0] if isinstance(person,dict) else None
            covers.append({'cover_observation_id':cover['id'],'filer_cik':data.get('filer_cik'),'reporting_name':name,
                   'report_type':data.get('report_type'),'registrant_type':data.get('registrant_type'),'manager_or_fund_file_number':data.get('file_number'),
                   'matched_series':[s for s in data.get('series',[]) if s.get('series_id') in series_ids],
                   'matched_included_managers':[m for m in data.get('included_managers',[]) if m.get('serial_no') in manager_serials]})
        results.append({'vote_observation_id':row['id'],'accession':row['accession'],'meeting_date':row['event_date'],
                        'issuer_cik':issuer,'state':state,'cusip':cs or None,'isin':ins or None,'issues':invalid,
                        'candidate_issuers':sorted(unique),'identifier_evidence':candidates,'filer_covers':covers,
                        'reported_series_ids':sorted(series_ids),'reported_manager_serials':sorted(manager_serials),
                        'serial_numbers_are_not_ciks':True,
                        'name_only_matching_used':False,'filer_is_not_voted_issuer':True})
    return {'votes':results,'note':'Current observed identifiers without an explicit validity interval remain candidates; original vote observations are unchanged.'}
