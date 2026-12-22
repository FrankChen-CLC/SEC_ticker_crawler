"""Source-bound financing stages and explicit Form D revision chains.

Registration capacity, pricing, future closings and actual reported issuance are
different observations. Never sum amendment totals or treat a bank's structured
note linked to another stock as issuance by that underlying stock.
"""
import json
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal,localcontext
from .common import accession,base_form,cik,number
from .filingparse import AMOUNT,paragraphs
from .xmlparse import result

FINANCE_TERMS=re.compile(r'\b(offering|issuance|issued?|sell|sold|sales agreement|underwriting agreement|securities purchase agreement|equity distribution|at.the.market|warrants?|convertible|shelf registration|selling stockholders?|selling shareholders?)\b',re.I)
CONDITIONAL=re.compile(r'\b(if|unless|expect(?:s|ed)? to|expected|plans? to|intends? to|anticipat(?:e|es|ed)|proposed|may|will|subject to)\b',re.I)
SUBJECT=r'(?:we|the company|the registrant)'
COMPLETED=re.compile(r'\b'+SUBJECT+r'\s+(?:(?:has|have|successfully)\s+){0,2}(?P<verb>issued and sold|completed|closed|sold|issued)\b',re.I)
PASSIVE_CLOSED=re.compile(r'\b(?:the\s+)?closing of (?:the|this|its) offering\s+(?:occurred|took place|was completed)\b',re.I)
CLOSING_ANNOUNCED=r'\b{subject}(?:\s*\([^)]{{0,200}}\)){{0,2}}(?:,\s*(?:a|an|the)\s+[^.;]{{1,240}},)?[,]?\s+(?:today\s+)?announced\s+the\s+closing\s+of\s+(?:(?:its|the|previously announced|best.efforts|public|private)\s+){{0,6}}offering\b'
PRICED=re.compile(r'\b'+SUBJECT+r'\s+(?:(?:has|have)\s+)?(?:announced (?:the )?pricing|priced (?:an?|the|its) (?:public |registered direct )?offering)\b',re.I)
AGREEMENT=re.compile(r'\b'+SUBJECT+r'\s+(?:(?:has|have)\s+)?entered into\b.{0,180}\b(?:sales agreement|underwriting agreement|securities purchase agreement|equity distribution agreement|at.the.market)',re.I)
CAPACITY=re.compile(r'\b(?:may (?:from time to time )?(?:offer|sell)|up to|aggregate (?:offering|sales) price|maximum aggregate offering)\b',re.I)
SECONDARY=re.compile(r'\b(?:selling (?:stockholders?|shareholders?)|resale (?:of|by)|we will not receive (?:any )?proceeds)\b',re.I)
SECURITY=re.compile(r'\b(?:common (?:stock|shares)|ordinary shares|preferred (?:stock|shares)|depositary shares|ADSs?|notes|warrants?|securities|units?)\b',re.I)
DATE_RE=re.compile(r'\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s*(20\d{2}|19\d{2})\b',re.I)
SHARES=re.compile(r'\b(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>billion|million|thousand)?\s+(?P<security>(?:(?:shares of (?:our |its )?)?(?:Class [A-Z] )?(?:common stock|ordinary shares|common shares|preferred shares)|shares|ADSs?|American depositary shares|warrants|units))\b',re.I)


def _dates(text):
    output=[]
    for m in DATE_RE.finditer(text):
        try:day=datetime.strptime(m.group(),'%B %d, %Y').date().isoformat()
        except ValueError:continue
        output.append({'date':day,'start':m.start(),'end':m.end(),'raw':m.group()})
    return output


