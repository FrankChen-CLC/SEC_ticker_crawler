"""Source-local ATM activity and contract terms without inferred dilution totals.

Reported sales periods, remaining authority, and future programs are distinct.
Term observations retain clause-local security names, never join all of an
issuer's warrants/notes into one contract, and never assume exercise/conversion.
"""
import re
import json
from datetime import datetime
from .common import cik,number
from .filingparse import AMOUNT,paragraphs
from .financing import _amounts,_dates,_subject,SHARES,DATE_RE
from .financial_tables import column_period
from .xmlparse import result

ATM=re.compile(r'\bat[\s-]the[\s-]market\b',re.I)
MONEY=r'(?:'+AMOUNT.pattern+r')'
PRICE=re.compile(r'(?P<label>(?:initial\s+conversion|(?:remaining\s+)?exercise)\s+price)\s+(?:of\s+|equal\s+to\s+|at\s+)?(?:approximately\s+)?'+MONEY,re.I)
RATE=re.compile(r'(?:initial\s+)?conversion rate\s+(?:for [^;]{0,100}?\s+)?(?:of|will initially be|(?:is|was)(?: initially)?|initially equal to|will be)\s+(?P<rate>\d[\d,]*(?:\.\d+)?)\s+shares\b(?P<title>[^;]{0,200}?)\s+per\s+'+MONEY+r'\s+principal amount',re.I)
SECURITY_NAME=re.compile(r"\b(?:(?:pre[\s-]funded|common|placement agent[’']s|Series\s+[A-Z0-9]+(?:\s+(?:common|preferred))?|(?:\d+(?:\.\d+)?%\s+)?convertible senior)\s+)?(?:warrants?|notes|debentures)\b",re.I)


def _sentences(block):
    # Decimal points, Inc., U.S., and parenthesized conditions are not split.
    return re.split(r'(?<=[.!?])\s+(?=(?:The |Each |A holder|Holders|We |Our |On |As of |In |During |Prior to |Subject to ))',block)


def _security(sentence,position):
    names=list(SECURITY_NAME.finditer(sentence[:position]))
    return names[-1].group() if names else None


def _money_match(match):
    # Reuse exact currency/scale normalization; no document-wide dollar guess.
    amounts=_amounts(match.group())
    return amounts[-1] if amounts else None


