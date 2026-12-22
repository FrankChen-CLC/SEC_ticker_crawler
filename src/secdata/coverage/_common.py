"""Shared helpers for the coverage suite modules.

Everything here is stdlib-only (production used bs4/lxml + MySQL helpers;
those are replaced by these compact equivalents).  Numeric values stay
EXACT decimal strings end to end — never binary floats.

Upstream parsing rules preserved from production ``core/parsers.py``:
dash/blank values parse to None (never fabricate 0), parenthesised negatives,
currency-symbol stripping, exact scale words, ISO/MDY/DMY date extraction.
"""
import re
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path

from ..ticker import archive_url, cik10, index_json_url  # noqa: F401 (re-used)

__all__ = [
    "normalize_space", "parse_decimal_str", "scale_decimal_str",
    "detect_currency", "parse_date_iso", "snippet_around", "read_universe",
    "html_to_clean_text", "extract_html_tables", "parse_filing_index_htm",
    "fetch_exhibits", "now_iso", "cik10", "archive_url", "index_json_url",
]

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_DASH_VALUES = frozenset({"", "-", "--", "---", "—", "–", "−", "n/a", "na",
                          "nil", "none", "."})
_DATE_ISO_RE = re.compile(
    r"\b(19\d{2}|20\d{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])\b")
_DATE_MDY_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.?\s+(\d{1,2}),?\s+(19\d{2}|20\d{2})\b", re.I)
_DATE_DMY_RE = re.compile(
    r"\b(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.?,?\s+(19\d{2}|20\d{2})\b", re.I)
_DATE_SLASH_MDY_RE = re.compile(
    r"\b(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])/(19\d{2}|20\d{2})\b")


def now_iso() -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def normalize_space(text) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ",
                  str(text).replace("\xa0", " ").replace("\u200b", "")).strip()


def parse_decimal_str(raw, allow_paren_neg=True):
    """Exact canonical decimal STRING from any numeric-ish input.

    Returns None for blanks/dashes/unparseable (never fabricates 0).
    """
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return format(raw.normalize(), "f") if raw != 0 else "0"
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        return str(Decimal(str(raw)))
    s = normalize_space(raw)
    if not s or s.lower() in _DASH_VALUES:
        return None
    neg = False
    if allow_paren_neg and s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    s = re.sub(r"^(?:US\$|USD|CAD\$|C\$|HK\$|A\$|S\$|NT\$|RMB|CNY|EUR|GBP|"
               r"JPY|CHF|€|£|¥|\$)\s*", "", s, flags=re.I)
    s = s.replace(",", "").replace("%", "").strip()
    if s.startswith("-"):
        neg = not neg
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()
    if not s or not re.fullmatch(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s):
        return None
    try:
        d = Decimal(s)
        if neg and d != 0:
            d = -d
        out = format(d, "f")
        if "." in out:
            out = out.rstrip("0").rstrip(".")
        return out or "0"
    except InvalidOperation:
        return None


def scale_decimal_str(val_str, scale_word):
    """Apply exact Decimal scaling (thousand/million/billion/trillion)."""
    if val_str is None:
        return None
    if not scale_word:
        return val_str
    w = str(scale_word).strip().lower()
    mult = {
        "thousand": Decimal("1000"), "thousands": Decimal("1000"),
        "k": Decimal("1000"),
        "million": Decimal("1000000"), "millions": Decimal("1000000"),
        "mm": Decimal("1000000"), "mn": Decimal("1000000"), "m": Decimal("1000000"),
        "billion": Decimal("1000000000"), "billions": Decimal("1000000000"),
        "bn": Decimal("1000000000"), "b": Decimal("1000000000"),
        "trillion": Decimal("1000000000000"),
        "trillions": Decimal("1000000000000"),
    }.get(w)
    if mult is None:
        return val_str
    try:
        d = Decimal(val_str) * mult
        out = format(d, "f")
        if "." in out:
            out = out.rstrip("0").rstrip(".")
        return out or "0"
    except InvalidOperation:
        return val_str


