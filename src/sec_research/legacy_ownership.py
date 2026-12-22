"""Labelled legacy Forms 3/4/5 tables, with physical cells kept for review.

No name-only cross-filing identity joins, balance carry-forward, transaction
fan-out across joint owners, currency guessing, or implicit amendment netting.
"""
import re
from datetime import datetime
from decimal import Decimal
from lxml import etree
from .common import base_form,cik,date,number
from .financial_tables import grid
from .xmlparse import result


def normalized(value):
    value=re.sub(r'(?<=[A-Za-z])-\s*(?=[A-Za-z])','',value)
    return ' '.join(value.replace('\xa0',' ').split()).casefold()


def field_name(primary,leaf):
    p=normalized(primary);q=normalized(leaf)
    if 'title of' in p and 'security' in p and 'underlying' not in p:return 'security_title'
    if 'deemed execution' in p:return 'deemed_execution_date'
    if 'transaction date' in p:return 'transaction_date'
    if 'transaction code' in p:return 'voluntary' if q=='v' else 'code'
    if 'conversion' in p or 'exercise price' in p:return 'exercise_price'
    if 'underlying' in p:
        return 'underlying_title' if q=='title' else 'underlying_quantity' if re.search(r'amount|number|shares',q) else None
    if 'exercisable' in p and 'expiration' in p:
        return 'expiration_date' if 'expiration' in q else 'date_exercisable' if 'exercisable' in q else None
    if 'securities acquired' in p or 'securities' in p and 'disposed of' in p:
        if q in {'(a)','a'}:return 'acquired_quantity'
        if q in {'(d)','d'}:return 'disposed_quantity'
        if 'amount' in q:return 'transaction_quantity'
        if 'price' in q:return 'price'
        if re.search(r'\(a\).*\(d\)',q):return 'acquired_disposed'
        return None
    if 'beneficially owned' in p:return 'post_balance'
    if 'ownership form' in p:return 'direct_indirect'
    if 'nature of' in p:return 'nature'
    if 'price of derivative' in p:return 'price'
    return None


def legacy_date(raw,filing_day=None):
    raw=re.sub(r'\(\d+\)|\[\d+\]','',raw or '').strip()
    known=date(raw)
    if known:return known,'explicit_four_digit_year'
    for fmt in ('%B %d, %Y','%b %d, %Y'):
        try:return datetime.strptime(raw,fmt).date().isoformat(),'explicit_four_digit_year'
        except ValueError:pass
    m=re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{2})',raw)
    if m and filing_day and date(filing_day):
        # Use the explicitly known filing century, never Python's 1969 pivot.
        # More distant past/future centuries remain ambiguous for review.
        filing_year=int(filing_day[:4]);century=filing_year//100*100
        candidates=[]
        for year in (century-100+int(m[3]),century+int(m[3]),century+100+int(m[3])):
            try:
                candidate=datetime(year,int(m[1]),int(m[2])).date().isoformat()
                if abs(year-filing_year)<=50:candidates.append(candidate)
            except ValueError:pass
        if len(candidates)==1:return candidates[0],'two_digit_year_unique_within_50_years_of_filing'
    return None,None


def _refs(raw):return re.findall(r'\((\d+)\)|\[(\d+)\]',raw or '')


def numeric(raw,issues,locator,field,allow_security_suffix=False):
    cleaned=re.sub(r'\((\d+)\)|\[(\d+)\]','',raw or '').strip()
    cleaned=re.sub(r'^\$\s*','',cleaned)
    if allow_security_suffix:
        m=re.fullmatch(r'([\d,]+(?:\.\d+)?)\s+((?:Class\s+\S+\s+)?(?:Common|Preferred)\s+Stock|shares?)',cleaned,re.I)
        if m:cleaned=m[1]
    value=number(cleaned)
    if cleaned and value is None:
        issues.append({'category':'LEGACY_OWNERSHIP_NUMBER_UNRESOLVED','locator':locator,'field':field,'reported_text':raw})
    return value


