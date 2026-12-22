"""Queryable joins on official bulk tables without duplicating all source rows.

Dimensions, taxonomy versions, issuer, as-filed period and package identity are
kept. These views do not invent presentation trees or sum overlapping cohorts.
"""
from .bulk import TABLE_SCHEMA

VIEWS="""
CREATE VIEW IF NOT EXISTS notes_numeric AS
 SELECT n.package_sha256,n.member,n.row_number,n.accession,s.cik issuer_cik,
 n.tag,n.taxonomy_version,n.dimh,
 json_extract(n.data,'$.value') reported_value,
 json_extract(n.data,'$.uom') unit,
 json_extract(n.data,'$.ddate') period_end_raw,
 json_extract(n.data,'$.qtrs') duration_quarters_raw,
 json_extract(n.data,'$.coreg') co_registrant,
 json_extract(s.data,'$.filed') filed_date_raw,
 json_extract(s.data,'$.form') form,
 d.data dimensions_data,n.data numeric_fields,p.uri package_uri
 FROM bulk_rows n JOIN bulk_packages p ON p.sha256=n.package_sha256 AND p.dataset='notes'
 LEFT JOIN bulk_rows s INDEXED BY bulk_package_accession ON s.package_sha256=n.package_sha256 AND s.accession=n.accession
 AND (lower(s.member)='sub.tsv' OR lower(s.member) LIKE '%/sub.tsv')
 LEFT JOIN bulk_rows d ON d.package_sha256=n.package_sha256 AND d.dimh=n.dimh
 AND (lower(d.member)='dim.tsv' OR lower(d.member) LIKE '%/dim.tsv')
 WHERE lower(n.member)='num.tsv' OR lower(n.member) LIKE '%/num.tsv';
CREATE VIEW IF NOT EXISTS notes_text AS
 SELECT b.*,p.uri package_uri FROM bulk_rows b JOIN bulk_packages p ON p.sha256=b.package_sha256
 WHERE p.dataset='notes' AND (lower(member)='txt.tsv' OR lower(member) LIKE '%/txt.tsv');
CREATE VIEW IF NOT EXISTS notes_relationships AS
 SELECT b.*,p.uri package_uri FROM bulk_rows b JOIN bulk_packages p ON p.sha256=b.package_sha256
 WHERE p.dataset='notes' AND (lower(member) IN ('cal.tsv','pre.tsv') OR lower(member) LIKE '%/cal.tsv' OR lower(member) LIKE '%/pre.tsv');
CREATE VIEW IF NOT EXISTS form_d_offerings AS
 SELECT o.package_sha256,o.member,o.row_number,o.accession,i.cik issuer_cik,
 json_extract(i.data,'$.ENTITYNAME') issuer_name,
 json_extract(i.data,'$.IS_PRIMARYISSUER_FLAG') primary_issuer_raw,
 json_extract(s.data,'$.SUBMISSIONTYPE') form,
 json_extract(s.data,'$.FILING_DATE') filing_date_raw,
 json_extract(o.data,'$.SALE_DATE') first_sale_date_raw,
 json_extract(o.data,'$.TOTALAMOUNTSOLD') total_sold_raw,
 json_extract(o.data,'$.TOTALOFFERINGAMOUNT') total_offering_raw,
 json_extract(o.data,'$.TOTALREMAINING') remaining_raw,
 json_extract(o.data,'$.PREVIOUSACCESSIONNUMBER') previous_accession_raw,
 json_extract(o.data,'$.ISAMENDMENT') amendment_raw,
 o.data offering_fields,i.data issuer_fields,p.uri package_uri
 FROM bulk_rows o JOIN bulk_packages p ON p.sha256=o.package_sha256 AND p.dataset='form_d'
 LEFT JOIN bulk_rows i INDEXED BY bulk_package_accession ON i.package_sha256=o.package_sha256 AND i.accession=o.accession
 AND (upper(i.member)='ISSUERS.TSV' OR upper(i.member) LIKE '%/ISSUERS.TSV')
 LEFT JOIN bulk_rows s INDEXED BY bulk_package_accession ON s.package_sha256=o.package_sha256 AND s.accession=o.accession
 AND (upper(s.member)='FORMDSUBMISSION.TSV' OR upper(s.member) LIKE '%/FORMDSUBMISSION.TSV')
 WHERE upper(o.member)='OFFERING.TSV' OR upper(o.member) LIKE '%/OFFERING.TSV';
"""


def install(store):
    store.db.executescript(TABLE_SCHEMA)
    for name in ("notes_numeric","notes_text","notes_relationships","form_d_offerings"):
        store.db.execute("DROP VIEW IF EXISTS "+name)
    store.db.executescript(VIEWS)
    return {"views":["notes_numeric","notes_text","notes_relationships","form_d_offerings"],
            "warning":"As-filed joins; amendments are not incremental fundraising and reported values are not automatic comparable series"}
