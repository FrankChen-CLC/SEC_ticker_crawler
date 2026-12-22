import tempfile
import unittest
from pathlib import Path
from sec_research.subsidiaries import parse,history,ownership
from sec_research.pipeline import ingest_document,parse_document
from sec_research.store import Store


def document(rows,header='<td>Name of Subsidiary</td><td>Jurisdiction of Incorporation</td><td>Percentage of Ownership</td>',prefix='',suffix=''):
    return ('<html><body><p>Exhibit 21.1</p><p>Subsidiaries of Parent, Inc.</p>'+prefix+'<table><tr>'+header+'</tr>'+rows+'</table>'+suffix+'</body></html>').encode()


class SubsidiariesTests(unittest.TestCase):
    def parse(self,body,typ='EX-21.1',form='10-K'):
        return parse(body,{'form':form,'report_date':'2025-12-31'},'1',typ)
    def entities(self,result):return [r for r in result['observations'] if r['kind']=='subsidiary_entity']
    def test_exact_ownership_parent_and_not_automatic_graph(self):
        r=self.parse(document('<tr><td>Child LLC</td><td>Delaware</td><td>99.125% Owned by Intermediate LLC</td></tr>'))
        row=self.entities(r)[0];o=row['data']['ownership'][0]
        self.assertEqual(o['percentage'],'99.125');self.assertEqual(row['data']['direct_owner_names_reported'],['Intermediate LLC'])
        self.assertFalse(row['data']['parent_relationship_resolved']);self.assertIsNone(row['data']['subsidiary_cik'])
    def test_omitted_subsidiaries_are_not_complete_registry(self):
        r=self.parse(document('<tr><td>Child</td><td>Ireland</td><td></td></tr>',suffix='<p>Other subsidiaries are omitted because they are not significant.</p>'))
        cover=r['observations'][0]['data'];self.assertTrue(cover['omission_stated']);self.assertFalse(cover['complete_group_registry'])
        self.assertEqual(self.entities(r)[0]['data']['ownership'][0]['percentage'],None)
    def test_foreign_exhibit_eight_requires_annual_form_and_title(self):
        body=document('<tr><td>Foreign Child</td><td>Taiwan</td><td></td></tr>')
        self.assertEqual(len(self.entities(self.parse(body,'EX-8.1','20-F'))),1)
        self.assertEqual(self.parse(body,'EX-8.1','F-4')['status'],'not_applicable')
        self.assertEqual(self.parse(b'<html><p>Exhibit 8.1 Tax opinion</p></html>','EX-8.1','20-F')['status'],'not_applicable')
    def test_merger_exhibit_filename_cannot_override_type(self):
        body=document('<tr><td>MergerCo</td><td>Delaware</td><td></td></tr>')
        r=parse_document(body,{'form':'8-K'},'EX-2.1','1',source_uri='https://www.sec.gov/Archives/edgar/data/1/ex21.htm')
        self.assertFalse(any(row['kind']=='subsidiary_entity' for p in r for row in p['observations']))
    def test_rowspan_and_spacer_columns(self):
        b=document('<tr><td>A</td><td></td><td rowspan="2">Ireland</td></tr><tr><td>B</td><td></td></tr>',
            header='<td></td><td></td><td>Jurisdictionof Incorporation</td>')
        rows=self.entities(self.parse(b));self.assertEqual([r['data']['jurisdiction_reported'] for r in rows],['Ireland','Ireland'])
    def test_as_of_only_explicit_heading_not_omission_footnote(self):
        b=document('<tr><td>A</td><td>China</td><td></td></tr>',prefix='<p>As of February 1, 2025</p>',suffix='<p>Other subsidiaries were omitted as of December 31, 2024.</p>')
        self.assertEqual(self.entities(self.parse(b))[0]['data']['disclosure_as_of'],'2025-02-01')
        b=document('<tr><td>A</td><td>China</td><td></td></tr>',suffix='<p>Other subsidiaries were omitted as of December 31, 2024.</p>')
        self.assertIsNone(self.entities(self.parse(b))[0]['data']['disclosure_as_of'])
    def test_vietnam_not_vie_and_vie_scope_requires_review(self):
        b=document('<tr><td>Vietnam Entity</td><td>Vietnam</td><td></td></tr>')
        self.assertEqual(self.parse(b)['status'],'parsed')
        b=document('<tr><td>Entity</td><td>China</td><td></td></tr>',suffix='<p>Includes variable interest entities (VIEs).</p>')
        self.assertEqual(self.entities(self.parse(b))[0]['data']['relationship_classification'],'requires_review_subsidiary_or_VIE')
        self.assertEqual(self.parse(b)['status'],'review')
    def test_ranges_inequalities_invalid_percentages_no_invented_number(self):
        for value in ['less than 50%','51% to 100%','approximately 80%','-5%','101%','1,000%']:
            self.assertIsNone(ownership(value,'Percentage of Ownership')['percentage'],value)
        self.assertTrue(ownership('100% (1)','Percentage of Ownership')['qualification_requires_review'])
    def test_plain_text_table_and_unknown_layout(self):
        b=b'Exhibit 21\nSubsidiaries of Parent\nName of Subsidiary    Jurisdiction of Incorporation    Percentage of Ownership\nChild LLC    Delaware    75%\n'
        self.assertEqual(self.entities(self.parse(b))[0]['data']['ownership'][0]['percentage'],'75')
        b=b'Exhibit 21\nSubsidiaries of Parent\nA\nB\n'
        self.assertTrue(self.parse(b)['issues']);self.assertFalse(self.entities(self.parse(b)))
    def test_unsupported_extra_column_not_silently_discarded(self):
        b=document('<tr><td>Child</td><td>Ireland</td><td>55%</td><td>Special restriction</td></tr>')
        r=self.parse(b);self.assertEqual(r['status'],'review');self.assertEqual(self.entities(r)[0]['data']['extra_columns'],['Special restriction'])
    def test_ingest_query_public_time_unknown_and_revision_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/'db.sqlite');b=document('<tr><td>Child</td><td>Ireland</td><td>50%</td></tr>')
            for n,accepted in [(1,'2025-01-01T00:00:00Z'),(2,None)]:
                f={'form':'10-K' if n==1 else '10-K/A','accession':'0000000001-25-00000'+str(n),'accepted_at':accepted}
                ingest_document(s,b,'https://www.sec.gov/child'+str(n),f,'1','EX-21')
            self.assertEqual(len(history(s,'1')['rows']),4)
            self.assertEqual(len(history(s,'1',as_of='2025-01-02T00:00:00Z')['rows']),2)
            self.assertEqual(history(s,'1',as_of='2024-01-01T00:00:00Z')['rows'],[])
            self.assertTrue(history(s,'1',limit=1)['has_more']);s.close()
    def test_entity_expansion_rejected(self):
        with self.assertRaises(ValueError):self.parse(b'<!ENTITY x SYSTEM "https://example.com">')
    def test_unrelated_binary_text_not_dispatched_as_subsidiary(self):
        self.assertEqual(parse(b'ordinary legacy text \x96',{'form':'10-K'})['status'],'not_applicable')
        r=self.parse(b'Exhibit 21\nSubsidiaries of Parent\nUnknown name \x96')
        self.assertEqual(r['status'],'unsupported');self.assertEqual(r['issues'][0]['category'],'SUBSIDIARY_TEXT_ENCODING_PENDING')
    def test_cli_foreign_standalone_attachment_type(self):
        import io
        from contextlib import redirect_stdout
        from sec_research.cli import main
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'file.html';db=Path(d)/'db.sqlite'
            p.write_bytes(document('<tr><td>Foreign Child</td><td>Taiwan</td><td></td></tr>'))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--db',str(db),'parse-file',str(p),'--form','20-F','--accession','0000000001-25-000001','--source-url','https://www.sec.gov/example.htm','--verified-issuer','1','--document-type','EX-8.1']),0)
            s=Store(db);self.assertEqual(len(history(s,'1')['rows']),2);s.close()


if __name__=='__main__':unittest.main()
