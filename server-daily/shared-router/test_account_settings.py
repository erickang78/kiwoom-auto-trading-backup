
import unittest as _ut
import tempfile as _tf
from pathlib import Path as _P
from unittest.mock import patch as _patch
import account_settings as _m
class ConnectionSummaryTests(_ut.TestCase):
    def test_saved_missing_and_no_secrets(self):
        with _tf.TemporaryDirectory() as td:
            r=_P(td);secret='REDACTED'
            a=r/'real.json';b=r/'upbit.json';a.write_text(secret);b.write_text(secret)
            tenant={'dashboard_root':str(r),'real_credentials_file':str(a),'upbit_credentials_file':str(b)}
            with _patch.object(_m,'trading_stopped',return_value=True):
                page=_m.account_page('synthetic',tenant,False)
                self.assertEqual(page.count('인증정보 저장됨'),2)
                self.assertNotIn(secret,page)
                for text in ['연결 상태','연결됨','앱 설정됨 · 연결 필요','앱 미설정','상태를 불러오지 못했습니다','/account/kakao/status']:
                    self.assertIn(text,page)
                a.unlink();b.unlink()
                self.assertEqual(_m.account_page('synthetic',tenant,False).count('인증정보 미설정'),2)
