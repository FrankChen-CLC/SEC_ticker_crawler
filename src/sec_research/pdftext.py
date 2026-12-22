"""Transient Poppler extraction, optional bounded OCR, page-based provenance."""
import binascii
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from .space import require_space


def decode_submission_payload(body,max_bytes=64*1024*1024):
    stripped=body.strip()
    if stripped.startswith(b'%PDF'):return stripped,'binary_pdf'
    stripped=re.sub(br'^<PDF>\s*',b'',stripped,flags=re.I)
    stripped=re.sub(br'\s*</PDF>$',b'',stripped,flags=re.I)
    lines=stripped.splitlines()
    if not lines or not re.fullmatch(br'begin [0-7]{3} [^\r\n]+',lines[0]):return body,None
    chunks=[];size=0;ended=False
    for line in lines[1:]:
        if line==b'end':ended=True;break
        if not line:continue
        try:chunk=binascii.a2b_uu(line)
        except binascii.Error as exc:
            # Some SEC encoders leave nonzero unused padding sextets on the
            # final line. Decode exactly the declared octets, never arbitrary
            # trailing data. This matches UU's length-prefixed representation.
            count=(line[0]-32)&63;encoded=line[1:]
            if not 32<=line[0]<=96 or not (count*8+5)//6<=len(encoded)<=4*((count+2)//3) or any(not 32<=v<=96 for v in encoded):
                raise ValueError('Malformed SEC uuencoded payload: '+str(exc))
            output=bytearray();buffer=0;bits=0
            for value in encoded:
                buffer=(buffer<<6)|((value-32)&63);bits+=6
                if bits>=8:
                    bits-=8;output.append((buffer>>bits)&255)
            chunk=bytes(output[:count])
        size+=len(chunk)
        if size>max_bytes:raise ValueError('Decoded payload exceeds explicit byte budget')
        chunks.append(chunk)
    if not ended:raise ValueError('Truncated uuencoded payload')
    return b''.join(chunks),'uuencode'


def _blocks(text,page,method):
    out=[]
    for i,paragraph in enumerate(re.split(r'\n\s*\n',text)):
        value=' '.join(paragraph.split())
        if value:out.append(('pdf/page[{}]/block[{}]'.format(page,i+1),value,method))
    return out


def extract(body,allow_ocr=False,time_budget=120,temp_root=None):
    if not body.startswith(b'%PDF'):raise ValueError('Not a decoded PDF')
    for tool in ('pdfinfo','pdftotext'):
        if not shutil.which(tool):raise RuntimeError('Required PDF reader missing: '+tool)
    parent=Path(temp_root) if temp_root else Path(__file__).resolve().parents[1]/'runtime'/'tmp'/'pdfs'
    parent.mkdir(parents=True,exist_ok=True);require_space(parent,reserve=len(body))
    started=time.monotonic();issues=[];all_blocks=[];page_status=[]
    with tempfile.TemporaryDirectory(prefix='extract-',dir=str(parent)) as directory:
        directory=Path(directory);source=directory/'source.pdf';source.write_bytes(body)
        info=subprocess.run(['pdfinfo',str(source)],capture_output=True,timeout=min(30,time_budget),check=True).stdout.decode('utf-8','replace')
        match=re.search(r'(?m)^Pages:\s*(\d+)',info)
        if not match:raise ValueError('PDF page count unavailable')
        pages=int(match.group(1))
        if pages<=0:raise ValueError('PDF must have at least one page')
        data=subprocess.run(['pdftotext','-layout','-enc','UTF-8',str(source),'-'],capture_output=True,timeout=max(1,time_budget-(time.monotonic()-started)),check=True).stdout.decode('utf-8','replace')
        texts=data.split('\f')
        if texts and not texts[-1].strip():texts.pop()
        if len(texts)!=pages:issues.append({'category':'PDF_PAGE_COUNT_TEXT_MISMATCH','pdf_pages':pages,'text_pages':len(texts)})
        for page in range(1,pages+1):
            text=texts[page-1] if page<=len(texts) else '';method='native_text'
            # Alphanumeric density detects an image-only/near-empty page; it
            # does not guarantee text accuracy or declare a blank page scanned.
            if len(re.sub(r'\W','',text))<30:
                if allow_ocr and shutil.which('pdftoppm') and shutil.which('tesseract') and time.monotonic()-started<time_budget:
                    require_space(directory,reserve=32*1024*1024)
                    prefix=directory/('page-'+str(page));remaining=max(1,time_budget-(time.monotonic()-started))
                    try:
                        subprocess.run(['pdftoppm','-f',str(page),'-l',str(page),'-singlefile','-r','180','-png',str(source),str(prefix)],capture_output=True,timeout=remaining,check=True)
                        remaining=max(1,time_budget-(time.monotonic()-started))
                        text=subprocess.run(['tesseract',str(prefix)+'.png','stdout','-l','eng'],capture_output=True,timeout=remaining,check=True).stdout.decode('utf-8','replace')
                        method='ocr_review_required';issues.append({'category':'OCR_TEXT_REQUIRES_REVIEW','page':page})
                    except (OSError,subprocess.SubprocessError) as exc:
                        method='low_text_unresolved';issues.append({'category':'PDF_OCR_PAGE_FAILED','page':page,'error':str(exc)})
                    finally:
                        png=Path(str(prefix)+'.png')
                        if png.exists():png.unlink()
                else:
                    method='low_text_unresolved';issues.append({'category':'PDF_LOW_TEXT_PAGE_REQUIRES_REVIEW','page':page})
            page_blocks=_blocks(text,page,method);all_blocks.extend(page_blocks)
            page_status.append({'page':page,'method':method,'characters':len(text),'blocks':len(page_blocks)})
    return {'blocks':all_blocks,'pages':page_status,'issues':issues,'original_retained':False,
            'text_complete':not any(p['method']=='low_text_unresolved' for p in page_status) and len(texts)==pages,
            'native_only':all(p['method']=='native_text' for p in page_status)}