def _amounts(text):
    rows=[]
    for m in AMOUNT.finditer(text):
        curr=m.group('currency').upper();currency={'US$':'USD','CAD$':'CAD','AUD$':'AUD','HK$':'HKD','€':'EUR','£':'GBP','RMB':'CNY'}.get(curr,curr)
        if currency=='$':currency=None
        before=text[max(0,m.start()-100):m.start()];after=text[m.end():m.end()+90]
        if re.match(r'\s*(?:per|for each)\s+(?:share|ADS|American depositary share)',after,re.I):role='price_per_security'
        elif re.search(r'net proceeds\b.{0,85}$',before,re.I) and not AMOUNT.search(re.split(r'net proceeds\b',before,flags=re.I)[-1]):role='net_proceeds'
        elif (re.search(r'gross proceeds\b.{0,85}$',before,re.I) and not AMOUNT.search(re.split(r'gross proceeds\b',before,flags=re.I)[-1])) or re.match(r'\s+(?:in\s+)?gross proceeds',after,re.I):role='gross_proceeds'
        elif re.search(r'(?:principal amount|aggregate principal)(?:\s+of|\s+approximately)*\s*$',before,re.I) or re.match(r'\s+(?:aggregate )?principal amount',after,re.I):role='principal_amount'
        else:role='unassigned_amount'
        rows.append({'value':number(m.group('value'),{'billion':9,'million':6,'thousand':3}.get((m.group('magnitude') or '').lower(),0)),
                     'currency':currency,'role':role,'start':m.start(),'end':m.end(),'raw':m.group()})
    return rows


def _instrument(text):
    if re.search(r'market.linked|auto.callable|contingent coupon|structured notes|principal.at.risk',text,re.I):return 'structured_note'
    if re.search(r'convertible (?:senior |subordinated )?notes?|convertible debentures?',text,re.I):return 'convertible_debt'
    kinds=[]
    if re.search(r'common (?:stock|shares)|ordinary shares|depositary shares|\bADSs?\b',text,re.I):kinds.append('common_equity')
    if re.search(r'preferred (?:stock|shares)',text,re.I):kinds.append('preferred_equity')
    if re.search(r'\bwarrants?\b',text,re.I):kinds.append('warrant')
    if re.search(r'\bnotes|\bdebentures|\bbonds',text,re.I):kinds.append('debt')
    return kinds[0] if len(kinds)==1 else 'mixed' if kinds else 'unknown'


def _subject(issuer_name):
    if not issuer_name:return SUBJECT
    words=re.findall(r'[A-Za-z0-9]+',issuer_name)
    alternatives={'CORP':r'(?:Corp\.?|Corporation)','CORPORATION':r'(?:Corp\.?|Corporation)',
                  'INC':r'(?:Inc\.?|Incorporated)','LTD':r'(?:Ltd\.?|Limited)','CO':r'(?:Co\.?|Company)'}
    name=r'\s+'.join(alternatives.get(w.upper(),re.escape(w)) for w in words)
    if not name:return SUBJECT
    alias=r'(?:,\s*or\s+the\s+Company,|\s*\(\s*(?:the\s+)?["“]Company["”]\s*\))?'
    return '(?:'+SUBJECT+'|'+name+alias+')'


