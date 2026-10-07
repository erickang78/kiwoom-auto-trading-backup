"""Read-only normalization of broker-proven manual exits of automatic buy lots.
This module has no broker client, submission path, or trading-control mutation.
"""
import datetime as dt
import hashlib
import json
from decimal import Decimal

TABLE='manual_execution_exits'
SCHEMA='''CREATE TABLE IF NOT EXISTS manual_execution_exits (
 id INTEGER PRIMARY KEY, execution_key TEXT NOT NULL UNIQUE,
 market TEXT NOT NULL, strategy TEXT NOT NULL, buy_intent_id INTEGER NOT NULL,
 exchange TEXT NOT NULL, code TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
 average TEXT NOT NULL, number TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
 fee TEXT, tax TEXT, source TEXT NOT NULL CHECK(source='manual'),
 verified_at TEXT NOT NULL, buy_fingerprint TEXT NOT NULL,
 UNIQUE(market,exchange,number,created), FOREIGN KEY(buy_intent_id) REFERENCES intents(id))'''

def exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone() is not None

def exits(db,market,strategy=None):
    if not exists(db):return []
    sql='SELECT * FROM '+TABLE+' WHERE market=?';args=[market]
    if strategy is not None:sql+=' AND strategy=?';args.append(strategy)
    return [dict(r) for r in db.execute(sql+' ORDER BY created,id',args)]

def fingerprint(row):
    return hashlib.sha256(json.dumps(dict(row),sort_keys=True,separators=(',',':')).encode()).hexdigest()

def execution_rows(db,market,strategy=None):
    sql='SELECT * FROM intents WHERE market=?';args=[market]
    if strategy is not None:sql+=' AND strategy=?';args.append(strategy)
    rows=[dict(r) for r in db.execute(sql+' ORDER BY id',args)]
    if not exists(db):return rows
    byid={r['id']:r for r in rows}
    for x in exits(db,market,strategy):
        buy=byid.get(x['buy_intent_id'])
        if buy is None or fingerprint(buy)!=x['buy_fingerprint']:raise ValueError('manual_exit_buy_changed')
        p=json.loads(buy['payload'])
        if (p['side'],p['exchange'],p['code'])!=('buy',x['exchange'],x['code']):raise ValueError('manual_exit_identity')
        payload=dict(p,side='sell',quantity=str(x['quantity']),price=x['average'],reason='영웅문 수동매도로 청산',trading_source='manual')
        rows.append(dict(id=10**12+x['id'],market=x['market'],strategy=x['strategy'],dedup='external:'+x['execution_key'],payload=json.dumps(payload),status='filled',number=x['number'],filled=x['quantity'],average=x['average'],applied=x['quantity'],created=x['created'],updated=x['updated'],remaining=0,trading_source='manual',buy_intent_id=x['buy_intent_id'],external_execution=True))
    # Place external exits before any future re-entry. Preserve original intent order on ties.
    rows.sort(key=lambda r:(dt.datetime.fromisoformat(r['created']),r['id']))
    for i,r in enumerate(rows):r['_ledger_sequence']=i
    return rows

def merge_costs(db,records,market,strategy=None):
    result=list(records)
    for x in exits(db,market,strategy):
        if x['fee'] is None or x['tax'] is None:continue
        fee,tax=Decimal(x['fee']),Decimal(x['tax'])
        if not all(v.is_finite() and v>=0 for v in (fee,tax)):raise ValueError('manual_exit_cost')
        result.append(dict(intent_id=10**12+x['id'],market=x['market'],strategy=x['strategy'],order_number=x['number'],trade_date=dt.datetime.fromisoformat(x['created']).astimezone(dt.timezone(dt.timedelta(hours=9))).strftime('%Y%m%d'),exchange=x['exchange'],code=x['code'],side='sell',currency='KRW' if market=='KR' else 'USD',source='ka10076',filled_quantity=x['quantity'],average=x['average'],fee=x['fee'],tax=x['tax'],status='filled',provisional=False))
    return result