def _row(cells,fields,filing,issuer,derivative,locator,owners,issues,period=None):
    raw={key:cells[i]['text'] for i,key in fields.items() if key}
    title=raw.get('security_title','').strip()
    if not title:return None
    footnote_refs=sorted({x or y for v in raw.values() for x,y in _refs(v)})
    trade=bool(raw.get('transaction_date','').strip() or raw.get('code','').strip() or
               any(raw.get(k,'').strip() for k in ('transaction_quantity','acquired_quantity','disposed_quantity')))
    ratio=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s+for\s+(\d+(?:\.\d+)?)\s*',raw.get('exercise_price',''),re.I)
    ratio_data={'numerator':ratio[1],'denominator':ratio[2],'basis':'reported_conversion_ratio_not_money'} if ratio and Decimal(ratio[1])>0 and Decimal(ratio[2])>0 else None
    values={k:None if k=='exercise_price' and ratio_data else numeric(raw.get(k),issues,locator,k,k=='post_balance') for k in
            ('transaction_quantity','acquired_quantity','disposed_quantity','price','post_balance','exercise_price','underlying_quantity')}
    ad=re.sub(r'\(\d+\)|\[\d+\]','',raw.get('acquired_disposed','')).strip()
    qty=values['transaction_quantity']
    if derivative and ('acquired_quantity' in raw or 'disposed_quantity' in raw):
        a=values['acquired_quantity'];d=values['disposed_quantity']
        if a is not None and d is None:qty=a;ad='A'
        elif d is not None and a is None:qty=d;ad='D'
        elif a is not None and d is not None:
            issues.append({'category':'LEGACY_DERIVATIVE_BOTH_ACQUIRED_AND_DISPOSED','locator':locator})
            qty=None;ad=None
    event,basis=legacy_date(raw.get('transaction_date'),filing.get('filing_date')) if trade else (period,None)
    code=re.sub(r'\(\d+\)|\[\d+\]','',raw.get('code','')).strip()
    dates={k:legacy_date(raw.get(k),filing.get('filing_date')) for k in ('date_exercisable','expiration_date','deemed_execution_date')}
    if trade and not event:issues.append({'category':'LEGACY_TRANSACTION_DATE_UNRESOLVED','locator':locator,'reported_text':raw.get('transaction_date')})
    if trade and (qty is None or not re.fullmatch(r'[A-Z](?:[345])?',code or '') or ad not in {'A','D'}):
        issues.append({'category':'LEGACY_TRANSACTION_FIELDS_INCOMPLETE','locator':locator})
    if not trade and values['post_balance'] is None:return None
    return {'kind':'insider_transaction' if trade else 'insider_holding','issuer_cik':cik(issuer),
            'event_date':event,'value':qty if trade else values['post_balance'],
            'unit':'derivative_units' if derivative else 'reported_security_units','locator':locator,
            'quality':'reported_legacy_table','data':dict(values,security_title=title,derivative=derivative,
              code=code or None,conversion_ratio=ratio_data,acquired_disposed=ad or None,direct_indirect=raw.get('direct_indirect') or None,
              nature=raw.get('nature') or None,owners=owners,raw_fields=raw,physical_cells=cells,field_cells={k:cells[i] for i,k in fields.items() if k},
              footnote_ids=footnote_refs,currency=None,explicit_dollar_sign=any('$' in x for x in raw.values()),
              date_basis=basis,dates={k:{'date':v[0],'basis':v[1],'reported_text':raw.get(k)} for k,v in dates.items()},
              amendment_is_new_transaction=False,no_balance_carry_forward=True,not_current_role=True)}


