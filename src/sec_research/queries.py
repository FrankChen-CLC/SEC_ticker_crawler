"""Query as-reported revisions without look-ahead or accidental FX mixing."""
import json
from collections import defaultdict
from decimal import Decimal
from .common import cik,dumps


def facts(store,issuer,concept=None,as_of=None,known_at=None):
    where=["issuer_cik=?"];args=[cik(issuer)]
    if concept:where.append("concept=?");args.append(concept)
    if as_of:
        # Missing acceptance timestamp is excluded, never replaced by the
        # report's period end or the later bulk package acquisition timestamp.
        where.append("accepted_at IS NOT NULL AND julianday(accepted_at)<=julianday(?)");args.append(as_of)
    if known_at:
        where.append("julianday((SELECT fetched_at FROM sources WHERE id=(SELECT source_id FROM parses WHERE id=financial_facts.parse_id)))<=julianday(?)")
        args.append(known_at)
    rows=[dict(r) for r in store.db.execute("SELECT * FROM financial_facts WHERE "+" AND ".join(where)+" ORDER BY period_end,accepted_at,id",args)]
    for r in rows:
        r["data"]=json.loads(r["data"]);r["dimensions"]=json.loads(r["dimensions"])
    return rows


def conflicts(store,issuer):
    """Different reported values are diagnostics, not automatic restatements.

    Match full interval, unit and dimensions. Accession revisions stay visible.
    """
    groups=defaultdict(list)
    for row in facts(store,issuer):
        # Inline unitRef IDs are file-local: compare resolved semantic units.
        unit=row["data"].get("unit",row["unit"])
        key=(row["concept"],row["period_start"],row["period_end"],dumps(unit),dumps(row["dimensions"]))
        if row["value"] is not None:groups[key].append(row)
    output=[]
    for key,rows in groups.items():
        if len({Decimal(r["value"]) for r in rows})>1:
            output.append({"concept":key[0],"period_start":key[1],"period_end":key[2],"unit":json.loads(key[3]),
                           "dimensions":json.loads(key[4]),"classification":"reported_value_conflict_requires_review",
                           "observations":[{k:r[k] for k in ("id","value","accession","filing_date","accepted_at","uri")} for r in rows]})
    return output


def currency_audit(store,issuer,concept=None):
    """Report competing monetary bases without converting or replacing values."""
    import re
    groups=defaultdict(lambda:defaultdict(list));intervals=defaultdict(set)
    for row in facts(store,issuer,concept):
        unit=row['data'].get('unit',row['unit'])
        currencies=[]
        if isinstance(unit,dict):
            for m in unit.get('measures',[])+unit.get('numerator',[]):
                if m.startswith('iso4217:'):currencies.append(m.split(':')[-1])
        elif isinstance(unit,str) and re.match(r'^[A-Z]{3}(?:/|$)',unit):currencies.append(unit[:3])
        currencies=set(currencies)
        if len(currencies)!=1:continue
        currency=next(iter(currencies));groups[row['concept']][currency].append(row)
        intervals[(row['concept'],row['period_start'],row['period_end'],dumps(row['dimensions']))].add(currency)
    out=[]
    for tag,bases in groups.items():
        evidence=[]
        for curr,rows in bases.items():
            evidence.append({'currency':curr,'observations':len(rows),'earliest_period_end':min((r['period_end'] for r in rows if r['period_end']),default=None),
                             'latest_period_end':max((r['period_end'] for r in rows if r['period_end']),default=None),
                             'accessions':sorted({r['accession'] for r in rows if r['accession']})})
        out.append({'concept':tag,'status':'requires_reporting_basis_selection' if len(bases)>1 else 'one_observed_currency',
                    'bases':evidence,'auto_fx_conversion':False,'confirms_reporting_currency_change':False})
    return {'issuer_cik':cik(issuer),'series':out,'same_interval_with_multiple_currencies':[
       {'concept':k[0],'period_start':k[1],'period_end':k[2],'dimensions':json.loads(k[3]),'currencies':sorted(v)}
       for k,v in intervals.items() if len(v)>1],
       'note':'Multiple source currencies are preserved. Selecting a reporting basis needs explicit disclosure, not an automatic latest-value replacement.'}