def parse_financing(body,filing,issuer=None,issuer_name=None):
    form=base_form(filing['form']);rows=[];issues=[]
    if form in {'F-6','F-6EF','F-6 POS'}:
        # ADS facility capacity and depositary fee calculations are not an
        # underlying issuer's primary capital offering. Keep filing metadata
        # and dedicated depositary evidence rather than financing events here.
        return dict(result('financing',[],status='not_applicable'),version='7')
    subject=_subject(issuer_name)
    completion_pattern=re.compile(COMPLETED.pattern.replace(SUBJECT,subject),re.I)
    pricing_pattern=re.compile(PRICED.pattern.replace(SUBJECT,subject),re.I)
    agreement_pattern=re.compile(AGREEMENT.pattern.replace(SUBJECT,subject),re.I)
    announced_closing=re.compile(CLOSING_ANNOUNCED.format(subject=subject),re.I)
    if form.startswith(('S-','F-')):
        rows.append({'kind':'financing_event','issuer_cik':cik(issuer),'concept':'registration_filed','quality':'form_metadata',
                     'event_date':filing.get('filing_date'),'locator':'filing/form',
                     'data':{'form':filing['form'],'is_amendment':filing['form'].endswith('/A'),'registration_is_not_issuance':True,'not_new_capital_total':True}})
    if form=='EFFECT':
        rows.append({'kind':'financing_event','issuer_cik':cik(issuer),'concept':'registration_effectiveness_notice','quality':'form_metadata',
                     'locator':'filing/form','data':{'not_closing_or_issuance':True}})
    for path,block in paragraphs(body):
        if not FINANCE_TERMS.search(block):continue
        # Keep stage decisions sentence-local so an actual historical sale does
        # not turn a separate future tranche into completed financing.
        sentences=re.split(r'(?<=[.!?])\s+(?=[A-Z])',block)
        for seq,sentence in enumerate(sentences):
            if not FINANCE_TERMS.search(sentence):continue
            if not SECURITY.search(sentence) and not re.search(r'offering|sales agreement|underwriting agreement|securities purchase agreement|equity distribution|at.the.market|shelf registration',sentence,re.I):continue
            instrument=_instrument(sentence);stage='unresolved';proof=None
            completed=completion_pattern.search(sentence) or PASSIVE_CLOSED.search(sentence) or announced_closing.search(sentence)
            if completed and 'verb' in completed.re.groupindex and completed.group('verb').lower()=='issued' and re.match(
               r'\s+(?:an?|the)\s+(?:press release|notice|statement|report|announcement|letter)\b',sentence[completed.end():],re.I):completed=None
            if completed and 'verb' in completed.re.groupindex and completed.group('verb').lower() in {'completed','closed'}:
                tail=sentence[completed.end():]
                if not re.match(r'\s+(?:(?:the|our|its|an|a|successful|previously announced|registered direct|public|private|underwritten|best efforts)\s+){0,6}(?:offering|sale|issuance|financing|placement)\b',tail,re.I):
                    completed=None
            if instrument=='structured_note':stage='structured_note_disclosure'
            elif completed and SECURITY.search(sentence) and not CONDITIONAL.search(sentence):stage='reported_completed';proof=completed
            elif pricing_pattern.search(sentence) and not CONDITIONAL.search(sentence):stage='priced';proof=pricing_pattern.search(sentence)
            elif agreement_pattern.search(sentence):
                proof=agreement_pattern.search(sentence)
                stage='underwriting_agreement' if re.search('underwriting agreement',proof.group(),re.I) else 'securities_purchase_agreement' if re.search('securities purchase agreement',proof.group(),re.I) else 'program_agreement'
            elif CAPACITY.search(sentence):stage='capacity_or_proposed'
            amounts=_amounts(sentence);dates=_dates(sentence)
            file_numbers=re.findall(r'\b(?:File\s+No\.?\s*)(\d{1,3}-\d{3,})\b',sentence,re.I)
            if stage=='unresolved' and file_numbers and re.search('registration statement',sentence,re.I):stage='registration_reference'
            quantities=[]
            for m in SHARES.finditer(sentence):
                quantities.append({'quantity':number(m.group('n'),{'billion':9,'million':6,'thousand':3}.get((m.group('scale') or '').lower(),0)),
                                   'security_title':m.group('security'),'start':m.start(),'end':m.end(),'raw':m.group()})
            tranches=[]
            for amount in amounts:
                after=sentence[amount['end']:amount['end']+150]
                tranche=re.match(r'\s*(?:aggregate )?principal amount of\s+(?P<coupon>\d+(?:\.\d+)?)%\s+(?:senior |unsecured |subordinated )*notes due\s+(?P<year>\d{4})\b',after,re.I)
                if tranche:
                    tranches.append({'principal':amount['value'],'currency':amount['currency'],
                                     'coupon_percent':number(tranche.group('coupon')),'maturity_year':tranche.group('year'),
                                     'maturity_precision':'year','amount_start':amount['start'],'not_confirmed_issuance':stage!='reported_completed'})
            if stage=='unresolved' and not amounts and not quantities:continue
            flow='secondary_or_resale' if SECONDARY.search(sentence) else 'unknown'
            # "We sold" alone does not prove that a quoted prospectus tranche
            # represents fresh primary issuance rather than resale/buyback.
            if stage=='reported_completed' and re.search(r'\b'+subject+r'\b.{0,100}\b(?:issued and sold|issued|completed|closed)\b',sentence,re.I) and flow!='secondary_or_resale':
                flow='issuer_primary_reported'
            gross=[a for a in amounts if a['role']=='gross_proceeds']
            # Keep an event day only with an explicit close temporal clause,
            # or a single leading "On <date>" for the completed statement.
            event_date=None
            if stage in {'reported_completed','program_agreement','underwriting_agreement','securities_purchase_agreement','priced'} and len(dates)==1:
                d=dates[0]
                if re.match(r'^On\s+',sentence,re.I) or re.search(r'(?:closed|closing|completed)\s+(?:on\s+)?$',sentence[max(0,d['start']-35):d['start']],re.I):
                    event_date=d['date']
            quality='reported_rule' if stage in {'reported_completed','priced','program_agreement','underwriting_agreement','securities_purchase_agreement'} and issuer else 'candidate_only'
            # Quotes are bounded around the matched stage; all numeric fields
            # retain offsets within this source sentence for re-verification.
            center=proof.start() if proof else 0;start=max(0,center-180);end=min(len(sentence),start+1600)
            rows.append({'kind':'financing_event','issuer_cik':cik(issuer),'concept':stage,'event_date':event_date,
                         'value':gross[0]['value'] if len(gross)==1 and gross[0]['currency'] else None,
                         'unit':gross[0]['currency'] if len(gross)==1 else None,
                         'locator':path+'/sentence['+str(seq+1)+']','quote':sentence[start:end],'quality':quality,
                         'data':{'form':filing['form'],'stage':stage,'instrument':instrument,'economic_flow':flow,
                                 'amounts':amounts,'security_quantities':quantities,'explicit_dates':dates,
                                 'registered_file_numbers':file_numbers,'note_tranches':tranches,
                                 'sentence_length':len(sentence),'quote_start':start,'quote_end':end,
                                 'not_new_capital_total':True,'amendment_is_incremental_capital':False,
                                 'issuer_identity':'caller_verified' if issuer else 'unresolved'}})
    parsed=result('financing',rows,issues,status='parsed');parsed['version']='7'
    return parsed