def _html_tables(root,filing,issuer,owners,issues,period):
    rows=[]
    for table in root.xpath('//table[not(.//table)]'):
        try:g=grid(table)
        except (ValueError,TypeError) as exc:
            issues.append({'category':'LEGACY_OWNERSHIP_TABLE_GEOMETRY_INVALID','error':str(exc)});continue
        start=next((i for i,r in enumerate(g) if any(re.search(r'1\.?\s*Title of (?:Derivative )?Security',x['text'],re.I) for x in r['origins'])),None)
        if start is None:continue
        first=g[start];derivative=any('derivative security' in normalized(c['text']) for c in first['origins'])
        width=max(first['mapped'],default=-1)+1;fields={};headers=[];end=start
        # Header cells have row/col spans; only consume a subheader row if
        # a spanning primary cell actually continues into it.
        while end+1<len(g) and any(c['row']<=end for c in g[end+1]['mapped'].values()):end+=1
        for col in range(width):
            chain=[]
            for ri in range(start,end+1):
                c=g[ri]['mapped'].get(col)
                if c and (not chain or c['path']!=chain[-1]['path']):chain.append(c)
            primary=chain[0]['text'] if chain else '';leaf=chain[-1]['text'] if chain else ''
            fields[col]=field_name(primary,leaf);headers.append({'column':col,'path':chain,'field':fields[col]})
        known=[k for k in fields.values() if k]
        if len(known)!=len(set(known)) or 'security_title' not in known or 'post_balance' not in known:
            issues.append({'category':'LEGACY_OWNERSHIP_COLUMNS_UNRESOLVED','locator':first['path'],'headers':headers,
                           'reported_rows':[r['origins'] for r in g[end+1:]]});continue
        for row in g[end+1:]:
            if not any(c['text'].strip() for c in row['origins']):continue
            if set(row['mapped'])!=set(range(width)) or any(c['span']!=1 or c['row']<end+1 for c in row['mapped'].values()):
                issues.append({'category':'LEGACY_OWNERSHIP_ROW_GEOMETRY_UNRESOLVED','locator':row['path'],'cells':row['origins']});continue
            cells={i:row['mapped'][i] for i in range(width)}
            if any(cells[i]['text'].strip() for i,key in fields.items() if key is None):
                issues.append({'category':'LEGACY_OWNERSHIP_UNMAPPED_COLUMN_VALUE','locator':row['path'],'cells':row['origins']})
            parsed=_row(cells,fields,filing,issuer,derivative,row['path'],owners,issues,period)
            if parsed:parsed['data']['headers']=headers;rows.append(parsed)
    return rows


def _ascii_form3(body,filing,issuer,owners,issues):
    """Fixed columns only for explicitly labelled Form 3 Table I.

    Later tables are retained as structured pending text, not silently skipped.
    Per-page reporting persons are scoped independently of the designated filer.
    """
    text=body.decode('utf-8','replace');rows=[];scope=None;period=None
    for index,m in enumerate(re.finditer(r'<TABLE\b[^>]*>(.*?)</TABLE>',text,re.I|re.S)):
        content=m[1];lines=content.splitlines();locator='text/table['+str(index+1)+']'
        if 'Name and Address of Reporting Person' in content:
            # Event-date column is labelled and physically separate from name.
            for line in lines:
                day=re.search(r'\b[A-Za-z]+\s+\d{1,2},\s*\d{4}\s*$',line)
                if day and line[:day.start()].strip() and not re.search(r'Name|Month|Issuer',line[:day.start()],re.I):
                    name=re.sub(r'\s*\(Designated Filer\)\s*','',line[:day.start()],flags=re.I).strip()
                    matching=[o for o in owners if any(re.sub(r'\W','',n).casefold()==re.sub(r'\W','',name).casefold() for n in o.get('names',[]))]
                    scope=[dict(matching[0],reported_name=name)] if len(matching)==1 else [{'cik':None,'reported_name':name,'identity_basis':'reported_page_name_only'}]
                    period=legacy_date(day[0],filing.get('filing_date'))[0];break
        header=next((i for i,line in enumerate(lines) if re.search(r'1\.\s*Title of Security',line,re.I)),None)
        if header is None:
            if re.search(r'1\.\s*Title of Derivative Security',content,re.I):
                rows.append({'kind':'ownership_unresolved_table','issuer_cik':cik(issuer),'locator':locator,
                             'quality':'pending_schema','data':{'owners':scope,'reported_lines':lines,'reason':'ascii_derivative_table_schema_pending'}})
                issues.append({'category':'LEGACY_ASCII_DERIVATIVE_TABLE_PENDING','locator':locator})
            continue
        starts=[p.start(1) for p in re.finditer(r'(?:^|\s)([1-4])\.\s+',lines[header])]
        if len(starts)!=4:
            issues.append({'category':'LEGACY_ASCII_COLUMNS_UNRESOLVED','locator':locator,'reported_lines':lines});continue
        fields={0:'security_title',1:'post_balance',2:'direct_indirect',3:'nature'}
        for ri,line in enumerate(lines[header+1:],header+2):
            parts=[line[start:starts[i+1] if i+1<len(starts) else len(line)].strip() for i,start in enumerate(starts)]
            if not re.match(r'\d[\d,]*(?:\.\d+)?(?:\s|$)',parts[1]):continue
            cells={i:{'text':value,'path':locator+'/line['+str(ri)+']/column['+str(i+1)+']'} for i,value in enumerate(parts)}
            row=_row(cells,fields,filing,issuer,False,locator+'/line['+str(ri)+']',scope or [],issues,period)
            if row:rows.append(row)
    return rows


