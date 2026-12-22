"""Label-anchored legacy 13D/G covers. Unknown values stay raw and uncomputed."""
import re
from .common import cik,number
from .textblocks import blocks
from .xmlparse import result
from .beneficial_actions import item_sections

PATTERNS={
 'person_name':r'NAMES?\s+OF\s+REPORTING\s+PERSONS?',
 'citizenship':r'CITIZENSHIP\s+OR\s+PLACE\s+OF\s+ORGANIZATION',
 'sole_voting':r'SOLE\s+VOTING\s+POWER',
 'shared_voting':r'SHARED\s+VOTING\s+POWER',
 'sole_dispositive':r'SOLE\s+DISPOSITIVE\s+POWER',
 'shared_dispositive':r'SHARED\s+DISPOSITIVE\s+POWER',
 'aggregate_shares':r'AGGREGATE\s+AMOUNT\s+BENEFICIALLY\s+OWNED\s+BY\s+EACH\s+(?:REPORTING\s+)?PERSON',
 'percent_class':r'PERCENT(?:AGE)?\s+OF\s+CLASS\s+REPRESENTED\s+BY\s+AMOUNT\s+IN\s+ROW\s*\(?\d+\)?',
 'person_type':r'TYPES?\s+OF\s+REPORTING\s+PERSONS?',
}
LABEL=re.compile('|'.join('(?P<'+name+'>'+pattern+')' for name,pattern in PATTERNS.items()),re.I)


def _first_line(value):
    lines=[s.strip(' \t:|') for s in value.splitlines() if s.strip(' \t:|')]
    for line in lines:
        if re.fullmatch(r'[-_=+]+',line):continue
        if re.fullmatch(r'(?:NUMBER OF|SHARES|BENEFICIALLY|OWNED BY|EACH|REPORTING|PERSON WITH)',line,re.I):continue
        line=re.sub(r'^(?:NUMBER OF|SHARES|BENEFICIALLY|OWNED BY|EACH|REPORTING|PERSON WITH)\s{2,}','',line,flags=re.I)
        if re.match(r'^(?:S\.?S\.?|I\.?R\.?S\.?|IDENTIFICATION|\(?SEE INSTRUCTIONS|\(ENTITIES ONLY)',line,re.I):continue
        return line
    return None


def scalar(raw,percentage=False):
    line=_first_line(raw)
    if line is None:return None
    if re.fullmatch(r'-\s*0\s*-',line):return '0'
    m=re.fullmatch(r'(?P<n>\d[\d,]*(?:\.\d+)?)(?:\s*%?\s*(?:\(\d+\)|\((?:See\s+)?Items?\s+[\d,\sand]+\)|\*)*)',line,re.I)
    return number(m.group('n')) if m else None


def parse_cover(body,filing,issuer=None):
    bs=blocks(body);joined='\n'.join(t for _,t in bs);rows=[];issues=[]
    matches=list(LABEL.finditer(joined));names=[m for m in matches if m.lastgroup=='person_name']
    item_start=re.search(r'(?im)^\s*Item\s+[1-7](?:[.(\s:-]|$)',joined)
    if item_start:names=[m for m in names if m.start()<item_start.start()]
    for owner_no,start in enumerate(names):
        end=names[owner_no+1].start() if owner_no+1<len(names) else item_start.start() if item_start else len(joined)
        selected=[m for m in matches if start.start()<=m.start()<end]
        fields={};offsets={}
        for i,m in enumerate(selected):
            stop=selected[i+1].start() if i+1<len(selected) else end
            # Exclude the next field's printed row number, not a seven-share
            # position that happens to equal a cover row ordinal.
            prefix_start=joined.rfind('\n',0,stop)+1
            if re.fullmatch(r'[|\s]*\d{1,2}[.)]?[|\s]*',joined[prefix_start:stop]):stop=prefix_start
            if m.lastgroup=='person_type':
                page=re.search(r'(?im)^\s*<PAGE>\s*$',joined[m.end():stop])
                if page:stop=m.end()+page.start()
            fields[m.lastgroup]=joined[m.end():stop].strip();offsets[m.lastgroup]={'start':m.end(),'end':stop}
        person=_first_line(fields.get('person_name',''))
        if person and re.match(r'^\d{1,2}[.)]?\s*(?:CHECK|SEC USE|SOURCE)',person,re.I):person=None
        tax_id=None
        if person and re.search(r'I\.?R\.?S\.?',fields.get('person_name',''),re.I):
            tax=re.search(r'\s+[-–]\s+(\d{2}-\d{7})$',person)
            if tax:tax_id=tax.group(1);person=person[:tax.start()].strip()
        aggregate=scalar(fields.get('aggregate_shares',''))
        data={'person_name':person,'tax_id_as_reported':tax_id,'raw_cover_fields':fields,'field_offsets':offsets,'owner_ordinal':owner_no+1,
              'reported_powers':{key:scalar(fields.get(key,''),percentage=key=='percent_class') for key in
                                 ('aggregate_shares','sole_voting','shared_voting','sole_dispositive','shared_dispositive','percent_class')},
              'do_not_sum_persons_or_powers':True,'owner_identity_status':'name_only_not_cross_filing_identity'}
        if not person or aggregate is None:issues.append({'category':'LEGACY_COVER_PARTIAL','owner_ordinal':owner_no+1,'person_name':person})
        rows.append({'kind':'beneficial','issuer_cik':cik(issuer),'value':aggregate,'unit':'shares','locator':'normalized_cover/person['+str(owner_no+1)+']',
                     'quality':'reported_legacy_cover' if person and aggregate is not None else 'unparsed','data':data})
    for section in item_sections(bs):
        text='\n'.join(t for _,t in section['blocks'])
        rows.append({'kind':'beneficial_item','issuer_cik':cik(issuer),'concept':'item_'+section['item'],'locator':section['locator'],
                     'quality':'reported_excerpt','quote':text[:2500],'data':{'item':section['item'],'excerpt_complete':len(text)<=2500}})
    from .identifiers import observed_identifier
    cover_text=joined[:item_start.start()] if item_start else joined[:30000]
    identifiers=set(re.findall(r'\bCUSIP\s*(?:NO\.?|NUMBER)?\s*[:#]?\s*([0-9A-Z*@#]{9})\b',cover_text,re.I))
    identifiers.update(re.findall(r'\b([0-9A-Z*@#]{9})[-_\s]*\(\s*CUSIP(?:\s+Number)?\s*\)',cover_text,re.I))
    for value in identifiers:rows.append(observed_identifier('CUSIP',value,issuer,'normalized_cover/CUSIP',filing))
    if not names:issues.append({'category':'LEGACY_BENEFICIAL_COVER_NOT_RESOLVED'})
    if not issuer:issues.append({'category':'ISSUER_IDENTITY_REQUIRES_SEC_SUBJECT_OR_VERIFIED_MAPPING'})
    parsed=result('legacy_beneficial',rows,issues);parsed['version']='3';return parsed
