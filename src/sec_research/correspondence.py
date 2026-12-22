"""Evidence-backed SEC review letters and replies, not nearest-date matching."""
import json
import re
from collections import defaultdict
from datetime import datetime
from .common import accession,cik,digest,dumps
from .textblocks import blocks
from .xmlparse import result

MONTHS='January February March April May June July August September October November December'.split()
DATE=r'(?:'+'|'.join(MONTHS)+r')\s+\d{1,2},\s*\d{4}'
FILE=re.compile(r'\bFile\s+(?:No\.?|Number)\s*[:.]?\s*(\d{1,3})\s*-\s*(\d{3,10})\b',re.I)
REFERENCED_LETTER=re.compile(r"(?:your(?:\s+comment)?|(?:the\s+)?(?:Staff[’']s|Commission[’']s)?\s*comment)\s+letter\s+(?:to .{1,100}?\s+)?dated\s+("+DATE+r')',re.I)


def iso(value):
    try:return datetime.strptime(re.sub(r'\s+',' ',value),'%B %d, %Y').date().isoformat()
    except ValueError:return None


def parse_letter(body,filing,issuer=None,source_blocks=None,ocr=False,incomplete_pdf=False):
    source_blocks=source_blocks if source_blocks is not None else blocks(body)
    bs=[(b[0],b[1]) for b in source_blocks];joined='\n'.join(t for _,t in bs)
    direction='sec_to_filer' if filing['form'].upper()=='UPLOAD' else 'filer_to_sec' if filing['form'].upper()=='CORRESP' else 'unknown'
    file_numbers=sorted({str(int(m[1])).zfill(3)+'-'+str(int(m[2])) for m in FILE.finditer(joined)})
    dates=[]
    for path,t in bs[:25]:
        match=re.fullmatch(DATE,t.strip(),re.I)
        if match and iso(match.group()):dates.append(iso(match.group()))
    letter_date=dates[0] if dates and len(set(dates))==1 else None
    referenced=[]
    for path,t in bs:
        for match in REFERENCED_LETTER.finditer(t):
            day=iso(match.group(1))
            if day:referenced.append({'date':day,'locator':path,'quote':match.group()})
        for match in re.finditer(r'\bletter\b.{0,450}?\bdated\s+('+DATE+r')',t,re.I):
            if re.search(r'comment\s+letter|\bStaff\b|\bCommission\b',match.group(),re.I):
                day=iso(match.group(1))
                if day and not any(r['date']==day and r['locator']==path for r in referenced):
                    referenced.append({'date':day,'locator':path,'quote':match.group()})
    rows=[];issues=[];items=[];current=None;part='question';item_blocks=[]
    for path,t in bs:
        closing=re.search(r'\bIn closing,\s+we remind you\b',t,re.I) if direction=='sec_to_filer' else None
        if closing and closing.start():item_blocks.append((path,t[:closing.start()].strip()));item_blocks.append((path+'/closing',t[closing.start():]))
        else:item_blocks.append((path,t))
    for path,t in item_blocks:
        if re.search(r'pdf/page\[[2-9]\d*\]/block\[1\]',path) and len(t)<240 and re.search(r'\bPage\s+\d+',t,re.I):continue
        if current and (re.match(r'^(?:In closing|Please contact|Sincerely|If you have any questions)\b',t,re.I) or
                        (len(t)<200 and re.match(r'^(?:Notes to Consolidated|Note\s+\d+\s*[-–])',t,re.I))):
            items.append(current);current=None
        numbered=re.match(r'^\s*(\d{1,3})[.)](?:\s+|(?=[A-Z])|$)(.*)',t,re.S)
        if numbered:
            if current:items.append(current)
            current={'number':numbered.group(1),'locator':path,'question':[numbered.group(2)],'response':[]};part='question'
        elif current:
            response=re.match(r'^(?:(?:Company|Our)\s+)?Response(?:\s*[:.]\s*|\s*$)(.*)',t,re.I|re.S)
            if response:part='response';current['response'].append(response.group(1))
            else:current[part].append(t)
    if current:items.append(current)
    question_numbers=[]
    for n,item in enumerate(items):
        question='\n'.join(item['question']).strip();response='\n'.join(item['response']).strip();question_numbers.append(item['number'])
        limit=12000
        if len(question)>limit or len(response)>limit:issues.append({'category':'CORRESPONDENCE_ITEM_EXCERPT_TRUNCATED','question_number':item['number']})
        rows.append({'kind':'correspondence_item','issuer_cik':cik(issuer),'event_date':letter_date,'locator':item['locator'],
                     'quality':'ocr_review_required' if ocr else 'incomplete_pdf_review' if incomplete_pdf else 'reported_text','quote':question[:1600],
                     'data':{'question_number':item['number'],'occurrence':n+1,'direction':direction,
                             'question':question[:limit],'response':response[:limit],
                             'question_sha256':digest(' '.join(question.split()).encode()),
                             'question_complete':len(question)<=limit,'response_complete':len(response)<=limit,
                             'response_boundary':'explicit_marker' if response else 'unresolved_or_not_applicable',
                             'question_text_may_include_response':direction=='filer_to_sec' and not response,
                             'file_numbers':file_numbers,'letter_date':letter_date}})
    document={'direction':direction,'letter_date':letter_date,'file_numbers':file_numbers,
              'referenced_letters':referenced,'referenced_accessions':sorted(set(re.findall(r'\b\d{10}-\d{2}-\d{6}\b',joined))),
              'question_numbers':question_numbers,'text_fingerprint':digest(' '.join(joined.split()).encode()),
              'ocr_review_required':ocr,'source_text_incomplete':incomplete_pdf,'filing_date_is_not_letter_date':True,
              'public_release_date':filing.get('public_release_date'),'public_release_basis':filing.get('public_release_basis')}
    rows.insert(0,{'kind':'correspondence_document','issuer_cik':cik(issuer),'event_date':letter_date,
                   'locator':'document/letter_metadata','quality':'ocr_review_required' if ocr else 'incomplete_pdf_review' if incomplete_pdf else 'reported_metadata','data':document})
    if not issuer:issues.append({'category':'CORRESPONDENCE_ISSUER_UNRESOLVED'})
    if not letter_date:issues.append({'category':'CORRESPONDENCE_LETTER_DATE_UNRESOLVED'})
    if not file_numbers:issues.append({'category':'CORRESPONDENCE_FILE_NUMBER_UNRESOLVED'})
    if ocr:issues.append({'category':'CORRESPONDENCE_OCR_REQUIRES_REVIEW'})
    if incomplete_pdf:issues.append({'category':'CORRESPONDENCE_PDF_TEXT_INCOMPLETE'})
    parsed=result('correspondence',rows,issues);parsed['version']='3'
    return parsed


