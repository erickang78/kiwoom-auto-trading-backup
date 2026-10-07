"""Extend existing encrypted local backups with verified S3 uploads."""
import argparse, datetime as dt, json
from pathlib import Path
import backup as db
import backup_local as local
from zoneinfo import ZoneInfo

def run(kind):
    local.run(kind)
    status_path=local.ROOT/'backup-status'/('local-'+kind+'-status.json')
    status=json.loads(status_path.read_text())
    try:
        config=json.loads((local.ROOT/'secrets/db-backup-config.json').read_text())
        credentials=json.loads(Path(config['credentials']).read_text())
        candidates=[p for p in local.DEST.glob(kind+'-*.cms') if db.digest(p)==status['sha256']]
        if not candidates:raise ValueError('local_backup_missing')
        encrypted=max(candidates,key=lambda p:p.stat().st_mtime_ns)
        now=dt.datetime.fromisoformat(status['last_attempt']).astimezone(ZoneInfo('Asia/Seoul'))
        keys=['daily/'+kind+'/'+now.strftime('%Y/%m/%d/')+encrypted.name]
        if now.day==1:keys.append('monthly/'+kind+'/'+now.strftime('%Y/%m/')+encrypted.name)
        results=[db.upload(config,credentials,key,encrypted) for key in keys]
        status.update(storage='encrypted_s3_and_local',objects=results,s3_ok=True,s3_last_success=dt.datetime.now(dt.timezone.utc).isoformat())
        db.write_status(status_path,status)
        print(json.dumps(dict(kind=kind,s3_ok=True,objects=results)),flush=True)
    except Exception as error:
        status.update(ok=False,s3_ok=False,error_type=type(error).__name__)
        db.write_status(status_path,status)
        raise RuntimeError('external_backup_failed') from None
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--kind',choices=['trading','members'],required=True);run(p.parse_args().kind)
