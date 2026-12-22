"""Issuer repurchase tables: reported periods, units and totals stay separate."""
import calendar
import json
import re
from datetime import date,datetime
from lxml import etree
from .common import base_form,cik,number
from .financial_tables import grid
from .xmlparse import result

VERSION='2'
MONTHS='January February March April May June July August September October November December'.split()
FULL_DATE=re.compile(r'('+'|'.join(MONTHS)+r')\s+(\d{1,2}),?\s+(\d{4})',re.I)
MONTH=re.compile(r'^('+'|'.join(MONTHS)+r')\s+(\d{4})$',re.I)


def text(node):return ' '.join(''.join(node.itertext()).replace('\u00a0',' ').split())


def role(label):
    compact=re.sub('[^a-z]','',label.lower())
    if 'averageprice' in compact and ('paidper' in compact or 'pershare' in compact):return 'average_price'
    if 'mayyetbepurchased' in compact:
        return 'remaining_amount' if 'dollarvalue' in compact or 'amount' in compact else 'remaining_shares'
    if ('totalpricepaid' in compact or 'totalamountpaid' in compact):return 'amount_paid'
    if 'number' in compact and 'purchased' in compact:
        return 'program_shares' if 'aspartof' in compact or 'under' in compact else 'total_shares'
    if compact in {'period','periods','month','monthofrepurchase','monthofpurchase'}:return 'period'
    return None


def period(label):
    cleaned=label.strip(' :')
    matches=list(FULL_DATE.finditer(cleaned))
    if len(matches)==2:
        try:
            days=[date(int(m[3]),next(i+1 for i,v in enumerate(MONTHS) if v.lower()==m[1].lower()),int(m[2])).isoformat() for m in matches]
        except ValueError:return None
        if days[0]<=days[1]:return {'start':days[0],'end':days[1],'basis':'explicit_date_range','reported':label}
    match=MONTH.fullmatch(cleaned)
    if match:
        year=int(match[2]);month=next(i+1 for i,v in enumerate(MONTHS) if v.lower()==match[1].lower())
        return {'start':date(year,month,1).isoformat(),'end':date(year,month,calendar.monthrange(year,month)[1]).isoformat(),'basis':'explicit_calendar_month','reported':label}
    return None


def _context(table):
    before=table.xpath('preceding::div[not(.//div or .//table)]|preceding::p[not(.//p or .//table)]')
    after=table.xpath('following::div[not(.//div or .//table)]|following::p[not(.//p or .//table)]')
    before=[n for n in before if text(n)][-5:];after=[n for n in after if text(n)][:3]
    return [{'locator':n.getroottree().getpath(n),'quote':text(n)[:1800]} for n in before], [{'locator':n.getroottree().getpath(n),'quote':text(n)[:1800]} for n in after]


def scale_for(field,header,intro):
    # Local column declarations take precedence; no scale from filing year or CIK.
    header=header.lower();intro=intro.lower();explicit=[]
    for word,n in [('thousands',3),('millions',6),('billions',9)]:
        if re.search(r'\bin\s+'+word+r'\b',header):explicit.append(n)
    if len(set(explicit))==1:return explicit[0],'explicit_column'
    if len(set(explicit))>1:return None,'conflicting_column_scales'
    if re.search(r'\b(?:thousands|millions|billions)\b',header):return None,'column_multiplier_grammar_pending'
    global_scale=re.search(r'\bin\s+(thousands|millions|billions)\b',intro)
    if not global_scale:return 0,'no_multiplier_reported'
    n={'thousands':3,'millions':6,'billions':9}[global_scale[1]]
    if field=='average_price' and re.search(r'except.{0,160}(?:per.share|average price)',intro):return 0,'explicit_per_share_exception'
    if field in {'total_shares','program_shares','remaining_shares'}:
        special=re.search(r'(?:number of )?shares.{0,70}(?:reflected|reported|expressed|stated) in (thousands|millions|billions)',intro)
        if special:return {'thousands':3,'millions':6,'billions':9}[special[1]],'explicit_share_exception'
        if re.search(r'\bexcept\b.{0,70}(?:number of )?shares',intro):return None,'share_exception_scale_pending'
        if re.search(r'dollars?\s+in\s+'+global_scale[1],intro):return 0,'money_only_multiplier'
    return n,'explicit_table_multiplier'