def parse_details(body,filing,issuer=None,issuer_name=None):
    rows=[];issues=[];subject=_subject(issuer_name)
    sale=re.compile(r'\b'+subject+r'\s+(?:(?:has|have|had)\s+)?(?:issued and sold|sold)\b',re.I)
    for path,block in paragraphs(body):
        if not re.search(r'at[\s-]the[\s-]market|warrants?|conversion rate|conversion price|notes|debentures',block,re.I):continue
        for seq,sentence in enumerate(_sentences(block)):
            locator=path+'/clause['+str(seq+1)+']'
            def emit(kind,concept,data,value=None,unit=None,start=0,end=None):
                end=end if end is not None else len(sentence)
                # Keep a bounded quote and exact local numeric match separately.
                quote_start=max(0,start-180);quote_end=min(len(sentence),max(end,quote_start+1800))
                rows.append({'kind':kind,'issuer_cik':cik(issuer),'concept':concept,'locator':locator+'/'+concept+'['+str(len(rows)+1)+']',
                  'value':value,'unit':unit,'quality':'reported_clause_requires_review' if issuer else 'candidate_only',
                  'quote':sentence[quote_start:min(quote_end,quote_start+2500)],
                  'data':dict(data,source_clause_length=len(sentence),quote_start=quote_start,quote_truncated=quote_end-quote_start>2500,
                     security_reference_raw=_security(sentence,start) or _security(sentence,len(sentence)),
                     security_references_raw=[m.group() for m in SECURITY_NAME.finditer(sentence)],instrument_link_confirmed=False,
                     contract_scope='source_document_and_clause_only',not_actual_exercise_or_conversion=True)})
            if ATM.search(sentence):
                actual=sale.search(sentence)
                if actual and not re.search(r'\b(?:if|unless|would|will|may|not|never|no)\b',sentence[:actual.end()],re.I):
                    tail=sentence[actual.end():]
                    tail=re.split(r'[,;]?\s+(?:and|but)\s+(?:we|the company)\s+(?:may|will|would|expect)\b',tail,flags=re.I)[0]
                    quantities=[{'quantity':number(m['n'],{'billion':9,'million':6,'thousand':3}.get((m['scale'] or '').lower(),0)),
                                 'security_title':m['security'],'raw':m.group(),'clause_start':actual.end()+m.start()} for m in SHARES.finditer(tail)]
                    amounts=_amounts(tail);proceeds=[a for a in amounts if a['role'] in {'net_proceeds','gross_proceeds'}]
                    period=column_period(sentence,'income')
                    if len(quantities)==1 and proceeds and not re.search(r'\b(?:will|may|would|if|unless)\b',tail,re.I):
                        emit('atm_activity','reported_sales',{'security_quantities':quantities,'proceeds':proceeds,'period':period,
                             'reported_sale_tail':tail[:2500],'proceeds_offsets_scope':'reported_sale_tail',
                             'reported_period_is_not_transaction_day':True,'overlapping_periods_must_not_be_summed':True,
                             'economic_flow':'issuer_sale_reported_not_verified_primary_cashflow'},start=actual.start())
                        if period:rows[-1]['period_start']=period['start'];rows[-1]['period_end']=period['end']
                    else:issues.append({'category':'ATM_REPORTED_SALE_FIELDS_UNRESOLVED','locator':locator,'reported_clause':sentence[:2500]})
                capacity=re.search(r'\b(remained available|remaining availability|remaining capacity|up to|aggregate offering price of)\b',sentence,re.I)
                if capacity:
                    emit('atm_program_capacity','remaining_capacity' if re.search('remain',capacity[0],re.I) else 'authorized_or_proposed_capacity',
                         {'amounts':_amounts(sentence),'explicit_dates':_dates(sentence),'capacity_is_not_issuance':True,
                          'program_identity_unresolved':True},start=capacity.start(),end=capacity.end())
            for match in PRICE.finditer(sentence):
                amount=_money_match(match)
                # Price words alone in share awards or KPI methodology are not
                # security terms. Require a local warrant/note antecedent.
                security=_security(sentence,match.start())
                if amount and security:
                    concept='conversion_price' if 'conversion' in match['label'].lower() else 'exercise_price'
                    emit('financing_term',concept,{'reported_amount':amount,'reported_match':match.group(),
                         'amount_offsets_scope':'reported_match',
                         'price_is_not_proceeds':True,'approximate':bool(re.search('approximately',match.group(),re.I))},
                         amount['value'],amount['currency'],match.start(),match.end())
            for match in RATE.finditer(sentence):
                amount=_money_match(match)
                emit('financing_term','conversion_rate',{'shares_per_basis':number(match['rate']),'principal_basis':amount,
                     'amount_offsets_scope':'reported_match',
                     'reported_match':match.group(),'initial_rate':bool(re.search(r'initial',match.group(),re.I)),
                     'reported_share_description':match['title'].strip(),'rate_is_not_number_of_shares_issued':True},
                     number(match['rate']),'reported_shares_per_principal_basis',match.start(),match.end())
            if re.search(r'\bwarrants?\b',sentence,re.I):
                duration=re.search(r'\b(?:expire|expiring)\s+(?P<duration>(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)(?:\s*\([\d.]+\))?)\s+(?P<unit>years?|months?)\s+from\s+(?:the\s+)?(?:date of\s+)?issuance',sentence,re.I)
                if duration:emit('financing_term','warrant_duration',{'duration_raw':duration['duration'],'duration_unit':duration['unit'],
                     'anchor':'issuance_date_not_assumed','expiration_date':None,'reported_match':duration.group()},start=duration.start(),end=duration.end())
                expiry=re.search(r'\b(?:expire(?:s)?|expiring)\s+(?:on\s+)?('+DATE_RE.pattern+r')',sentence,re.I)
                if expiry:
                    dates=_dates(expiry.group())
                    emit('financing_term','expiration_date',{'explicit_dates':dates,'reported_match':expiry.group()},start=expiry.start(),end=expiry.end())
                if re.search(r'until\s+(?:all[^.]{0,80})?(?:warrants?\s+(?:are\s+)?)?exercised in full',sentence,re.I):
                    emit('financing_term','until_exercised_in_full',{'fixed_expiration_date_not_reported':True})
                if re.search(r'beneficial(?:ly)? own|beneficial ownership',sentence,re.I) and re.search(r'\d+(?:\.\d+)?%',sentence):
                    values=re.findall(r'\b\d+(?:\.\d+)?%',sentence)
                    emit('financing_term','beneficial_ownership_blocker',{'reported_percentages':values,
                         'alternative_elections_not_current_ownership':True,'condition_requires_review':True})
                if re.search(r'cashless exercise',sentence,re.I):
                    emit('financing_term','cashless_exercise_clause',{'availability_not_inferred':True,'condition_requires_review':True})
            if re.search(r'\bnotes|\bdebentures',sentence,re.I):
                interest=re.search(r'\b(?:bear|pay)\s+interest\s+at\s+(?:a\s+rate\s+of\s+)?(\d+(?:\.\d+)?)%\s+per\s+(year|annum)',sentence,re.I)
                if interest:emit('financing_term','annual_interest_percent',{'reported_match':interest.group()},number(interest[1]),'percent_per_year',interest.start(),interest.end())
                maturity=re.search(r'\b(?:notes|debentures)\s+(?:will\s+)?mature\s+on\s+('+DATE_RE.pattern+r')',sentence,re.I)
                if maturity:emit('financing_term','maturity_date',{'explicit_dates':_dates(maturity.group()),'subject_to_earlier_conversion_redemption':True},start=maturity.start(),end=maturity.end())
                if re.search(r'\b(?:may|right to require|have the right to require)\b.{0,120}\b(?:redeem|repurchase)',sentence,re.I):
                    emit('financing_term','redemption_or_repurchase_right',{'explicit_dates':_dates(sentence),
                         'posture':'prohibited_or_restricted' if re.search(r'\bmay not\s+(?:redeem|repurchase)',sentence,re.I) else 'conditional_or_stated_right',
                         'conditions_require_review':True,'right_is_not_executed_cash_flow':True})
            if re.search(r'\b(?:warrants?|conversion rate|conversion price)\b',sentence,re.I) and re.search(r'anti.dilution|(?:proportionately\s+)?adjust(?:ed|ment).*?(?:split|stock dividend)|will not be adjusted',sentence,re.I):
                emit('financing_term','adjustment_clause',{'adjustment_formula_not_normalized':True,'condition_requires_review':True})
    parsed=result('financing_details',rows,issues,status='review' if issues else 'parsed');parsed['version']='1';return parsed


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer):raise ValueError('Provide a valid issuer CIK')
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Limit must be 1..5000 and after-id nonnegative')
    args=[cik(issuer),after_id];where=["o.issuer_cik=?","o.id>?",
       "o.kind IN ('financing_event','financing_term','atm_activity','atm_program_capacity')"]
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
       'totals_computed':False,'contracts_automatically_merged':False,'cross_source_deduplicated':False,
       'note':'Capacity, overlapping reported sales periods, event stages, and contractual terms are distinct. No net dilution or cashflow inferred.',
       'pagination_note':'Restart after ingestion or parser upgrades; IDs traverse the current active snapshot.',
       'as_of_note':'Unknown SEC acceptance is excluded; filing/report/event dates are not substituted.'}
