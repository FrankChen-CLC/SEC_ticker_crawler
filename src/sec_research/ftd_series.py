"""CUSIP/day evidence consensus: preserve observations without summing balances.

Identical values in overlapping files are repeated evidence, not new fails.
Conflicts remain unresolved; no publication-order or source-vintage guessing.
"""
import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal
from .common import dumps
from .ftd import VERSION,init


def decimal_key(value):
    if value is None:return None
    number=Decimal(value)
    if not number.is_finite():raise ValueError('Non-finite FTD measure requires source verification')
    exact=format(number,'f')
    return exact.rstrip('0').rstrip('.') if '.' in exact else exact


def summarize(rows,total):
    if total>100:
        return {'resolution':'review_source_budget','observation_count':total,'quantity':None,'price':None,
                'quantity_status':'not_determined','price_status':'not_determined','sources_truncated':True,
                'quantity_candidates':None,'price_candidates':None,'has_measure_conflict':None,'price_currency':None,
                'missing_price_observations':None,'source_anomalies':['source_budget_exhausted'],
                'identity_texts':None,'identity_texts_differ':None}
    quantities=sorted({decimal_key(r['quantity']) for r in rows if r['quantity'] is not None},key=Decimal)
    prices=sorted({decimal_key(r['price']) for r in rows if r['price'] is not None},key=Decimal)
    invalid_quantity=any(r['quantity'] is None for r in rows)
    missing_prices=sum(r['price'] is None for r in rows)
    qstate='unknown_or_invalid' if invalid_quantity else 'conflicting' if len(quantities)>1 else 'consistent'
    pstate='conflicting' if len(prices)>1 else 'not_reported' if not prices else 'partially_reported' if missing_prices else 'consistent'
    anomalies=[]
    for row in rows:
        detail=json.loads(row['details'])
        anomalies.extend(k for k in detail if k.startswith('invalid_') or k=='quantity_below_documented_reporting_minimum')
    identities=sorted({(r['symbol'],r['description']) for r in rows})
    resolution='review_source_anomaly' if anomalies or invalid_quantity else 'conflicting_measures' if 'conflicting' in {qstate,pstate} else 'consistent_measures'
    return {'resolution':resolution,'observation_count':total,
        'quantity':quantities[0] if qstate=='consistent' else None,'quantity_status':qstate,'quantity_candidates':quantities,
        'price':prices[0] if len(prices)==1 else None,'price_status':pstate,'price_candidates':prices,
        'has_measure_conflict':'conflicting' in {qstate,pstate},
        'missing_price_observations':missing_prices,'price_currency':None,'source_anomalies':sorted(set(anomalies)),
        'identity_texts':[{'symbol':s,'description':d} for s,d in identities],
        'identity_texts_differ':len(identities)>1,'sources_truncated':False}


def series(store,cusip,start=None,end=None,limit=100,after_date=None,known_at=None,as_of=None,snapshot=None):
    if store.db.in_transaction:raise ValueError('FTD series needs its own pinned read transaction')
    init(store)
    if not isinstance(cusip,str) or not re.fullmatch(r'[0-9A-Z*@#]{8}\d',cusip.strip().upper()):raise ValueError('Exact nine-character CUSIP required')
    if not 1<=limit<=500:raise ValueError('Series limit must be 1..500 dates')
    if after_date and not snapshot:raise ValueError('Resume requires the previous source snapshot fingerprint')
    if snapshot and not re.fullmatch(r'[0-9a-f]{64}',snapshot):raise ValueError('Invalid source snapshot fingerprint')
    cusip=cusip.strip().upper()
    where=["m.parser=?","m.state IN ('imported','review')","r.cusip=?","r.settlement_date IS NOT NULL"]
    args=[VERSION,cusip]
    for value,op in [(start,'>='),(end,'<='),(after_date,'>')]:
        if value:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value) or datetime.strptime(value,'%Y-%m-%d').date().isoformat()!=value:raise ValueError('ISO calendar date required')
            where.append('r.settlement_date'+op+'?');args.append(value)
    if start and end and start>end:raise ValueError('Start date is after end date')
    time_where=[];time_args=[]
    for name,value,column in [('known_at',known_at,'m.imported_at'),('as_of',as_of,'p.publication_at')]:
        if value:
            if datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:raise ValueError(name+' requires an explicit UTC offset')
            time_where.append(column+' IS NOT NULL AND julianday('+column+')<=julianday(?)');time_args.append(value)
    where+=time_where;args+=time_args
    join=' FROM ftd_rows r JOIN ftd_members m ON m.id=r.member_id JOIN ftd_packages p ON p.sha256=m.package_sha256 '
    try:
        store.db.execute('BEGIN')
        members=[list(r) for r in store.db.execute('''SELECT m.id,m.package_sha256,m.name,m.sha256,m.structured_sha256,
            m.imported_at,m.state,p.publication_at FROM ftd_members m JOIN ftd_packages p ON p.sha256=m.package_sha256
            WHERE m.parser=? AND m.state IN ('imported','review')'''+(' AND '+' AND '.join(time_where) if time_where else '')+' ORDER BY m.id',[VERSION]+time_args)]
        fingerprint=hashlib.sha256(dumps({'parser':VERSION,'cusip':cusip,'start':start,'end':end,
            'known_at':known_at,'as_of':as_of,'members':members}).encode()).hexdigest()
        if snapshot and snapshot!=fingerprint:raise ValueError('FTD source snapshot changed; restart pagination')
        days=[dict(r) for r in store.db.execute('SELECT r.settlement_date,count(*) observation_count'+join+'WHERE '+' AND '.join(where)+
                ' GROUP BY r.settlement_date ORDER BY r.settlement_date LIMIT ?',args+[limit+1])]
        more=len(days)>limit;days=days[:limit];output=[]
        for day in days:
            rows=[dict(r) for r in store.db.execute('''SELECT r.id,r.row_number,r.row_sha256,r.quantity,r.price,r.price_reported,
                r.symbol,r.description,r.cusip_check_digit_valid,r.reporting_minimum_shares,r.details,
                m.name member,m.sha256 member_sha256,m.package_sha256,m.imported_at,p.source_url,p.publication_at'''+join+
                'WHERE '+' AND '.join(where)+' AND r.settlement_date=? ORDER BY r.id LIMIT 101',args+[day['settlement_date']])]
            result=summarize(rows,day['observation_count'])
            output.append(dict(result,settlement_date=day['settlement_date'],cusip=cusip,issuer_cik=None,
                identity_mapping_confirmed=False,sources=[dict(r,details=json.loads(r['details'])) for r in rows[:100]]))
        return {'rows':output,'has_more':more,'next_after_date':days[-1]['settlement_date'] if more else None,
            'snapshot':fingerprint,'parser':VERSION,'resolver_version':'ftd-cusip-day-consensus-v1',
            'scope':'CUSIP/day source measures only; repeated observations never summed; no latest-vintage selection',
            'not_daily_new_fails':True,'missing_dates_not_imputed_to_zero':True,'publication_time_not_inferred':True}
    finally:
        if store.db.in_transaction:store.db.rollback()
