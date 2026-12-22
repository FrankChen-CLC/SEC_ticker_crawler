"""Source blocks without duplicated nested HTML rows or destroyed plain-text lines."""
import re
from lxml import etree


def blocks(body):
    if not re.search(br'<(?:html|body|table|p|div|pre)\b',body[:32768],re.I):
        text=body.decode('utf-8','replace')
        return [('text/line['+str(i+1)+']',line.strip()) for i,line in enumerate(text.splitlines()) if line.strip()]
    root=etree.fromstring(body,etree.HTMLParser(no_network=True,recover=True))
    for n in root.xpath('//script|//style'):n.getparent().remove(n)
    selected=root.xpath('//p[not(.//p or .//div or .//table)]|//tr[not(.//tr or .//p or .//div)]|//div[not(.//div or .//p or .//table)]|//pre')
    if not selected:selected=[root]
    result=[]
    for n in selected:
        path=n.getroottree().getpath(n)
        if n.tag.lower()=='pre':
            for i,line in enumerate(''.join(n.itertext()).splitlines()):
                if line.strip():result.append((path+'/line['+str(i+1)+']',line.strip()))
            continue
        text=' '.join(''.join(n.itertext()).replace('\u00a0',' ').split())
        if text:result.append((path,text))
    return result
