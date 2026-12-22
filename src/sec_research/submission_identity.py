"""SEC SGML header roles; never derive an issuer from an accession prefix."""
import re
from .common import base_form,cik,date
from .xmlparse import result
from .transactions import SUBJECT_FORMS
from .depositary import ADR_FORMS

REGISTRANT_FORMS={'8-K','6-K','10-K','10-Q','20-F','40-F','10-K405','10-KSB','10-QSB',
 'S-1','S-3','S-3ASR','S-4','S-8','S-11','F-1','F-3','F-3ASR','F-4','F-10',
 'DEF 14A','DEFA14A','PRE 14A','DEFM14A','DEF 14C','DEFA14C','NT 10-K','NT 10-Q','NT 20-F',
 '424B1','424B2','424B3','424B4','424B5','424B7','424B8','FWP'}


def inspect(body,filing):
    m=re.search(br'<SEC-HEADER>(.*?)</SEC-HEADER>',body,re.I|re.S)
    if not m:return None,result('submission_identity',[],[{'category':'MISSING_SEC_HEADER'}],'unsupported')
    header=m.group(1).decode('utf-8','replace')
    reported_type=re.search(r'CONFORMED SUBMISSION TYPE:\s*([^\r\n]+)',header,re.I)
    if reported_type and reported_type.group(1).strip().upper()!=filing['form'].upper():
        raise ValueError('SEC header form contradicts discovery metadata')
    header=re.sub(r'(?im)^\s*<(FILER|SUBJECT COMPANY|FILED BY|FILED FOR|ISSUER|REPORTING-OWNER)>\s*$',r'\1:',header)
    sections=list(re.finditer(r'(?m)^\s*(FILER|SUBJECT COMPANY|FILED BY|FILED FOR|ISSUER|REPORTING-OWNER):\s*$',header,re.I))
    rows=[];filers=[]
    for i,start in enumerate(sections):
        section=header[start.end():sections[i+1].start() if i+1<len(sections) else len(header)]
        cs=re.findall(r'CENTRAL INDEX KEY:\s*(\d+)',section,re.I)
        names=re.findall(r'COMPANY CONFORMED NAME:\s*([^\r\n]+)',section,re.I)
        for c in cs:
            ident=cik(c)
            if not ident:continue
            role=start.group(1).upper()
            rows.append({'kind':'submission_party','issuer_cik':None,'locator':'SEC-HEADER/'+role,
                         'data':{'cik':ident,'role':role,'names':names,'source':'SEC_header'}})
            if role=='FILER':filers.append(ident)
    c=None;issues=[];basis=None
    if base_form(filing['form']) in REGISTRANT_FORMS:
        if len(set(filers))==1:c=filers[0];basis='SEC_header_filer'
        else:issues.append({'category':'REGISTRANT_HEADER_IDENTITY_UNRESOLVED','filer_ciks':sorted(set(filers))})
    form=base_form(filing['form'])
    desired=['SUBJECT COMPANY'] if '13D' in form or '13G' in form or form in SUBJECT_FORMS|ADR_FORMS else ['ISSUER','SUBJECT COMPANY'] if form in {'3','4','5','144'} else ['FILED FOR','FILER'] if form in {'UPLOAD','CORRESP','LETTER'} else []
    conflict=False
    if form in {'3','4','5','144'}:
        candidates={r['data']['cik'] for r in rows if r['data']['role'] in desired}
        if len(candidates)>1:
            conflict=True;issues.append({'category':'OWNERSHIP_HEADER_ISSUER_CONFLICT','candidate_ciks':sorted(candidates)})
    for role in desired:
        if conflict:break
        choices={r['data']['cik'] for r in rows if r['data']['role']==role}
        if len(choices)==1:c=next(iter(choices));basis='SEC_header_'+role.lower().replace(' ','_');break
        if len(choices)>1:
            issues.append({'category':'SUBJECT_HEADER_IDENTITY_AMBIGUOUS','role':role});break
    if form in ADR_FORMS and c is None and not any(r['data']['role']=='SUBJECT COMPANY' for r in rows):
        filer_rows=[r for r in rows if r['data']['role']=='FILER']
        # Historical F-6 programs can have only FILER, named "Company / ADR".
        # Resolve a filing-program context only when the original primary cover
        # literally matches that name (case/spacing and /ADR suffix only). This
        # does not establish an operating-company CIK or a depositary identity.
        if len(filer_rows)==1 and len(filer_rows[0]['data']['names'])==1:
            name=filer_rows[0]['data']['names'][0]
            if re.search(r'/\s*ADR\s*/?\s*$',name,re.I):
                expected=' '.join(re.sub(r'\s*/\s*ADR\s*/?\s*$','',name,flags=re.I).upper().split())
                for doc in re.finditer(br'<DOCUMENT>\s*(.*?)</DOCUMENT>',body,re.I|re.S):
                    match=re.search(br'<TEXT>\s*',doc[1],re.I)
                    typ=re.search(br'<TYPE>([^\r\n<]+)',doc[1][:match.start()] if match else b'',re.I)
                    if not typ or base_form(typ[1].decode('ascii','replace').strip()) not in ADR_FORMS:continue
                    cover=doc[1][match.end():match.end()+16384].decode('utf-8','replace')
                    title=re.search(r'(?mi)^[ \t]*([^<>\r\n]{2,200})[ \t]*\r?\n\s*\(Exact\s+name\s+of\s+issuer\s+of\s+(?:the\s+)?deposited\s+securities',cover)
                    if title and ' '.join(title[1].upper().split())==expected:
                        c=filer_rows[0]['data']['cik'];basis='SEC_header_filer_ADR_program_cover_exact'
                        issues.append({'category':'F6_ADR_PROGRAM_CONTEXT_ONLY','program_cik':c,'cover_issuer_name':title[1].strip(),
                                       'operating_issuer_cik_not_verified':True});break
    public_marker=b'<PRIVATE-TO-PUBLIC>' in body.upper()
    doc_date=re.match(br'<SEC-DOCUMENT>[^\r\n]*:\s*(\d{8})',body,re.I)
    release=date(doc_date.group(1).decode()) if doc_date and public_marker else None
    rows.append({'kind':'submission_timing','locator':'SEC-HEADER/visibility','quality':'reported_metadata',
                 'data':{'private_to_public':public_marker,'public_release_date':release,
                         'filed_as_of_date':date(re.search(r'FILED AS OF DATE:\s*(\d{8})',header).group(1)) if re.search(r'FILED AS OF DATE:\s*(\d{8})',header) else None,
                         'public_release_basis':'SEC_DOCUMENT_date_on_PRIVATE_TO_PUBLIC_submission' if release else None,
                         'public_release_precision':'day' if release else None,
                         'original_acceptance_is_not_public_availability':public_marker}})
    if form in SUBJECT_FORMS and c is None:
        issues.append({'category':'TRANSACTION_SUBJECT_IDENTITY_UNRESOLVED','bidder_filer_not_used_as_target':True})
    if form in ADR_FORMS and c is None:
        issues.append({'category':'DEPOSITED_SECURITIES_ISSUER_UNRESOLVED','depositary_filed_by_not_used_as_issuer':True})
    parsed=result('submission_identity',rows,issues);parsed['version']='6';parsed['issuer_identity_basis']=basis;return c,parsed
