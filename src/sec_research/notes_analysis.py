"""Evidence-bound CAL checks and revenue dimension candidates from Notes.

An arithmetic match is never promoted to a proven complete business tree.
No subset fitting, no model-generated numbers, and no cross-period/currency sums.
"""
import json
from collections import defaultdict
from decimal import Decimal,localcontext
from .common import accession,number
from .projections import install

REVENUE_ROOTS={"Revenues","RevenueFromContractWithCustomerExcludingAssessedTax",
               "RevenueFromContractWithCustomerIncludingAssessedTax","SalesRevenueNet","Revenue"}


def dimensions(data):
    if data is None:return None,"missing_dimensions"
    row=json.loads(data) if isinstance(data,str) else data
    if row.get('segt') in {'1','true',True}:return None,"truncated_dimensions"
    out={}
    for part in row.get('segments','').split(';'):
        if not part:continue
        if '=' not in part:return None,"unparsed_dimensions"
        axis,member=part.split('=',1)
        if axis in out:return None,"duplicate_axis"
        out[axis]=member
    return out,None


def interval(value):
    decimal=value.get('dcml')
    if decimal is None or decimal=='':return None
    if decimal.upper()=='INF':return Decimal(0)
    try:
        decimal=int(decimal)
        if abs(decimal)>100:return None
        return Decimal(10)**(-decimal)/2
    except (ValueError,TypeError):return None


def analyze(store,acc,package=None):
    acc=accession(acc)
    if not acc:raise ValueError('Valid accession required')
    install(store)
    params=[acc];where='accession=?'
    if package:where+=' AND package_sha256=?';params.append(package)
    numeric=[dict(r) for r in store.db.execute('SELECT * FROM notes_numeric WHERE '+where,params)]
    packages={n['package_sha256'] for n in numeric}
    if len(packages)!=1:
        raise ValueError('Select exactly one package snapshot; found '+str(len(packages)))
    package=next(iter(packages));gaps=[];facts=[]
    for n in numeric:
        fields=json.loads(n['numeric_fields']);value=number(fields.get('value'))
        dims,error=dimensions(n['dimensions_data'])
        if error or value is None:
            gaps.append({'row':n['row_number'],'reason':error or 'invalid_value'});continue
        n.update(fields=fields,dimensions=dims,value=Decimal(value))
        facts.append(n)
    # Context selector includes package, full tag/version, end, reported quarter
    # duration, dimensional hash, coregistrant and preferred-context indicator.
    indexed=defaultdict(list)
    def context(n):
        f=n['fields'];return tuple(f.get(k,'') for k in ('ddate','qtrs','uom','dimh','coreg','iprx','durp','datp'))
    for n in facts:indexed[(n['tag'],n['taxonomy_version'],context(n))].append(n)
    def unique(tag,version,ctx):
        candidates=indexed.get((tag,version,ctx),[])
        if len(candidates)!=1:return None
        return candidates[0]
    arcs=[]
    for r in store.db.execute("SELECT data,row_number FROM bulk_rows WHERE package_sha256=? AND accession=? AND (lower(member)='cal.tsv' OR lower(member) LIKE '%/cal.tsv')",(package,acc)):
        arcs.append((json.loads(r['data']),r['row_number']))
    signs={a.get('negative') for a,_ in arcs}
    if '-1' in signs and signs<={'-1','1'}:encoding='signed'
    elif '0' in signs and signs<={'0','1'}:encoding='boolean_negative'
    else:encoding='ambiguous'
    checks=[];groups=defaultdict(list)
    for a,row in arcs:groups[(a.get('grp'),a.get('ptag'),a.get('pversion'))].append((a,row))
    with localcontext() as decimal_context:
        decimal_context.prec=100
        for (group,tag,version),children in groups.items():
            for parent in [f for f in facts if f['tag']==tag and f['taxonomy_version']==version]:
                chosen=[];reason=None
                if encoding=='ambiguous':
                    checks.append({'quality':'unresolved','reason':'ambiguous_cal_weight_encoding','group':group,
                                   'parent_tag':tag,'version':version,'parent_row':parent['row_number']})
                    continue
                for child,line in children:
                    n=unique(child.get('ctag'),child.get('cversion'),context(parent))
                    if n is None:reason='missing_or_ambiguous_child_context';break
                    weight=Decimal(child['negative']) if encoding=='signed' else Decimal(-1 if child['negative']=='1' else 1)
                    chosen.append((n,weight,line))
                if len({(n['tag'],n['taxonomy_version']) for n,_,_ in chosen})!=len(chosen):reason='duplicate_child_arc'
                tolerances=[interval(parent['fields'])]+[interval(n['fields']) for n,_,_ in chosen]
                if None in tolerances:reason=reason or 'unknown_rounding_interval'
                total=sum((n['value']*w for n,w,_ in chosen),Decimal(0))
                tolerance=sum(tolerances,Decimal(0)) if None not in tolerances else None
                delta=parent['value']-total
                quality='unresolved' if reason else 'structural_reconciled' if abs(delta)<=tolerance else 'arithmetic_mismatch'
                checks.append({'quality':quality,'reason':reason,'group':group,'parent_tag':tag,'version':version,
                               'parent_row':parent['row_number'],'child_rows':[n['row_number'] for n,_,_ in chosen],
                               'arc_rows':[line for _,_,line in chosen],'context':context(parent),'delta':str(delta),
                               'rounding_tolerance':str(tolerance) if tolerance is not None else None,
                               'full_original_semantics_verified':False})
        cohorts=[]
        for root in [n for n in facts if n['tag'] in REVENUE_ROOTS and not n['dimensions'] and not n['fields'].get('coreg')]:
            rootctx=context(root);grouped=defaultdict(list)
            for child in facts:
                childctx=context(child)
                if child['tag']!=root['tag'] or child['taxonomy_version']!=root['taxonomy_version']:continue
                if any(childctx[i]!=rootctx[i] for i in range(len(rootctx)) if i!=3):continue
                # Each candidate is one reported axis, all available members.
                if len(child['dimensions'])!=1:continue
                axis,member=next(iter(child['dimensions'].items()));grouped[axis].append((member,child))
            for axis,children in grouped.items():
                if len(children)<2:continue
                if len({member for member,_ in children})!=len(children):
                    gaps.append({'axis':axis,'reason':'ambiguous_dimension_member_values'});continue
                total=sum((n['value'] for _,n in children),Decimal(0))
                cohorts.append({'quality':'dimensional_candidate_only','axis':axis,'root_row':root['row_number'],
                                'members':[{'member':member,'row':n['row_number'],'value':str(n['value'])} for member,n in children],
                                'delta':str(root['value']-total),'complete_partition_proven':False})
    return {'accession':acc,'package_sha256':package,'weight_encoding':encoding,'numeric_rows':len(numeric),
            'calculation_checks':checks,'revenue_cohorts':cohorts,'gaps':gaps,
            'semantic_precision_validated':False}
