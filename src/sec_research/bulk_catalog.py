"""Read-only cross-catalog availability; no copied or unverified promises.

Parquet receipts suppress HTTP only for the same accession, requested purpose,
known issuer scope, usable artifact and independently checked current SHA.
"""
import json
import sqlite3
from pathlib import Path
from .common import cik


class BulkCatalogs:
    def __init__(self,store,paths=None):
        self.store=store;self.paths=paths or [];self.sources=[];self.owned=[];self.artifact_cache={}

    def __enter__(self):
        self.sources=[(str(self.store.path.resolve()),self.store.db)];seen={self.store.path.resolve()}
        try:
            for path in self.paths:
                path=Path(path).resolve()
                if path in seen:continue
                db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
                db.execute('PRAGMA query_only=ON');db.execute('PRAGMA cache_size=-8192');self.owned.append(db)
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='structured_availability'").fetchone():
                    raise ValueError('Bulk catalog has no structured availability table: '+str(path))
                self.sources.append((str(path),db));seen.add(path)
            return self
        except BaseException:
            self.__exit__(None,None,None);raise

    def __exit__(self,*args):
        for db in self.owned:db.close()
        self.owned=[]

    def _parquet(self,path,db,receipt,data):
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'cf_settings','cf_parts','cf_members'}.issubset(tables):return 'bulk_local_repair','missing_parquet_catalog_tables'
        member=db.execute('''SELECT * FROM cf_members WHERE package_sha256=? AND member=? AND parser=?''',
          (receipt['package_sha256'],data.get('source_member'),data.get('parser'))).fetchone()
        if not member or member['source_sha256']!=data.get('source_sha256') or member['cik']!=cik(data.get('issuer_cik')):
            return 'bulk_local_repair','member_provenance_mismatch'
        if member['state']!='available' or member['issue_rows'] or member['rows']<=0:return 'bulk_review_required','member_not_unambiguous_and_available'
        header=json.loads(member['header'])
        if cik(header.get('cik'))!=member['cik']:return 'bulk_review_required','issuer_not_verified_in_payload'
        part=db.execute('SELECT * FROM cf_parts WHERE source_sha256=? AND parser=?',(member['source_sha256'],member['parser'])).fetchone()
        setting=db.execute("SELECT value FROM cf_settings WHERE key='artifact_root'").fetchone()
        if not part or not setting:return 'bulk_local_repair','artifact_manifest_missing'
        root=Path(setting[0])
        if root.is_symlink():return 'bulk_local_repair','artifact_root_is_symlink'
        try:
            from .compact_facts import _part_path,_valid
            file=_part_path(root,part['filename']);stat=file.stat()
            key=(path,part['source_sha256'],part['parser'],part['sha256'],stat.st_size,stat.st_mtime_ns)
            if key not in self.artifact_cache:self.artifact_cache[key]=_valid(root,part)
            if not self.artifact_cache[key]:return 'bulk_local_repair','artifact_hash_or_schema_invalid'
        except (OSError,ValueError):return 'bulk_local_repair','artifact_missing_or_unsafe'
        except ImportError:return 'bulk_local_repair','local_columnar_dependency_unavailable'
        if part['rows']!=member['rows']:return 'bulk_local_repair','member_row_count_mismatch'
        if part['issue_rows']:return 'bulk_review_required','artifact_has_review_rows'
        if 'cf_verifications' not in tables:return 'bulk_pending_verification','no_independent_verification_receipt'
        proof=db.execute('''SELECT state,rows FROM cf_verifications WHERE source_sha256=? AND parser=?
          AND artifact_sha256=? AND verifier='independent-source-rows-v1' ''',(part['source_sha256'],part['parser'],part['sha256'])).fetchone()
        if not proof:return 'bulk_pending_verification','current_artifact_not_yet_verified'
        if proof['state']!='passed' or proof['rows']!=part['rows']:return 'bulk_review_required','independent_source_check_not_passed'
        data['_checked_artifact_sha256']=part['sha256'];data['_checked_rows']=part['rows']
        return 'covered','current_artifact_and_source_rows_verified'

    def lookup(self,acc,purpose,issuer_ciks=None):
        expected={cik(c) for c in (issuer_ciks or [])};expected.discard(None)
        covered=[];deferred=[];covered_issuers=set()
        for path,db in self.sources:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='structured_availability'").fetchone():continue
            for r in db.execute("SELECT * FROM structured_availability WHERE accession=? AND capability=? AND state IN ('available','artifact_invalid')",(acc,purpose)):
                r=dict(r);data=json.loads(r['details']);issuer=cik(data.get('issuer_cik'))
                item={'catalog':path,'accession':acc,'capability':purpose,'package_sha256':r['package_sha256'],'issuer_cik':issuer}
                if data.get('storage')!='parquet':
                    if r['state']!='available':continue
                    # Existing row-based package receipts keep their prior
                    # exact-accession/purpose semantics; never widen capability.
                    if expected and issuer and issuer not in expected:continue
                    covered.append(dict(item,reason='structured_row_package_receipt'));covered_issuers.update(expected);continue
                if purpose!='standard_entity_facts' or not expected or issuer not in expected:continue
                state,reason=self._parquet(path,db,r,data) if r['state']=='available' else ('bulk_local_repair','availability_receipt_invalidated')
                item.update(state=state,reason=reason)
                if state=='covered':
                    item.update(source_sha256=data.get('source_sha256'),artifact_sha256=data.get('_checked_artifact_sha256'),source_rows=data.get('_checked_rows'))
                    covered.append(item);covered_issuers.add(issuer)
                else:deferred.append(item)
        if covered and (not expected or expected.issubset(covered_issuers)):return {'state':'covered','receipts':covered,'deferred':deferred}
        if deferred:return {'state':deferred[0]['state'],'receipts':[],'deferred':deferred}
        return {'state':'missing','receipts':[],'deferred':[]}


def issuer_scope(store,acc):
    proven={r[0] for r in store.db.execute("SELECT DISTINCT cik FROM filing_entities WHERE accession=? AND role='document_issuer'",(acc,))}
    if proven:return sorted(proven)
    return [r[0] for r in store.db.execute("SELECT DISTINCT cik FROM filing_entities WHERE accession=? AND role='catalog_subject' ORDER BY cik",(acc,))]