def threads(store,issuer=None,as_of=None):
    if as_of:
        try:datetime.strptime(as_of,'%Y-%m-%d')
        except ValueError:raise ValueError('Correspondence as-of requires YYYY-MM-DD; source visibility is day-granular')
    args=[];where="WHERE o.kind='correspondence_document'"
    if issuer:where+=' AND o.issuer_cik=?';args.append(cik(issuer))
    records=[dict(r) for r in store.db.execute('''SELECT o.*,s.accession,s.uri,s.sha256,f.filing_date
      FROM active_observations o JOIN parses p ON p.id=o.parse_id JOIN sources s ON s.id=p.source_id
      LEFT JOIN filings f ON f.accession=s.accession '''+where,args)]
    groups=defaultdict(list);visibility_exclusions=[]
    for row in records:
        row['data']=json.loads(row['data']);d=row['data']
        if as_of and (not d.get('public_release_date') or d['public_release_date']>as_of):
            visibility_exclusions.append({'id':row['id'],'accession':row['accession'],'public_release_date':d.get('public_release_date'),
                                          'reason':'public_release_unknown_or_after_as_of'});continue
        # Multiple representations inside the same public filing belong to a
        # letter-level group; distinct filings sharing a date remain distinct.
        key=(row['accession'],row['issuer_cik'],d['direction'],d['letter_date'],tuple(d['file_numbers']))
        groups[key].append(row)
    edges=[];unresolved=[]
    for key,representations in groups.items():
        if key[2]!='filer_to_sec':continue
        references={r['date'] for node in representations for r in node['data']['referenced_letters']}
        explicit={a for node in representations for a in node['data']['referenced_accessions']}
        for day in references:
            if not key[3] or day>key[3]:
                unresolved.append({'response_accession':key[0],'referenced_date':day,
                                   'reason':'response_date_unknown_or_reference_in_future'})
                continue
            candidates=[]
            for target,nodes in groups.items():
                if target[2]!='sec_to_filer' or not key[1] or key[1]!=target[1] or target[3]!=day:continue
                if not key[4] or not set(key[4])&set(target[4]):continue
                if any(n['data']['ocr_review_required'] or n['data'].get('source_text_incomplete') for n in nodes+representations):continue
                if explicit and target[0] not in explicit:
                    # A referenced financial report accession is not itself a
                    # letter reference; only constrain when it points to a
                    # known correspondence accession.
                    known_letter_accessions={k[0] for k in groups}
                    if explicit&known_letter_accessions:continue
                candidates.append(target)
            if len(candidates)==1:
                target=candidates[0];letters=groups[target]
                numbers=sorted(set(n for r in letters for n in r['data']['question_numbers']) & set(n for r in representations for n in r['data']['question_numbers']),key=int)
                edges.append({'response_accession':key[0],'letter_accession':target[0],'issuer_cik':key[1],
                              'referenced_letter_date':day,'file_numbers':sorted(set(key[4])&set(target[4])),
                              'basis':'explicit_comment_letter_date_same_issuer_and_file_number',
                              'source_observation_ids':[r['id'] for r in representations],
                              'target_observation_ids':[r['id'] for r in letters],
                              'matching_question_numbers':numbers,'question_pair_basis':'same_number_in_explicitly_linked_letter_not_semantic_answer_verification',
                              'letter_public_release_dates':sorted({r['data']['public_release_date'] for r in letters if r['data'].get('public_release_date')})})
            else:unresolved.append({'response_accession':key[0],'referenced_date':day,'reason':'ambiguous' if candidates else 'no_verified_letter_match',
                                    'candidate_accessions':[t[0] for t in candidates]})
        if not references:unresolved.append({'response_accession':key[0],'reason':'no_explicit_comment_letter_date'})
    pairs=[]
    def item_rows(nodes):
        ids={n['parse_id'] for n in nodes};out=[]
        for pid in ids:
            for r in store.db.execute("SELECT id,data FROM active_observations WHERE parse_id=? AND kind='correspondence_item'",(pid,)):
                out.append({'id':r['id'],'data':json.loads(r['data'])})
        return out
    for edge in edges:
        source_nodes=[r for reps in groups.values() for r in reps if r['id'] in edge['source_observation_ids']]
        target_nodes=[r for reps in groups.values() for r in reps if r['id'] in edge['target_observation_ids']]
        seen=set()
        for reply in item_rows(source_nodes):
            for question in item_rows(target_nodes):
                q=question['data'];r=reply['data']
                if q['question_number']!=r['question_number'] or not q['question_complete'] or not r['question_complete'] or not r['response_complete']:continue
                qwords=[m.group().casefold() for m in re.finditer(r'\w+',q['question'])]
                rwords=list(re.finditer(r'\w+',r['question']))
                if len(qwords)<20 or [m.group().casefold() for m in rwords[:len(qwords)]]!=qwords:continue
                end=rwords[len(qwords)-1].end()
                if r['response_boundary']=='explicit_marker':
                    if len(rwords)!=len(qwords):continue
                    answer=r['response'];basis='exact_reproduced_question_and_explicit_response_marker'
                else:
                    answer=r['question'][end:].lstrip(' .,:;\n');basis='exact_reproduced_question_token_prefix'
                if not answer.strip():continue
                key=(q['question_number'],digest(' '.join(answer.split()).encode()))
                if key in seen:continue
                seen.add(key);pairs.append({'letter_accession':edge['letter_accession'],'response_accession':edge['response_accession'],
                   'question_number':q['question_number'],'question_observation_id':question['id'],'response_observation_id':reply['id'],
                   'boundary_basis':basis,'response_excerpt':answer[:12000],
                   'response_review_required':True,'semantic_adequacy_not_assessed':True})
    unresolved_items=[{'letter_accession':e['letter_accession'],'response_accession':e['response_accession'],'question_number':n,
                      'reason':'quoted_question_differs_or_response_boundary_unresolved'} for e in edges for n in e['matching_question_numbers']
                      if not any(p['response_accession']==e['response_accession'] and p['letter_accession']==e['letter_accession'] and p['question_number']==n for p in pairs)]
    return {'links':edges,'question_response_pairs':pairs,'question_pairs_unresolved':unresolved_items,'unresolved':unresolved,'visibility_exclusions':visibility_exclusions,'as_of_day':as_of,
            'method':'explicit_evidence_only_no_nearest_date_or_name_join',
            'public_timing_warning':'Original SEC acceptance can precede public release for private-to-public correspondence.'}
