"""Strict structured SEC XML parsers. No float conversion or name-only joins.

Different reporting persons, accounts, securities and amendment rows stay
independent. Missing values remain NULL, and unsupported old formats are gaps.
"""
import re
from decimal import Decimal,localcontext
from lxml import etree
from .common import boolean,cik,date,number

VERSION="1"


def local(node):
    return etree.QName(node).localname if isinstance(node.tag,str) else ""


def load(body):
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b",body,re.I):
        raise ValueError("DTD/entity declarations are forbidden")
    # Pre-XML EDGAR submission containers can wrap a complete XML document
    # (including its declaration) in an SGML <XML> envelope. Only unwrap an
    # exact outer envelope; never recover malformed inner financial XML.
    wrapper=re.fullmatch(br'\s*<XML>\s*(.*?)\s*</XML>\s*',body,re.I|re.S)
    if wrapper:body=wrapper[1]
    parser=etree.XMLParser(resolve_entities=False,no_network=True,recover=False,huge_tree=False)
    return etree.fromstring(body,parser)


def nodes(root,name):
    return [e for e in root.iter() if local(e)==name] if root is not None else []


def first(root,name):
    return next((e for e in root.iter() if local(e)==name),None) if root is not None else None


def text(node):
    return "".join(node.itertext()).strip() if node is not None else None


def field(root,name):
    return text(first(root,name))


def direct(root,name):
    return next((e for e in root if local(e)==name),None)


def struct(node):
    """Preserve parsed form fields, including repetitions and attributes, not XML."""
    if len(node)==0:
        return text(node)
    out={}
    if node.attrib:out["@attributes"]=dict(node.attrib)
    for child in node:
        key=local(child)
        if not key:continue
        value=struct(child)
        out.setdefault(key,[]).append(value)
    return out


def result(parser,rows,issues=None,status=None):
    issues=issues or []
    return {"parser":parser,"version":VERSION,"observations":rows,"issues":issues,
            "status":status or ("review" if issues else "parsed" if rows else "unsupported")}


def issue(category,node=None,**kw):
    return dict(category=category,locator=node.getroottree().getpath(node) if node is not None else None,**kw)


def loc(node):return node.getroottree().getpath(node)


def _checked_number(root,name,issues):
    raw=field(root,name);n=number(raw)
    if raw and n is None and raw.lower()!="indefinite":issues.append(issue("INVALID_NUMBER",first(root,name),raw=raw))
    return n


def parse_144(body,filing=None):
    root=load(body);info=first(root,"formData");issues=[]
    if info is None or first(info,"issuerInfo") is None:
        return result("144",[],[issue("UNSUPPORTED_144_SCHEMA",root)])
    issuer=first(info,"issuerInfo");c=cik(field(issuer,"issuerCik"));rows=[]
    person=field(issuer,"nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold")
    if not c:issues.append(issue("MISSING_ISSUER_CIK",issuer))
    for i,n in enumerate(nodes(info,"securitiesInformation")):
        units=_checked_number(n,"noOfUnitsSold",issues)
        row={"kind":"proposed_sale","issuer_cik":c,"event_date":date(field(n,"approxSaleDate")),
             "value":units,"unit":"shares","locator":loc(n),
             "data":{"seller_name":person,"security_title":field(n,"securitiesClassTitle"),
                     "aggregate_market_value":_checked_number(n,"aggregateMarketValue",issues),
                     "outstanding_units":_checked_number(n,"noOfUnitsOutstanding",issues),
                     "exchange":field(n,"securitiesExchangeName"),"sale_status":"proposed_only",
                     "currency":None,"fields":struct(n)}}
        rows.append(row)
    for n in nodes(info,"securitiesSoldInPast3Months"):
        rows.append({"kind":"144_prior_sale","issuer_cik":c,"event_date":date(field(n,"saleDate")),
                     "value":_checked_number(n,"amountOfSecuritiesSold",issues),"unit":"shares","locator":loc(n),"data":struct(n)})
    rows.append({"kind":"144_notice","issuer_cik":c,"event_date":date(field(root,"noticeDate")),"locator":loc(issuer),
                 "data":{"issuer":struct(issuer),"notice_signature":struct(first(root,"noticeSignature")) if first(root,"noticeSignature") is not None else None,
                         "remarks":field(root,"remarks"),"not_execution":True}})
    return result("144",rows,issues)