def form_d_chains(store,issuer=None):
    from .projections import install
    install(store)
    where="WHERE upper(primary_issuer_raw) IN ('YES','TRUE','1','Y')";args=[]
    if issuer:where+=' AND issuer_cik=?';args.append(cik(issuer))
    source=[dict(r) for r in store.db.execute('SELECT * FROM form_d_offerings '+where,args)]
    grouped=defaultdict(list)
    for r in source:grouped[r['accession']].append(r)
    reports={};gaps=[]
    for acc,rows in grouped.items():
        signatures={(r['issuer_cik'],r['total_sold_raw'],r['total_offering_raw'],r['previous_accession_raw'],r['amendment_raw']) for r in rows}
        if len(signatures)!=1:
            gaps.append({'accession':acc,'reason':'conflicting_package_or_primary_issuer_observations'});continue
        r=rows[0];reports[acc]={'accession':acc,'issuer_cik':r['issuer_cik'],'form':r['form'],'filing_date_raw':r['filing_date_raw'],
            'sold':number(r['total_sold_raw']),'offering':number(r['total_offering_raw']),
            'offering_raw':r['total_offering_raw'],'currency':'USD','previous_accession':accession(r['previous_accession_raw']),
            'previous_raw':r['previous_accession_raw'],'amendment_raw':r['amendment_raw'],
            'source_rows':[{'package_sha256':x['package_sha256'],'member':x['member'],'row_number':x['row_number']} for x in rows]}
    for acc,row in reports.items():
        seen={acc};parent=row['previous_accession'];root=acc;state='root';difference=None
        is_amendment=str(row['amendment_raw']).upper() in {'YES','TRUE','1','Y'} or row['form']=='D/A'
        if is_amendment and not parent:state='amendment_parent_unresolved';root=None
        while parent:
            if parent in seen:state='cycle';root=None;break
            seen.add(parent)
            if parent not in reports:state='parent_not_available';root=None;break
            p=reports[parent]
            if p['issuer_cik']!=row['issuer_cik']:state='issuer_mismatch';root=None;break
            if parent==row['previous_accession'] and p['sold'] is not None and row['sold'] is not None:
                with localcontext() as context:
                    context.prec=max(80,len(row['sold'])+len(p['sold'])+10)
                    difference=str(Decimal(row['sold'])-Decimal(p['sold']))
            root=parent;parent=p['previous_accession'];state='explicit_chain'
            if not parent and (str(p['amendment_raw']).upper() in {'YES','TRUE','1','Y'} or p['form']=='D/A'):
                state='ancestor_parent_unresolved';root=None
        row.update(chain_state=state,root_accession=root,reported_total_change=difference,
                   change_is_verified_cashflow=False,do_not_sum_amendment_totals=True)
    return {'reports':list(reports.values()),'gaps':gaps,'basis':'explicit_PREVIOUSACCESSIONNUMBER_and_verified_primary_issuer_only'}
