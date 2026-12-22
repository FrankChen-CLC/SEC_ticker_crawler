"""Small, strict numeric transform support; unknown grammar remains a gap.

SEC numwordsen examples include 'nineteen hundred forty-four' and
'Seventy Thousand and one'. We intentionally do not guess fractions, durations,
ordinals, mixed digits, or unrecognized phrases.
"""
import re

ONES={name:value for value,name in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split())}
TENS={name:value for name,value in zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(),range(20,100,10))}
SCALES={'thousand':10**3,'million':10**6,'billion':10**9,'trillion':10**12,'quadrillion':10**15,'quintillion':10**18}


def _small(tokens):
    if len(tokens)==1:
        return ONES.get(tokens[0],TENS.get(tokens[0]))
    if len(tokens)==2 and tokens[0] in TENS and tokens[1] in ONES and 0<ONES[tokens[1]]<10:
        return TENS[tokens[0]]+ONES[tokens[1]]
    return None


def _group(tokens,leading_and=False):
    if leading_and and tokens and tokens[0]=='and':tokens=tokens[1:]
    if not tokens:return None
    if 'hundred' not in tokens:return _small(tokens)
    if tokens.count('hundred')!=1:return None
    i=tokens.index('hundred');prefix=_small(tokens[:i]);suffix=tokens[i+1:]
    if prefix is None or not 0<prefix<100:return None
    if suffix and suffix[0]=='and':
        if len(suffix)==1:return None
        suffix=suffix[1:]
    tail=_small(suffix) if suffix else 0
    if tail is None:return None
    return prefix*100+tail


def english_cardinal(text):
    normalized=text.lower().replace('\u00a0',' ').strip()
    if not re.fullmatch(r'[a-z\s-]+',normalized):return None
    tokens=re.split(r'[\s-]+',normalized);group=[];total=0;last_scale=10**21;had_scale=False
    for token in tokens:
        if token not in SCALES:group.append(token);continue
        scale=SCALES[token];value=_group(group,leading_and=had_scale)
        if value is None or value<=0 or scale>=last_scale:return None
        total+=value*scale;last_scale=scale;group=[];had_scale=True
    tail=_group(group,leading_and=had_scale) if group else 0
    if tail is None or (not group and not had_scale):return None
    return str(total+tail)


def format_namespace(node,value):
    if not value:return None
    if value.startswith('{'):return value.split('}')[0][1:]
    prefix=value.split(':')[0] if ':' in value else ''
    current=node
    while current is not None:
        if prefix in current.nsmap:return current.nsmap[prefix]
        key='xmlns:'+prefix if prefix else 'xmlns'
        if key in current.attrib:return current.attrib[key]
        current=current.getparent()
    return None


def known_format(namespace,name):
    standard={
      'http://www.xbrl.org/inlineXBRL/transformation/'+day
      for day in ('2010-04-20','2011-07-31','2015-02-26','2020-02-12','2022-02-16')}
    if name=='numwordsen':return namespace=='http://www.sec.gov/inlineXBRL/transformation/2015-08-31'
    return namespace in standard
