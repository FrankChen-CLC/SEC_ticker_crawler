"""Inline XBRL facts, risk metadata, and reviewable narrative evidence.

Reported facts retain context/entity/unit/dimensions/scale/decimals. No inferred
sum of overlapping segments, no stale FX conversion, no restatement claim from
two different values alone. Narrative matches stay candidates, never executions.
"""
import re
from lxml import etree
from .common import cik,date,number
from .xmlparse import result
from .transforms import english_cardinal,format_namespace,known_format

RISK_ITEMS={"1.01":"material_agreement","1.02":"agreement_termination","1.03":"bankruptcy",
 "1.05":"cybersecurity_incident","2.01":"acquisition_completed","2.02":"earnings_release",
 "2.03":"financial_obligation","2.04":"debt_acceleration_trigger","2.05":"restructuring",
 "2.06":"impairment","3.01":"listing_compliance_notice","3.02":"unregistered_equity_sale",
 "3.03":"security_holder_rights_change","4.01":"auditor_change","4.02":"non_reliance",
 "5.01":"control_change","5.02":"officer_director_change","5.03":"charter_change",
 "5.07":"shareholder_vote","5.08":"shareholder_nomination"}
FINANCING=re.compile(r"\b(at.the.market|convertible (?:senior )?notes?|warrants?|public offering|registered direct|private placement|shelf registration|equity distribution|selling stockholders?|selling shareholders?)\b",re.I)
RISK_TERMS=re.compile(r"\b(material weakness|going concern|covenant|restatement|default|cybersecurity incident|delist|liquidity)\b",re.I)
AMOUNT=re.compile(r"(?P<currency>US\$|CAD\$|AUD\$|USD|EUR|GBP|CAD|AUD|HK\$|RMB|CNY|\$|€|£)\s*(?P<value>\d[\d,]*(?:\.\d+)?)\s*(?P<magnitude>billion|million|thousand)?\b",re.I)
COVER_FIELDS={'EntityRegistrantName','EntityCentralIndexKey','DocumentType','DocumentPeriodEndDate',
 'DocumentFiscalYearFocus','DocumentFiscalPeriodFocus','EntityReportingCurrencyISOCode','DocumentCurrencyISOCode',
 'EntityShellCompany','EntityEmergingGrowthCompany','EntitySmallBusiness','EntityFilerCategory',
 'TradingSymbol','SecurityExchangeName','AmendmentFlag','AmendmentDescription','AuditorName','AuditorFirmId','AuditorLocation'}


def lname(node):
    return node.tag.split("}")[-1].split(":")[-1].lower() if isinstance(node.tag,str) else ""


def attr(node,key):
    return next((v for k,v in node.attrib.items() if k.split("}")[-1].split(":")[-1].lower()==key.lower()),None)


def _text(node,exclude=False):
    parts=[]
    def walk(n):
        if exclude and lname(n)=="exclude":return
        if n.text:parts.append(n.text)
        for child in n:
            walk(child)
            if child.tail:parts.append(child.tail)
    walk(node)
    return "".join(parts).strip()


def _children(node,name):return [e for e in node.iter() if lname(e)==name]
def _one(node,name):return next((e for e in node.iter() if lname(e)==name),None)
def _field(node,name):
    n=_one(node,name)
    return _text(n) if n is not None else None


def _html(body):
    # HTML may have a harmless DOCTYPE; entity declarations and network loading
    # are forbidden. lxml HTML parser doesn't expand arbitrary XML entities.
    if re.search(br"<!\s*ENTITY\b",body,re.I):raise ValueError("Entity declarations forbidden")
    return etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True))


