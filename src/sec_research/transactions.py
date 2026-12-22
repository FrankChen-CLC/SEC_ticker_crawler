"""Evidence-local merger/tender terms; no inferred deal identities or closing.

Amounts are exact text. An amendment never replaces another filing implicitly.
Registrant CIK is not necessarily the acquisition target or consideration payer.
"""
import json
import re
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from .common import base_form, cik, number
from .financing import _dates
from .textblocks import blocks
from .xmlparse import result

SUBJECT_FORMS={'SC TO-T','SC TO-I','SC TO-C','SC 14D9','SC 13E3','SC 13E4','SC 13E4F'}
TRANSACTION=re.compile(r'\b(?:merger|tender offer|offer to purchase|acquisition|going.private)\b',re.I)
MONEY=re.compile(r'(?P<currency>U\.S\.\s*\$|US\$|CAD\$|AUD\$|HK\$|USD|CAD|EUR|GBP|\$|€|£)\s*(?P<n>\d[\d,]*(?:\.\d+)?)(?:\s+(?P<scale>billion|million|thousand))?',re.I)
SECURITY=r'(?:ordinary shares?|American depositary shares?|ADSs?|shares?)'


def term_context(text):
    if re.search(r'non.binding|indication of interest|(?:delivered|submitted).{0,100}\bproposal\b|proposed (?:an? |the )?exchange ratio|phase \d+ offer|revised.{0,50}offer|\bproposal\s+(?:implied|noted|provided|included)',text,re.I):
        posture='proposal_or_negotiation_history'
    elif re.search(r'under (?:the )?(?:terms of (?:the )?)?merger agreement|at the effective time|upon completion|shall be.*converted|will be.*converted',text,re.I):
        posture='agreement_terms_not_executed'
    else:posture='requires_review'
    return {'term_posture':posture,'explicit_date_references':_dates(text),
            'effective_current_terms_not_inferred':True}


def price_reference(text,position):
    """Classify proxy valuation references separately from offer consideration."""
    before=text[:position]
    if re.search(r'conversion price|exercise price',before,re.I):return 'conversion_or_exercise_price'
    if re.search(r'implied (?:value|price)|implies.*(?:value|price)|implied a price|implied value|implied.*consideration',before,re.I):return 'implied_transaction_value'
    if re.search(r'price targets?|equity research|analyst',before,re.I):return 'analyst_price_reference'
    if re.search(r'\bNAV\b|\bDCF\b|discounted cash flow|book value|earnings',before,re.I):return 'valuation_or_earnings_reference'
    if re.search(r'closing price|closing prices|historical.*price|volume.weighted|weighted average|market price|share price assumed',before,re.I):return 'market_price_reference'
    return None


def clauses(text):
    # Only split at an explicit sentence-leading word. This keeps U.S., p.m.,
    # company abbreviations and decimal ratios intact, with source offsets.
    start=0
    for m in re.finditer(r'(?<=[.!?])\s+(?=(?:The|Each|On|As|In|At|We|Our|All|Parent|Purchaser|If|Following|Subject)\b)',text):
        yield start,text[start:m.start()]
        start=m.end()
    if start<len(text):yield start,text[start:]


def money(match):
    curr=re.sub(r'\s+','',match['currency']).upper()
    return {'value':number(match['n'],{'billion':9,'million':6,'thousand':3}.get((match['scale'] or '').lower(),0)),
            'currency':{'U.S.$':'USD','US$':'USD','CAD$':'CAD','AUD$':'AUD','HK$':'HKD','€':'EUR','£':'GBP','$':None}.get(curr,curr),
            'raw':match.group()}


