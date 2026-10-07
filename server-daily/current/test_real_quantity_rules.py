import datetime as dt
import json
from unittest.mock import patch
from test_auto_trading import AutoTests, NOW, SCAN
import auto_trading as auto
import signal_validation as signal

class RealRuleTests(AutoTests):
    def test_real_boundaries_and_virtual_unchanged(self):
        for market,fx in [('KR',None),('US',1000)]:
            for krw,expected in [(9999,10),(10000,4),(29999,4),(30000,1),(30001,1)]:
                price=krw if market=='KR' else str(krw/1000)
                self.assertEqual(signal.buy_quantity(market,price,fx,auto.REAL_RULES),expected)
        self.assertEqual(signal.buy_quantity('KR',9999),5)
        self.assertEqual(signal.buy_quantity('KR',30000),2)
    def test_new_order_quantities(self):
        for price,expected in [(9990,10),(10000,4),(29950,4),(30000,1)]:
            with self.subTest(price=price):
                self.sent.clear()
                with auto.connect(self.db) as db:
                    db.execute('DELETE FROM intents')
                    row=db.execute("SELECT data FROM portfolios WHERE market='KR'").fetchone()
                    state=json.loads(row[0]);state['positions']={};state['seen']={}
                    db.execute("UPDATE portfolios SET data=? WHERE market='KR'",(json.dumps(state),))
                self.seed();self.run_cycle(price=price)
                self.assertEqual(self.sent[0]['quantity'],str(expected))
    def test_ten_position_signal_cap(self):
        stocks=[dict(code=f'{i:06d}',exchange='KRX',name=str(i)) for i in range(11)]
        scan={**SCAN,'stocks':stocks}
        state=signal.initial(NOW)
        def quotes(vol):return {'KRX:'+p['code']:{'cur_prc':10000,'trde_qty':vol} for p in stocks}
        signal.step(state,scan,quotes(10),NOW,'KR','trend',rules=auto.REAL_RULES)
        events=signal.step(state,scan,quotes(20),NOW+dt.timedelta(seconds=60),'KR','trend',rules=auto.REAL_RULES)
        self.assertEqual(len(events),10);self.assertEqual(len(state['positions']),10)
    def test_budget_still_blocks_ten_share_buy(self):
        with auto.connect(self.db) as db:db.execute("UPDATE portfolios SET budget='99900' WHERE market='KR'")
        self.run_cycle(price=9990);self.assertEqual(self.sent,[])

    def test_new_partial_fill_and_exit_preserve_quantity(self):
        self.run_cycle(price=9990)
        report=lambda qty,left,price: [{'ord_no':'123','stk_cd':'A005930','cntr_qty':str(qty),'cntr_uv':str(price),'ord_remnq':str(left)}]
        self.run_cycle(price=9990,holdings={'005930':4},reports=report(4,6,9990))
        self.assertEqual(self.status()['positions'][0]['quantity'],4)
        self.run_cycle(price=9990,holdings={'005930':10},reports=report(10,0,9990))
        self.assertEqual(self.status()['positions'][0]['quantity'],10)
        self.seed();self.run_cycle(price=10600,holdings={'005930':10})
        self.assertEqual(self.sent[-1]['side'],'sell');self.assertEqual(self.sent[-1]['quantity'],'10')