def display_orders(db,market,strategy,limit=30):
    rows=execution_rows(db,market,strategy);marks={}
    for x in exits(db,market,strategy):
        marks.setdefault(x['buy_intent_id'],[]).append(x)
    # Keep original automatic limit and include the linked buys for every displayed manual exit.
    originals=[r for r in rows if not r.get('external_execution')][-limit:]
    external=[r for r in rows if r.get('external_execution')]
    selected={r['id']:r for r in originals+external}
    for r in rows:
        if r['id'] in marks:
            r['manual_exit']=dict(source='manual',quantity=sum(x['quantity'] for x in marks[r['id']]),complete=sum(x['quantity'] for x in marks[r['id']])==r['applied'])
            selected[r['id']]=r
    return sorted(selected.values(),key=lambda r:(dt.datetime.fromisoformat(r['created']),r['id']),reverse=True)

def apply_verified_exits(db,evidence):
    """Caller owns BEGIN IMMEDIATE + the common gate; never creates automatic intents."""
    if db.execute('SELECT SUM(enabled) FROM portfolios').fetchone()[0]!=0:raise ValueError('real_flags_changed')
    if db.execute("SELECT COUNT(*) FROM intents WHERE status IN ('accepted','partial','unknown','reconcile_error')").fetchone()[0]:raise ValueError('unresolved_orders')
    db.execute(SCHEMA);changes={};added=0
    for e in evidence:
        p=e['position'];key=':'.join((e['trade_date'],'KR',p['exchange'],e['number'].lstrip('0'),'sell'))
        existing=db.execute('SELECT * FROM '+TABLE+' WHERE execution_key=?',(key,)).fetchone()
        expected=(e['strategy'],e['buy_id'],p['exchange'],p['code'],e['quantity'],e['average'],e['number'],e['fee'],e['tax'])
        if existing:
            actual=tuple(existing[k] for k in ['strategy','buy_intent_id','exchange','code','quantity','average','number','fee','tax'])
            if actual!=expected:raise ValueError('external_execution_conflict')
            continue
        buy=db.execute('SELECT * FROM intents WHERE id=?',(e['buy_id'],)).fetchone()
        if buy is None or fingerprint(buy)!=fingerprint(e['buy_row']):raise ValueError('buy_changed')
        strategy=e['strategy']
        if strategy not in changes:
            pf=db.execute("SELECT * FROM portfolios WHERE market='KR' AND strategy=?",(strategy,)).fetchone()
            changes[strategy]=[pf,json.loads(pf['data'])]
        pf,state=changes[strategy];position_key=p['exchange']+':'+p['code']
        if state['positions'].get(position_key)!=p or p['quantity']!=e['quantity']:raise ValueError('position_changed')
        # No invented execution time: the observed broker confirmation is the date-policy anchor.
        stamp=e['broker_verified_at']
        if dt.datetime.fromisoformat(stamp).astimezone(dt.timezone(dt.timedelta(hours=9))).strftime('%Y%m%d')!=e['trade_date']:raise ValueError('confirmation_day')
        db.execute('INSERT INTO '+TABLE+' (execution_key,market,strategy,buy_intent_id,exchange,code,quantity,average,number,created,updated,fee,tax,source,verified_at,buy_fingerprint) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (key,'KR',strategy,e['buy_id'],p['exchange'],p['code'],e['quantity'],e['average'],e['number'],stamp,stamp,e['fee'],e['tax'],'manual',stamp,fingerprint(buy)))
        del state['positions'][position_key];added+=1
    for strategy,(pf,state) in changes.items():
        # Invalidate the old result; a fresh account check remains mandatory before any start.
        state.pop('restart_check',None)
        db.execute("UPDATE portfolios SET data=?,revision=revision+1 WHERE market='KR' AND strategy=?",(json.dumps(state),strategy))
    return added


def filled_times(db,market,strategy):
    rows=[dict(r) for r in db.execute('SELECT created FROM intents WHERE market=? AND strategy=? AND applied>0',(market,strategy))]
    rows.extend(dict(created=x['created']) for x in exits(db,market,strategy))
    return rows
