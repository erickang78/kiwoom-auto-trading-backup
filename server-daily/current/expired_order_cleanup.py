"""Safely remove prior-day, zero-fill KR orders after broker reconciliation."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import sqlite3
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
TRADES = Path('/opt/kiwoom/state/auto-trading.sqlite3')
CONTROL = Path('/opt/kiwoom/state/trading-control.sqlite3')
KAKAO = Path('/opt/kiwoom/state/kakao-notifications.sqlite3')
BACKUPS = Path('/opt/kiwoom/state/cleanup-backups')
HISTORY = Path('/opt/kiwoom/state/order-cleanup-runs.jsonl')


def record_run(record, path=HISTORY):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = (json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n').encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        os.write(descriptor, payload)
        os.fsync(descriptor)
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def is_confirmed_cancelled(intent, report):
    """Require an exact broker row, matching code, and zero fills/remaining."""
    if report is None or not all(key in report for key in ('cntr_qty', 'ord_remnq', 'ord_qty', 'stk_cd')):
        return False
    try:
        payload = json.loads(intent['payload'])
        return (
            int(report['cntr_qty']) == 0
            and int(report['ord_remnq']) == 0
            and
            int(intent['filled']) == 0
            and int(intent['applied']) == 0
            and str(report['stk_cd']).strip() == str(payload['code']).strip()
            and int(report['ord_qty']) == int(payload['quantity'])
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False


def enqueue_notice(text, day, path=KAKAO, kind=1):
    # Reserve a high negative ID range for system notices (virtual fills use small IDs).
    notice_id = -(9_000_000_000_000 + int(day.strftime('%Y%m%d')) * 10 + kind)
    import kakao_notifications as kakao
    with kakao.locked(path) as db:
        db.execute(
            "INSERT OR IGNORE INTO queue(intent,qty,text,status) VALUES(?,1,?,'pending')",
            (notice_id, text),
        )
        db.commit()


def _run_once(now=None, trades_path=TRADES, control_path=CONTROL, kakao_path=KAKAO,
              backups=BACKUPS, client_factory=None, rows_for_day=None):
    """Reconcile yesterday's zero-fill KR intents, archive minimal audit, then delete."""
    from trading_control import locked
    import auto_trading as engine

    now = now or dt.datetime.now(dt.timezone.utc)
    local_now = now.astimezone(KST)
    today = local_now.date()
    if client_factory is None:
        client_factory = engine.trade.client
    if rows_for_day is None:
        rows_for_day = engine.order_rows

    # The gate serializes this maintenance against order submission/reconciliation.
    with locked(control_path) as gate:
        client = None
        try:
            targets = []
            unverified = 0
            with sqlite3.connect(trades_path, timeout=30) as db:
                db.row_factory = sqlite3.Row
                candidates = db.execute(
                    "SELECT * FROM intents WHERE market='KR' AND status IN ('accepted','partial') "
                    "ORDER BY id"
                ).fetchall()
            by_day = {}
            for intent in candidates:
                created = dt.datetime.fromisoformat(intent['created']).astimezone(KST)
                order_day = created.date()
                if order_day >= today or not intent['number']:
                    continue
                by_day.setdefault(order_day, []).append(intent)
            if by_day:
                client = client_factory('real')
            for order_day, intents in by_day.items():
                try:
                    reports = rows_for_day(client, 'KR', order_day.strftime('%Y%m%d'))
                except Exception:
                    unverified += len(intents)
                    continue
                for intent in intents:
                    matches = [r for r in reports if str(r.get('ord_no', '')).lstrip('0') == str(intent['number']).lstrip('0')]
                    if len(matches) == 1 and is_confirmed_cancelled(intent, matches[0]):
                        targets.append((intent, order_day, matches[0]))
                    else:
                        unverified += 1

            if not targets:
                if unverified:
                    enqueue_notice(
                        f'[주문 확인 필요] 국내 자동매매의 전일 이전 미체결 후보 {unverified}건을 키움 주문내역과 안전하게 대조하지 못해 서버 DB에 보존했습니다. 대시보드에서 주문 상태를 확인해 주세요.',
                        today, kakao_path, kind=2,
                    )
                return {'deleted': 0, 'retained': len(candidates), 'unverified': unverified}

            backups.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup_path = backups / ('auto-trading-before-cleanup-' + local_now.strftime('%Y%m%dT%H%M%S%z') + '.sqlite3')
            source = sqlite3.connect(trades_path, timeout=30)
            try:
                destination = sqlite3.connect(backup_path)
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            finally:
                source.close()
            backup_path.chmod(0o600)

            removed = 0
            with sqlite3.connect(trades_path, timeout=30) as db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN IMMEDIATE')
                db.execute(
                    'CREATE TABLE IF NOT EXISTS order_cleanup_audit '
                    '(id INTEGER PRIMARY KEY, market TEXT, strategy TEXT, status TEXT, created TEXT, '
                    'updated TEXT, filled INTEGER, cleaned_at TEXT, reason TEXT)'
                )
                for original, order_day, report in targets:
                    current = db.execute('SELECT * FROM intents WHERE id=?', (original['id'],)).fetchone()
                    # Revalidate against the same fetched broker row and current DB row.
                    if (current is None or current['status'] not in ('accepted', 'partial')
                            or current['number'] != original['number']
                            or current['payload'] != original['payload']
                            or not is_confirmed_cancelled(current, report)):
                        continue
                    db.execute(
                        'INSERT OR IGNORE INTO order_cleanup_audit VALUES(?,?,?,?,?,?,?,?,?)',
                        (current['id'], current['market'], current['strategy'], current['status'],
                         current['created'], current['updated'], current['filled'],
                         now.isoformat(), 'broker_confirmed_zero_fill_zero_remaining'),
                    )
                    db.execute('DELETE FROM intent_failures WHERE intent_id=?', (current['id'],))
                    removed += db.execute('DELETE FROM intents WHERE id=?', (current['id'],)).rowcount
                db.commit()

            if removed:
                enqueue_notice(
                    f'[주문정리] 국내 실제매매에서 장 종료 후 키움 조회로 체결 0주·미체결 잔량 0주가 확인된 주문 {removed}건을 서버 활성 주문 DB에서 제거했습니다.',
                    today, kakao_path,
                )
            if unverified:
                enqueue_notice(
                    f'[주문 확인 필요] 국내 자동매매의 전일 이전 미체결 후보 {unverified}건을 키움 주문내역과 안전하게 대조하지 못해 서버 DB에 보존했습니다. 대시보드에서 주문 상태를 확인해 주세요.',
                    today, kakao_path, kind=2,
                )
            return {'deleted': removed, 'retained': len(candidates) - removed, 'unverified': unverified, 'backup': backup_path.name}
        finally:
            if client is not None:
                close = getattr(client, 'close', None)
                if callable(close):
                    close()


def run(now=None, trades_path=TRADES, control_path=CONTROL, kakao_path=KAKAO,
        backups=BACKUPS, client_factory=None, rows_for_day=None, history_path=HISTORY):
    run_at = now or dt.datetime.now(dt.timezone.utc)
    if run_at.tzinfo is None:
        run_at = run_at.replace(tzinfo=dt.timezone.utc)
    try:
        result = _run_once(run_at, trades_path, control_path, kakao_path, backups,
                           client_factory, rows_for_day)
    except Exception as error:
        record_run({
            'run_at': run_at.isoformat(), 'status': 'failure',
            'deleted': 0, 'retained': None, 'unverified': None,
            'message': (str(error) or error.__class__.__name__)[:300],
        }, history_path)
        raise
    record_run({
        'run_at': run_at.isoformat(), 'status': 'success',
        'deleted': int(result.get('deleted', 0)),
        'retained': int(result.get('retained', 0)),
        'unverified': int(result.get('unverified', 0)),
        'message': '확인되지 않은 주문은 보존함' if result.get('unverified') else '완료',
    }, history_path)
    return result


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False))
