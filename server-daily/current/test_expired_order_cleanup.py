import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

MODULE = Path(__file__).with_name('expired_order_cleanup.py')
SPEC = importlib.util.spec_from_file_location('expired_order_cleanup', MODULE)
CLEANUP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLEANUP)


class CleanupEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.intent = {
            'payload': json.dumps({'code': '005930', 'quantity': '5'}),
            'filled': 0,
            'applied': 0,
        }
        self.report = {'stk_cd': '005930', 'ord_qty': '5', 'cntr_qty': '0', 'ord_remnq': '0'}

    def test_only_exact_zero_fill_zero_remaining_order_is_eligible(self):
        self.assertTrue(CLEANUP.is_confirmed_cancelled(self.intent, self.report))

    def test_any_fill_preserves_order(self):
        self.assertFalse(CLEANUP.is_confirmed_cancelled(self.intent, {**self.report, 'cntr_qty': '1'}))

    def test_nonzero_remaining_preserves_order(self):
        self.assertFalse(CLEANUP.is_confirmed_cancelled(self.intent, {**self.report, 'ord_remnq': '1'}))

    def test_mismatched_stock_or_quantity_preserves_order(self):
        self.assertFalse(CLEANUP.is_confirmed_cancelled(self.intent, {**self.report, 'stk_cd': '000660'}))
        self.assertFalse(CLEANUP.is_confirmed_cancelled(self.intent, {**self.report, 'ord_qty': '4'}))

    def test_missing_broker_fields_never_means_cancelled(self):
        self.assertFalse(CLEANUP.is_confirmed_cancelled(self.intent, {'cntr_qty': '0', 'ord_remnq': '0'}))

    def _run_fixture(self, remaining='0', filled='0', day_offset=1, hour=16):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        trade_db = root / 'trade.sqlite3'
        control_db = root / 'control.sqlite3'
        kakao_db = root / 'kakao.sqlite3'
        backups = root / 'backups'
        with sqlite3.connect(trade_db) as db:
            db.executescript('''
                CREATE TABLE intents (id INTEGER PRIMARY KEY,market TEXT,strategy TEXT,dedup TEXT,payload TEXT,status TEXT,number TEXT,filled INTEGER,average TEXT,applied INTEGER,created TEXT,updated TEXT);
                CREATE TABLE intent_failures (intent_id INTEGER PRIMARY KEY,data TEXT);
            ''')
            now = datetime(2026,10,7,hour,0,tzinfo=CLEANUP.KST)
            created = (now - timedelta(days=day_offset)).isoformat()
            db.execute('INSERT INTO intents VALUES (1,?,?,?,?,?,?,?,?,?,?,?)', (
                'KR', 'trend', 'd1', json.dumps({'code':'005930','quantity':'5'}), 'accepted',
                '123', int(filled), None, int(filled), created, created,
            ))
        with sqlite3.connect(control_db) as db:
            db.execute('CREATE TABLE control (id INTEGER PRIMARY KEY,enabled INTEGER,revision INTEGER)')
            db.execute('INSERT INTO control VALUES (1,1,0)')
        with sqlite3.connect(kakao_db) as db:
            db.execute('CREATE TABLE queue (id INTEGER PRIMARY KEY,intent INTEGER,qty INTEGER,text TEXT,status TEXT,attempts INTEGER DEFAULT 0,due REAL DEFAULT 0,at TEXT,UNIQUE(intent,qty))')

        @contextmanager
        def locked(path):
            db = sqlite3.connect(path)
            try:
                db.execute('BEGIN IMMEDIATE')
                yield db
                db.commit()
            finally:
                db.close()

        fake_trade = SimpleNamespace(client=lambda mode: object())
        fake_engine = SimpleNamespace(
            trade=fake_trade,
            order_rows=lambda client, market, day: [{
                'ord_no':'123','stk_cd':'005930','ord_qty':'5','cntr_qty':filled,'ord_remnq':remaining,
            }],
        )

        @contextmanager
        def kakao_locked(path):
            db = sqlite3.connect(path)
            try:
                yield db
                db.commit()
            finally:
                db.close()

        fake_kakao = SimpleNamespace(locked=kakao_locked)
        modules = {
            'trading_control': SimpleNamespace(locked=locked),
            'auto_trading': fake_engine,
            'kakao_notifications': fake_kakao,
        }
        with patch.dict(sys.modules, modules):
            result = CLEANUP.run(now, trade_db, control_db, kakao_db, backups)
        with sqlite3.connect(trade_db) as db:
            active = db.execute('SELECT COUNT(*) FROM intents').fetchone()[0]
            audits = db.execute("SELECT COUNT(*) FROM order_cleanup_audit").fetchone()[0] if db.execute("SELECT name FROM sqlite_master WHERE name='order_cleanup_audit'").fetchone() else 0
        with sqlite3.connect(kakao_db) as db:
            queued = db.execute('SELECT COUNT(*) FROM queue').fetchone()[0]
        return temp, result, active, audits, queued

    def test_run_removes_broker_confirmed_order_after_backup_and_queues_notice(self):
        temp, result, active, audits, queued = self._run_fixture()
        with temp:
            self.assertEqual(result['deleted'], 1)
            self.assertEqual(active, 0)
            self.assertEqual(audits, 1)
            self.assertEqual(queued, 1)
            self.assertTrue(list((Path(temp.name) / 'backups').glob('*.sqlite3')))

    def test_run_preserves_order_with_remaining_quantity(self):
        temp, result, active, audits, queued = self._run_fixture(remaining='1')
        with temp:
            self.assertEqual(result['deleted'], 0)
            self.assertEqual(active, 1)
            self.assertEqual(audits, 0)
            self.assertEqual(queued, 1)



    def test_same_day_zero_fill_zero_remaining_cleanup(self):
        temp,result,active,audits,queued=self._run_fixture(day_offset=0)
        with temp:
            self.assertEqual((result['deleted'],active,audits,queued),(1,0,1,1))
    def test_same_day_before_1600_preserved(self):
        temp,result,active,audits,queued=self._run_fixture(day_offset=0,hour=15)
        with temp:
            self.assertEqual((result['deleted'],active,audits,queued),(0,1,0,0))
    def test_partial_fill_is_preserved(self):
        temp,result,active,audits,queued=self._run_fixture(day_offset=0,filled='1')
        with temp:
            self.assertEqual((result['deleted'],active,audits),(0,1,0))
    def test_kst_date_and_future_order_guard(self):
        now=datetime(2026,10,7,16,tzinfo=CLEANUP.KST)
        self.assertTrue(CLEANUP.eligible_order_day(now.date(),now))
        self.assertFalse(CLEANUP.eligible_order_day(now.date()+timedelta(days=1),now))
        self.assertFalse(CLEANUP.eligible_order_day(now.date(),now.replace(hour=15,minute=59)))

if __name__ == '__main__':
    unittest.main()