def value(parts,field,header,intro):
    raw=' '.join(v for v in parts if v).strip();scale,basis=scale_for(field,header,intro)
    currency=None
    if field in {'amount_paid','average_price','remaining_amount'}:
        if re.search(r'US\$|\bUSD\b|U\.?S\.? dollars',header+' '+raw,re.I):currency='USD'
    clean=re.sub(r'^(?:US\$|USD|\$)\s*','',raw,flags=re.I).strip()
    # Do not strip parenthetical digits: they can be an accounting sign or note.
    normalized=number(clean,scale) if scale is not None else None
    missing=not raw or raw in {'-','—','–','−'}
    return {'reported':raw,'value':normalized,'scale':scale,'scale_basis':basis,'currency':currency,
        'missing_or_dash_not_assumed_zero':missing,'unit':'reported_shares' if field.endswith('shares') else 'currency_per_reported_share' if field=='average_price' else 'currency',
        'requires_review':bool(raw) and not missing and normalized is None}


def parse(body,filing,issuer=None):
    def output(rows,issues=None,status=None):return dict(result('repurchases',rows,issues,status),version=VERSION)
    if base_form(filing.get('form','')) not in {'10-K','10-Q','10-KT','10-QT','20-F','40-F','8-K','6-K'}:return output([],status='not_applicable')
    if body.startswith(b'%PDF'):return output([],status='not_applicable')
    if len(body)>32*1024**2:return output([],[{'category':'REPURCHASE_BODY_BUDGET'}],status='unsupported')
    if re.search(br'<!\s*ENTITY\b',body,re.I):raise ValueError('Entity declarations forbidden')
    if not re.search(br'purchased|repurchases',body,re.I):return output([],status='not_applicable')
    root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True));rows=[];issues=[];tables=0
    for table in root.xpath('//table[not(.//table)]'):
        plain=text(table);compact=re.sub('[^a-z]','',plain.lower())
        if 'averageprice' not in compact or 'purchased' not in compact or 'number' not in compact:continue
        try:g=grid(table)
        except (ValueError,TypeError) as exc:issues.append({'category':'REPURCHASE_GRID_PENDING','error':str(exc)});continue
        header_index=None;headers=None
        for i,row in enumerate(g[:12]):
            candidates=[(e,role(e['text'])) for e in row['origins'] if role(e['text'])]
            kinds=[k for e,k in candidates]
            if 'average_price' in kinds and any(k in kinds for k in ['total_shares','program_shares']):header_index=i;headers=candidates;break
        if headers is None:
            issues.append({'category':'REPURCHASE_HEADER_PENDING','locator':table.getroottree().getpath(table)});continue
        if len({k for e,k in headers})!=len(headers):
            issues.append({'category':'REPURCHASE_AMBIGUOUS_COLUMNS','locator':table.getroottree().getpath(table)});continue
        tables+=1;path=table.getroottree().getpath(table);before,after=_context(table)
        # Only the immediately preceding nonempty paragraph may set table units.
        intro=before[-1]['quote'] if before else ''
        if not re.search(r'(?:repurchas|purchas)',intro,re.I) and not re.fullmatch(r'\(?\s*(?:amounts?\s+)?in\s+(?:thousands|millions|billions)\b.*',intro,re.I):
            intro=''
        rows.append({'kind':'repurchase_disclosure','issuer_cik':cik(issuer),'locator':path+'/disclosure','quality':'reported_table_scope',
            'data':{'table_locator':path,'headers':[{ 'field':k,'label':e['text'],'locator':e['path']} for e,k in headers],
                'preceding_evidence':before,'following_evidence':after,'authorization_chain_not_resolved':True,
                'annual_cash_flow_not_added_to_period_purchases':True,'automatic_ADS_conversion':False}})
        ordered=sorted(headers,key=lambda p:p[0]['col']);pending_period=None
        period_col=next((e['col'] for e,k in headers if k=='period'),0)
        for row in g[header_index+1:]:
            entries=row['origins'];visible=[e for e in entries if e['text']]
            if not visible:continue
            label=row['mapped'].get(period_col,{}).get('text','');reported_period=period(label)
            # Date-only parent rows govern following transaction-category rows.
            if reported_period and len(visible)==1:pending_period=reported_period;continue
            total=bool(re.fullmatch(r'(?:grand )?total(?:\s*\([^)]*\))?',label,re.I))
            if total:pending_period=None
            bounds=reported_period or (None if total else pending_period)
            fields={};locators={}
            for j,(header,field) in enumerate(ordered):
                if field=='period':continue
                end=ordered[j+1][0]['col'] if j+1<len(ordered) else 512
                cells=[e for e in entries if header['col']<=e['col']<end]
                fields[field]=value([e['text'] for e in cells],field,header['text'],intro)
                locators[field]=[e['path'] for e in cells if e['text']]
            if not any(v['reported'] for v in fields.values()):
                issues.append({'category':'REPURCHASE_ROW_WITHOUT_VALUES','locator':row['path'],'label':label[:300]});continue
            if not total and bounds is None:
                issues.append({'category':'REPURCHASE_PERIOD_PENDING','locator':row['path'],'label':label[:300]})
            for key,v in fields.items():
                if v['requires_review'] or v['scale'] is None:issues.append({'category':'REPURCHASE_VALUE_REVIEW','locator':row['path'],'field':key,'reported':v['reported']})
            rows.append({'kind':'repurchase_period','issuer_cik':cik(issuer),'locator':row['path'],'quality':'reported_table_row',
                'period_start':bounds['start'] if bounds else None,'period_end':bounds['end'] if bounds else None,
                'data':{'period_reported':bounds['reported'] if bounds else label,'period_basis':bounds['basis'] if bounds else None,
                    'row_label':label,'row_role':'aggregate_total' if total else 'period_observation','fields':fields,'field_locators':locators,
                    'table_locator':path,'not_additive_with_total_rows':True,'current_authorization_not_inferred':True,
                    'shares_not_assumed_ADS_or_ordinary':True,'automatic_ADS_conversion':False,
                    'actual_cash_flow_not_computed_from_rounded_average_price':True,'remaining_authority_not_actual_purchases':True}})
            if len(rows)>=5000:issues.append({'category':'REPURCHASE_OBSERVATION_BUDGET'});break
        if len(rows)>=5000 or tables>=100:
            if tables>=100:issues.append({'category':'REPURCHASE_TABLE_BUDGET'})
            break
    return output(rows,issues,status='review' if issues else 'parsed' if rows else 'not_applicable')


def history(store,issuer,limit=100,after_id=0,as_of=None,known_at=None):
    if not cik(issuer) or not 1<=limit<=5000 or after_id<0:raise ValueError('Invalid repurchase query window')
    where=["o.issuer_cik=?","o.id>?","o.kind IN ('repurchase_period','repurchase_disclosure')"];args=[cik(issuer),after_id]
    for name,value,column in [('as_of',as_of,'f.accepted_at'),('known_at',known_at,'s.fetched_at')]:
        if value:
            if datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError(name+' requires timezone')
            where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');args.append(value)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,p.version,s.uri,s.sha256,s.accession,s.fetched_at,f.form,f.accepted_at
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession
      WHERE '''+' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:row['data']=json.loads(row['data']);row['dimensions']=json.loads(row['dimensions'])
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
        'scope':'as-filed repurchase table observations, not deduplicated programs, current capacity or total cash flows'}
