"""Dispatch a single original document or SGML submission into structured rows."""
import re
import subprocess
from urllib.parse import urljoin
from .common import base_form,cik,digest
from .filingparse import parse_ix,parse_narrative
from .xmlparse import PARSERS,parse as parse_xml,result
from .financing import parse_financing
from .submission_identity import inspect as inspect_identity
from .financial_tables import parse_tables
from .legacy_beneficial import parse_cover
from .beneficial_actions import parse_actions
from .correspondence import parse_letter
from .pdftext import decode_submission_payload,extract as extract_pdf
from .textblocks import blocks as text_blocks
from .legacy_ownership import parse_legacy as parse_legacy_ownership
from .financing_details import parse_details as parse_financing_details
from .taxonomy import parse as parse_taxonomy
from .schema_components import parse as parse_schema_components
from .transactions import parse as parse_transactions
from .contracts import parse as parse_contracts
from .depositary import parse as parse_depositary,ADR_FORMS
from .subsidiaries import parse as parse_subsidiaries
from .repurchases import parse as parse_repurchases
from .trading_plans import parse as parse_trading_plans

TAXONOMY_TYPES=('EX-101.SCH','EX-101.CAL','EX-101.DEF','EX-101.LAB','EX-101.PRE','EX-101.REF')


def documents(body):
    matches=list(re.finditer(br"<DOCUMENT>\s*",body,re.I))
    if not matches:return
    for i,m in enumerate(matches):
        end=re.search(br"</DOCUMENT>",body[m.end():],re.I)
        if end is None:raise ValueError("Truncated SGML document")
        chunk=body[m.end():m.end()+end.start()]
        textmatch=re.search(br"<TEXT>\s*",chunk,re.I)
        if not textmatch:continue
        header=chunk[:textmatch.start()]
        fields={k.decode().lower():v.decode("utf-8","replace").strip() for k,v in re.findall(br"<(TYPE|SEQUENCE|FILENAME|DESCRIPTION)>([^\r\n<]*)",header,re.I)}
        content=chunk[textmatch.end():]
        content=re.sub(br"\s*</TEXT>\s*$",b"",content,flags=re.I)
        yield i,fields,content


