"""Sanitized code only, repository-scoped SSH deploy key; no trading operations."""
import datetime as dt,json,os,shutil,subprocess,tempfile
from pathlib import Path
import backup_code as legacy
import backup_local as local
ROOT=Path('/opt/kiwoom');REPO=ROOT/'code-backup/repository';STATUS=ROOT/'backup-status/code-status.json';BRANCH='server-daily-backup'
def git(*args,cwd=REPO,check=True):
    return subprocess.run(['git',*args],cwd=cwd,env=legacy.ENV,check=check,capture_output=True,text=True,timeout=180)
def run():
    os.umask(0o077);now=dt.datetime.now(dt.timezone.utc).isoformat();prior={}
    if STATUS.exists():
        try:prior=json.loads(STATUS.read_text())
        except (OSError,ValueError):pass
    try:
        if not REPO.exists():git('clone','--no-checkout',legacy.REMOTE,str(REPO),cwd=REPO.parent)
        git('config','core.hooksPath','/dev/null');git('config','user.name','Ubuntu-1 code backup');git('config','user.email','backup@localhost')
        git('fetch','origin',BRANCH)
        if git('rev-parse','--verify',BRANCH,check=False).returncode:git('checkout','-b',BRANCH,'FETCH_HEAD')
        else:
            git('checkout',BRANCH)
            if git('merge-base','--is-ancestor','FETCH_HEAD','HEAD',check=False).returncode:
                if not git('merge-base','--is-ancestor','HEAD','FETCH_HEAD',check=False).returncode:
                    git('merge','--ff-only','FETCH_HEAD')
                else:
                    if git('status','--porcelain').stdout:
                        raise RuntimeError('backup_worktree_dirty')
                    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
                    git('update-ref','refs/backup/pre-merge-local-'+stamp,'HEAD')
                    git('update-ref','refs/backup/pre-merge-remote-'+stamp,'FETCH_HEAD')
                    # The next snapshot is generated from production. Preserve the
                    # other history as a parent without restoring obsolete files.
                    git('merge','--no-ff','--no-edit','--allow-unrelated-histories','-s','ours','FETCH_HEAD','-m','Preserve both source backup histories')
        with tempfile.TemporaryDirectory(prefix='sanitized-source-',dir=REPO.parent) as td:
            stage=Path(td);_,summary=local.prepare('code',stage);manifest=json.loads((stage/'manifest.json').read_text());target=REPO/'server-daily'
            if target.is_symlink():raise ValueError('snapshot_symlink')
            if target.exists():shutil.rmtree(target)
            target.mkdir()
            for name in [x['path'] for x in manifest['files']]+['manifest.json']:
                dest=target/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(stage/name,dest)
        git('add','-A','--','server-daily')
        known=legacy.secret_values(ROOT/'secrets')
        for name in filter(None,git('ls-files','-z').stdout.split('\0')):
            if legacy.inspect(name,subprocess.check_output(['git','show',':'+name],cwd=REPO,env=legacy.ENV),known):raise ValueError('index_secret_scan_failed')
        changed=git('diff','--cached','--quiet',check=False).returncode
        if changed==1:git('commit','-m','Ubuntu-1 sanitized source backup '+now)
        elif changed!=0:raise RuntimeError('git_diff_failed')
        commit=git('rev-parse','HEAD').stdout.strip();git('push','origin','HEAD:refs/heads/'+BRANCH)
        remote=git('ls-remote','origin','refs/heads/'+BRANCH).stdout.split()[0]
        if remote!=commit:raise RuntimeError('remote_commit_mismatch')
        value=dict(ok=True,storage='private_github',last_attempt=now,last_success=dt.datetime.now(dt.timezone.utc).isoformat(),file_count=summary['file_count'],commit=commit,changed=bool(changed))
        legacy.status(value);print('GITHUB_CODE_BACKUP_OK',summary['file_count'],commit,flush=True)
    except Exception as e:
        legacy.status(dict(ok=False,storage='private_github',last_attempt=now,last_success=prior.get('last_success'),error_type=type(e).__name__))
        print('GITHUB_BACKUP_ERROR_TYPE',type(e).__name__,flush=True);raise RuntimeError('github_backup_failed') from None
if __name__=='__main__':
    local.run('code');run()
