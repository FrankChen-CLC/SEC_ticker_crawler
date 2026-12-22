"""Evidence-local ADS/ADR ratios, with exact rational values and no EPS rewriting.

Issuer context is not an independently verified historical security mapping.
Reported old/new bases and proposed/approximate effective dates stay separate.
"""
import json
import re
from datetime import datetime
from fractions import Fraction
from .common import cik
from .financing import DATE_RE,_dates
from .transforms import english_cardinal
from .textblocks import blocks
from .xmlparse import result

ADR_FORMS={'F-6','F-6EF','F-6 POS'}
VERSION='2'
ADS=r'(?:ADSs?|ADRs?|American deposit[ao]ry shares?|American deposit[ao]ry receipts?)'
WORDS=r'(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|and|half|halves|quarter|quarters|thirds?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|twentieths?)'
DIGIT=r'(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:\s*/\s*\d+(?:st|nd|rd|th)?)?'
NUM=r'(?:'+DIGIT+r'|'+WORDS+r'(?:[ -]'+WORDS+r'){0,11})(?:\s*\(\s*'+DIGIT+r'\s*\))?'
SUFFIX=r'\s+(?P<verb>will represent|shall represent|represents?|represented|representing|equals?|to)\s+(?:the right to receive\s+)?(?P<quantity>'+NUM+r'(?:\s+of\s+(?:one|1)(?:\s*\(1\))?)?)\s+(?P<security>(?:(?:fully paid\s+)?(?:(?:Class|Series)\s+[A-Z0-9]+\s+)?(?:non[- ]voting\s+)?(?:ordinary|common|preferred|preference)\s+(?:shares?|stock)|CHESS Units? of Foreign Securities|CUFS))\b'
PATTERNS=[re.compile(r'(?<![\w.,/+\-−])(?P<basis>each|'+NUM+r')\s+(?P<ads>'+ADS+r')(?:\s*\([^)]{0,80}\)|,\s*or\s+ADSs?,?){0,2}'+SUFFIX,re.I),
          re.compile(r'\b(?P<ads>'+ADS+r'),?\s+(?P<basis>each)'+SUFFIX,re.I)]
FRACTIONS={'half':2,'halves':2,'quarter':4,'quarters':4,'third':3,'fourth':4,'fifth':5,'sixth':6,'seventh':7,'eighth':8,'ninth':9,'tenth':10,'twentieth':20}


def simple_number(text):
    text=text.lower().strip();text=re.sub(r'(?<=\d)(?:st|nd|rd|th)\b','',text)
    if text=='each':return Fraction(1)
    if re.fullmatch(DIGIT,text,re.I):return Fraction(text.replace(',','').replace(' ',''))
    if text in FRACTIONS:return Fraction(1,FRACTIONS[text])
    fraction=re.fullmatch(r'(.+?)[ -](half|halves|quarter|quarters|thirds?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|twentieths?)',text)
    if fraction:
        numerator=english_cardinal(fraction[1]);denominator=FRACTIONS.get(fraction[2],FRACTIONS.get(fraction[2].rstrip('s')))
        if numerator is not None and denominator:return Fraction(int(numerator),denominator)
    cardinal=english_cardinal(text)
    return Fraction(int(cardinal)) if cardinal is not None else None


def quantity(text):
    if len(text)>512:return None,['quantity_length_budget']
    text=re.sub(r'\s+of\s+(?:one|1)(?:\s*\(1\))?$','',text,flags=re.I).strip()
    parenthetical=re.fullmatch(r'(.*?)\s*\(([^()]*)\)',text)
    if not parenthetical:return simple_number(text),[]
    first=simple_number(parenthetical[1]);second=simple_number(parenthetical[2])
    if second is None:return None,['unsupported_parenthetical_quantity']
    if first is None:return second,['unsupported_words_parenthetical_only']
    if first!=second:return None,['words_and_digits_disagree']
    return first,[]