def _parse_document(body,filing,document_type=None,verified_issuer=None,issuer_name=None,identity_basis=None,allow_ocr=False,source_uri=None):
    form=base_form(filing["form"]);typ=document_type or filing["form"]
    if typ.upper().startswith(TAXONOMY_TYPES):
        out=[parse_taxonomy(body,filing,verified_issuer,source_uri)]
        if typ.upper().startswith('EX-101.SCH'):out.append(parse_schema_components(body,source_uri))
        return out
    if body.startswith(b"%PDF"):
        try:
            extracted=extract_pdf(body,allow_ocr=allow_ocr)
            pdf_result=result('pdf_extraction',[{'kind':'pdf_page','locator':'pdf/page['+str(p['page'])+']','quality':p['method'],'data':p} for p in extracted['pages']],extracted['issues'])
            if form in {'UPLOAD','CORRESP','LETTER'}:
                return [pdf_result,parse_letter(body,filing,verified_issuer,extracted['blocks'],
                   ocr=any(p['method']=='ocr_review_required' for p in extracted['pages']),incomplete_pdf=not extracted['text_complete'])]
            return [pdf_result,result('pdf_semantics',[],[{'category':'PDF_SEMANTIC_FORM_PARSER_PENDING','form':form}],'unsupported')]
        except (RuntimeError,ValueError,TimeoutError,OSError,subprocess.SubprocessError) as exc:
            return [result('pdf_extraction',[],[{'category':'PDF_EXTRACTION_FAILED','error':str(exc)}],'unsupported')]
    stripped=body.lstrip()
    if form in {'SC 13D','SC 13G','SCHEDULE 13D','SCHEDULE 13G'} and typ.upper().startswith('EX-') and not (
       re.search(br'NAMES?\s+OF\s+REPORTING\s+PERSON',body,re.I) and re.search(br'AGGREGATE\s+AMOUNT\s+BENEFICIALLY',body,re.I)):
        evidence=[]
        for path,text_value in text_blocks(body):
            if re.search(r'joint filing|power of attorney|voting agreement|shareholders? agreement|registration rights|investor rights|proxy agreement',text_value,re.I):
                evidence.append({'kind':'beneficial_attachment','issuer_cik':cik(verified_issuer),'locator':path,'quote':text_value[:2500],
                  'quality':'reported_excerpt','data':{'document_type':typ,'excerpt_complete':len(text_value)<=2500,
                   'issuer_basis':'filing_context_not_independent_party_identity','legal_effect_not_inferred':True}})
        return [result('beneficial_attachment',evidence,status='parsed')]
    if form in PARSERS and (stripped.startswith(b"<?xml") or (b"<html" not in stripped[:1000].lower() and stripped.startswith(b"<") and
       not re.search(br'<(?:TABLE|PRE|BODY|!DOCTYPE)\b',stripped[:2000],re.I))):
        parsed=parse_xml(body,filing)
        actual={r.get('issuer_cik') for r in parsed['observations'] if r.get('issuer_cik')}
        if verified_issuer and actual-{cik(verified_issuer)}:
            parsed['issues'].append({'category':'XML_ISSUER_CONTRADICTS_VERIFIED_CONTEXT','issuer_ciks':sorted(actual),'context_cik':cik(verified_issuer)});parsed['status']='review'
        out=[parsed]
        if '13D' in form:out.append(parse_actions(body,filing,next(iter(actual)) if len(actual)==1 else None))
        return out
    results=[]
    if form in {'3','4','5'}:
        if typ.upper().startswith('EX-'):
            return [result('ownership_attachment',[{'kind':'ownership_attachment','issuer_cik':cik(verified_issuer),
                     'locator':'document/supporting_attachment','data':{'document_type':typ,'not_a_separate_transaction_table':True}}])]
        return [parse_legacy_ownership(body,filing,verified_issuer)]
    if form in {'SC 13D','SC 13G','SCHEDULE 13D','SCHEDULE 13G'}:
        results.append(parse_cover(body,filing,verified_issuer))
        if '13D' in form:results.append(parse_actions(body,filing,verified_issuer))
        return results
    if form in {'UPLOAD','CORRESP','LETTER'}:return [parse_letter(body,filing,verified_issuer)]
    identity_basis=identity_basis or ('caller_verified' if verified_issuer else 'unresolved')
    # Attachments may contain financial XBRL regardless of the parent form.
    if re.search(br"<(?:\w+:)?(?:nonFraction|nonNumeric)\b",body,re.I):
        inline=parse_ix(body,filing);results.append(inline)
        if not verified_issuer:
            cover={cik(r['data']['reported_text']) for r in inline['observations']
                   if r['kind']=='filing_metadata' and r['concept'].split(':')[-1]=='EntityCentralIndexKey'
                   and cik(r['data']['reported_text'])==r.get('issuer_cik')
                   and (r['data'].get('concept_namespace') or '').startswith('http://xbrl.sec.gov/dei/')}
            cover.discard(None)
            if len(cover)==1:
                verified_issuer=next(iter(cover));identity_basis='dei_cover_matching_entity_context'
    narrative=parse_narrative(body,filing,typ)
    for row in narrative["observations"]:
        row["issuer_cik"]=cik(verified_issuer)
        if verified_issuer:row.setdefault("data",{})["issuer_basis"]=identity_basis
    results.append(narrative)
    financing=parse_financing(body,filing,verified_issuer,issuer_name)
    for row in financing['observations']:row['data']['issuer_identity']=identity_basis
    results.append(financing)
    details=parse_financing_details(body,filing,verified_issuer,issuer_name)
    for row in details['observations']:row['data']['issuer_identity']=identity_basis
    if details['observations'] or details['issues']:results.append(details)
    transactions=parse_transactions(body,filing,verified_issuer,typ)
    for row in transactions['observations']:row['data']['issuer_identity']=identity_basis
    # Empty parsed results also retire an earlier parser's false positive.
    results.append(transactions)
    if form in {'6-K','20-F','40-F','10-K','10-Q','10-K405','10-KSB','10-QSB','8-K'}:
        tables=parse_tables(body,filing,verified_issuer)
        if tables['observations'] or tables['issues']:results.append(tables)
    if form in PARSERS:
        results.append(result("legacy_"+form,[],[{"category":"LEGACY_STRUCTURED_FORM_REQUIRES_PARSER","document_type":typ}],"unsupported"))
    return results


