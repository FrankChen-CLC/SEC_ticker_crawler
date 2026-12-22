"""13D purpose disclosures. Filing type and percentage never imply activism."""
import re
from .textblocks import blocks
from .xmlparse import load,local,text,result


def item_sections(source_blocks):
    headings=[]
    for i,(path,t) in enumerate(source_blocks):
        m=re.match(r'^\s*Item\s+(\d)(?:[.(\s:-]|$)',t,re.I)
        if m:headings.append((i,m.group(1),path))
    out=[]
    for i,(start,num,path) in enumerate(headings):
        end=headings[i+1][0] if i+1<len(headings) else len(source_blocks)
        out.append({'item':num,'locator':path,'blocks':source_blocks[start:end]})
    return out


def classify(text_value):
    categories=[]
    for tag,pattern in [('board_representation',r'\b(?:board|director).{0,70}(?:nominat|elect|represent|seat)|\bnominat.{0,70}(?:director|board)'),
                        ('strategic_alternatives',r'\bstrategic alternatives?\b'),
                        ('sale_or_merger',r'\b(?:sale of (?:the )?company|merger|acquisition|take.private)\b'),
                        ('capital_return',r'\b(?:repurchase|buyback|special dividend|return of capital)\b'),
                        ('governance_change',r'\b(?:governance|bylaws?|charter|poison pill)\b')]:
        if re.search(pattern,text_value,re.I):categories.append(tag)
    negated=bool(re.search(r'\b(?:no|not have any|neither).{0,35}(?:plans?|proposals?|intentions?)\b',text_value,re.I))
    reserved=bool(re.search(r'\b(?:reserve.{0,25}right|may from time to time|may consider|may engage|depending on)\b',text_value,re.I))
    actual=bool(re.search(r'\b(?:reporting persons?|undersigned|investor)\b.{0,140}\b(?:sent|delivered|submitted|nominated|requested|entered into)\b',text_value,re.I))
    intended=bool(re.search(r'\b(?:reporting persons?|undersigned|investor)\b.{0,120}\b(?:intend|plan|propose|seek|urge|request)\w*\b',text_value,re.I))
    posture='mixed_requires_review' if negated and (actual or intended) else 'negated_current_plans' if negated else 'reserved_rights' if reserved else 'reported_action' if actual else 'stated_intention' if intended else 'candidate_only'
    return categories,posture


def parse_actions(body,filing,issuer=None):
    if '13D' not in filing['form'].upper():return result('beneficial_actions',[],status='parsed')
    source=blocks(body)
    if body.lstrip().startswith(b'<?xml'):
        root=load(body)
        source=[('xml/'+local(n),text(n) or '') for n in root.iter() if local(n).lower()=='item4']
        sections=[{'item':'4','locator':p,'blocks':[(p,t)]} for p,t in source]
    else:sections=item_sections(source)
    rows=[];issues=[]
    for section in sections:
        if section['item']!='4':continue
        joined_blocks=[];last_index=None;last_prefix=None
        for path,t in section['blocks']:
            line=re.match(r'^(.*)/line\[(\d+)\]$',path)
            if line and joined_blocks and last_prefix==line.group(1) and last_index is not None and int(line.group(2))==last_index+1:
                joined_blocks[-1]=(joined_blocks[-1][0],joined_blocks[-1][1]+' '+t)
            else:joined_blocks.append((path,t))
            last_index=int(line.group(2)) if line else None;last_prefix=line.group(1) if line else None
        for path,t in joined_blocks:
            for seq,sentence in enumerate(re.split(r'(?<=[.!?])\s+(?=[A-Z])',t)):
                categories,posture=classify(sentence)
                if not categories and posture=='candidate_only':continue
                rows.append({'kind':'beneficial_action','issuer_cik':issuer,'concept':posture,'quality':'reported_disclosure' if posture in {'reported_action','stated_intention','negated_current_plans','reserved_rights'} else 'candidate_only',
                             'locator':path+'/sentence['+str(seq+1)+']','quote':sentence[:2000],
                             'data':{'categories':categories,'posture':posture,'item':'4','excerpt_complete':len(sentence)<=2000,
                                     'activist_label_inferred_from_filing':False,'event_date':None,'action_scope':'as_described_reporting_person_group_not_individual_attribution'}})
    if not any(s['item']=='4' for s in sections):issues.append({'category':'ITEM_4_PURPOSE_NOT_RESOLVED'})
    parsed=result('beneficial_actions',rows,issues,status='review' if issues else 'parsed');parsed['version']='2';return parsed
