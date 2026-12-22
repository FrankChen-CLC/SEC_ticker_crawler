"""Paginated, as-reported insider history; no invented current positions."""
import json
from datetime import datetime
from .common import cik,date


def history(store,issuer=None,owner=None,start=None,end=None,as_of=None,known_at=None,limit=500,after_id=0):
    if not issuer and not owner:raise ValueError('Provide an issuer CIK or reporting-owner CIK')
    if issuer and not cik(issuer) or owner and not cik(owner):raise ValueError('Invalid CIK')
    if not 1<=limit<=5000 or after_id<0:raise ValueError('Limit must be 1..5000 and after-id nonnegative')
    for value in (start,end):
        if value and (date(value)!=value):raise ValueError('Event dates require YYYY-MM-DD')
    if start and end and start>end:raise ValueError('Start exceeds end')
    for value in (as_of,known_at):
        if value:
            dt=datetime.fromisoformat(value.replace('Z','+00:00'))
            if dt.tzinfo is None:raise ValueError('As-of/known-at require a timestamp with UTC offset')
    where=["o.kind IN ('insider_transaction','insider_holding')","o.id>?"];args=[after_id]
    if issuer:where.append('o.issuer_cik=?');args.append(cik(issuer))
    if owner:
        where.append("""(o.owner_cik=? OR EXISTS (SELECT 1 FROM json_each(o.data,'$.owners') j
          WHERE json_extract(CASE WHEN j.type='object' THEN j.value ELSE '{}' END,'$.cik')=?))""")
        args.extend([cik(owner),cik(owner)])
    if start:where.append('o.event_date>=?');args.append(start)
    if end:where.append('o.event_date<=?');args.append(end)
    if as_of:
        where.append('f.accepted_at IS NOT NULL AND julianday(f.accepted_at)<=julianday(?)');args.append(as_of)
    if known_at:where.append('julianday(s.fetched_at)<=julianday(?)');args.append(known_at)
    rows=[dict(r) for r in store.db.execute('''SELECT o.*,s.accession,s.uri,s.sha256,s.fetched_at,
      f.form,f.filing_date,f.accepted_at,p.parser,p.version FROM active_observations o
      JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id JOIN filings f ON f.accession=s.accession
      WHERE '''+' AND '.join(where)+' ORDER BY o.id LIMIT ?',args+[limit+1])]
    more=len(rows)>limit;rows=rows[:limit]
    for row in rows:
        row['data']=json.loads(row['data']);row['dimensions']=json.loads(row['dimensions'])
        row['is_amendment']=row['form'].endswith('/A')
        row['owner_filter_basis']='explicit_CIK_in_source_reporting_group' if owner else None
    return {'rows':rows,'has_more':more,'next_after_id':rows[-1]['id'] if more else None,
            'semantics':'as_reported_rows_no_amendment_netting_no_joint_owner_fanout',
            'current_positions_inferred':False,'cross_source_deduplicated':False,
            'snapshot_note':'Pagination IDs apply to the current active parser snapshot; restart traversal after an ingestion or parser upgrade.',
            'as_of_note':'Requires known SEC acceptance; unknown timestamps are excluded. No event-date or filing-date substitute.'}
