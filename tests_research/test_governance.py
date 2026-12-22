import binascii
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sec_research.beneficial_actions import parse_actions
from sec_research.correspondence import parse_letter,threads
from sec_research.identifiers import cusip_valid,isin_valid,map_votes
from sec_research.legacy_beneficial import parse_cover
from sec_research.pdftext import decode_submission_payload,extract
from sec_research.store import Store
from sec_research.submission_identity import inspect
from sec_research.xmlparse import parse_npx,result
from sec_research.pipeline import parse_document


class Governance(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.store=Store(self.root/'db.sqlite')
    def tearDown(self):self.store.close();self.tmp.cleanup()

    def test_legacy_cover_footnote_and_missing_field_do_not_become_row_ordinal(self):
        b=b'''<html><p>1 Names of Reporting Persons</p><p>Example LLC</p><p>7 Sole Voting Power</p><p>0</p>
        <p>8 Shared Voting Power</p><p>9 Sole Dispositive Power</p><p>7</p><p>10 Shared Dispositive Power</p><p>-0-</p>
        <p>11 Aggregate Amount Beneficially Owned by Each Reporting Person</p><p>9,007,199,254,740,993 (See Items 3, 4 and 5)</p>
        <p>13 Percent of Class Represented by Amount in Row (11)</p><p>79.6% (See Item 5)*</p><p>14 Type of Reporting Person</p><p>OO</p>
        <p>Item 1. Security and Issuer</p></html>'''
        row=next(r for r in parse_cover(b,{'form':'SC 13D'},'1')['observations'] if r['kind']=='beneficial')
        self.assertEqual(row['value'],'9007199254740993');self.assertIsNone(row['data']['reported_powers']['shared_voting'])
        self.assertEqual(row['data']['reported_powers']['sole_dispositive'],'7')
        self.assertEqual(row['data']['reported_powers']['percent_class'],'79.6')

    def test_ascii_vertical_title_and_reverse_cusip(self):
        b=b'''82980K107
---------------------
(CUSIP Number)
1 NAME OF REPORTING PERSON
JANA PARTNERS LLC
7 SOLE VOTING POWER
10,676,665
NUMBER OF             8 SHARED VOTING POWER
SHARES
BENEFICIALLY                  -0-
9 SOLE DISPOSITIVE POWER
REPORTING
PERSON WITH                   10,676,665
10 SHARED DISPOSITIVE POWER
-0-
11 AGGREGATE AMOUNT BENEFICIALLY OWNED BY EACH PERSON
10,676,665
13 PERCENT OF CLASS REPRESENTED BY AMOUNT IN ROW (11)
14.5%
14 TYPE OF REPORTING PERSON
IA
<PAGE>
Item 5. Interest in Securities
'''
        r=parse_cover(b,{'form':'SC 13D/A'},'943820');row=next(x for x in r['observations'] if x['kind']=='beneficial')
        self.assertEqual(row['value'],'10676665');self.assertEqual(row['data']['reported_powers']['shared_voting'],'0')
        self.assertEqual(row['data']['reported_powers']['sole_dispositive'],'10676665')
        self.assertTrue(any(x['kind']=='security_identifier' and x['data']['check_digit_valid'] for x in r['observations']))

    def test_13g_type_and_reserved_rights_never_imply_activism(self):
        b=b'<html><p>Item 4. Purpose of Transaction</p><p>The Reporting Persons may consider seeking board representation from time to time.</p></html>'
        self.assertFalse(parse_actions(b,{'form':'SC 13G'})['observations'])
        rows=parse_actions(b,{'form':'SC 13D'})['observations'];self.assertTrue(all(r['concept']!='reported_action' for r in rows))

    def test_wrapped_ascii_item4_action_and_exhibit_routing(self):
        b=b'Item 4. Purpose of Transaction\n\nThe Reporting Persons delivered\na letter seeking board representation.\n\nItem 5. Interest in Securities\n'
        r=parse_actions(b,{'form':'SC 13D'})
        self.assertTrue(any(x['concept']=='reported_action' for x in r['observations']))
        attachment=b'<html><p>Joint Filing Agreement</p><p>Each person agrees to this joint filing.</p></html>'
        parsers=parse_document(attachment,{'form':'SC 13D'},'EX-99.1','1')
        self.assertEqual([p['parser'] for p in parsers],['beneficial_attachment','contracts','depositary','subsidiaries','repurchases','trading_plans'])
        self.assertFalse(any(r['kind']=='beneficial' for p in parsers for r in p['observations']))

    def add_letter(self,acc,form,day,reference='',company='1',public='2024-06-14',suffix=''):
        source=[('header',day),('file','File No. 001-12345')]
        if reference:source.append(('reference',reference))
        source.extend([('question','1. Please provide a detailed explanation of the revenue recognition policy and the quantitative reconciliation for each category of services for every financial period presented.'),('response','Response: The requested details are set out below.')])
        f={'accession':acc,'form':form,'public_release_date':public}
        parsed=parse_letter(b'',f,company,source)
        self.store.ingest((acc+suffix).encode(),'https://www.sec.gov/'+acc+suffix,f,parsed)

    def test_correspondence_thread_uses_explicit_reference_and_public_release(self):
        self.add_letter('0000000001-24-000001','UPLOAD','March 6, 2024')
        self.add_letter('0000000001-24-000002','CORRESP','March 20, 2024','We respond to your comment letter dated March 6, 2024.')
        self.assertEqual(len(threads(self.store,'1')['links']),1)
        self.assertEqual(threads(self.store,'1','2024-03-21')['links'],[])
        self.assertEqual(len(threads(self.store,'1','2024-06-14')['links']),1)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM correspondence').fetchone()[0],4)

    def test_correspondence_ambiguous_dates_and_other_issuer_are_not_joined(self):
        self.add_letter('0000000001-24-000001','UPLOAD','March 6, 2024')
        self.add_letter('0000000001-24-000003','UPLOAD','March 6, 2024')
        self.add_letter('0000000001-24-000002','CORRESP','March 20, 2024','We respond to your letter dated March 6, 2024.')
        r=threads(self.store,'1');self.assertFalse(r['links']);self.assertEqual(r['unresolved'][0]['reason'],'ambiguous')

    def test_correspondence_future_reference_and_unknown_reply_date_require_review(self):
        self.add_letter('0000000001-24-000001','UPLOAD','March 6, 2024')
        for day in ('March 5, 2024','Date unavailable'):
            with self.subTest(day=day):
                self.add_letter('0000000001-24-000002','CORRESP',day,'We respond to your comment letter dated March 6, 2024.',suffix=day)
                report=threads(self.store,'1');self.assertFalse(report['links'])
                self.assertEqual(report['unresolved'][0]['reason'],'response_date_unknown_or_reference_in_future')

    def test_correspondence_explicit_response_preserves_answer(self):
        self.add_letter('0000000001-24-000001','UPLOAD','March 6, 2024')
        self.add_letter('0000000001-24-000002','CORRESP','March 20, 2024','We respond to your comment letter dated March 6, 2024.')
        pairs=threads(self.store,'1')['question_response_pairs']
        self.assertEqual(len(pairs),1);self.assertEqual(pairs[0]['response_excerpt'],'The requested details are set out below.')
        self.assertEqual(pairs[0]['boundary_basis'],'exact_reproduced_question_and_explicit_response_marker')

    def test_response_comma_in_wrapped_question_is_not_response_marker(self):
        parsed=parse_letter(b'',{'form':'UPLOAD'},'1',[('d','March 6, 2024'),('f','File No. 001-12345'),('q','1. As part of your'),('q2','response, please provide a reconciliation.')])
        item=next(r for r in parsed['observations'] if r['kind']=='correspondence_item')
        self.assertIn('response, please',item['data']['question']);self.assertEqual(item['data']['response'],'')

    def test_private_to_public_header_records_two_distinct_days(self):
        body=b'''<SEC-DOCUMENT>a.txt : 20240614
<SEC-HEADER>x
<PRIVATE-TO-PUBLIC>
CONFORMED SUBMISSION TYPE: UPLOAD
FILED AS OF DATE: 20240306
FILED FOR:
 CENTRAL INDEX KEY: 320193
</SEC-HEADER>'''
        issuer,r=inspect(body,{'form':'UPLOAD'});self.assertEqual(issuer,'320193')
        timing=next(x['data'] for x in r['observations'] if x['kind']=='submission_timing')
        self.assertEqual(timing['filed_as_of_date'],'2024-03-06');self.assertEqual(timing['public_release_date'],'2024-06-14')

    def test_uuencoded_pdf_bytes_and_truncation(self):
        raw=b'%PDF-1.5\nexample bytes\n%%EOF';encoded=b'<PDF>\nbegin 644 letter\n'+binascii.b2a_uu(raw)+b'`\nend\n</PDF>'
        self.assertEqual(decode_submission_payload(encoded)[0],raw)
        with self.assertRaises(ValueError):decode_submission_payload(encoded.replace(b'end\n',b''))

    def test_pdf_native_pages_keep_locations_without_retaining_original(self):
        outputs=[subprocess.CompletedProcess([],0,stdout=b'Pages: 2\n'),subprocess.CompletedProcess([],0,stdout=b'March 6, 2024\n\nFirst page of a sufficiently long native text letter with a question.\fSecond page of the native text letter with enough words for extraction.\f')]
        with patch('sec_research.pdftext.subprocess.run',side_effect=outputs),patch('sec_research.pdftext.shutil.which',return_value='/tool'):
            r=extract(b'%PDF fixture',temp_root=self.root/'pdf-temp')
        self.assertTrue(r['native_only']);self.assertEqual(len(r['pages']),2)
        self.assertTrue(r['blocks'][0][0].startswith('pdf/page[1]'))
        self.assertEqual(list((self.root/'pdf-temp').iterdir()),[])

    def cover(self,typ):
        return ('<edgarSubmission><headerData><registrantType>IM</registrantType><filerInfo><filer><issuerCredentials><cik>1840735</cik></issuerCredentials></filer></filerInfo></headerData><formData><coverPage><reportInfo><reportType>'+typ+'</reportType><noticeExplanation>Policy not to vote</noticeExplanation></reportInfo></coverPage></formData></edgarSubmission>').encode()

    def test_npx_notice_is_not_a_missing_vote_table_and_filer_is_not_issuer(self):
        r=parse_npx(self.cover('INSTITUTIONAL MANAGER NOTICE REPORT'))
        self.assertFalse(r['issues']);row=r['observations'][0]
        self.assertEqual(row['owner_cik'],'1840735');self.assertIsNone(row.get('issuer_cik'))
        self.assertTrue(row['data']['notice_only'])
        self.assertTrue(parse_npx(self.cover('INSTITUTIONAL MANAGER VOTING REPORT'))['issues'])
        self.assertFalse(parse_npx(self.cover('INSTITUTIONAL MANAGER VOTING REPORT'),{'npx_information_table_present':True})['issues'])

    def test_npx_parent_total_is_not_inferred_from_first_vote(self):
        b=b'<proxyVoteTable><proxyTable><issuerName>X</issuerName><vote><voteRecord><howVoted>FOR</howVoted><sharesVoted>60</sharesVoted></voteRecord></vote></proxyTable></proxyVoteTable>'
        r=parse_npx(b);proposal=next(x for x in r['observations'] if x['kind']=='proxy_proposal')
        self.assertIsNone(proposal['data']['total_shares_voted'])

    def test_identifier_checks_and_no_name_based_issuer_mapping(self):
        self.assertTrue(cusip_valid('037833100'));self.assertFalse(cusip_valid('037833101'))
        self.assertTrue(isin_valid('US0378331005'));self.assertFalse(isin_valid('US0378331006'))
        row={'kind':'proxy_vote','event_date':'2026-05-20','locator':'/vote','data':{'issuer_name':'Apple Inc.','cusip':'037833100','isin':'US0378331005'}}
        self.store.ingest(b'vote','https://www.sec.gov/vote',{'accession':'0000000001-26-000001','form':'N-PX'},result('test',[row]))
        mapped=map_votes(self.store)['votes'][0];self.assertEqual(mapped['state'],'unresolved_identifier');self.assertIsNone(mapped['issuer_cik'])

    def test_identifier_observation_without_validity_is_not_all_history_mapping(self):
        rows=[{'kind':'security_identifier','issuer_cik':'320193','concept':'CUSIP','locator':'/id',
               'data':{'scheme':'CUSIP','identifier':'037833100','check_digit_valid':True,'observed_on':'2026-06-01','valid_from':None,'valid_to':None}},
              {'kind':'proxy_vote','event_date':'2026-05-20','locator':'/vote','data':{'cusip':'037833100','isin':'US0378331005'}}]
        self.store.ingest(b'source','https://www.sec.gov/source',{'accession':'0000000001-26-000001','form':'N-PX'},result('test',rows))
        row=map_votes(self.store)['votes'][0];self.assertEqual(row['state'],'candidate_requires_temporal_review');self.assertIsNone(row['issuer_cik'])
        self.assertEqual(self.store.db.execute("SELECT issuer_cik FROM observations WHERE kind='proxy_vote'").fetchone()[0],None)

    def test_npx_series_and_manager_serial_are_scoped_to_same_filing(self):
        f={'accession':'0000000001-26-000001','form':'N-PX'}
        rows=[{'kind':'npx_cover','locator':'/cover','data':{'filer_cik':'1540305','report_type':'FUND VOTING REPORT',
           'series':[{'series_id':'S000065066','name':'Fund A','lei':'same'},{'series_id':'S000073033','name':'Fund B','lei':'same'}],
           'included_managers':[{'serial_no':'95','form13f_file_number':'028-21631','name':'Manager','cik':None}]}},
          {'kind':'proxy_vote','locator':'/vote','event_date':'2026-05-20','data':{'cusip':'037833100','series':[{'seriesId':['S000073033']}],
            'managers':[{'otherManagers':[{'otherManager':['95']}]}]}}]
        self.store.ingest(b'fund','https://www.sec.gov/fund',f,result('test',rows));r=map_votes(self.store)['votes'][0]
        cover=r['filer_covers'][0]
        self.assertEqual([x['series_id'] for x in cover['matched_series']],['S000073033'])
        self.assertIsNone(cover['matched_included_managers'][0]['cik']);self.assertIsNone(r['issuer_cik'])

    def test_explicit_identifier_interval_does_not_leak_to_older_votes(self):
        f={'accession':'0000000001-26-000001','form':'N-PX'}
        rows=[{'kind':'security_identifier','issuer_cik':'320193','locator':'/id','concept':'CUSIP','data':{'scheme':'CUSIP','identifier':'037833100',
          'check_digit_valid':True,'valid_from':'2026-01-01','valid_to':'2026-12-31'}},
          {'kind':'proxy_vote','locator':'/new','event_date':'2026-05-20','data':{'cusip':'037833100'}},
          {'kind':'proxy_vote','locator':'/old','event_date':'2010-05-20','data':{'cusip':'037833100'}}]
        self.store.ingest(b'interval','https://www.sec.gov/interval',f,result('test',rows))
        states={r['meeting_date']:r['state'] for r in map_votes(self.store)['votes']}
        self.assertEqual(states['2026-05-20'],'resolved_explicit_interval');self.assertEqual(states['2010-05-20'],'outside_verified_identifier_intervals')

    def test_expired_identifier_for_other_issuer_does_not_conflict_with_explicit_current_interval(self):
        f={'accession':'0000000001-26-000001','form':'N-PX'}
        rows=[{'kind':'security_identifier','issuer_cik':c,'locator':'/id/'+c,'concept':'CUSIP','data':{'scheme':'CUSIP','identifier':'037833100','check_digit_valid':True,'valid_from':start,'valid_to':end}}
              for c,start,end in [('1','2000-01-01','2001-01-01'),('2','2026-01-01','2026-12-31')]]
        rows.append({'kind':'proxy_vote','locator':'/vote','event_date':'2026-05-20','data':{'cusip':'037833100'}})
        self.store.ingest(b'two-intervals','https://www.sec.gov/intervals',f,result('test',rows));r=map_votes(self.store)['votes'][0]
        self.assertEqual(r['state'],'resolved_explicit_interval');self.assertEqual(r['issuer_cik'],'2')


if __name__=='__main__':unittest.main()
