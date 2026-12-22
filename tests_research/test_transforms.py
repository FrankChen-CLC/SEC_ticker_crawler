import unittest
from sec_research.transforms import english_cardinal
from sec_research.filingparse import parse_ix


class Transforms(unittest.TestCase):
    def test_sec_official_cardinal_examples_and_precision(self):
        self.assertEqual(english_cardinal('nineteen hundred forty-four'),'1944')
        self.assertEqual(english_cardinal('Seventy Thousand and one'),'70001')
        self.assertEqual(english_cardinal('one quintillion one'),'1000000000000000001')
        self.assertEqual(english_cardinal('zero'),'0')
        for text in ['one and one-half','one hundred and','one thousand thousand','one point five','ten 10','not one','one million one billion']:
            self.assertIsNone(english_cardinal(text),text)

    def source(self,namespace,text,fmt='numwordsen'):
        return ('''<html xmlns:t="'''+namespace+'''"><body><xbrli:context id="c"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context><xbrli:unit id="u"><xbrli:measure>shares</xbrli:measure></xbrli:unit><ix:nonFraction name="x:Count" contextRef="c" unitRef="u" format="t:'''+fmt+'''" scale="0">'''+text+'''</ix:nonFraction></body></html>''').encode()

    def test_namespace_is_not_ignored_and_failed_field_is_structured(self):
        good=parse_ix(self.source('http://www.sec.gov/inlineXBRL/transformation/2015-08-31','three'),{'form':'20-F'})
        self.assertEqual(good['observations'][0]['value'],'3')
        bad=parse_ix(self.source('https://example.test/other-transform','three'),{'form':'20-F'})
        self.assertEqual(bad['issues'][0]['category'],'UNSUPPORTED_IX_TRANSFORM_NAMESPACE')
        row=bad['observations'][0]
        self.assertEqual(row['kind'],'financial_fact_unparsed');self.assertEqual(row['data']['raw'],'three')
        self.assertEqual(row['data']['context']['issuer_cik'],'1')


if __name__=='__main__':unittest.main()
