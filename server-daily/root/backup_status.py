"""Only sanitized backup health is exposed to authenticated dashboard sessions."""
import datetime as dt
import json
from pathlib import Path

def _read_status_legacy(path='/opt/kiwoom/backup-status/status.json',now=None,kind='database'):
    now=now or dt.datetime.now(dt.timezone.utc)
    result={'status':'unavailable','last_success':None,'last_attempt':None,'database_count':None,'stale_after_seconds':93600}
    try:
        data=json.loads(Path(path).read_text())
        for field in ('last_success','last_attempt'):
            if data.get(field):
                timestamp=dt.datetime.fromisoformat(data[field])
                if timestamp.tzinfo is None or timestamp>now+dt.timedelta(minutes=5):raise ValueError('invalid_time')
                result[field]=timestamp.isoformat()
        complete=data.get('database_count')==5 if kind=='database' else isinstance(data.get('file_count'),int) and data['file_count']>0
        if data.get('database_count')==5:result['database_count']=5
        if data.get('ok') is False:result['status']='failed'
        elif not result['last_success']:result['status']='never'
        else:
            age=(now-dt.datetime.fromisoformat(result['last_success'])).total_seconds()
            result['status']='stale' if age>=93600 else ('ok' if data.get('ok') is True and complete else 'unavailable')
        if kind=='database':result['code']=_read_status_legacy(Path(path).with_name('code-status.json'),now,kind='code')
        return result
    except FileNotFoundError:result['status']='never'
    except (OSError,ValueError,TypeError,AttributeError):pass
    return result


def _read_local(path, now, kind):
    result = {'status':'unavailable','storage':'encrypted_local_only','last_success':None,'last_attempt':None,
              'database_count':None,'file_count':None,'integrity':None,'secret_scan':None,'stale_after_seconds':93600}
    try:
        data = json.loads(Path(path).read_text())
        if not isinstance(data,dict) or data.get('storage')!='encrypted_local_only' or data.get('kind')!=kind:
            return result
        for field in ('last_success','last_attempt'):
            if data.get(field):
                value=dt.datetime.fromisoformat(data[field])
                if value.tzinfo is None or value>now+dt.timedelta(minutes=5):raise ValueError('invalid_time')
                result[field]=value.isoformat()
        complete = (data.get('database_count')==(5 if kind=='trading' else 1) and data.get('integrity')=='ok') if kind!='code' else (type(data.get('file_count')) is int and data['file_count']>0 and data.get('secret_scan')=='passed')
        if kind!='code' and complete:result.update(database_count=data['database_count'],integrity='ok')
        if kind=='code' and complete:result.update(file_count=data['file_count'],secret_scan='passed')
        if data.get('ok') is False:result['status']='failed'
        elif not result['last_success']:result['status']='never'
        elif complete and data.get('ok') is True:
            result['status']='stale' if (now-dt.datetime.fromisoformat(result['last_success'])).total_seconds()>=93600 else 'ok'
        return result
    except FileNotFoundError:result['status']='never'
    except (OSError,ValueError,TypeError,AttributeError):pass
    return result


def read_status(path='/opt/kiwoom/backup-status/status.json',now=None,kind='database'):
    now=now or dt.datetime.now(dt.timezone.utc)
    directory=Path(path).parent
    if kind!='database' or not (directory/'local-trading-status.json').exists():
        return _read_status_legacy(path,now,kind)
    result=_read_local(directory/'local-trading-status.json',now,'trading')
    result['schedule_kst']='01:05';result['members']=_read_local(directory/'local-members-status.json',now,'members');result['members']['schedule_kst']='01:08'
    result['code']=_read_local(directory/'local-code-status.json',now,'code');result['code']['schedule_kst']='01:10'
    result['code']['github']=_read_status_legacy(directory/'code-status.json',now,kind='code')
    if result['code']['github']['status']=='ok':
        result['code']['storage']='encrypted_local_and_private_github'
    result['storage_notice']='거래·회원: 서버 내 암호화 백업 · 코드: 서버 내 암호화 + 비공개 GitHub' if result['code']['github']['status']=='ok' else '서버 내 암호화 백업 · 외부 업로드 상태 확인 필요'
    return result
