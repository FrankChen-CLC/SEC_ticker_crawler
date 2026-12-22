import io
import json
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path

from sec_research.common import number
from sec_research.store import Store
from sec_research.discovery import import_submissions,parse_master,refresh_reasons
from sec_research.bulk import import_companyfacts,import_tables
from sec_research.xmlparse import parse,parse_npx,parse_ownership,load,result
from sec_research.filingparse import parse_ix,parse_narrative
from sec_research.pipeline import ingest_document
from sec_research.http import validate_url


class Integrity(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=Store(self.root/'test.sqlite')
    def tearDown(self):self.store.close();self.temp.cleanup()
    def zip(self,name,members):
        p=self.root/name
        with zipfile.ZipFile(p,'w') as z:
            for k,v in members.items():z.writestr(k,v)
        return p
    def filing(self,form='4',acc='0000000001-26-000001'):
        return {'form':form,'accession':acc,'filing_date':'2026-01-01'}

    def test_precision_and_missing_are_distinct(self):
        self.assertEqual(number('9,007,199,254,740,993.0000001'),'9007199254740993.0000001')
        self.assertEqual(number(0),'0');self.assertIsNone(number(None))
        self.assertEqual(number('(1,200.25)',3),'-1200250.00')
        self.assertIsNone(number('12,34'))

    def test_failed_new_parse_preserves_old_and_reimports_are_idempotent(self):
        parsed=result('test',[{'kind':'insider_holding','value':'0','locator':'/position','issuer_cik':'1'}])
        self.store.ingest(b'old','https://www.sec.gov/a',self.filing(),parsed)
        self.store.ingest(b'old','https://www.sec.gov/a',self.filing(),parsed)
        self.assertEqual(self.store.status()['counts']['observations'],1)
        invalid=result('test',[{'kind':'insider_holding','value':1.5,'locator':'/position'}])
        with self.assertRaises(ValueError):self.store.ingest(b'new','https://www.sec.gov/a',self.filing(),invalid)
        self.assertEqual(self.store.status()['counts']['sources'],1)

    def test_two_sources_same_filing_do_not_replace_amendment(self):
        r=result('test',[{'kind':'beneficial','value':'10','locator':'/person'}])
        self.store.ingest(b'one','https://www.sec.gov/one',self.filing('SCHEDULE 13D'),r)
        self.store.ingest(b'two','https://www.sec.gov/two',self.filing('SCHEDULE 13D/A','0000000001-26-000002'),r)
        self.assertEqual(self.store.status()['counts']['filings'],2)
        self.assertEqual(self.store.status()['counts']['observations'],2)

    def test_submissions_keeps_foreign_historical_and_ambiguous_subject(self):
        recent={'accessionNumber':['0000000001-26-000001'],'form':['6-K'],'filingDate':['2026-01-01'],'primaryDocument':['a.htm']}
        j={'cik':1,'name':'Foreign Issuer','entityType':'operating','tickers':['ADR'],'exchanges':['NYSE'],'stateOfIncorporation':'F4',
           'filings':{'recent':recent,'files':[{'name':'CIK0000000001-submissions-001.json'}]}}
        history={'accessionNumber':['0000000001-01-000001'],'form':['20-F'],'filingDate':['2001-01-01']}
        p=self.zip('subs.zip',{'CIK0000000001.json':json.dumps(j),'CIK0000000001-submissions-001.json':json.dumps(history)})
        import_submissions(self.store,p)
        self.assertEqual(self.store.status()['counts']['filings'],2)
        roles={r[0] for r in self.store.db.execute('SELECT role FROM filing_entities')}
        self.assertEqual(roles,{'catalog_subject'})
        self.assertEqual(self.store.status()['counts']['securities'],1)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM jobs').fetchone()[0],0)

    def test_companyfacts_decimal_json_no_float_and_currencies_separate(self):
        raw='{"cik":1,"facts":{"us-gaap":{"Assets":{"units":{"USD":[{"val":9007199254740993.1234567,"accn":"0000000001-26-000001","end":"2025-12-31"}],"EUR":[{"val":0,"accn":"0000000001-26-000001","end":"2025-12-31"}]}}}}}'
        p=self.zip('facts.zip',{'CIK0000000001.json':raw})
        import_companyfacts(self.store,p)
        values=dict(self.store.db.execute('SELECT unit,value FROM observations'))
        self.assertEqual(values,{'USD':'9007199254740993.1234567','EUR':'0'})
        import_companyfacts(self.store,p)
        self.assertEqual(self.store.status()['counts']['observations'],2)

    def test_bulk_member_failure_rolls_back_not_partial_success(self):
        p=self.zip('bad.zip',{'num.tsv':'adsh\ttag\tvalue\n000000000126000001\tAssets\t1\n000000000126000002\tAssets\t2\textra\n'})
        with self.assertRaises(ValueError):import_tables(self.store,p,'notes')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM bulk_rows').fetchone()[0],0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM bulk_checkpoints').fetchone()[0],0)

    def test_wrong_zip_and_empty_sec_object_do_not_become_zero_facts(self):
        wrong=self.zip('wrong.zip',{'not-companyfacts.json':'{}'})
        with self.assertRaises(ValueError):import_companyfacts(self.store,wrong)
        empty=self.zip('empty.zip',{'CIK0000000001.json':'{}'})
        r=import_companyfacts(self.store,empty)
        self.assertEqual(r['empty_members'],['CIK0000000001.json'])
        self.assertEqual(self.store.status()['counts']['observations'],0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM structured_availability").fetchone()[0],0)

    def test_null_json_is_invalid_not_an_official_empty_object(self):
        p=self.zip('null.zip',{'CIK0000000001.json':'null'})
        r=import_companyfacts(self.store,p)
        self.assertEqual(len(r['failed_members']),1)
        self.assertFalse(r['empty_members'])

    def test_master_invalid_page_never_means_zero_filings(self):
        with self.assertRaises(ValueError):list(parse_master(b'<html>Access Denied</html>'))
        b=b'CIK|Company Name|Form Type|Date Filed|Filename\n1|Foreign|40-F|1999-01-01|edgar/data/1/0000000001-99-000001.txt\n'
        self.assertEqual(list(parse_master(b))[0]['form'],'40-F')
        self.assertIn('ownership',refresh_reasons('SCHEDULE 13D/A'))
        self.assertIn('financials',refresh_reasons('6-K/A'))

    def test_ownership_joint_reporting_not_duplicated_and_identity_is_issuer(self):
        body=b'''<ownershipDocument><documentType>4</documentType><issuer><issuerCik>0000000001</issuerCik></issuer>
        <reportingOwner><reportingOwnerId><rptOwnerCik>9</rptOwnerCik></reportingOwnerId></reportingOwner>
        <reportingOwner><reportingOwnerId><rptOwnerCik>8</rptOwnerCik></reportingOwnerId></reportingOwner>
        <nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-01-01</value></transactionDate><transactionAmounts>
        <transactionShares><value>100.00000001</value></transactionShares></transactionAmounts><postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>0</value></sharesOwnedFollowingTransaction></postTransactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>'''
        r=parse_ownership(body);trades=[x for x in r['observations'] if x['kind']=='insider_transaction']
        self.assertEqual(len(trades),1);self.assertEqual(trades[0]['issuer_cik'],'1')
        self.assertEqual(trades[0]['value'],'100.00000001');self.assertEqual(trades[0]['data']['post_balance'],'0')
        self.assertEqual(len(trades[0]['data']['owners']),2)

    def test_npx_split_votes_do_not_repeat_total_or_guess_issuer(self):
        b=b'''<proxyVoteTable xmlns="http://www.sec.gov/edgar/document/npxproxy/informationtable"><proxyTable><issuerName>X</issuerName><cusip>123456789</cusip>
        <meetingDate>05/20/2026</meetingDate><sharesVoted>100</sharesVoted><sharesOnLoan>4</sharesOnLoan><vote>
        <voteRecord><howVoted>FOR</howVoted><sharesVoted>60</sharesVoted></voteRecord>
        <voteRecord><howVoted>AGAINST</howVoted><sharesVoted>40</sharesVoted></voteRecord></vote></proxyTable></proxyVoteTable>'''
        votes=[r for r in parse_npx(b)['observations'] if r['kind']=='proxy_vote'];self.assertEqual([v['value'] for v in votes],['60','40'])
        self.assertTrue(all(v.get('issuer_cik') is None for v in votes))

    def test_ix_context_units_sign_scale_dimensions_and_unsupported(self):
        b=b'''<html xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12"><body><xbrli:context id="c"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier><xbrli:segment>
        <xbrldi:explicitMember dimension="x:GeographicAxis">x:EuropeMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
        <xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
        <xbrli:unit id="u"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>
        <ix:nonFraction name="x:Revenue" contextRef="c" unitRef="u" format="ixt:num-comma-decimal" scale="3" sign="-">1.234,50</ix:nonFraction>
        <ix:nonFraction name="x:Other" contextRef="missing" unitRef="u">2</ix:nonFraction></body></html>'''
        r=parse_ix(b,self.filing('20-F'));self.assertEqual(r['observations'][0]['value'],'-1234500.00')
        self.assertEqual(r['observations'][0]['data']['unit']['measures'],['iso4217:EUR'])
        self.assertEqual(r['observations'][0]['dimensions']['members'][0]['member'],'x:EuropeMember')
        self.assertEqual(r['issues'][0]['category'],'MISSING_CONTEXT')

    def test_amended_8k_and_negated_narrative_are_not_confirmed_events(self):
        r=parse_narrative(b'<html><p>There is no material weakness. A shelf registration permits $100 million.</p></html>',
                          dict(self.filing('8-K/A'),items='1.05,3.02'))
        events=[x for x in r['observations'] if x['kind']=='risk_event']
        self.assertEqual({x['concept'] for x in events},{'cybersecurity_incident','unregistered_equity_sale'})
        clues=[x for x in r['observations'] if x['kind']=='risk_clue'];self.assertEqual(clues[0]['quality'],'candidate_only')
        offers=[x for x in r['observations'] if x['kind']=='offering'];self.assertIsNone(offers[0]['data']['amount_mentions'][0]['currency'])

    def test_reject_xml_entities_and_unofficial_redirect_targets(self):
        with self.assertRaises(ValueError):load(b'<!DOCTYPE x [<!ENTITY a "1">]><x>&a;</x>')
        for url in ['http://www.sec.gov/a','https://www.sec.gov.evil.test/a','https://www.sec.gov:444/a','https://user@www.sec.gov/a']:
            with self.assertRaises(ValueError):validate_url(url)

    def test_fixed_zero_is_reported_transform_not_missing_number(self):
        b=b'''<html xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12"><body><xbrli:context id="c"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context><xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit><ix:nonFraction name="x:Loss" contextRef="c" unitRef="u" format="ixt:fixed-zero">N/A</ix:nonFraction></body></html>'''
        r=parse_ix(b,self.filing('20-F'));self.assertEqual(r['observations'][0]['value'],'0');self.assertFalse(r['issues'])


if __name__=='__main__':unittest.main()