def parse_document(body,filing,document_type=None,verified_issuer=None,issuer_name=None,identity_basis=None,allow_ocr=False,source_uri=None):
    out=_parse_document(body,filing,document_type,verified_issuer,issuer_name,identity_basis,allow_ocr,source_uri)
    if (document_type or '').upper().startswith(TAXONOMY_TYPES):return out
    # Run for supporting ownership/beneficial exhibits too, which have dedicated
    # early-return routes. Empty results can retire an older parser's mistakes.
    contracts=parse_contracts(body,filing,verified_issuer,source_uri)
    for row in contracts['observations']:
        row['data']['document_type']=document_type or filing['form']
        row['data']['issuer_identity']=identity_basis or ('caller_verified' if verified_issuer else 'unresolved')
    depositary=parse_depositary(body,filing,verified_issuer)
    for row in depositary['observations']:
        row['data']['issuer_identity']=identity_basis or ('caller_verified' if verified_issuer else 'unresolved')
        row['data']['filing_filed_by_parties']=filing.get('_verified_filed_by_parties',[])
        row['data']['filed_by_role_is_not_issuer_identity']=True
    subsidiaries=parse_subsidiaries(body,filing,verified_issuer,document_type)
    for row in subsidiaries['observations']:
        row['data']['issuer_identity']=identity_basis or ('caller_verified' if verified_issuer else 'unresolved')
    repurchases=parse_repurchases(body,filing,verified_issuer)
    for row in repurchases['observations']:
        row['data']['issuer_identity']=identity_basis or ('caller_verified' if verified_issuer else 'unresolved')
    trading_plans=parse_trading_plans(body,filing,verified_issuer)
    for row in trading_plans['observations']:
        row['data']['filing_context_identity']=identity_basis or ('caller_verified' if verified_issuer else 'unresolved')
    return out+[contracts,depositary,subsidiaries,repurchases,trading_plans]


