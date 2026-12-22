"""Conservative financial-statement HTML tables for untagged foreign reports.

Dates, duration, currency and scale come from each physical column's headers.
No publication-date quarter guessing, no unlabeled-total guessing, no non-GAAP
reconciliation promoted into financial statements, no ADS/share conversion.
"""
import calendar
import re
from datetime import date,datetime
from decimal import Decimal
from lxml import etree
from .common import cik,number
from .xmlparse import result

METRICS=[
 ('revenue','money',r'^(?:total |net )?revenues?(?:,? net)?$'),
 ('operating_income','money',r'^(?:operating (?:income|profit|loss)(?: \(loss\)| \(income\))?|(?:income|profit|loss)(?: \(loss\)| \(income\))? from operations)$'),
 ('net_income','money',r'^net (?:income|profit|loss)(?: \((?:loss|income)\))?(?: attributable to (?:the )?(?:company|shareholders|owners of the company))?$'),
 ('eps_basic','eps',r'^basic (?:net )?(?:income|earnings|loss) per (?:ordinary )?share$'),
 ('eps_diluted','eps',r'^diluted (?:net )?(?:income|earnings|loss) per (?:ordinary )?share$'),
 ('total_assets','money',r'^total assets$'),
 ('equity','money',r'^total (?:shareholders.? |stockholders.? |owners.? )?equity$'),
 ('cash_equivalents','money',r'^cash and cash equivalents$'),
 ('operating_cash_flow','money',r'^(?:net )?cash (?:provided by|used in|used for|provided by \(used in\)|used in \(provided by\)) operating activities$'),
]
MONTHS='January February March April May June July August September October November December'.split()
DAY=re.compile(r'('+'|'.join(MONTHS)+r')\s+(\d{1,2}),?\s+(\d{4})',re.I)


def _text(node):return ' '.join(''.join(node.itertext()).replace('\u00a0',' ').split())


def grid(table):
    rows=[];pending={}
    for ri,tr in enumerate(table.xpath('./tr|./thead/tr|./tbody/tr|./tfoot/tr')):
        mapped={};origins=[]
        for col,(remaining,entry) in list(pending.items()):
            mapped[col]=entry
            if remaining<=1:del pending[col]
            else:pending[col]=(remaining-1,entry)
        col=0
        for cell in tr.xpath('./td|./th'):
            while col in mapped:col+=1
            colspan=int(cell.get('colspan','1'));rowspan=int(cell.get('rowspan','1'))
            if not 0<colspan<=256 or not 0<rowspan<=256 or col+colspan>512:raise ValueError('Unbounded financial-table span')
            entry={'text':_text(cell),'path':cell.getroottree().getpath(cell),'col':col,'span':colspan,'row':ri}
            origins.append(entry)
            for offset in range(colspan):
                if col+offset in mapped:raise ValueError('Overlapping financial-table spans')
                mapped[col+offset]=entry
                if rowspan>1:pending[col+offset]=(rowspan-1,entry)
            col+=colspan
        rows.append({'mapped':mapped,'origins':origins,'path':tr.getroottree().getpath(tr)})
    return rows


def metric(label):
    label=re.sub(r'\s+',' ',label).strip(' :').lower()
    for name,kind,pattern in METRICS:
        if re.fullmatch(pattern,label):return name,kind
    return None,None


def statement_kind(title):
    if re.search(r'non.gaap|adjusted ebitda|reconciliation|reconcile',title,re.I):return None
    if re.search(r'(?:balance sheets?|statements? of financial position)',title,re.I):return 'balance'
    if re.search(r'statements? of (?:profit or loss|operations|income|comprehensive (?:income|loss))',title,re.I):return 'income'
    if re.search(r'statements? of cash flows?',title,re.I):return 'cash_flow'
    return None


def units(title):
    currencies=set()
    for pattern,code in [(r'U\.?S\.? dollars|United States dollars|\bUSD\b','USD'),
                         (r'Canadian dollars|\bCAD\b','CAD'),(r'\bEUR\b|\beuros\b','EUR'),
                         (r'\bRMB\b|\bCNY\b|renminbi','CNY'),(r'\bILS\b|new Israeli shekels','ILS')]:
        if re.search(pattern,title,re.I):currencies.add(code)
    scales={value for word,value in [('thousands',3),('millions',6),('billions',9)] if re.search(r'\bin\s+'+word+r'\b',title,re.I)}
    if re.search(r"['’]000|\(000s?\)",title):scales.add(3)
    unknown_scale=not scales and re.search(r'thousands?|millions?|billions?',title,re.I)
    # No explicit scale is not silently interpreted as units.
    return (next(iter(currencies)) if len(currencies)==1 else None,
            next(iter(scales)) if len(scales)==1 else 0 if re.search(r'\b(?:USD|CAD|EUR|dollars|euros)\b',title,re.I) and not scales and not unknown_scale else None)


