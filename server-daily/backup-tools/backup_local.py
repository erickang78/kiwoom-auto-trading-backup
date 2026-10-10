"""Encrypted local backups only. No trading/broker imports or remote uploads."""
import argparse,datetime as dt,hashlib,json,os,sqlite3,tarfile,tempfile,uuid
from pathlib import Path
import backup as db_backup
import backup_code as code_backup
ROOT=Path('/opt/kiwoom')
DEST=ROOT/'backups/encrypted-local'
CERT=ROOT/'backup-tools/recovery-public.crt'

def snapshot_sqlite(source,target):
    src=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True,timeout=15)
    dst=sqlite3.connect(target)
    try:src.backup(dst,pages=128,sleep=.1)
    finally:dst.close();src.close()
    target.chmod(0o600);db_backup.inspect_db(target)

def prepare(kind,stage):
    if kind=='trading':
        archive,manifest=db_backup.snapshot(ROOT/'state',stage)
        return archive,dict(database_count=len(manifest['databases']),integrity='ok')
    if kind=='members':
        snapshot_sqlite(ROOT/'shared-router/secrets/users.sqlite3',stage/'users.sqlite3')
        files=['users.sqlite3'];photos=ROOT/'shared-router/secrets/photos'
        if photos.exists():
            if photos.is_symlink():raise ValueError('photo_directory_symlink')
            for p in photos.iterdir():
                if p.is_symlink() or not p.is_file():raise ValueError('photo_path_invalid')
                if p.stat().st_size>5*1024*1024:raise ValueError('photo_size_invalid')
                target=stage/'photos'/p.name;target.parent.mkdir(exist_ok=True,mode=0o700);target.write_bytes(p.read_bytes());target.chmod(0o600);files.append(str(target.relative_to(stage)))
        manifest=dict(format=1,kind=kind,files=[dict(path=n,sha256=db_backup.digest(stage/n)) for n in files],integrity='ok',session_policy='restore passwords; review/invalidate sessions before reuse')
        (stage/'manifest.json').write_text(json.dumps(manifest));files.append('manifest.json')
        archive=stage/'members.tar.gz'
        with tarfile.open(archive,'w:gz') as tar:
            for name in files:tar.add(stage/name,arcname=name,recursive=False)
        return archive,dict(database_count=1,photo_count=len(files)-2,integrity='ok')
    if kind!='code':raise ValueError('kind')
    files=code_backup.source_files()
    # Ubuntu-1 serves via its current web stack; the old Caddy file is absent.
    if not files['config/Caddyfile'].is_file():
        del files['config/Caddyfile']
    nginx=Path('/etc/nginx/nginx.conf')
    if nginx.is_file():files['config/nginx/nginx.conf']=nginx
    enabled=Path('/etc/nginx/sites-enabled')
    if enabled.is_dir():
        for config in enabled.iterdir():
            if config.is_file():files['config/nginx/sites-enabled/'+config.name]=config.resolve()
    # Include application/auth source omitted by the old snapshot collector; no secrets/config databases.
    for p in (ROOT/'shared-router').rglob('*'):
        rel=p.relative_to(ROOT/'shared-router')
        if any(x in ('secrets','state','logs','__pycache__','.git') or x.startswith('.') for x in rel.parts):continue
        if p.is_file() and p.suffix in ('.py','.html','.js','.css'):files['shared-router/'+str(rel)]=p
    # Redact credential-shaped test fixtures in the backup copy, never in live files.
    import re
    fixture_literal=re.compile(rb"(?im)((?:secret|password|access_token|refresh_token|api_key)\s*[=:]\s*)([\x27\x22])([A-Za-z0-9_./+\-=]{16,})([\x27\x22])")
    for name,source in list(files.items()):
        if source.name.startswith('test_') and source.suffix=='.py':
            data=source.read_bytes()
            clean=fixture_literal.sub(lambda m:m[1]+m[2]+b'REDACTED'+m[4],data)
            if clean!=data:
                copy=stage/'.sanitized-input'/name;copy.parent.mkdir(parents=True,exist_ok=True);copy.write_bytes(clean);files[name]=copy
    count=code_backup.capture(files,stage,code_backup.secret_values(ROOT/'secrets'))
    archive=stage/'code.tar.gz'
    with tarfile.open(archive,'w:gz') as tar:
        for name in list(files)+['manifest.json']:tar.add(stage/name,arcname=name,recursive=False)
    return archive,dict(file_count=count,secret_scan='passed')

def run(kind):
    os.umask(0o077)
    now=dt.datetime.now(dt.timezone.utc);status=ROOT/'backup-status'/('local-'+kind+'-status.json')
    prior={}
    if status.exists():
        try:prior=json.loads(status.read_text())
        except (OSError,ValueError):pass
    try:
        if not CERT.is_file():raise FileNotFoundError('recovery_certificate_missing')
        DEST.mkdir(mode=0o700,parents=True,exist_ok=True);os.chmod(DEST,0o700)
        with tempfile.TemporaryDirectory(prefix='local-'+kind+'-backup-',dir='/tmp') as td:
            stage=Path(td);archive,summary=prepare(kind,stage)
            encrypted=stage/'encrypted.cms';db_backup.encrypt(archive,CERT,encrypted)
            name=kind+'-'+now.strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex+'.cms'
            target=DEST/name;tmp=DEST/(name+'.new');tmp.write_bytes(encrypted.read_bytes());tmp.chmod(0o600);tmp.replace(target)
            value=dict(ok=True,storage='encrypted_local_only',kind=kind,last_attempt=now.isoformat(),last_success=dt.datetime.now(dt.timezone.utc).isoformat(),sha256=db_backup.digest(target),**summary)
            status.parent.mkdir(mode=0o750,exist_ok=True);db_backup.write_status(status,value)
            print(json.dumps({k:v for k,v in value.items() if k!='sha256'}),flush=True)
    except Exception as error:
        status.parent.mkdir(mode=0o750,exist_ok=True);value=dict(ok=False,storage='encrypted_local_only',kind=kind,last_attempt=now.isoformat(),last_success=prior.get('last_success'),error_type=type(error).__name__)
        db_backup.write_status(status,value);print(json.dumps(value),flush=True);raise RuntimeError('local_backup_failed') from None
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--kind',choices=['trading','members','code'],required=True);run(p.parse_args().kind)
