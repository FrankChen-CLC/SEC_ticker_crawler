"""Disk budgets and explicit, verified package cleanup inside this project only."""
import json
import re
import shutil
from pathlib import Path
from .common import dumps,utcnow

DEFAULT_FREE_FLOOR=10*1024**3


class LowSpace(RuntimeError):
    pass


def require_space(directory,reserve=0,min_free=DEFAULT_FREE_FLOOR):
    if reserve<0 or min_free<0:raise ValueError('Space budgets cannot be negative')
    path=Path(directory)
    while not path.exists():path=path.parent
    free=shutil.disk_usage(path).free
    if free<min_free+reserve:
        raise LowSpace('Free disk {} bytes below floor {} + reserved {}'.format(free,min_free,reserve))
    return free


def prune_package(store,directory,package_sha,apply=False):
    """Delete only an owned hash ZIP with an imported-all, exact manifest.

    A sample import or a member checkpoint alone never authorizes cleanup.
    Source provenance and structured rows are untouched. External ZIPs cannot be
    addressed by this API, and symlinks are refused before resolving paths.
    """
    from .bulk import file_sha
    from .common import digest
    from .http import validate_url
    if not re.fullmatch(r'[0-9a-f]{64}',package_sha):raise ValueError('Expected SHA256')
    directory=Path(directory)
    if directory.is_symlink():raise ValueError('Package directory may not be a symlink')
    directory=directory.resolve();artifact=directory/(package_sha+'.zip')
    try:directory.relative_to(store.path.parent.resolve())
    except ValueError:raise ValueError('Cleanup is restricted to package directories beside the selected project database')
    if artifact.is_symlink() or not artifact.is_file():raise ValueError('Owned hash ZIP missing or symlinked')
    manifests=[]
    for p in directory.glob('*.json'):
        if p.is_symlink():continue
        try:meta=json.loads(p.read_text())
        except (ValueError,OSError):continue
        if meta.get('sha256')==package_sha and meta.get('artifact')==artifact.name:manifests.append((p,meta))
    if not manifests:raise ValueError('No downloader ownership manifest for hash ZIP')
    rows=store.db.execute('SELECT dataset,state,details FROM coverage WHERE scope=? OR scope=?',
                          (package_sha,package_sha+':all')).fetchall()
    supported={'structured_tables_imported','snapshot_imported','metadata_imported'}
    eligible=[]
    for row in rows:
        details=json.loads(row['details'])
        schema_ok=row['state']!='structured_tables_imported' or details.get('availability',{}).get('schema_verified') is True
        known_empty=not details.get('empty_members') or details.get('unavailable_members_verified') is True
        if schema_ok and known_empty and row['state'] in supported and not details.get('sample') and not details.get('failed_members') and not details.get('missing_requested_ciks'):
            eligible.append(row['dataset'])
    if not eligible:raise ValueError('Complete package import not verified; sample/failed imports cannot be pruned')
    if file_sha(artifact)!=package_sha:raise ValueError('Package hash mismatch before cleanup')
    result={'artifact':str(artifact),'sha256':package_sha,'bytes':artifact.stat().st_size,
            'datasets':eligible,'deleted':False,'mode':'apply' if apply else 'dry_run'}
    if apply:
        # Serialize against an in-flight downloader for every manifest URL key.
        import fcntl
        locks=[]
        try:
            keys=set()
            for p,meta in manifests:
                validate_url(meta['url'])
                keys.add(digest(meta['url'].encode()))
            for key in sorted(keys):
                lock=open(directory/(key+'.lock'),'a');locks.append(lock)
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if file_sha(artifact)!=package_sha:raise ValueError('Package changed during cleanup')
            artifact.unlink()
            for p,meta in manifests:
                meta['pruned_at']=utcnow();meta['structured_import_verified']=eligible
                temp=p.with_suffix('.json.tmp');temp.write_text(dumps(meta));temp.replace(p)
            result['deleted']=True
        finally:
            for lock in locks:lock.close()
    return result