def parse_d(body,filing=None):
    root=load(body);issues=[];issuer=first(root,"primaryIssuer");offering=first(root,"offeringData")
    if issuer is None or offering is None:return result("form_d",[],[issue("UNSUPPORTED_D_SCHEMA",root)])
    c=cik(field(issuer,"cik"));amounts=first(offering,"offeringSalesAmounts")
    if not c:issues.append(issue("MISSING_ISSUER_CIK",issuer))
    if amounts is None:return result("form_d",[],[issue("MISSING_OFFERING_AMOUNTS",offering)])
    values={name:_checked_number(amounts,name,issues) for name in ("totalOfferingAmount","totalAmountSold","totalRemaining")}
    row={"kind":"private_offering","issuer_cik":c,"event_date":date(field(offering,"dateOfFirstSale")),
         "value":values["totalAmountSold"],"unit":"USD","locator":loc(offering),
         "data":{"amounts":values,"amount_raw":struct(amounts),"issuer":struct(issuer),
                 "offering_fields":struct(offering),"related_persons":[struct(n) for n in nodes(root,"relatedPersonInfo")],
                 "amendment_is_new_capital":False,"valuation":None}}
    return result("form_d",[row],issues)


def parse_beneficial(body,filing=None):
    root=load(body);issues=[];issuer=first(root,"issuerInfo")
    c=cik(field(root,"issuerCik"));rows=[]
    people=nodes(root,"reportingPersonInfo")
    if not people:
        # Schema versions can use reportingPerson without Info; require the
        # exact aggregate field to avoid signature/name matches.
        people=[n for n in root.iter() if direct(n,"reportingPersonName") is not None
                and first(n,"reportingPersonBeneficiallyOwnedAggregateNumberOfShares") is not None]
    for n in people:
        fields={name:_checked_number(n,name,issues) for name in (
            "reportingPersonBeneficiallyOwnedAggregateNumberOfShares","soleVotingPower","sharedVotingPower",
            "soleDispositivePower","sharedDispositivePower","reportingPersonPercentOfClass","classPercent")}
        rows.append({"kind":"beneficial","issuer_cik":c,"owner_cik":cik(field(n,"reportingPersonCIK") or field(n,"reportingPersonCik")),
                     "event_date":date(field(root,"eventDateRequiresFilingThisStatement")),
                     "value":fields["reportingPersonBeneficiallyOwnedAggregateNumberOfShares"],"unit":"shares", "locator":loc(n),
                     "data":{"person_name":field(n,"reportingPersonName"),"reported_powers":fields,
                             "fields":struct(n),"do_not_sum_persons_or_powers":True}})
    # Item 4 purpose (13D) and 13G narratives remain structured item fields;
    # no activist label inferred merely from filing type or beneficial percentage.
    cover={}
    for n in root:
        name=local(n)
        if name in {"headerData","signatureBlock"}:continue
        if name in {"formData","formInformation"}:
            for child in n:
                if local(child) not in {"reportingPersonInfo","reportingPersons"}:cover[local(child)]=struct(child)
        else:cover[name]=struct(n)
    rows.append({"kind":"beneficial_disclosure","issuer_cik":c,"locator":loc(root),"data":cover})
    if not people:issues.append(issue("NO_STRUCTURED_REPORTING_PERSON",root))
    if not c:issues.append(issue("MISSING_ISSUER_CIK",root))
    from .identifiers import observed_identifier
    for n in nodes(root,'issuerCusipNumber'):
        rows.append(observed_identifier('CUSIP',text(n),c,loc(n),filing or {},field(root,'securitiesClassTitle')))
    parsed=result("beneficial",rows,issues);parsed['version']='2';return parsed