def deadline_times(text):
    """Normalize explicitly zoned times only; preserve each historical date.

    One minute after 11:59 p.m. rolls into the next calendar day. Ambiguous
    fall-back local times and nonexistent spring-forward times stay unresolved.
    """
    output=[]
    for m in re.finditer(r'(?:(one minute (?:after|following))\s+)?(\d{1,2}):(\d{2})\s*([ap])\.?m\.?',text,re.I):
        tail=text[m.end():];dates=_dates(tail)
        item={'raw':m.group(),'start':m.start(),'source_date':dates[0]['date'] if dates else None,
              'timezone':None,'normalized_timestamp':None,'date_role':'previous' if re.search(r'previous|formerly|originally',text[max(0,m.start()-130):m.start()],re.I) else 'requires_review'}
        if dates:
            zone_text=tail[:dates[0]['start']]
            if re.search(r'\b(?:Eastern Time|New York City time|New York time)\b',zone_text,re.I):item['timezone']='America/New_York'
            hour=int(m[2]);minute=int(m[3])
            if item['timezone'] and 1<=hour<=12 and minute<60:
                naive=datetime.fromisoformat(dates[0]['date']).replace(hour=hour%12+(12 if m[4].lower()=='p' else 0),minute=minute)
                if m[1]:naive+=timedelta(minutes=1)
                zone=ZoneInfo(item['timezone']);a=naive.replace(tzinfo=zone,fold=0);b=naive.replace(tzinfo=zone,fold=1)
                if a.utcoffset()==b.utcoffset() and a.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)==naive:
                    item['normalized_timestamp']=a.isoformat()
        output.append(item)
    return output