def parse_ix(body,filing):
    root=_html(body);issues=[];contexts={};units={};rows=[]
    def expanded(node,value):
        namespace=format_namespace(node,value)
        return '{'+namespace+'}'+value.split(':')[-1] if namespace and value else None
    for n in _children(root,"context"):
        dims=[];dimension_issues=[];seen_dimensions=set()
        for x in n.iter():
            if lname(x) in {"explicitmember","typedmember"}:
                axis=attr(x,'dimension');member=_text(x);typed=lname(x)=='typedmember'
                parent=next((a for a in x.iterancestors() if lname(a) in {'segment','scenario'}),None)
                item={'axis':axis,'member':member,'typed':typed,'axis_expanded':expanded(x,axis),
                  'member_expanded':None if typed else expanded(x,member),'container':lname(parent) if parent is not None else None,
                  'container_namespace':format_namespace(parent,parent.tag) if parent is not None else None,
                  'dimension_namespace':format_namespace(x,x.tag),'locator':x.getroottree().getpath(x)}
                if item['axis_expanded'] is None or not typed and item['member_expanded'] is None:dimension_issues.append('DIMENSION_QNAME_UNRESOLVED')
                if item['container_namespace']!='http://www.xbrl.org/2003/instance' or item['dimension_namespace']!='http://xbrl.org/2006/xbrldi':dimension_issues.append('DIMENSION_CONTEXT_NAMESPACE_UNRESOLVED')
                if item['axis_expanded'] in seen_dimensions and item['axis_expanded']:dimension_issues.append('REPEATED_DIMENSION_IN_CONTEXT')
                if item['axis_expanded']:seen_dimensions.add(item['axis_expanded'])
                if typed:
                    def typed_tree(t):return {'tag_as_parsed':t.tag,'namespace':format_namespace(t,t.tag),'attributes':dict(t.attrib),
                      'text':t.text,'children':[typed_tree(c) for c in t if isinstance(c.tag,str)]}
                    item['typed_content']=[typed_tree(c) for c in x if isinstance(c.tag,str)]
                    item['typed_content_validation']='pending_html_tag_case_not_preserved'
                dims.append(item)
        identifier=_one(n,"identifier")
        ident=_text(identifier) if identifier is not None else None
        scheme=attr(identifier,"scheme") if identifier is not None else None
        ctx={"issuer_cik":cik(ident) if scheme and scheme.rstrip('/').lower()=="http://www.sec.gov/cik" else None,"entity_identifier":ident,
             "identifier_scheme":attr(identifier,"scheme") if identifier is not None else None,
             "start":date(_field(n,"startdate")),"end":date(_field(n,"enddate") or _field(n,"instant")),"dimensions":dims,
             'dimension_issues':sorted(set(dimension_issues)),
             'non_dimensional_containers':sorted({lname(c) for c in n.iter() if lname(c) in {'segment','scenario'} and ((c.text or '').strip() or any(lname(v) not in {'explicitmember','typedmember'} for v in c if isinstance(v.tag,str)))}),
             'non_dimensional_content':any((c.text or '').strip() or any(lname(v) not in {'explicitmember','typedmember'} for v in c if isinstance(v.tag,str)) for c in n.iter() if lname(c) in {'segment','scenario'})}
        key=attr(n,"id")
        if key in contexts and contexts[key]!=ctx:
            issues.append({"category":"CONFLICTING_CONTEXT_ID","locator":key})
            contexts[key]['dimension_issues']=sorted(set(contexts[key].get('dimension_issues',[])+['CONFLICTING_CONTEXT_ID']))
        else:contexts[key]=ctx
    for n in _children(root,"unit"):
        key=attr(n,"id");divide=_one(n,"divide")
        if divide is None:unit={"measures":[_text(x) for x in _children(n,"measure")]}
        else:
            num=_one(n,"unitnumerator");den=_one(n,"unitdenominator")
            unit={"numerator":[_text(x) for x in _children(num,"measure")] if num is not None else [],
                  "denominator":[_text(x) for x in _children(den,"measure")] if den is not None else []}
        if key in units and units[key]!=unit:issues.append({"category":"CONFLICTING_UNIT_ID","locator":key})
        else:units[key]=unit
    for n in root.iter():
        if lname(n)=='nonnumeric' and (attr(n,'name') or '').split(':')[-1] in COVER_FIELDS:
            name=attr(n,'name');ctxid=attr(n,'contextref');ctx=contexts.get(ctxid,{})
            path=n.getroottree().getpath(n)
            rows.append({'kind':'filing_metadata','issuer_cik':ctx.get('issuer_cik'),'concept':name,'locator':path,
                         'quality':'reported','data':{'reported_text':_text(n,exclude=True),'context_id':ctxid,
                           'concept_namespace':format_namespace(n,name),'continued_at':attr(n,'continuedat')}})
            if attr(n,'continuedat'):issues.append({'category':'COVER_CONTINUATION_REQUIRES_RESOLUTION','locator':path})
            continue
        if lname(n) not in {"nonfraction","fraction"}:continue
        # Avoid ordinary HTML elements without XBRL identity.
        name=attr(n,"name");ctxid=attr(n,"contextref")
        if not name or not ctxid:continue
        path=n.getroottree().getpath(n);ctx=contexts.get(ctxid)
        if ctx is None:
            issues.append({"category":"MISSING_CONTEXT","locator":path,"context":ctxid});continue
        if lname(n)=="fraction":
            issues.append({"category":"UNSUPPORTED_IX_FRACTION","locator":path});continue
        raw=_text(n,exclude=True);fmt=(attr(n,"format") or "").split(":")[-1].lower()
        nil=attr(n,"nil") in ("true","1")
        def unsupported(category,**details):
            # Keep the minimal structured failed field and its full context so
            # new transforms can be developed without fetching the whole filing.
            issues.append(dict(category=category,locator=path,raw=raw,concept=name,context_id=ctxid,**details))
            rows.append({'kind':'financial_fact_unparsed','issuer_cik':ctx['issuer_cik'],'concept':name,
                         'period_start':ctx['start'],'period_end':ctx['end'],'unit':attr(n,'unitref'),
                         'dimensions':{'members':ctx['dimensions']},'locator':path,'quality':'unparsed',
                         'data':{'raw':raw,'format':attr(n,'format'),'format_namespace':format_namespace(n,attr(n,'format')),
                                 'context':ctx,'context_id':ctxid,'resolved_unit':units.get(attr(n,'unitref')),
                                 'scale':attr(n,'scale'),'sign':attr(n,'sign'),'decimals':attr(n,'decimals')}})
        if fmt and not nil and not known_format(format_namespace(n,attr(n,'format')),fmt):
            unsupported('UNSUPPORTED_IX_TRANSFORM_NAMESPACE',format=fmt);continue
        normalized=re.sub(r"\s+","",raw)
        if nil:normalized=''
        elif fmt=='numwordsen':
            normalized=english_cardinal(raw)
            if normalized is None:
                unsupported('UNSUPPORTED_ENGLISH_CARDINAL',format=fmt);continue
        elif fmt in {"numcommadecimal","num-comma-decimal"}:
            normalized=normalized.replace(".","").replace(",",".")
        elif fmt=="fixed-zero":normalized="0"
        elif fmt in {"numdash","num-dash","zerodash","zero-dash"} and normalized in {"-","—","–","﹣"}:normalized="0"
        elif fmt not in {"","numdotdecimal","num-dot-decimal","numdotdecimalin","num-dot-decimal-in"}:
            unsupported('UNSUPPORTED_IX_TRANSFORM',format=fmt);continue
        value=None if nil else number(normalized,attr(n,"scale") or 0,attr(n,"sign"))
        if not nil and value is None:
            unsupported('INVALID_IX_NUMBER');continue
        unitid=attr(n,"unitref");u=units.get(unitid)
        if u is None:issues.append({"category":"MISSING_UNIT","locator":path,"unit":unitid})
        rows.append({"kind":"financial_fact","issuer_cik":ctx["issuer_cik"],"period_start":ctx["start"],"period_end":ctx["end"],
                     "concept":name,"value":value,"unit":unitid,"dimensions":{"members":ctx["dimensions"]},"locator":path,
                     "data":{"context_id":ctxid,"context":ctx,"unit":u,"reported_text":raw,
                             'concept_expanded':expanded(n,name),
                             "scale":attr(n,"scale"),"decimals":attr(n,"decimals"),"format":attr(n,"format"),"nil":nil}})
    if not rows and not issues:issues.append({"category":"NO_INLINE_NUMERIC_FACTS"})
    parsed=result("inline_xbrl",rows,issues);parsed['version']='5'
    return parsed