def parse_legacy(body,filing,issuer=None):
    issues=[];rows=[];owners=filing.get('_verified_reporting_owners') or []
    if re.search(br'<!\s*(?:DOCTYPE|ENTITY)\b',body,re.I):
        # Ordinary HTML doctype is harmless, external entities are not loaded.
        if re.search(br'<!\s*ENTITY\b',body,re.I):return result('legacy_ownership',[],[{'category':'LEGACY_OWNERSHIP_ENTITY_DECLARATION'}],'unsupported')
    root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True))
    if root is None:return result('legacy_ownership',[],[{'category':'LEGACY_OWNERSHIP_EMPTY_DOCUMENT'}],'unsupported')
    period=filing.get('report_date');metadata=[];footnotes={}
    for cell in root.xpath('//td[not(.//td)]|//th[not(.//th)]'):
        t=' '.join(''.join(cell.itertext()).replace('\xa0',' ').split());path=cell.getroottree().getpath(cell)
        if re.match(r'\d+\.\s*(?:Name and Address|Relationship of|Statement for|If Amendment)',t,re.I):
            metadata.append({'locator':path,'reported_text':t})
        if re.match(r'\d+\.\s*Statement for',t,re.I):
            # Keep month-only annual periods at month precision, never add day 1.
            m=re.search(r'(\d{1,2}/\d{1,2}/\d{2,4}|[A-Za-z]+\s+\d{1,2},\s*\d{4})\s*$',t)
            if m and not period:period=legacy_date(m[1],filing.get('filing_date'))[0]
        if t.startswith('Explanation of Responses:'):
            # Repeated '(1) (1)' from nested anchors stays visible in raw text.
            matches=list(re.finditer(r'\((\d+)\)\s*(?:\(\1\)\s*)?',t))
            for i,m in enumerate(matches):footnotes[m[1]]=t[m.end():matches[i+1].start() if i+1<len(matches) else len(t)].strip()
    rows.extend(_html_tables(root,filing,issuer,owners,issues,period))
    if not root.xpath('//tr') and base_form(filing['form'])=='3':rows.extend(_ascii_form3(body,filing,issuer,owners,issues))
    for row in rows:
        row['data']['footnotes']={ref:footnotes.get(ref) for ref in row['data'].get('footnote_ids',[])}
        missing=[ref for ref,text in row['data']['footnotes'].items() if text is None]
        if missing:issues.append({'category':'LEGACY_OWNERSHIP_FOOTNOTE_UNRESOLVED','locator':row['locator'],'ids':missing})
    if not issuer:issues.append({'category':'LEGACY_OWNERSHIP_ISSUER_UNRESOLVED'})
    if not any(r['kind'] in {'insider_transaction','insider_holding'} for r in rows):issues.append({'category':'LEGACY_OWNERSHIP_NO_NORMALIZED_ROWS'})
    rows.insert(0,{'kind':'ownership_disclosure','issuer_cik':cik(issuer),'event_date':period,'locator':'document/legacy_ownership',
      'data':{'document_type':filing['form'],'owners':owners,'metadata':metadata,'footnotes':footnotes,
              'original_submission_is_not_replaced':True,'no_automatic_owner_fanout':True}})
    rows.extend({'kind':'reporting_owner','issuer_cik':cik(issuer),'owner_cik':owner.get('cik'),
                 'locator':'document/SEC_header_reporting_owner['+str(i+1)+']','data':owner} for i,owner in enumerate(owners))
    parsed=result('legacy_ownership',rows,issues);parsed['version']='2';return parsed