def detect_currency(text):
    """Explicit ISO currency code. Bare '$' -> USD_UNSPECIFIED (never guess US$)."""
    if not text:
        return None
    t = str(text).strip()
    patterns = [
        (r"\b(?:US\$|U\.S\.\s*\$|U\.S\.\s*dollars?|USD)\b", "USD"),
        (r"\b(?:CA\$|CAD\$|C\$|CAD|Canadian\s+dollars?)\b", "CAD"),
        (r"\b(?:HK\$|HKD|Hong\s+Kong\s+dollars?)\b", "HKD"),
        (r"\b(?:NT\$|NTD|TWD|New\s+Taiwan\s+dollars?)\b", "TWD"),
        (r"\b(?:A\$|AU\$|AUD|Australian\s+dollars?)\b", "AUD"),
        (r"\b(?:S\$|SGD|Singapore\s+dollars?)\b", "SGD"),
        (r"\b(?:RMB|CNY|Renminbi|Chinese\s+Yuan)\b", "CNY"),
        (r"\b(?:EUR|Euros?)\b|€", "EUR"),
        (r"\b(?:GBP|Pounds?\s+Sterling)\b|£", "GBP"),
        (r"\b(?:JPY|Japanese\s+Yen)\b", "JPY"),
        (r"\b(?:CHF|Swiss\s+Francs?)\b", "CHF"),
        (r"\b(?:KRW|Korean\s+Won)\b|₩", "KRW"),
        (r"\b(?:BRL|R\$|Brazilian\s+Reais|Brazilian\s+Real)\b", "BRL"),
        (r"\b(?:INR|Indian\s+Rupees?)\b|₹", "INR"),
        (r"\b(?:ILS|NIS|New\s+Israeli\s+Shekels?)\b", "ILS"),
        (r"\b(?:SEK|Swedish\s+Krona)\b", "SEK"),
        (r"\b(?:DKK|Danish\s+Krone)\b", "DKK"),
        (r"\b(?:MXN|Mexican\s+Pesos?)\b", "MXN"),
        (r"\b(?:ZAR|South\s+African\s+Rand)\b", "ZAR"),
    ]
    for pat, code in patterns:
        if re.search(pat, t, re.I):
            return code
    if "¥" in t:
        return "JPY_OR_CNY"
    if "$" in t:
        return "USD_UNSPECIFIED"
    return None


def parse_date_iso(text):
    """Any common filing date format -> ISO YYYY-MM-DD, else None."""
    if not text:
        return None
    s = normalize_space(text)
    m = _DATE_ISO_RE.search(s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _DATE_MDY_RE.search(s)
    if m:
        mon = _MONTHS.get(m.group(1).lower()[:3], _MONTHS.get(m.group(1).lower(), 0))
        if mon:
            return "%04d-%02d-%02d" % (int(m.group(3)), mon, int(m.group(2)))
    m = _DATE_DMY_RE.search(s)
    if m:
        mon = _MONTHS.get(m.group(2).lower()[:3], _MONTHS.get(m.group(2).lower(), 0))
        if mon:
            return "%04d-%02d-%02d" % (int(m.group(3)), mon, int(m.group(1)))
    m = _DATE_SLASH_MDY_RE.search(s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(3)), int(m.group(1)), int(m.group(2)))
    return None


def snippet_around(text, start, end, radius=180) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    return normalize_space(text[lo:hi])


def read_universe(path):
    """One ticker per line; '#' comments and blank lines ignored."""
    if not path:
        return []
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line.split()[0].upper())
    return out