def paragraphs(body):
    root=_html(body)
    for n in root.xpath("//script|//style"):
        n.getparent().remove(n)
    # Deepest semantic blocks avoid returning nested table/body duplicates.
    blocks=root.xpath("//p[not(.//p)]|//tr[not(.//tr)]|//div[not(.//div or .//p or .//table)]")
    if not blocks:blocks=[root]
    out=[]
    for n in blocks:
        t=" ".join(_text(n).split())
        if t:out.append((n.getroottree().getpath(n),t))
    return out


def parse_narrative(body,filing,document_type=None):
    form=filing["form"].upper();base=re.sub(r"/A$","",form);rows=[];issues=[]
    blocks=paragraphs(body)
    if base.startswith("NT "):
        rows.append({"kind":"risk_event","event_date":filing.get("filing_date"),"concept":"late_filing_notice",
                     "quality":"form_metadata","locator":"filing/form","data":{"form":form,"delayed_report":base[3:]}})
    if base in {"25","25-NSE","15-12B","15-12G","15-15D"}:
        rows.append({"kind":"risk_event","event_date":filing.get("filing_date"),"concept":"listing_or_registration_change",
                     "quality":"form_metadata","locator":"filing/form","data":{"form":form,"does_not_alone_prove_trading_ended":True}})
    if base=="8-K" and (document_type is None or document_type.upper().removesuffix('/A')=='8-K'):
        items={s.strip() for s in (filing.get("items") or "").split(",") if s.strip()}
        if not items:
            # Restrict fallback to explicit headings, not arbitrary prose refs.
            for path,t in blocks:
                match=re.match(r"^Item\s+(\d\.\d{2})(?:\s|[.:-]|$)",t,re.I)
                if match:items.add(match.group(1))
        for item in sorted(items):
            if item in RISK_ITEMS:
                rows.append({"kind":"risk_event","concept":RISK_ITEMS[item],"event_date":filing.get("filing_date"),
                             "quality":"item_metadata","locator":"filing/items/"+item,"data":{"item":item,"amendment":form.endswith("/A"),"event_date_is_filing_date":True}})
        if not items:issues.append({"category":"NO_8K_ITEMS_RESOLVED"})
    for path,t in blocks:
        if base in {"UPLOAD","CORRESP","LETTER"}:
            question=re.match(r"^(\d{1,3})[.)]\s",t)
            if question or RISK_TERMS.search(t):
                rows.append({"kind":"correspondence","locator":path,"quote":t[:1200],"quality":"reported_excerpt",
                             "data":{"direction":"sec_to_filer" if base=="UPLOAD" else "filer_to_sec" if base=="CORRESP" else "unknown",
                                     "question_number":question.group(1) if question else None,"excerpt_complete":len(t)<=1200,
                                     "thread_status":"unlinked","referenced_accessions":re.findall(r"\d{10}-\d{2}-\d{6}",t)}})
        m=FINANCING.search(t)
        if m:
            amounts=[]
            for a in AMOUNT.finditer(t):
                curr=a.group("currency").upper();currency={"US$":"USD","CAD$":"CAD","AUD$":"AUD","HK$":"HKD","€":"EUR","£":"GBP","RMB":"CNY"}.get(curr,curr)
                if currency=="$":currency=None
                amounts.append({"value":number(a.group("value"),{"billion":9,"million":6,"thousand":3}.get((a.group("magnitude") or "").lower(),0)),
                                "currency":currency,"start":a.start(),"end":a.end(),"raw":a.group()})
            rows.append({"kind":"offering","locator":path,"quote":t[:1600],"quality":"candidate_only",
                         "data":{"instrument_term":m.group(),"amount_mentions":amounts,"stage":"unresolved",
                                 "not_issuance_or_dilution_total":True,"excerpt_complete":len(t)<=1600,"form":form}})
        r=RISK_TERMS.search(t)
        if r:
            rows.append({"kind":"risk_clue","concept":r.group().lower(),"locator":path,"quote":t[:1200],"quality":"candidate_only",
                         "data":{"form":form,"negation_not_resolved":True,"event_not_confirmed":True}})
    if base in {"UPLOAD","CORRESP","LETTER"}:
        rows.append({"kind":"correspondence_cover","locator":"filing/form","quality":"form_metadata",
                     "data":{"form":form,"paragraphs":len(blocks),"thread_status":"unlinked","disclosure_is_delayed":True}})
    if base=="6-K":
        rows.append({"kind":"foreign_current_report","locator":"filing/form","quality":"form_metadata",
                     "data":{"requires_attachments_for_financials":True,"no_us_8k_item_assumption":True}})
    parsed=result("narrative",rows,issues);parsed['version']='3';return parsed