def ingest_document(store,body,uri,filing,verified_issuer=None,document_type=None,allow_ocr=False):
    header_result=None
    identity_basis='caller_verified' if verified_issuer else 'unresolved'
    if re.search(br'<SEC-HEADER>',body,re.I):
        header_issuer,header_result=inspect_identity(body,filing)
        if header_issuer and verified_issuer and header_issuer!=cik(verified_issuer):
            raise ValueError('Verified issuer conflicts with SEC registrant header')
        if header_issuer:verified_issuer=header_issuer;identity_basis=header_result.get('issuer_identity_basis') or 'SEC_header_registrant'
        if base_form(filing['form']) in ADR_FORMS:
            filed_by=[{'cik':r['data']['cik'],'names':r['data']['names'],'role':'FILED BY','identity_basis':'SEC_header_filed_by'}
                      for r in header_result['observations'] if r['kind']=='submission_party' and r['data']['role']=='FILED BY']
            filing=dict(filing,_verified_filed_by_parties=filed_by)
        if base_form(filing['form']) in {'3','4','5'}:
            reporters=[{'cik':r['data']['cik'],'names':r['data']['names'],'identity_basis':'SEC_header_reporting_owner'}
                       for r in header_result['observations'] if r['kind']=='submission_party' and r['data']['role']=='REPORTING-OWNER']
            filing=dict(filing,_verified_reporting_owners=reporters)
        timing=next((r['data'] for r in header_result['observations'] if r['kind']=='submission_timing'),{})
        if not filing.get('filing_date') and timing.get('filed_as_of_date'):filing=dict(filing,filing_date=timing['filed_as_of_date'])
        if timing.get('public_release_date'):
            filing=dict(filing,public_release_date=timing['public_release_date'],public_release_basis=timing['public_release_basis'])
    entity=store.db.execute('SELECT name FROM entities WHERE cik=?',(cik(verified_issuer),)).fetchone() if verified_issuer else None
    issuer_name=entity[0] if entity else None
    if header_result and verified_issuer:
        reported_names={name for r in header_result['observations'] if r['kind']=='submission_party'
                        and r['data']['cik']==cik(verified_issuer) and r['data']['role'] in {'FILER','SUBJECT COMPANY','ISSUER','FILED FOR'}
                        for name in r['data']['names']}
        # The current entity snapshot can have a different legal name after a
        # historical rename; prefer this filing's explicit registrant name.
        if reported_names:issuer_name=next(iter(reported_names)) if len(reported_names)==1 else None
    pieces=list(documents(body) or [])
    if 'N-PX' in filing['form'].upper() and pieces:
        filing=dict(filing,npx_information_table_present=any(re.search(br'<(?:\w+:)?proxyVoteTable\b',content,re.I) for _,_,content in pieces))
    elif 'N-PX' in filing['form'].upper():
        companion=store.db.execute("""SELECT 1 FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
          WHERE s.accession=? AND o.kind='proxy_vote' LIMIT 1""",(filing['accession'],)).fetchone()
        filing=dict(filing,npx_information_table_present=bool(companion))
    output=[]
    if header_result:output.append(store.ingest(body,uri,filing,header_result))
    if not pieces:
        for parsed in parse_document(body,filing,document_type,verified_issuer,issuer_name,identity_basis,allow_ocr,uri):
            output.append(store.ingest(body,uri,filing,parsed))
        return output
    submission_sha=digest(body)
    inventory=[];inventory_issues=[]
    expected=re.search(br'PUBLIC DOCUMENT COUNT:\s*(\d+)',body[:body.upper().find(b'</SEC-HEADER>')+13] if b'</SEC-HEADER>' in body.upper() else b'',re.I)
    if expected and int(expected.group(1))!=len(pieces):
        inventory_issues.append({'category':'SUBMISSION_DOCUMENT_COUNT_MISMATCH','expected':int(expected.group(1)),'observed':len(pieces)})
    for i,fields,content in pieces:
        filename=fields.get('filename','');typ=fields.get('type','').upper()
        mode='text_parser_dispatch'
        if filename.lower().endswith(('.jpg','.jpeg','.gif','.png')) or typ=='GRAPHIC':mode='unexamined_graphic'
        elif filename.lower().endswith(('.xlsx','.zip')):mode='unsupported_binary'
        elif typ.startswith(TAXONOMY_TYPES):mode='taxonomy_structure_parser'
        inventory.append({'kind':'document_inventory','issuer_cik':None,'locator':'submission/document['+str(i)+']',
                          'quality':'inventory_only','data':dict(fields,bytes=len(content),payload_sha256=digest(content),
                             hash_scope='submission_document_payload',processing=mode,issuer_context=verified_issuer)})
        if mode not in {'text_parser_dispatch','taxonomy_structure_parser'}:
            inventory_issues.append({'category':'DOCUMENT_NOT_STRUCTURALLY_PARSED','document_index':i,'type':typ,'processing':mode})
    inventory_result=result('submission_inventory',inventory,inventory_issues);inventory_result['version']='2'
    output.append(store.ingest(body,uri,filing,inventory_result))
    for i,fields,content in pieces:
        typ=fields.get("type","").upper()
        filename=fields.get("filename","")
        if typ=='GRAPHIC' or filename.lower().endswith((".jpg",".jpeg",".gif",".png",".xlsx",".zip")):continue
        child_uri=uri+"#document={}&filename={}".format(i,filename)
        try:decoded,encoding=decode_submission_payload(content) if filename.lower().endswith('.pdf') else (content,None)
        except ValueError as exc:
            output.append(store.ingest(content,child_uri,filing,result('payload_decode',[],[{'category':'SUBMISSION_PAYLOAD_DECODE_FAILED','error':str(exc)}],'unsupported')));continue
        if filename.lower().endswith('.pdf') and not decoded.startswith(b'%PDF'):
            output.append(store.ingest(content,child_uri,filing,result('payload_decode',[],[{'category':'DECODED_PAYLOAD_IS_NOT_PDF'}],'unsupported')));continue
        for parsed in parse_document(decoded,filing,typ,verified_issuer,issuer_name,identity_basis,allow_ocr,urljoin(uri,filename)):
            if parsed['status'] in {'parsed','review'} and parsed['parser'] in {'ownership','beneficial','form_d','144','npx'}:
                old_failure=store.db.execute("""SELECT p.parser FROM parses p JOIN sources s ON s.id=p.source_id
                  WHERE s.uri=? AND s.sha256=? AND p.parser=? AND p.status='unsupported' LIMIT 1""",
                  (child_uri,digest(decoded),base_form(filing['form']))).fetchone()
                if old_failure:
                    retired=result(old_failure[0],[],status='not_applicable');retired['version']='routing_invalid_xml_parser_v1'
                    output.append(store.ingest(decoded,child_uri,filing,retired))
            if parsed['parser']=='beneficial_attachment':
                previous=store.db.execute("""SELECT DISTINCT p.parser FROM parses p JOIN sources s ON s.id=p.source_id
                  WHERE s.uri=? AND s.sha256=? AND p.parser IN ('legacy_beneficial','beneficial_actions')""",(child_uri,digest(decoded))).fetchall()
                for old in previous:
                    retired=result(old[0],[],status='not_applicable');retired['version']='routing_not_applicable_v1'
                    output.append(store.ingest(decoded,child_uri,filing,retired))
            if parsed['parser']=='legacy_beneficial' and header_result:
                for row in parsed['observations']:
                    if row['kind']!='beneficial':continue
                    name=re.sub(r'\W+','',row['data'].get('person_name','')).casefold()
                    reporters={r['data']['cik'] for r in header_result['observations'] if r['kind']=='submission_party'
                               and r['data']['role'] in {'FILED BY','REPORTING-OWNER'}
                               and any(re.sub(r'\W+','',n).casefold()==name for n in r['data']['names'])}
                    if len(reporters)==1:
                        row['owner_cik']=next(iter(reporters));row['data']['owner_identity_status']='SEC_header_exact_reporter_name'
            for row in parsed["observations"]:
                row.setdefault("data",{}).update(submission_sha256=submission_sha,document_fields=fields,source_encoding=encoding)
            output.append(store.ingest(decoded,child_uri,filing,parsed))
    return output