def column_period(header,kind):
    dates=[]
    for match in DAY.finditer(header):
        try:dates.append(datetime.strptime(match.group().replace(',',''),'%B %d %Y').date())
        except ValueError:pass
    if len(set(dates))!=1:return None
    end=dates[0]
    if set(re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',header))!={str(end.year)}:return None
    if kind=='balance':return {'start':None,'end':end.isoformat(),'basis':'explicit_instant_header','months':None}
    months=set()
    if re.search(r'\b(?:three|six|nine|twelve|3|6|9|12)\s+(?:and|&)\s+(?:three|six|nine|twelve|3|6|9|12)\s+months?',header,re.I):return None
    for word,n in [('three',3),('six',6),('nine',9),('twelve',12),('3',3),('6',6),('9',9),('12',12)]:
        if re.search(r'\b'+word+r'\s+months?\s+ended',header,re.I):months.add(n)
    if re.search(r'\byear\s+ended',header,re.I):months.add(12)
    if re.search(r'\bquarter\s+ended',header,re.I):months.add(3)
    if len(months)!=1:return None
    n=next(iter(months))
    if end.day!=calendar.monthrange(end.year,end.month)[1]:return None
    year,month=divmod(end.year*12+end.month-n,12)
    return {'start':date(year,month+1,1).isoformat(),'end':end.isoformat(),'basis':'explicit_month_duration_and_month_end_header','months':n}


def parse_tables(body,filing,issuer=None):
    root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True));rows=[];issues=[];table_count=0
    for table in root.xpath('//table'):
        if table.xpath('.//table'):continue
        if any(isinstance(n.tag,str) and n.tag.split(':')[-1].lower()=='nonfraction' for n in table.iter()):continue
        try:g=grid(table)
        except (ValueError,TypeError) as exc:
            issues.append({'category':'UNSUPPORTED_TABLE_GRID','error':str(exc),'locator':table.getroottree().getpath(table)});continue
        title=' '.join(e['text'] for row in g[:4] for e in row['origins'])
        kind=statement_kind(title)
        if not kind:continue
        table_count+=1;currency,scale=units(title)
        first_metric=next((i for i,row in enumerate(g) if row['origins'] and metric(row['origins'][0]['text'])[0]),None)
        if first_metric is None:
            issues.append({'category':'NO_KNOWN_FINANCIAL_TABLE_LABELS','locator':table.getroottree().getpath(table)});continue
        first_data=next((i for i,row in enumerate(g) if len(row['origins'])>1 and row['origins'][0]['text']
                         and any(number(e['text'].rstrip(')')+')' if e['text'].startswith('(') and not e['text'].endswith(')') else e['text']) is not None
                                 for e in row['origins'][1:])),first_metric)
        headers=g[:first_data];periods={}
        for col in {c for row in g for c in row['mapped']}:
            parts=[]
            for row in headers:
                value=row['mapped'].get(col,{}).get('text','')
                if value and (not parts or parts[-1]!=value):parts.append(value)
            joined=' '.join(parts);period=column_period(joined,kind)
            periods[col]=(period,joined)
        for row in g[first_data:]:
            cells=row['origins']
            if not cells:continue
            label=cells[0]['text'];name,unit_kind=metric(label)
            for index,cell in enumerate(cells[1:],1):
                raw=cell['text'];joined=raw
                if raw.startswith('(') and not raw.endswith(')') and index+1<len(cells) and cells[index+1]['text']==')':joined=raw+')'
                elif index>0 and index+1<len(cells) and cells[index-1]['text']=='(' and cells[index+1]['text']==')':joined='('+raw+')'
                if joined in {'-','—','–'}:
                    if name:
                        rows.append({'kind':'financial_table_unmapped','issuer_cik':cik(issuer),'locator':cell['path'],'quality':'unresolved',
                                     'data':{'reported_label':label,'reported_text':raw,'reason':'untagged_dash_not_assumed_zero'}})
                        issues.append({'category':'UNTAGGED_DASH_REQUIRES_INTERPRETATION','locator':cell['path'],'label':label})
                    continue
                value=number(joined)
                if value is None:continue
                period,header=periods.get(cell['col'],(None,''))
                evidence={'reported_label':label,'reported_text':raw,'reconstructed_number':joined,'column':cell['col'],
                          'column_header':header,'table_title':title,'statement_kind':kind,'currency':currency,'scale':scale,
                          'period_basis':period['basis'] if period else None,'source_form':filing['form']}
                if not name or not period or scale is None or (unit_kind in {'money','eps'} and not currency):
                    rows.append({'kind':'financial_table_unmapped','issuer_cik':cik(issuer),'locator':cell['path'],
                                 'quality':'unresolved','data':evidence})
                    if name:issues.append({'category':'TABLE_FACT_CONTEXT_UNRESOLVED','locator':cell['path'],'label':label})
                    continue
                applied_scale=0 if unit_kind=='eps' else scale
                value=number(joined,applied_scale) if joined not in {'-','—','–'} else '0'
                sign_basis='cell'
                # Exact unopposed loss/used labels imply a negative balance;
                # combined "income (loss)" labels rely on the cell's own sign.
                if ('loss' in label.lower() and not re.search(r'income|profit',label,re.I)) or ('used' in label.lower() and not re.search('provided',label,re.I)):
                    value=str(Decimal(value).copy_abs().copy_negate());sign_basis='explicit_loss_or_cash_used_label'
                rows.append({'kind':'financial_table_fact','issuer_cik':cik(issuer),'concept':'reported_table:'+name,
                             'value':value,'unit':currency+'/reported_share' if unit_kind=='eps' else currency,
                             'period_start':period['start'],'period_end':period['end'],'locator':cell['path'],'quality':'reported_table',
                             'data':dict(evidence,months=period['months'],applied_scale=applied_scale,sign_basis=sign_basis,
                                         share_basis='as_reported_no_ADS_conversion' if unit_kind=='eps' else None)})
    parsed=result('financial_tables',rows,issues,status='review' if issues or any(r['kind']=='financial_table_unmapped' for r in rows) else 'parsed')
    parsed['tables_considered']=table_count
    return parsed
