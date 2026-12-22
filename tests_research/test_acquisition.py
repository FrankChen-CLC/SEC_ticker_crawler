import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
import requests
from requests.structures import CaseInsensitiveDict

from sec_research.bulk import download,import_tables
from sec_research.common import digest,dumps
from sec_research.http import Client
from sec_research.store import Store
from sec_research.jobs import plan_filings
from sec_research.availability import install,record,available
from sec_research.space import LowSpace,prune_package,require_space


class Response:
    def __init__(self,status,headers,chunks=(),error=None):
        self.status_code=status;self.headers=CaseInsensitiveDict(headers);self.chunks=chunks;self.error=error;self.closed=False
    def close(self):self.closed=True
    def raise_for_status(self):
        if self.status_code>=400:raise requests.HTTPError(str(self.status_code),response=self)
    def iter_content(self,*args):
        yield from self.chunks
        if self.error:raise self.error


class Session:
    def __init__(self,responses):self.responses=list(responses);self.calls=[]
    def get(self,url,**kwargs):
        self.calls.append((url,kwargs));return self.responses.pop(0)


class Acquisition(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.directory=self.root/'packages'
        self.store=Store(self.root/'db.sqlite');self.url='https://www.sec.gov/test.zip';self.clients=[]
    def tearDown(self):
        self.store.close()
        for c in self.clients:c.db.close()
        self.tmp.cleanup()
    def zipbytes(self,members=None):
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            for k,v in (members or {'data.txt':'key\tvalue\na\t1\n'}).items():z.writestr(k,v)
        return out.getvalue()
    def client(self,responses):
        c=Client(self.root/'network.sqlite','Research test@example.com');c._slot=lambda:None;c.session=Session(responses);self.clients.append(c);return c

    def test_interrupted_zip_resumes_exact_pinned_range(self):
        body=self.zipbytes();cut=30
        c=self.client([Response(200,{'Content-Length':str(len(body)),'ETag':'"one"'},[body[:cut]],requests.ConnectionError('interrupted')),
                       Response(206,{'Content-Range':'bytes {}-{}/{}'.format(cut,len(body)-1,len(body)),'ETag':'"one"'},[body[cut:]])])
        with self.assertRaises(requests.ConnectionError):download(c,self.url,self.directory,min_free=0)
        out=download(c,self.url,self.directory,min_free=0)
        self.assertEqual(out['sha256'],digest(body));self.assertEqual(out['resumed_from'],cut)
        self.assertEqual(c.session.calls[1][1]['headers']['Range'],'bytes=30-')
        self.assertEqual(c.session.calls[1][1]['headers']['If-Range'],'"one"')
        self.assertEqual((self.directory/out['artifact']).read_bytes(),body)

    def test_wrong_range_or_changed_validator_never_appends(self):
        body=self.zipbytes();cut=20
        c=self.client([Response(200,{'Content-Length':str(len(body)),'ETag':'"one"'},[body[:cut]],requests.ConnectionError('interrupted')),
                       Response(206,{'Content-Range':'bytes {}-{}/{}'.format(cut,len(body)-1,len(body)),'ETag':'"different"'},[body[cut:]])])
        with self.assertRaises(requests.ConnectionError):download(c,self.url,self.directory,min_free=0)
        with self.assertRaises(ValueError):download(c,self.url,self.directory,min_free=0)
        self.assertEqual(next(self.directory.glob('*.part')).read_bytes(),body[:cut])

    def test_if_range_full_new_response_restarts_instead_of_concatenating(self):
        old=self.zipbytes();new=self.zipbytes({'data.txt':'key\tvalue\na\t2000\n'});cut=20
        c=self.client([Response(200,{'Content-Length':str(len(old)),'ETag':'"old"'},[old[:cut]],requests.ConnectionError('interrupted')),
                       Response(200,{'Content-Length':str(len(new)),'ETag':'"new"'},[new])])
        with self.assertRaises(requests.ConnectionError):download(c,self.url,self.directory,min_free=0)
        out=download(c,self.url,self.directory,min_free=0)
        self.assertEqual(out['sha256'],digest(new));self.assertEqual(out['bytes'],len(new))

    def test_conditional_refresh_304_uses_hash_verified_cached_zip(self):
        body=self.zipbytes();c=self.client([Response(200,{'Content-Length':str(len(body)),'ETag':'"one"'},[body]),Response(304,{})])
        download(c,self.url,self.directory,min_free=0)
        out=download(c,self.url,self.directory,min_free=0,refresh=True)
        self.assertTrue(out['not_modified']);self.assertEqual(c.session.calls[1][1]['headers']['If-None-Match'],'"one"')

    def test_insufficient_space_defers_before_network(self):
        c=self.client([])
        with patch('sec_research.space.shutil.disk_usage') as usage:
            usage.return_value.free=1
            with self.assertRaises(LowSpace):download(c,self.url,self.directory,min_free=10)
        self.assertEqual(c.session.calls,[])

    def test_bulk_coverage_is_exact_accession_and_purpose(self):
        install(self.store);acc='0000000001-26-000001'
        with self.store.db:
            self.store.filing({'accession':acc,'form':'20-F','archive_path':'edgar/data/1/'+acc+'.txt'},'1')
            record(self.store,acc,'note_facts','a'*64)
        self.assertEqual(plan_filings(self.store,purpose='note_facts'),0)
        self.assertEqual(plan_filings(self.store,purpose='full_document'),1)
        self.assertFalse(available(self.store,acc,'standard_entity_facts'))

    def test_prune_refuses_sample_and_requires_explicit_apply(self):
        body=self.zipbytes();c=self.client([Response(200,{'Content-Length':str(len(body)),'ETag':'"one"'},[body])])
        out=download(c,self.url,self.directory,min_free=0);sha=out['sha256']
        with self.store.db:self.store.coverage('form_d',sha+':all','sample_imported',sample=True)
        with self.assertRaises(ValueError):prune_package(self.store,self.directory,sha)
        with self.store.db:self.store.coverage('form_d',sha+':all','structured_tables_imported',sample=False,availability={'schema_verified':True})
        preview=prune_package(self.store,self.directory,sha);self.assertFalse(preview['deleted'])
        self.assertTrue((self.directory/out['artifact']).exists())
        self.assertTrue(prune_package(self.store,self.directory,sha,apply=True)['deleted'])

    def test_package_schema_missing_fields_is_not_complete_or_reusable(self):
        names=['FORMDSUBMISSION','ISSUERS','OFFERING','RELATEDPERSONS','RECIPIENTS','SIGNATURES']
        body=self.zipbytes({name+'.tsv':'ACCESSIONNUMBER\tWRONGFIELD\n0000000001-26-000001\tx\n' for name in names})
        p=self.root/'bad-schema.zip';p.write_bytes(body)
        out=import_tables(self.store,p,'form_d')
        self.assertFalse(out['availability']['schema_verified'])
        self.assertFalse(available(self.store,'0000000001-26-000001','private_offering_fields'))
        self.assertEqual(self.store.db.execute("SELECT state FROM coverage WHERE dataset='form_d'").fetchone()[0],'unverified_package_schema')

    def test_refresh_retains_old_snapshot_cleanup_receipt(self):
        old=self.zipbytes();new=self.zipbytes({'data.txt':'key\tvalue\na\t2\n'})
        c=self.client([Response(200,{'Content-Length':str(len(old)),'ETag':'"one"'},[old]),
                       Response(200,{'Content-Length':str(len(new)),'ETag':'"two"'},[new])])
        one=download(c,self.url,self.directory,min_free=0)
        two=download(c,self.url,self.directory,min_free=0,refresh=True)
        with self.store.db:self.store.coverage('form_d',one['sha256']+':all','structured_tables_imported',sample=False,availability={'schema_verified':True})
        self.assertTrue(prune_package(self.store,self.directory,one['sha256'],apply=True)['deleted'])
        self.assertTrue((self.directory/two['artifact']).exists())


if __name__=='__main__':unittest.main()
