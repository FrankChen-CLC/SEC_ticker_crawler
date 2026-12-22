import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(body):
    return hashlib.sha256(body).hexdigest()


def cik(value):
    s = str(value or "").strip()
    if not re.fullmatch(r"\d{1,10}", s) or not int(s):
        return None
    return str(int(s))


def accession(value):
    s = str(value or "").strip()
    if re.fullmatch(r"\d{18}", s):
        return s[:10] + "-" + s[10:12] + "-" + s[12:]
    return s if re.fullmatch(r"\d{10}-\d{2}-\d{6}", s) else None


def number(value, scale=0, sign=None):
    """Exact decimal text. Missing and invalid are NULL, never zero or float."""
    if isinstance(value,float):
        raise ValueError("Binary float input would lose source precision")
    if isinstance(value,Decimal):
        if not value.is_finite():return None
        value=format(value,"f")
    s = str(value if value is not None else "").strip().replace("\u2212", "-").replace("\u00a0", "")
    if not s or s.lower() in {"n/a", "na", "none", "null", "-", "—", "indefinite"}:
        return None
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+", s):
        return None
    try:
        scale = int(scale)
        if abs(scale) > 100:
            return None
        with localcontext() as ctx:
            ctx.prec = max(80, len(s) + abs(scale) + 10)
            v = Decimal(s.replace(",", "")) * (Decimal(10) ** scale)
            if sign == "-":
                v = -v
            return format(v, "f")
    except (InvalidOperation, ValueError):
        return None


def date(value):
    s = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def boolean(value):
    s = str(value or "").strip().lower()
    return True if s in {"1", "true", "yes"} else False if s in {"0", "false", "no"} else None


def base_form(form):
    return str(form).upper().removesuffix("/A") if hasattr(str, "removesuffix") else re.sub(r"/A$", "", str(form).upper())