def parse_ownership(body,filing=None):
    root=load(body);issues=[];rows=[]
    if local(root)!="ownershipDocument":return result("ownership",[],[issue("UNSUPPORTED_OWNERSHIP_SCHEMA",root)])
    c=cik(field(first(root,"issuer"),"issuerCik"));owners=[]
    for n in nodes(root,"reportingOwner"):
        owner={"cik":cik(field(n,"rptOwnerCik")),"name":field(n,"rptOwnerName"),
               "is_officer":boolean(field(n,"isOfficer")),"is_director":boolean(field(n,"isDirector")),
               "is_ten_percent":boolean(field(n,"isTenPercentOwner")),"title":field(n,"officerTitle"),
               "relationship":struct(first(n,"reportingOwnerRelationship")) if first(n,"reportingOwnerRelationship") is not None else None}
        owners.append(owner)
        rows.append({"kind":"reporting_owner","issuer_cik":c,"owner_cik":owner["cik"],"locator":loc(n),"data":owner})
    footnotes={n.get("id"):text(n) for n in nodes(root,"footnote")}
    security_nodes=0
    for n in root.iter():
        name=local(n)
        legacy=name in {'nonDerivativeSecurity','derivativeSecurity'}
        if name not in {"nonDerivativeTransaction","nonDerivativeHolding","derivativeTransaction","derivativeHolding",'nonDerivativeSecurity','derivativeSecurity'}:continue
        security_nodes+=1
        if legacy and field(root,'documentType') not in {'3','3/A'}:
            issues.append(issue('LEGACY_SECURITY_NODE_OUTSIDE_FORM3',n))
            rows.append({'kind':'ownership_unresolved_security','issuer_cik':c,'locator':loc(n),'data':struct(n)});continue
        is_trade=name.endswith("Transaction")
        qty_name="transactionShares" if is_trade or name=='nonDerivativeSecurity' else "sharesOwnedFollowingTransaction"
        value=_checked_number(n,qty_name,issues)
        derivative=name.startswith('derivative')
        row={"kind":"insider_transaction" if is_trade else "insider_holding","issuer_cik":c,
             "event_date":date(field(n,"transactionDate")) if is_trade else date(field(root,"periodOfReport")),
             "value":value,"unit":"derivative_units" if derivative else "reported_security_units","locator":loc(n),
             "data":{"security_title":field(n,"securityTitle"),"derivative":derivative,
                     "price":_checked_number(n,"transactionPricePerShare",issues),"currency":None,
                     "exercise_price":_checked_number(n,'conversionOrExercisePrice',issues),
                     "underlying_security_title":field(n,'underlyingSecurityTitle'),
                     "underlying_security_shares":_checked_number(n,'underlyingSecurityShares',issues),
                     "underlying_security_value":_checked_number(n,'underlyingSecurityValue',issues),
                     "date_exercisable":date(field(n,'exerciseDate')),"expiration_date":date(field(n,'expirationDate')),
                     "deemed_execution_date":date(field(n,'deemedExecutionDate')),
                     "derivative_units_are_not_underlying_shares":derivative,
                     "quantity_basis":"legacy_Form3_transactionShares_is_reported_holding" if name=='nonDerivativeSecurity' else
                        "not_reported_in_legacy_schema" if legacy and value is None else "reported_transaction_units" if is_trade else "reported_post_balance",
                     "code":field(n,"transactionCode"),"acquired_disposed":field(n,"transactionAcquiredDisposedCode"),
                     "direct_indirect":field(n,"directOrIndirectOwnership"),"nature":field(n,"natureOfOwnership"),
                     "post_balance":_checked_number(n,"sharesOwnedFollowingTransaction",issues),
                     "owners":owners,"fields":struct(n),"footnotes":{x.get("id"):footnotes.get(x.get("id")) for x in nodes(n,"footnoteId")},
                     "original_submission_date":date(field(root,"dateOfOriginalSubmission")),"not_current_role":True}}
        rows.append(row)
    rows.append({"kind":"ownership_disclosure","issuer_cik":c,"event_date":date(field(root,"periodOfReport")),"locator":loc(root),
                 "data":{"owners":owners,"footnotes":footnotes,"no_securities_owned":boolean(field(root,"noSecuritiesOwned")),
                         "remarks":field(root,"remarks"),"document_type":field(root,"documentType"),
                         "schema_version":field(root,'schemaVersion'),"security_nodes":security_nodes}})
    if not security_nodes and boolean(field(root,'noSecuritiesOwned')) is not True:
        issues.append(issue('OWNERSHIP_NO_SECURITY_ROWS_OR_EXPLICIT_NONE',root))
    if security_nodes and boolean(field(root,'noSecuritiesOwned')) is True:
        issues.append(issue('OWNERSHIP_NONE_CONTRADICTS_SECURITY_ROWS',root))
    if not c:issues.append(issue("MISSING_ISSUER_CIK",root))
    parsed=result("ownership",rows,issues);parsed['version']='3';return parsed


