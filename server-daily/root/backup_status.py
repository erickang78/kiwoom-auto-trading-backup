"""Expose sanitized local and S3 backup health to authenticated dashboard sessions."""
import datetime as dt
import json
from pathlib import Path

STALE_AFTER = 93600


def _read_status_legacy(path, now, kind):
    result = {'status':'unavailable','last_success':None,'last_attempt':None,
              'database_count':None,'file_count':None,'stale_after_seconds':STALE_AFTER}
    try:
        data=json.loads(Path(path).read_text())
        for field in ('last_success','last_attempt'):
            if data.get(field):
                value=dt.datetime.fromisoformat(data[field])
                if value.tzinfo is None or value>now+dt.timedelta(minutes=5):raise ValueError('invalid_time')
                result[field]=value.isoformat()
        complete=data.get('database_count')==5 if kind=='database' else type(data.get('file_count')) is int and data['file_count']>0
        if data.get('database_count')==5:result['database_count']=5
        if data.get('file_count'):result['file_count']=data['file_count']
        if data.get('ok') is False:result['status']='failed'
        elif not result['last_success']:result['status']='never'
        else:
            age=(now-dt.datetime.fromisoformat(result['last_success'])).total_seconds()
            result['status']='stale' if age>=STALE_AFTER else ('ok' if data.get('ok') is True and complete else 'unavailable')
    except FileNotFoundError:result['status']='never'
    except (OSError,ValueError,TypeError,AttributeError):pass
    return result


def _read_local(path, now, kind):
    result={'status':'unavailable','storage':'encrypted_local_only','s3_ok':None,
            'last_success':None,'last_attempt':None,'database_count':None,'file_count':None,
            'integrity':None,'secret_scan':None,'stale_after_seconds':STALE_AFTER}
    try:
        data=json.loads(Path(path).read_text())
        storage=data.get('storage')
        if not isinstance(data,dict) or storage not in ('encrypted_local_only','encrypted_s3_and_local') or data.get('kind')!=kind:
            return result
        external=storage=='encrypted_s3_and_local'
        result['storage']=storage
        result['s3_ok']=data.get('s3_ok') is True if external else None
        if external:result['s3_object_count']=len(data.get('objects',[])) if isinstance(data.get('objects'),list) else 0
        for field in ('last_success','last_attempt'):
            if data.get(field):
                value=dt.datetime.fromisoformat(data[field])
                if value.tzinfo is None or value>now+dt.timedelta(minutes=5):raise ValueError('invalid_time')
                result[field]=value.isoformat()
        complete=(data.get('database_count')==(5 if kind=='trading' else 1) and data.get('integrity')=='ok') if kind!='code' else type(data.get('file_count')) is int and data['file_count']>0 and data.get('secret_scan')=='passed'
        if external and (result['s3_ok'] is not True or result.get('s3_object_count',0)<1):complete=False
        if kind!='code' and complete:result.update(database_count=data['database_count'],integrity='ok')
        if kind=='code' and complete:result.update(file_count=data['file_count'],secret_scan='passed')
        if data.get('ok') is False:result['status']='failed'
        elif not result['last_success']:result['status']='never'
        elif complete and data.get('ok') is True:
            result['status']='stale' if (now-dt.datetime.fromisoformat(result['last_success'])).total_seconds()>=STALE_AFTER else 'ok'
    except FileNotFoundError:result['status']='never'
    except (OSError,ValueError,TypeError,AttributeError):pass
    return result


def _read_status_without_smsg(path='/opt/kiwoom/backup-status/status.json',now=None,kind='database'):
    now=now or dt.datetime.now(dt.timezone.utc)
    directory=Path(path).parent
    trading=directory/'local-trading-status.json'
    if kind!='database' or not trading.exists():
        return _read_status_legacy(path,now,kind)
    result=_read_local(trading,now,'trading');result['schedule_kst']='01:05'
    result['members']=_read_local(directory/'local-members-status.json',now,'members');result['members']['schedule_kst']='01:08'
    result['code']=_read_local(directory/'local-code-status.json',now,'code');result['code']['schedule_kst']='01:10'
    result['code']['github']=_read_status_legacy(directory/'code-status.json',now,'code')
    if result['code']['github']['status']=='ok':result['code']['storage']='encrypted_local_and_private_github'
    result['storage_notice']='거래·회원: 서버와 암호화 S3 백업 · 코드: 서버 내 암호화 + 비공개 GitHub' if result['code']['github']['status']=='ok' else '거래·회원: 서버와 암호화 S3 백업 · 코드: 외부 백업 상태 확인 필요'
    return result

def read_status(path='/opt/kiwoom/backup-status/status.json',now=None,kind='database'):
    now=now or dt.datetime.now(dt.timezone.utc)
    result=_read_status_without_smsg(path,now,kind)
    result['smsg']={}
    try:
        items=json.loads(Path('/opt/kiwoom/backup-status/smsg-status.json').read_text())
        for key in ('github','code','data'):
            data=items.get(key,{})
            entry={'status':'never','last_success':data.get('last_success'),'file_count':data.get('file_count'),'schedule_kst':data.get('schedule_kst')}
            if data.get('ok') is False:entry['status']='failed'
            elif entry['last_success']:
                time=dt.datetime.fromisoformat(entry['last_success'])
                if time.tzinfo is None or time>now+dt.timedelta(minutes=5):entry['status']='unavailable'
                else:entry['status']='stale' if (now-time).total_seconds()>=STALE_AFTER else ('ok' if data.get('ok') is True else 'unavailable')
            result['smsg'][key]=entry
    except (OSError,ValueError,TypeError,AttributeError):pass
    return result
