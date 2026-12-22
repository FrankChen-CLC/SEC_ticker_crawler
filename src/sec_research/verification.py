"""Read-only checks against independently recorded real-source sample values.

This is bounded feasibility/accuracy evidence. It never marks market-wide or
maximum-history coverage complete, even when every sample check passes.
"""
import json
from .common import utcnow
from .queries import currency_audit
from .correspondence import threads
from .identifiers import map_votes

BWAY_EXPECTED={
 'revenue':('18146000','USD'),
 'operating_income':('2590000','USD'),
 'net_income':('2222000','USD'),
 'eps_basic':('0.06','USD/reported_share'),
 'eps_diluted':('0.05','USD/reported_share'),
 'operating_cash_flow':('6183000','USD'),
}


def verify_samples(store):
    checks=[]
    def check(name,passed,**evidence):checks.append(dict(name=name,passed=bool(passed),**evidence))
    integrity=store.db.execute('PRAGMA integrity_check').fetchone()[0]
    foreign_keys=[tuple(r) for r in store.db.execute('PRAGMA foreign_key_check')]
    check('sqlite_integrity',integrity=='ok' and not foreign_keys,integrity=integrity,foreign_key_errors=foreign_keys)
    acc='0001171843-26-007310'
    for metric,(value,unit) in BWAY_EXPECTED.items():
        found=[dict(r) for r in store.db.execute('''SELECT id,value,unit,uri,sha256 FROM financial_facts
          WHERE issuer_cik='1505065' AND accession=? AND concept=? AND period_start='2026-07-01' AND period_end='2026-09-30' ''',
          (acc,'reported_table:'+metric))]
        check('BWAY_Q3_2026_'+metric,bool(found) and {(r['value'],r['unit']) for r in found}=={(value,unit)},
              expected={'value':value,'unit':unit},observed=found)
    ytd=[tuple(r) for r in store.db.execute('''SELECT value,period_start,period_end FROM financial_facts
       WHERE issuer_cik='1505065' AND accession=? AND concept='reported_table:revenue' AND period_start='2026-01-01' AND period_end='2026-09-30' ''',(acc,))]
    check('BWAY_nine_months_separate',bool(ytd) and all(r[0]=='50784000' for r in ytd),observed=ytd)
    vmar=currency_audit(store,'1813783','ifrs-full:Revenue')
    bases={b['currency'] for series in vmar['series'] for b in series['bases']}
    check('VMAR_original_CAD_and_USD_preserved',{'CAD','USD'}.issubset(bases),currencies=sorted(bases),auto_fx_conversion=False)
    tsm=[dict(r) for r in store.db.execute('''SELECT o.value,o.data,s.uri FROM active_observations o
      JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
      WHERE s.accession='0001628280-26-025362' AND o.kind='financial_fact' AND json_extract(o.data,'$.format') LIKE '%numwordsen' ''')]
    check('TSM_SEC_English_cardinals_parsed',len(tsm)==3 and all(r['value'] is not None for r in tsm),
          observed=[{'value':r['value'],'source':r['uri'],'reported_text':json.loads(r['data']).get('reported_text')} for r in tsm])
    expected_owners={
      '0001193125-23-269458':{'TPG GP A, LLC':('281708474','79.6'),'David Bonderman':('282197288','79.7'),
                             'James G. Coulter':('284744152','80.4'),'Jon Winkelried':('282047458','79.7')},
      '0001104659-23-016606':{'The Vanguard Group':('204600119','8.32')},
      '0000902664-06-000010':{'JANA PARTNERS LLC':('10676665','14.5')},
    }
    for accession,expected in expected_owners.items():
        found=[dict(r) for r in store.db.execute('''SELECT o.value,o.data,s.uri,s.sha256 FROM active_observations o
          JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id WHERE s.accession=? AND o.kind='beneficial' ''',(accession,))]
        values={json.loads(r['data'])['person_name']:(r['value'],json.loads(r['data'])['reported_powers']['percent_class']) for r in found}
        check('legacy_ownership_'+accession,values==expected and len(found)==len(expected),expected=expected,observed=values,
              sources=[{'uri':r['uri'],'sha256':r['sha256']} for r in found])
    letters=threads(store,'320193');early=threads(store,'320193','2024-03-21');released=threads(store,'320193','2024-06-14')
    apple_edges=[e for e in letters['links'] if e['letter_accession']=='0000000000-24-002512' and e['response_accession']=='0000320193-24-000042']
    check('Apple_correspondence_explicit_thread_and_public_release',len(apple_edges)==1 and not early['links'] and len(released['links'])==1,
          links=apple_edges,early_visible_links=len(early['links']),release_day_links=len(released['links']))
    paired={p['question_number'] for p in letters['question_response_pairs']}
    unresolved={p['question_number'] for p in letters['question_pairs_unresolved']}
    check('Apple_question_boundary_preserves_uncertainty',paired=={'2'} and unresolved=={'1'},paired=sorted(paired),unresolved=sorted(unresolved))
    covers=[dict(r) for r in store.db.execute("SELECT id,parse_id,owner_cik,issuer_cik,data FROM active_observations WHERE kind='npx_cover'")]
    notice=[r for r in covers if r['owner_cik']=='2040070']
    check('NPX_notice_is_valid_without_votes',len(notice)==1 and json.loads(notice[0]['data'])['notice_only'] and
          not store.db.execute('SELECT 1 FROM issues WHERE parse_id=?',(notice[0]['parse_id'],)).fetchone(),
          cover_observation_ids=[r['id'] for r in notice])
    fund=[json.loads(r['data']) for r in covers if r['owner_cik']=='1540305']
    check('NPX_fund_series_and_manager_serial_are_distinct',len(fund)==1 and
          {x['series_id'] for x in fund[0]['series']}=={'S000065066','S000073033'} and
          any(m['serial_no']=='95' and m['cik'] is None and m['form13f_file_number']=='028-21631' for m in fund[0]['included_managers']),observed=fund)
    votes=[v for v in map_votes(store)['votes'] if v['accession']=='0001840735-26-000032']
    amazon=[v for v in votes if v['cusip']=='023135106']
    check('NPX_filer_identity_and_temporal_mapping_uncertainty',len(votes)==6 and len(amazon)==1 and
          amazon[0]['state']=='candidate_requires_temporal_review' and amazon[0]['candidate_issuers']==['1018724'] and
          all(v['issuer_cik'] is None and any(c['filer_cik']=='1840735' for c in v['filer_covers']) for v in votes),
          observed=[{'cusip':v['cusip'],'state':v['state'],'candidate_issuers':v['candidate_issuers']} for v in votes])
    def ownership_rows(accession):
        rows=[dict(r) for r in store.db.execute('''SELECT o.kind,o.event_date,o.value,o.unit,o.data,s.uri,s.sha256
          FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
          WHERE s.accession=? AND o.kind IN ('insider_transaction','insider_holding')''',(accession,))]
        for r in rows:r['data']=json.loads(r['data'])
        return rows
    nvda=ownership_rows('0001197648-02-000002')
    expected_nvda={('insider_transaction','2002-11-21','10000','M','A',False),
      ('insider_transaction','2002-11-21','10000','S','D',False),
      ('insider_transaction','2002-11-12','3000','G','D',False),
      ('insider_transaction','2002-11-12','1000','G','D',False),
      ('insider_holding','2002-11-21','78000',None,None,False),
      ('insider_transaction','2002-11-21','10000','M','D',True)}
    observed_nvda={(r['kind'],r['event_date'],r['value'],r['data']['code'],r['data']['acquired_disposed'],r['data']['derivative']) for r in nvda}
    check('NVDA_2002_HTML_trades_and_standalone_holding',len(nvda)==6 and observed_nvda==expected_nvda,
          observed=[{'kind':r['kind'],'date':r['event_date'],'value':r['value'],'code':r['data']['code'],'derivative':r['data']['derivative']} for r in nvda])
    peek=ownership_rows('0001184754-02-000002')
    sale=[r for r in peek if r['data']['code']=='S'];option=[r for r in peek if r['data']['derivative']]
    check('AMZN_2002_HTML_sale_and_option_terms',len(peek)==3 and len(sale)==1 and len(option)==1 and
          sale[0]['value']=='12000' and sale[0]['data']['price']=='22.20' and sale[0]['data']['post_balance']=='50000' and
          option[0]['unit']=='derivative_units' and option[0]['data']['exercise_price']=='13.375' and
          option[0]['data']['dates']['expiration_date']['date']=='2003-09-30',
          observed=[{'value':r['value'],'unit':r['unit'],'code':r['data']['code'],'price':r['data']['price']} for r in peek])
    annual=ownership_rows('0001217831-03-000003')
    check('AMZN_2003_Form5_conversion_ratio_not_price',len(annual)==1 and annual[0]['value']=='20000' and
          annual[0]['event_date']=='2002-04-30' and annual[0]['data']['exercise_price'] is None and
          annual[0]['data']['conversion_ratio']=={'numerator':'1','denominator':'1','basis':'reported_conversion_ratio_not_money'},
          observed=annual)
    gci=ownership_rows('0000896415-96-000128')
    check('GCI_1996_ASCII_joint_owners_are_separately_scoped',len(gci)==2 and
          {r['value'] for r in gci}=={'976017','17882'} and all(r['event_date']=='1996-10-31' for r in gci) and
          all(r['data']['owners'][0]['cik']==('1026812' if r['value']=='976017' else None) for r in gci),
          observed=[{'value':r['value'],'owners':r['data']['owners'],'source':r['uri']} for r in gci])
    serlet=ownership_rows('0001181431-03-013739');derivatives=[r for r in serlet if r['data']['derivative']]
    underlying=sorted(int(r['data']['underlying_security_shares']) for r in derivatives)
    expected_underlying=sorted([648,40000,40000,25000,25000,25000,65000,4688,4687,4688,4687,4688,4687,4688,4687,
                               4688,4687,4688,4687,4688,4687,4688,4687,25000,50000,50000,50000])
    check('Apple_2003_X0101_security_tags_and_underlying_units',len(serlet)==28 and len(derivatives)==27 and
          all(r['kind']=='insider_holding' for r in serlet) and underlying==expected_underlying and
          all(r['value'] is None and r['unit']=='derivative_units' for r in derivatives) and
          [r['value'] for r in serlet if not r['data']['derivative']]==['3819'],
          ordinary_values=[r['value'] for r in serlet if not r['data']['derivative']],derivative_rows=len(derivatives),
          reported_underlying_shares=underlying,derivative_contract_counts_not_inferred=True)
    def financing_rows(acc,filename,kinds=('financing_term','atm_activity','atm_program_capacity')):
        rows=[dict(r) for r in store.db.execute('''SELECT o.kind,o.concept,o.value,o.unit,o.period_start,o.period_end,o.data,s.uri,s.sha256
          FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
          WHERE s.accession=? AND s.uri LIKE ? AND o.kind IN ('''+','.join('?' for _ in kinds)+')',
          [acc,'%filename='+filename]+list(kinds))]
        for r in rows:r['data']=json.loads(r['data'])
        return rows
    mstr=financing_rows('0000950170-24-118951','mstr-ex99_1.htm')
    actual=[r for r in mstr if r['kind']=='atm_activity'];capacities={r['concept']:r for r in mstr if r['kind']=='atm_program_capacity'}
    check('MSTR_2024_ATM_actual_sales_and_two_capacities_distinct',len(actual)==1 and len(capacities)==2 and
          (actual[0]['period_start'],actual[0]['period_end'])==('2024-07-01','2024-09-30') and
          actual[0]['data']['security_quantities'][0]['quantity']=='8048449' and
          actual[0]['data']['proceeds'][0]['value']=='1100000000.0' and actual[0]['data']['proceeds'][0]['role']=='net_proceeds' and
          capacities['remaining_capacity']['data']['amounts'][0]['value']=='891300000.0' and
          capacities['authorized_or_proposed_capacity']['data']['amounts'][0]['value']=='21000000000',
          observed=[{'kind':r['kind'],'concept':r['concept'],'period_start':r['period_start'],'period_end':r['period_end']} for r in mstr])
    warrant=financing_rows('0001104659-25-123289','tm2534000d1_ex1-1.htm')
    price={(r['value'],r['unit']) for r in warrant if r['concept']=='exercise_price'}
    check('VMAR_warrant_USD_and_CAD_prices_preserved',('0.375','USD') in price and ('0.001','CAD') in price,
          observed=sorted(price,key=str),contract_merge_assumed=False)
    vmar=financing_rows('0001104659-25-123289','tm2534000d1_6k.htm')
    blocker=[r for r in vmar if r['concept']=='beneficial_ownership_blocker']
    duration=[r for r in vmar if r['concept']=='warrant_duration'];expiry=[r for r in vmar if r['concept']=='expiration_date']
    check('VMAR_blocker_duration_and_agent_expiry_not_conflated',len(blocker)==1 and blocker[0]['data']['reported_percentages']==['4.99%','9.99%'] and
          len(duration)==1 and duration[0]['data']['duration_raw']=='five' and duration[0]['data']['expiration_date'] is None and
          len(expiry)==1 and expiry[0]['data']['explicit_dates'][0]['date']=='2030-12-17',
          blocker_percentages=blocker[0]['data']['reported_percentages'] if blocker else [],agent_expiry=expiry[0]['data']['explicit_dates'] if expiry else [])
    notes=financing_rows('0001193125-24-064321','d749312d8k.htm');byconcept={}
    for r in notes:byconcept.setdefault(r['concept'],[]).append(r)
    rate=byconcept.get('conversion_rate',[]);cp=byconcept.get('conversion_price',[]);interest=byconcept.get('annual_interest_percent',[]);maturity=byconcept.get('maturity_date',[])
    check('MSTR_2024_convertible_rate_price_coupon_maturity',len(rate)==len(cp)==len(interest)==len(maturity)==1 and
          rate[0]['value']=='0.6677' and rate[0]['data']['principal_basis']['value']=='1000' and cp[0]['value']=='1497.68' and
          interest[0]['value']=='0.625' and maturity[0]['data']['explicit_dates'][0]['date']=='2030-03-15' and
          any(r['data']['posture']=='prohibited_or_restricted' for r in byconcept.get('redemption_or_repurchase_right',[])),
          observed=[{'concept':r['concept'],'value':r['value'],'unit':r['unit']} for r in notes])
    closed=financing_rows('0001104659-25-123289','tm2534000d1_ex99-2.htm',('financing_event',))
    priced=financing_rows('0001104659-25-123289','tm2534000d1_ex99-1.htm',('financing_event',))
    completed=[r for r in closed if r['concept']=='reported_completed']
    check('VMAR_completed_unit_offering_not_future_pricing_or_common_share_total',len(completed)==1 and
          any(q['quantity']=='32000000' and q['security_title']=='units' for q in completed[0]['data']['security_quantities']) and
          not any(r['concept']=='reported_completed' for r in priced),
          completed_rows=len(completed),pricing_document_completed_rows=sum(r['concept']=='reported_completed' for r in priced))
    return {'generated_at':utcnow(),'sample_checks_passed':all(c['passed'] for c in checks),'checks':checks,
            'coverage_claim':'bounded_real_source_samples_only','complete_market_history_confirmed':False,
            'remaining_scope_document':'docs/STATUS.md','status':store.status()}