def rational(value):
    d=value.denominator;twos=fives=0
    while d%2==0:d//=2;twos+=1
    while d%5==0:d//=5;fives+=1
    decimal=None
    if d==1 and max(twos,fives)<=1000:
        places=max(twos,fives);digits=str(value.numerator*2**(places-twos)*5**(places-fives)).zfill(places+1)
        decimal=(digits[:-places]+'.'+digits[-places:]).rstrip('0').rstrip('.') if places else digits
    return {'numerator':str(value.numerator),'denominator':str(value.denominator),'decimal':decimal}


def security_key(title):
    title=re.sub(r'^fully paid\s+','',title.lower())
    return re.sub(r'\bshares?\b','share',' '.join(title.split()))


def ratio_blocks(body):
    """Join adjacent physical lines; do not infer or rearrange table columns.

    Literal text offsets are normalized within a range of original line numbers.
    HTML paragraphs remain separate blocks; unsupported column interleaving is
    still an explicit grammar gap rather than a guessed ratio.
    """
    pending=[];prefix=None;first=last=None
    for path,text in blocks(body):
        line=re.fullmatch(r'(.*)/line\[(\d+)\]',path)
        if line and pending and line[1]==prefix and int(line[2])==last+1:
            pending.append(text);last=int(line[2]);continue
        if pending:
            yield prefix+'/lines['+str(first)+'-'+str(last)+']',' '.join(pending);pending=[]
        if line:prefix=line[1];first=last=int(line[2]);pending=[text]
        else:yield path,text
    if pending:yield prefix+'/lines['+str(first)+'-'+str(last)+']',' '.join(pending)


def change_timing(prefix,suffix):
    boundary=r'(?<=[.!?])\s+(?=(?:On\b|Effective\b|We\b|Unless\b|If\b|As\b|The\s+(?!change\b|ADS ratio change\b|ratio change\b)))'
    prefix=re.split(boundary,prefix,flags=re.I)[-1]
    suffix=re.split(boundary,suffix,maxsplit=1,flags=re.I)[0]
    suffix=re.split(r'\band\s+(?:subsequently|then)\b|\bsubsequently\b',suffix,1,flags=re.I)[0]
    context=prefix+' '+suffix
    explicit=re.search(r'\beffective\s+(?:(?:as of|on or about|on or after|on|from)\s+)?('+DATE_RE.pattern+r')',context,re.I)
    actions=list(re.finditer(r'\b(expected|expects?|will|plans?|intends?|proposed|changed|effected|implemented|became effective|announced)\b',prefix,re.I))
    last=actions[-1][1].lower() if actions else None
    stage='reported_effected' if last in {'changed','effected','implemented','became effective'} else 'announced_or_planned' if last else 'effectiveness_unconfirmed'
    if re.search(r'expected to be effective|will (?:be|become) effective|plans? to',context,re.I):stage='announced_or_planned'
    if re.search(r'\b(?:if|unless|would|may|could)\b',prefix,re.I) or re.search(r'\bnot\b.{0,20}\b(?:changed|effected|implemented)\b',prefix,re.I):stage='conditional_or_negated_statement'
    found=_dates(explicit.group()) if explicit else []
    chosen=found[0]['date'] if found else None
    precision='on_or_about' if explicit and re.search('on or about',explicit.group(),re.I) else 'on_or_after' if explicit and re.search('on or after',explicit.group(),re.I) else 'day' if explicit else None
    if not chosen and stage=='reported_effected':
        dates=re.findall(r'\bon\s+('+DATE_RE.pattern+r')',suffix,re.I)
        before=_dates(prefix) if re.match(r'\s*On\b',prefix,re.I) else []
        found=_dates(dates[0][0]) if len(dates)==1 else []
        candidates={r['date'] for r in before+found}
        if len(candidates)==1:chosen=next(iter(candidates));precision='day'
    return {'stage':stage,'stated_effective_date':chosen,'effective_date_precision':precision,
            'reported_effective_date':chosen if stage=='reported_effected' and precision=='day' else None,
            'date_references':_dates(context),'effective_interval_not_constructed':True}