def parse_npx(body,filing=None):
    root=load(body);issues=[];rows=[]
    tables=nodes(root,"proxyTable")
    for n in tables:
        details={"issuer_name":field(n,"issuerName"),"cusip":field(n,"cusip"),"isin":field(n,"isin"),
                 "description":field(n,"voteDescription"),"categories":[text(x) for x in nodes(n,"categoryType")],
                 "total_shares_voted":number(text(direct(n,'sharesVoted'))),
                 "shares_on_loan":number(text(direct(n,'sharesOnLoan'))),
                 "managers":[struct(x) for x in nodes(n,"voteManager")],"series":[struct(x) for x in nodes(n,"voteSeries")],
                 "issuer_identity_status":"unresolved_cusip_isin"}
        rows.append({'kind':'proxy_proposal','event_date':date(field(n,'meetingDate')),'locator':loc(n),
                     'data':dict(details,fields=struct(n))})
        votes=nodes(n,"voteRecord")
        if not votes:issues.append(issue("MISSING_VOTE_BREAKDOWN",n))
        parts=[number(field(v,'sharesVoted')) for v in votes]
        if None in parts:issues.append(issue('VOTE_SHARES_MISSING_OR_INVALID',n))
        elif votes and details['total_shares_voted'] is not None:
            with localcontext() as ctx:
                ctx.prec=max(100,sum(len(p) for p in parts)+20)
                if sum((Decimal(p) for p in parts),Decimal(0))!=Decimal(details['total_shares_voted']):
                    issues.append(issue('VOTE_BREAKDOWN_DOES_NOT_RECONCILE',n,declared_total=details['total_shares_voted'],parts=parts))
        for v in votes:
            rows.append({"kind":"proxy_vote","issuer_cik":None,"event_date":date(field(n,"meetingDate")),
                         "value":_checked_number(v,"sharesVoted",issues),"unit":"shares","locator":loc(v),
                         "data":dict(details,how_voted=field(v,"howVoted"),management_recommendation=field(v,"managementRecommendation"),
                                     vote_fields=struct(v))})
    if not tables:
        # N-PX cover and proxy voting information table are separate documents.
        cover=first(root,'coverPage')
        if cover is None:return result('npx',[],[issue('UNSUPPORTED_NPX_SCHEMA',root)],'unsupported')
        typ=field(cover,'reportType');notice=bool(typ and 'NOTICE' in typ.upper())
        filer=cik(field(first(first(root,'headerData'),'filer'),'cik'))
        data={'filer_cik':filer,'registrant_type':field(root,'registrantType'),'report_type':typ,
              'notice_only':notice,'notice_explanation':field(cover,'noticeExplanation'),
              'file_number':field(cover,'fileNumber'),'period_of_report':date(field(root,'periodOfReport')),
              'reporting_person':struct(first(cover,'reportingPerson')) if first(cover,'reportingPerson') is not None else None,
              'cover_fields':struct(cover),'summary_fields':struct(first(root,'summaryPage')) if first(root,'summaryPage') is not None else None,
              'series':[{'series_id':field(n,'idOfSeries'),'name':field(n,'nameOfSeries'),'lei':field(n,'leiOfSeries')} for n in nodes(root,'seriesReports')],
              'included_managers':[{'serial_no':field(n,'serialNo'),'form13f_file_number':field(n,'form13FFileNumber'),
                 'name':field(n,'name'),'cik':cik(field(n,'cik')),'fields':struct(n)} for n in nodes(first(root,'summaryPage'),'investmentManagers')],
              'filer_cik_is_not_voted_issuer':True}
        rows.append({'kind':'npx_cover','owner_cik':filer,'period_end':data['period_of_report'],'locator':loc(cover),'data':data})
        if not notice and not (filing or {}).get('npx_information_table_present'):issues.append(issue('NPX_COVER_REQUIRES_INFORMATION_TABLE',cover))
        if notice and (filing or {}).get('npx_information_table_present'):issues.append(issue('NPX_NOTICE_CONTRADICTS_INFORMATION_TABLE',cover))
    parsed=result("npx",rows,issues);parsed['version']='4';return parsed


PARSERS={"144":parse_144,"D":parse_d,"SCHEDULE 13D":parse_beneficial,"SCHEDULE 13G":parse_beneficial,
         "SC 13D":parse_beneficial,"SC 13G":parse_beneficial,"3":parse_ownership,"4":parse_ownership,
         "5":parse_ownership,"N-PX":parse_npx,"N-PX CTR":parse_npx}


def parse(body,filing):
    form=re.sub(r"/A$","",filing["form"].upper())
    if form not in PARSERS:raise ValueError("Unsupported XML form "+form)
    try:
        return PARSERS[form](body,filing)
    except (etree.XMLSyntaxError,ValueError) as exc:
        name={'144':'144','D':'form_d','3':'ownership','4':'ownership','5':'ownership',
              'SC 13D':'beneficial','SC 13G':'beneficial','SCHEDULE 13D':'beneficial','SCHEDULE 13G':'beneficial'}.get(form,'npx')
        parsed=result(name,[],[{"category":"UNSUPPORTED_OR_INVALID_XML","error":str(exc)}],status="unsupported")
        parsed['version']='invalid_xml_v2';return parsed