def parse(body,filing,issuer=None,document_type=None):
    rows=[];issues=[];form=base_form(filing['form'])
    dedicated=form in SUBJECT_FORMS|{'S-4','F-4','DEFM14A'}
    for path,block in blocks(body):
        if not (TRANSACTION.search(block) or dedicated):continue
        for offset,text in clauses(block):
            def emit(kind,concept,data,value=None,unit=None,start=0,end=None):
                end=len(text) if end is None else end
                qstart=max(0,start-200);qend=min(len(text),max(end,qstart+1800))
                rows.append({'kind':'transaction_'+kind,'concept':concept,'issuer_cik':cik(issuer),
                  'value':value,'unit':unit,'locator':path+'/clause-offset['+str(offset)+']/'+concept+'['+str(len(rows)+1)+']',
                  'quote':text[qstart:min(qend,qstart+2500)],'quality':'reported_clause_requires_review' if issuer else 'candidate_only',
                  'data':dict(data,clause_offset=offset,match_start=start,match_end=end,quote_start=qstart,
                    source_clause_length=len(text),quote_truncated=qend-qstart>2500,
                    document_type=document_type or filing['form'],entity_role='transaction_subject' if form in SUBJECT_FORMS else 'filing_registrant',
                    deal_target_cik=cik(issuer) if form in SUBJECT_FORMS else None,
                    deal_link_confirmed=False,scope='source_document_and_clause_only',amendment_does_not_implicitly_replace_prior=True,
                    **term_context(text))})

            # Price needs a local per-security basis or an explicit defined cash
            # consideration label. Par/nominal values are never offer prices.
            for m in MONEY.finditer(text):
                before=text[max(0,m.start()-75):m.start()];after=text[m.end():m.end()+150]
                if re.search(r'(?:par|nominal|exercise)\s+(?:value|price)\s*(?:of\s*)?$',before,re.I) or re.match(r'\s*(?:par|nominal)\s+value',after,re.I):continue
                basis=re.match(r'\s*(?:per|for each)\s+('+SECURITY+r')\b',after,re.I)
                defined=(re.search(r'^\s*(?:in\s+)?cash\b.{0,100}Per Share Cash Consideration',after,re.I) or
                         re.search(r'cash\s+in\s+an?\s+amount\s+equal\s+to\s*$',before,re.I) and re.search(r'Per Share Cash Consideration',after,re.I))
                if not (basis or defined):continue
                if not (dedicated or re.search(r'offer|consideration|purchase price|converted|receive|entitled',text,re.I)):continue
                a=money(m);contingent=bool(re.search(r'\b(?:up to|maximum|not more than)\s*$',before,re.I))
                explicit_cash=bool(defined or re.search(r'\bcash\b',text[m.end():m.end()+200],re.I))
                reference=price_reference(text,m.start())
                if reference:
                    emit('valuation',reference,dict(a,security_basis=basis[1] if basis else None,
                         not_offer_cash_price=True,reference_only=True),a['value'],a['currency'],m.start(),m.end())
                    continue
                emit('consideration','cash_price_per_security' if explicit_cash else 'price_per_security',dict(a,security_basis=basis[1] if basis else 'share_defined_cash_consideration',
                     amount_role='maximum_not_guaranteed' if contingent else 'stated_price',payment_completed_not_inferred=True,
                     cash_medium_explicit=explicit_cash,payment_medium_requires_review=not explicit_cash),
                     a['value'],a['currency'],m.start(),m.end())
            for m in re.finditer(r'\b(one|\d+)\s+(?:contingent value right|divested asset proceed(?:s)? right|CVR|DAP Right)s?\b',text,re.I):
                value='1' if m[1].lower()=='one' else number(m[1])
                emit('consideration','contingent_right',{'cash_value':None,'cash_value_unknown':True,'right_reference':m.group()},value,'right',m.start(),m.end())
            for m in re.finditer(r'\bexchange ratio[”"\s]*(?:of|is|was|means|equal to)\s*(\d+(?:\.\d+)?)',text,re.I):
                emit('consideration','exchange_ratio',{'ratio_basis_requires_review':True,'reported_match':m.group()},number(m[1]),'reported_exchange_ratio',m.start(),m.end())
            stock=re.search(r'\beach\s+(?:(?:eligible|outstanding|issued and outstanding)\s+)?share\b.{0,800}?\b(?:converted into|exchanged for|receive)\b.{0,120}?\b(\d+(?:\.\d+)?)\s+(?:validly issued,\s*fully paid and non-assessable\s+)?((?:shares?\s+of\s+[^;,.()]{1,100})|(?:(?!per\b|for\b|in\b|cash\b)(?:[A-Z][A-Za-z’\x27-]*\s+){1,8}?(?:common\s+)?shares?))\b',text,re.I)
            if stock:
                emit('consideration','stock_per_target_share',{'reported_match':stock.group(),
                     'receiving_security_reference_raw':stock[2],'receiving_security_cik':None,
                     'exceptions_and_elections_require_review':True,'actual_exchange_not_inferred':True},
                     number(stock[1]),'reported_shares_per_target_share',stock.start(),stock.end())
            for fee in re.finditer(r'\b(?:reverse\s+)?termination (?:fee|payment)\b',text,re.I):
                tail=text[fee.end():]
                connector=re.match(r'\s*(?:(?:in (?:an? )?amount|equal to|of|up to|approximately)\s*){0,3}',tail,re.I)
                amount=MONEY.match(tail,connector.end())
                if amount:
                    a=money(amount)
                    emit('term','termination_fee',dict(a,fee_reference=fee.group(),payer_cik=None,
                         payer_not_inferred=True,payment_completed_not_inferred=True,
                         trigger_conditions_require_review=True),a['value'],a['currency'],fee.start(),fee.end()+amount.end())

            # Recognize only explicit reported event predicates. Negation and
            # future conditions before the predicate prevent completed status.
            events=[('merger_completed',r'\b(?:completed|consummated)\s+(?:the\s+)?(?:acquisition|merger)\b'),
                    ('accepted_for_payment',r'\b(?:irrevocably\s+)?accepted\s+for\s+payment\b'),
                    ('tender_expired',r'\b(?:the\s+)?(?:tender\s+)?offer(?:\s+and\s+withdrawal\s+rights)?\s+(?:has\s+)?expired\b'),
                    ('offer_extended',r'\b(?:announced\s+(?:an?\s+|the\s+)?extension|extended\s+(?:the\s+)?(?:tender\s+)?offer)\b')]
            for concept,pattern in events:
                for m in re.finditer(pattern,text,re.I):
                    prefix=text[:m.start()]
                    if re.search(r'\b(?:if|unless|will|would|may|expects?|expected|anticipates?|intends?|plans?|subject to)\b',prefix,re.I):continue
                    if re.search(r'\b(?:not|never|no)\b(?:\s+\w+){0,3}\s*$',prefix,re.I):continue
                    dates=_dates(prefix)
                    emit('event',concept,{'explicit_event_date':dates[-1]['date'] if len(dates)==1 else None,
                         'date_candidates':dates,'reported_not_independently_verified':True,'accepted_is_not_paid':concept=='accepted_for_payment'},start=m.start(),end=m.end())
            tender=re.search(r'\b(\d[\d,]*(?:\.\d+)?)\s+('+SECURITY+r')\b.{0,120}?\bvalidly tendered\b',text,re.I)
            if tender:
                percent=re.search(r'(\d+(?:\.\d+)?)\s*%',text[tender.end():])
                emit('tender_result','shares_tendered',{'security_basis':tender[2],
                     'reported_percentage':percent[1] if percent else None,'denominator_raw':text[tender.end():tender.end()+1000],
                     'denominator_not_normalized':True,'not_actual_payment':True},number(tender[1]),'reported_security',tender.start(),tender.end())
            if re.search(r'\bconditions?\b',text,re.I) and re.search(r'satisfied|waived|subject to|conditioned|not subject',text,re.I):
                state='requires_review'
                if re.search(r'\b(?:if|would|unless|subject to)\b',text,re.I):state='conditional_clause_not_actual_status'
                elif re.search(r'not\s+(?:(?:yet|been)\s+){0,2}satisfied',text,re.I):state='negative_condition_status_requires_scope_review'
                elif re.search(r'satisfied\s+or\s+waived',text,re.I):state='satisfied_or_waived'
                emit('condition','closing_conditions',{'reported_state':state,'individual_conditions_not_inferred':True})
            if re.search(r'\b(?:expiration|expire|expired|deadline|end date|outside date|termination date)\b',text,re.I):
                dates=_dates(text)
                if dates:emit('deadline','reported_deadline',{'date_candidates':dates,'reported_times':deadline_times(text),'time_expression_raw':text[:1800],
                    'normalized_timestamp':None,'date_role_requires_review':True,'source_year_not_corrected':True,
                    'deadline_type':'outside_or_termination_date' if re.search(r'end date|outside date|termination date',text,re.I) else 'offer_deadline',
                    'extension_is_conditional':bool(re.search(r'may be extended|if|unless',text,re.I))})
    parsed=result('transactions',rows,issues,status='parsed');parsed['version']='5';return parsed


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer):raise ValueError('Provide a valid issuer CIK')
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Limit must be 1..5000 and after-id nonnegative')
    args=[cik(issuer),after_id];where=["o.issuer_cik=?","o.id>?",
      "o.kind IN ('transaction_consideration','transaction_event','transaction_tender_result','transaction_condition','transaction_deadline','transaction_term','transaction_valuation')"]
    for name,value,column in [('as_of',as_of,'f.accepted_at'),('known_at',known_at,'s.fetched_at')]:
        if value:
            dt=datetime.fromisoformat(value.replace('Z','+00:00'))
            if dt.tzinfo is None:raise ValueError(name+' requires an explicit UTC offset')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,s.accession,s.uri,s.sha256,s.fetched_at,
      f.form,f.filing_date,f.accepted_at,p.parser,p.version FROM active_observations o
      JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession
      WHERE '''+' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for r in rows:r['data']=json.loads(r['data']);r['dimensions']=json.loads(r['dimensions'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
            'scope':'source clauses; no inferred current deal status or cross-source deduplication'}