def parse(body,filing,issuer=None):
    rows=[];issues=[];intermediate_gap_reported=False
    if body.startswith(b'%PDF') or b'\x00' in body[:4096]:return dict(result('depositary',[],status='not_applicable'),version=VERSION)
    for path,text in ratio_blocks(body):
        if not re.search(ADS,text,re.I):continue
        matches=[]
        for pattern in PATTERNS:matches.extend(pattern.finditer(text))
        matches=sorted({(m.start(),m.end()):m for m in matches}.values(),key=lambda m:m.start())
        local=[]
        block_metadata={'retroactively_adjusted_per_ADS_amounts_stated':bool(re.search(r'retroactively|retrospectively',text,re.I)),
            'adjusted_to_reflect_ratio_change_stated':bool(re.search(r'adjusted to reflect',text,re.I) and re.search(r'ADS Ratio|ratio change',text,re.I)),
            'conditions_or_adjustment_language':bool(re.search(r'\b(?:until|subject to|distribution|amended|adjusted)\b',text,re.I))}
        def emit(kind,concept,data,start,end,value=None):
            if len(rows)>=10000:
                if not any(i['category']=='DEPOSITARY_OBSERVATION_BUDGET_EXHAUSTED' for i in issues):issues.append({'category':'DEPOSITARY_OBSERVATION_BUDGET_EXHAUSTED','limit':10000})
                return None
            qstart=max(0,start-180);qend=min(len(text),max(end,qstart+1800))
            row={'kind':kind,'concept':concept,'issuer_cik':cik(issuer),'locator':path+'/'+kind+'['+str(len(rows)+1)+']',
                 'value':value,'unit':('underlying_shares_per_' if kind=='depositary_ratio' else 'CUFS_per_')+data['depositary_unit'] if kind in {'depositary_ratio','depositary_intermediate_ratio'} else None,
                 'quality':'reported_ratio_requires_review' if issuer else 'candidate_only','quote':text[qstart:min(qend,qstart+2500)],
                 'data':dict(data,match_start=start,match_end=end,quote_start=qstart,quote_truncated=qend-qstart>2500,
                     source_block_length=len(text),security_identity_mapping_confirmed=False,issuer_role='filing_context_only',
                     auto_conversion_applied=False,scope='source_document_and_block_only',
                     reported_basis_not_assumed_current=True,filing_context_cik_not_assumed_operating_issuer=True,**block_metadata)}
            rows.append(row);return row
        for m in matches:
            try:ads,aissues=quantity(m['basis']);ordinary,oissues=quantity(m['quantity'])
            except (ValueError,ZeroDivisionError):ads=ordinary=None;aissues=['invalid_ratio_quantity'];oissues=[]
            problems=aissues+oissues
            if ads is None or ordinary is None or ads<=0 or ordinary<=0:
                issues.append({'category':'DEPOSITARY_RATIO_QUANTITY_UNRESOLVED','locator':path,'raw':m.group()[:500],'issues':problems});continue
            ratio=ordinary/ads
            unit='ADR' if re.search(r'\bADRs?\b|receipts?',m['ads'],re.I) else 'ADS'
            intermediate=bool(re.search(r'CHESS|CUFS',m['security'],re.I))
            row=emit('depositary_intermediate_ratio' if intermediate else 'depositary_ratio','underlying_per_'+unit,{'depositary_quantity':rational(ads),'underlying_quantity':rational(ordinary),
                'depositary_unit':unit,'ratio':rational(ratio),'depositary_reference_raw':m['ads'],'depositary_quantity_raw':m['basis'],'underlying_quantity_raw':m['quantity'],
                'underlying_security_title_raw':m['security'],'underlying_kind':'CUFS_intermediate' if intermediate else 'reported_shares',
                'direct_share_ratio':not intermediate,'direct_ordinary_share_ratio':bool(re.search(r'\bordinary\b',m['security'],re.I)),
                'ratio_role':'reported_basis','verb_raw':m['verb'],'quantity_issues':problems},m.start(),m.end(),rational(ratio)['decimal'])
            if row is None:break
            local.append((m,row,ratio))
            if problems:issues.append({'category':'DEPOSITARY_RATIO_QUANTITY_REVIEW','locator':row['locator'],'issues':problems})
        i=0
        while i+1<len(local):
            old,oldrow,oldratio=local[i];new,newrow,newratio=local[i+1]
            prefix=text[max(0,old.start()-400):old.start()];connector=text[old.end():new.start()]
            froms=list(re.finditer(r'\bfrom\b',prefix,re.I))
            if not froms or re.search(r'\bto\b',prefix[froms[-1].end():],re.I) or not re.search(r'\bto\b',connector,re.I):i+=1;continue
            suffix=text[new.end():min(len(text),local[i+2][0].start() if i+2<len(local) else new.end()+400)]
            timing=change_timing(prefix,suffix);same=security_key(old['security'])==security_key(new['security']) and oldrow['data']['depositary_unit']==newrow['data']['depositary_unit']
            oldrow['data']['ratio_role']='old';newrow['data']['ratio_role']='new'
            row=emit('depositary_ratio_change','reported_old_new_ratio',dict(timing,old_ratio=rational(oldratio),new_ratio=rational(newratio),
                old_ratio_locator=oldrow['locator'],new_ratio_locator=newrow['locator'],underlying_titles_match=same,
                ratio_change_factor=rational(newratio/oldratio) if same and not oldrow['data']['quantity_issues'] and not newrow['data']['quantity_issues'] else None,
                factor_definition='new_underlying_units_per_depositary_unit_divided_by_old',factor_is_not_underlying_share_split=True,
                conditions_and_security_identity_require_review=True),old.start(),new.end())
            if row is not None:row['event_date']=timing['reported_effective_date']
            i+=2
        ratio_hint=bool(re.search(r'\beach\b.{0,80}'+ADS+r'.{0,80}\brepresent',text,re.I))
        intermediate_hint=bool(re.search(r'\b(?:CHESS|CUFS)\b',text,re.I))
        if not intermediate_gap_reported and intermediate_hint and (ratio_hint or any(row['kind']=='depositary_intermediate_ratio' for _,row,_ in local)):
            emit('depositary_ratio_gap','intermediate_security',{'reason':'CHESS_or_other_intermediate_security_not_direct_ordinary_share_ratio'},0,min(len(text),1000));intermediate_gap_reported=True
            issues.append({'category':'DEPOSITARY_INTERMEDIATE_SECURITY_PENDING','locator':path})
        elif not matches and ratio_hint and not intermediate_hint:
            issues.append({'category':'DEPOSITARY_RATIO_GRAMMAR_PENDING','locator':path,'excerpt':text[:500]})
        if len(rows)>=10000:
            if not any(i['category']=='DEPOSITARY_OBSERVATION_BUDGET_EXHAUSTED' for i in issues):issues.append({'category':'DEPOSITARY_OBSERVATION_BUDGET_EXHAUSTED','limit':10000})
            break
    return dict(result('depositary',rows,issues,status='review' if issues else 'parsed'),version=VERSION)


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer):raise ValueError('Valid filing-context issuer CIK required')
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Limit must be 1..5000 and after-id nonnegative')
    where=["o.issuer_cik=?","o.id>?","o.kind IN ('depositary_ratio','depositary_intermediate_ratio','depositary_ratio_change','depositary_ratio_gap')"];args=[cik(issuer),after_id]
    for name,value,column in [('as_of',as_of,'f.accepted_at'),('known_at',known_at,'s.fetched_at')]:
        if value:
            if datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError(name+' requires an explicit UTC offset')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,s.uri,s.sha256,s.accession,s.fetched_at,f.form,f.accepted_at,p.version
        FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession
        WHERE '''+' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data']);row['dimensions']=json.loads(row['dimensions'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,'automatic_EPS_or_share_conversion':False,
            'scope':'reported ratio evidence; not a verified effective security history'}