# ------------------------------------------------------------------- HTML
_SKIP_TAGS = {"script", "style", "noscript", "ix:header"}
_BLOCK_TAGS = {"p", "div", "tr", "table", "br", "li", "h1", "h2", "h3", "h4",
               "h5", "h6", "section", "header", "footer", "ul", "ol"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_clean_text(data) -> str:
    """Strip markup (incl. hidden iXBRL headers) to normalized text lines."""
    text_in = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
    p = _TextExtractor()
    p.feed(text_in)
    p.close()
    lines = [normalize_space(ln) for ln in "".join(p.parts).splitlines()]
    return "\n".join(ln for ln in lines if ln)


class _TableExtractor(HTMLParser):
    """Top-level <table> grids with colspan expansion + preceding-context text."""

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.tables = []
        self._depth = 0
        self._rows = None
        self._row = None
        self._cell = None
        self._colspan = 1
        self._skip = 0
        self._recent = []       # text chunks before the current table
        self._context = ""

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._rows = []
                ctx = [t for t in reversed(self._recent) if t]
                self._context = " | ".join(ctx)[:300]
                self._recent = []
            return
        if self._depth != 1 or self._rows is None:
            return
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
            try:
                self._colspan = max(1, min(20, int(dict(attrs).get("colspan", 1))))
            except (ValueError, TypeError):
                self._colspan = 1

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "table":
            if self._depth == 1 and self._rows:
                self.tables.append({"table_index": len(self.tables),
                                    "context_before": self._context,
                                    "rows": self._rows})
            self._depth = max(0, self._depth - 1)
            self._rows = None if self._depth == 0 else self._rows
            return
        if self._depth != 1 or self._rows is None:
            return
        if tag in ("td", "th") and self._cell is not None:
            val = normalize_space("".join(self._cell))
            self._row.append(val)
            for _ in range(self._colspan - 1):
                self._row.append("")
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(v for v in self._row):
                self._rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        elif self._depth == 0:
            chunk = normalize_space(data)
            if chunk:
                self._recent.append(chunk[:300])
                del self._recent[:-4]


def extract_html_tables(data):
    """All top-level HTML tables -> [{table_index, context_before, rows}]."""
    text_in = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
    p = _TableExtractor()
    p.feed(text_in)
    p.close()
    return p.tables


def parse_filing_index_htm(html):
    """Rows of the SEC filing index (``tableFile``) as exhibit tuples:
    (seq, description, filename, doc_type, size)."""
    out = []
    for tbl in extract_html_tables(html):
        rows = tbl["rows"]
        if not rows:
            continue
        header = " ".join(rows[0]).lower()
        if "document" not in header or "type" not in header:
            continue
        for r in rows[1:]:
            if len(r) < 4:
                continue
            fname = normalize_space(r[2]).split()[0] if normalize_space(r[2]) else ""
            if not fname:
                continue
            out.append((normalize_space(r[0]), normalize_space(r[1])[:300],
                        fname, normalize_space(r[3]).upper(),
                        normalize_space(r[4]) if len(r) > 4 else ""))
        if out:
            break
    return out


def fetch_exhibits(client, cik, accession):
    """Exhibit list for a filing: ``-index.htm`` tableFile first (exact
    EX-21.1 vs EX-2.1 document types), index.json fallback."""
    exhibits = []
    try:
        html = client.get_text(archive_url(cik, accession,
                                   accession + "-index.htm"))
        exhibits = [
            {"seq": seq, "description": desc, "filename": fname.split()[0],
             "type": dtype, "size": size,
             "url": archive_url(cik, accession, fname.split()[0])}
            for seq, desc, fname, dtype, size in parse_filing_index_htm(html)
        ]
    except Exception:
        exhibits = []
    if exhibits:
        return exhibits
    try:
        payload = client.get_json(index_json_url(cik, accession))
    except Exception:
        return []
    for item in (payload.get("directory") or {}).get("item", []):
        name = item.get("name") or ""
        if not name:
            continue
        exhibits.append({"seq": "", "description": "", "filename": name,
                         "type": (item.get("type") or "").upper(),
                         "size": str(item.get("size", "")),
                         "url": archive_url(cik, accession, name)})
    return exhibits