"""Run one worker per deployment: python auto_worker.py (same Secrets as Streamlit)."""
import datetime as dt
import argparse
import logging
import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from functools import lru_cache
from threading import Lock, Thread
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from exchange_calendars import get_calendar

import auto_strategy as rules
from rebound_live import QQQ_FILTER_KEY, beats_qqq, fetch_rebound_bars
import box
from paper_client import AccountClient, AccountError, configuration
from paper_intraday import parse_quote
from paper_market import exchange_rate, confirmed_prices

NY = ZoneInfo('America/New_York')
CAL = get_calendar('XNYS')
LOG = logging.getLogger('nasdaq')
fx_for = lru_cache(maxsize=5)(exchange_rate)


def shares(row):
    try:
        n = int(str(row.get('accumulatedTradingVolume', '')).replace(',', ''))
        return n if n >= 0 else None
    except ValueError:
        return None


def display_quote(quote):
    if not quote:
        return {}
    return {'price': float(quote['price']), 'observed_at': quote.get('observed_at')}


def bulk_quotes(symbols, closing=None):
    def fetch(batch):
        response = requests.get('https://polling.finance.naver.com/api/realtime/worldstock/stock/'
                                + ','.join(batch), timeout=8)
        response.raise_for_status()
        return response.json()['datas']
    result = {}
    keys = sorted(symbols)
    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(fetch, keys[i:i+20]) for i in range(0,len(keys),20)]
        for future in futures:
            try:
                rows = future.result()
            except (requests.RequestException, ValueError, KeyError):
                continue
            for row in rows:
                symbol = row.get('reutersCode')
                try:
                    q = parse_quote(row, 'us', symbol)
                    at_close = (closing is not None and pd.Timestamp(q['observed_at']) == closing
                                and q['delay_minutes']==0 and row.get('tradableStatus')=='tradable'
                                and row.get('tradeStopType',{}).get('name')=='TRADING')
                    if symbol in symbols and (at_close if closing is not None else q['eligible']):
                        q['volume'] = shares(row)
                        result[symbol] = q
                except (ValueError, KeyError, ArithmeticError):
                    continue
    return result


class Scanner:
    def __init__(self):
        self.lock = Lock()
        self.day = None
        self.frames = {}
        self.names = {}
        self.watch = {}
        self.support_boxes = {}
        self.stats = {}
        self.watched_quotes = {}
        self.state_path = Path(__file__).with_name('.auto-watch.sqlite3-v6')

    def prepare(self, day):
        if self.day != day:
            listing = box.list_nasdaq().set_index('Key')
            raw = box.fetch_many(list(listing.index), 250, box.fetch_us)
            prior = CAL.previous_session(pd.Timestamp(day)).date()
            frames = {}
            for key, df in raw.items():
                old = df.loc[df.index.date < day]
                if len(old) >= 120 and old.index[-1].date() == prior:
                    frames[key] = old
            if not frames:
                raise RuntimeError(f'No confirmed histories for {prior}')
            with self.lock:
                self.day, self.frames = day, frames
                self.support_boxes = {}
                self.names, self.watch = listing.to_dict('index'), {}
                self.watched_quotes = {}
                with closing(sqlite3.connect(self.state_path)) as db, db:
                    db.execute('create table if not exists boxes(day text,symbol text,params text,primary key(day,symbol))')
                    db.execute('delete from boxes where day<>?',(str(day),))
                    db.execute('create table if not exists support_boxes(day text,symbol text,params text,primary key(day,symbol))')
                    db.execute('delete from support_boxes where day<>?',(str(day),))
                    for symbol, raw in db.execute('select symbol,params from support_boxes where day=?',(str(day),)):
                        if symbol in frames:
                            support, upper, enabled = json.loads(raw)
                            self.support_boxes[symbol] = (Decimal(support), Decimal(upper), enabled)
                    for symbol, raw_params in db.execute('select symbol,params from boxes where day=?',(str(day),)):
                        lo, hi, flags, *wick = json.loads(raw_params)
                        if symbol in frames:
                            self.watch[symbol] = (Decimal(lo), Decimal(hi), flags,
                                                  Decimal(wick[0]) if wick and wick[0] is not None else None)
            LOG.info('prepared universe=%d histories=%d', len(self.names), len(frames))

    def scan(self, day):
        started = time.monotonic()
        self.prepare(day)
        quotes = bulk_quotes(set(self.names))
        found, found_support = {}, {}
        for key, q in quotes.items():
            frame = self.frames.get(key)
            if frame is None:
                continue
            if key in self.support_boxes:
                found_support[key] = self.support_boxes[key]
            else:
                levels = rules.repeated_support_box(frame, day, float(q['price']), q['volume'], rules.D_MIN_TURNOVER_USD)
                if levels:
                    _, enabled = rules.trends(frame, upper_include_120=False)
                    found_support[key] = (*levels, enabled)
            bounds = rules.candidate(frame, day, float(q['price']), q['volume'],
                                     min_value=rules.LIVE_MIN_TURNOVER_USD)
            if bounds:
                if key not in self.watch:
                    lo, hi, wick = bounds
                    rebound_low = Decimal(str(wick)) if wick is not None else None
                    found[key] = Decimal(str(lo)), Decimal(str(hi)), rules.trends(frame, upper_include_120=False), rebound_low
                else:
                    found[key] = self.watch[key]
        with self.lock:
            # Keep the first qualifying box for today's signal surveillance.
            with closing(sqlite3.connect(self.state_path)) as db, db:
                for key, value in found.items():
                    if key not in self.watch:
                        lo, hi, flags, rebound_low = value
                        db.execute('insert or ignore into boxes values(?,?,?)',
                                   (str(day),key,json.dumps([str(lo),str(hi),flags,
                                                           str(rebound_low) if rebound_low is not None else None])))
                        self.watch[key] = value
                for key, (support, upper, enabled) in found_support.items():
                    if key not in self.support_boxes:
                        db.execute('insert or ignore into support_boxes values(?,?,?)',
                                   (str(day), key, json.dumps([str(support), str(upper), enabled])))
                        self.support_boxes[key] = support, upper, enabled
            rows = []
            for symbol in sorted(self.watch.keys() | self.support_boxes.keys()):
                lo, hi, flags, _ = self.watch.get(symbol, (None, None, (False, False), None))
                support, ceiling, lower_ready = self.support_boxes.get(symbol, (None, None, False))
                rows.append({
                    'symbol': symbol, 'code': self.names[symbol]['Code'], 'name': self.names[symbol]['Name'],
                    'lower': float(lo) if lo is not None else None, 'upper': float(hi) if hi is not None else None,
                    'rebound_low': float(support) if support is not None else None,
                    'rebound_upper': float(ceiling) if ceiling is not None else None,
                    'upper_ready': bool(flags[0]), 'lower_ready': bool(lower_ready),
                    'candidate': symbol in found or symbol in found_support, **display_quote(quotes.get(symbol)),
                })
            self.stats = dict(scan_at=pd.Timestamp.now(tz='UTC').isoformat(),universe=len(self.names),
                              fresh=len(quotes),candidates=len(found.keys() | found_support.keys()),
                              elapsed=round(time.monotonic()-started,2),candidate_rows=rows)
        LOG.info('scan universe=%d histories=%d fresh=%d upper=%d D-support=%d',
                 len(self.names),len(self.frames),len(quotes),len(self.watch),len(self.support_boxes))

    def status_payload(self):
        with self.lock:
            status = dict(self.stats, id=1, updated=pd.Timestamp.now(tz='UTC').isoformat(),
                          rules_version=rules.RULES_VERSION)
            rows = {row['symbol']: row.copy() for row in status.get('candidate_rows', [])}
            for symbol, quote in self.watched_quotes.items():
                row = rows.get(symbol)
                if row and (not row.get('observed_at') or
                            pd.Timestamp(quote['observed_at']) >= pd.Timestamp(row['observed_at'])):
                    row.update(display_quote(quote))
            status['candidate_rows'] = list(rows.values())
            return status

    def run(self):
        while True:
            start = time.monotonic()
            try:
                now = pd.Timestamp.now(tz=NY)
                if CAL.is_open_on_minute(now.floor('min')):
                    self.scan(now.date())
                elif self.day != now.date() and CAL.is_session(now.date()):
                    opens = CAL.session_open(now.date())
                    if opens-pd.Timedelta(minutes=30) <= now < opens:
                        self.prepare(now.date())
            except Exception:
                LOG.exception('scan failed')
            elapsed = time.monotonic()-start
            if elapsed > 60:
                LOG.warning('scan overrun %.1fs', elapsed)
            time.sleep(max(1,60-elapsed))


def final_volume_failed(lot, frame, today):
    if not lot['extended'] or frame is None:
        return False
    volumes = frame.Volume
    bought = pd.Timestamp(lot['bought'])
    if bought not in volumes:
        return False
    dates = CAL.sessions_in_range(lot['extended_day'],today)
    for session in dates[1:-1]:
        prev = CAL.previous_session(session)
        if session in volumes and prev in volumes and volumes[session] <= volumes[prev] and (
                int(volumes[session])*10 < int(volumes[bought])*7):
            return True
    return False


@lru_cache(maxsize=1024)
def closed_mark(region,symbol,day):
    frame = confirmed_prices(region,symbol)
    return float(frame.Close.iloc[-1])


def watch_tick(client, scanner, previous):
    now = pd.Timestamp.now(tz=NY)
    today = now.date()
    if not CAL.is_session(pd.Timestamp(today)):
        previous.clear()
        return
    close = CAL.session_close(pd.Timestamp(today))
    closing = close if close <= now < close+pd.Timedelta(seconds=175) else None
    if closing is None and not CAL.is_open_on_minute(now.floor('min')):
        previous.clear()
        return
    configs = client.rows('paper_auto_config',service=True)
    lots = client.rows('paper_auto_lots',params={'closed':'is.null','select':f'*,{rules.AUTO_BUY_ORDER}'},service=True)
    if not any(c['enabled'] for c in configs) and not lots:
        return
    with scanner.lock:
        valid = scanner.day == today
        watch = scanner.watch.copy() if valid else {}
        support_boxes = scanner.support_boxes.copy() if valid else {}
        names = scanner.names
        frames = scanner.frames if valid else {}
    if closing is not None:
        watch = {}
        support_boxes = {}
        lots = [l for l in lots if len(CAL.sessions_in_range(l['bought'],today))>=20
                or (l.get('rebound_half_r') is False and
                    len(CAL.sessions_in_range(l['bought'],today)) <= 3)]
    watched = watch.keys() | support_boxes.keys()
    quotes = bulk_quotes(watched | {l['symbol'] for l in lots}, closing)
    with scanner.lock:
        if scanner.day in (None, today):
            scanner.watched_quotes.update({symbol: quote for symbol, quote in quotes.items() if symbol in watched})
    if not quotes:
        return
    fx, fx_day = fx_for(today-dt.timedelta(days=1))
    rebound_charts = {}

    @lru_cache(maxsize=None)
    def qqq_filter_enabled(uid):
        try:
            rows = client.rows("paper_preferences", params={"user_id": "eq." + uid, "select": "settings"},
                               service=True)
        except AccountError:
            LOG.warning("계정의 상대강도 설정을 확인할 수 없어 하단 진입을 건너뜀")
            return None
        settings = rows[0].get("settings") if rows else None
        return isinstance(settings, dict) and settings.get(QQQ_FILTER_KEY) is True

    marks = {'us:'+k:str(q['price']*fx) for k,q in quotes.items()}

    def trade(uid, symbol, strategy, side, why, lot=None):
        q = quotes[symbol]
        ident = uuid.uuid5(uuid.NAMESPACE_URL,'|'.join([uid,symbol,strategy,side,q['observed_at']]))
        if lot:
            lo, hi = lot['lo'], lot['hi']
        elif strategy == '하단 반등':
            lo, hi, _ = support_boxes[symbol]
        else:
            lo, hi, _, _ = watch[symbol]
        name = names.get(symbol,{})
        payload = dict(user=uid,order=str(ident),symbol=symbol,code=name.get('Code',symbol.split('.')[0]),
                       name=name.get('Name',symbol),strategy=strategy,side=side,price=str(q['price']),
                       at=q['observed_at'],fx=str(fx),fx_day=str(fx_day),lo=str(lo),hi=str(hi),
                       lot=lot['id'] if lot else None,reason=why,closing=closing is not None,
                       confirmed_rebound=side=='buy' and strategy=='하단 반등',
                       marks=marks if side=='buy' else {})
        client.rpc('paper_auto_trade',{'p':payload},service=True)

    occupied = {(l['user_id'],l['symbol'],l['strategy']) for l in lots}
    for lot in lots:
        sym = lot['symbol']
        q = quotes.get(sym)
        if not q:
            continue
        frame = frames.get(sym)
        sessions = len(CAL.sessions_in_range(lot['bought'],today))
        close = CAL.session_close(pd.Timestamp(today))
        due = sessions>20 or (sessions==20 and now >= close)
        if lot.get('rebound_half_r') is False and sessions <= 3:
            _, half_r, _ = rules.rebound_levels(lot)
            if q['price'] >= half_r:
                client.request('PATCH','/rest/v1/paper_auto_lots',
                               params={'id':'eq.'+lot['id'],'closed':'is.null','rebound_half_r':'eq.false'},
                               data={'rebound_half_r':True},service=True)
                lot['rebound_half_r'] = True
        if closing is not None and not due:
            continue
        previous_volume = int(frame.Volume.iloc[-1]) if frame is not None else None
        why = rules.decision(lot,q['price'],q['volume'],previous_volume,
                             final_volume_failed(lot,frame,today),due,sessions)
        if why=='익절 보류':
            client.request('PATCH','/rest/v1/paper_auto_lots',params={'id':'eq.'+lot['id'],'extended':'eq.false'},
                           data={'extended':True,'extended_day':str(today)},service=True)
        elif why:
            trade(lot['user_id'],sym,lot['strategy'],'sell',why,lot)
    for config in configs:
        if not config['enabled']:
            continue
        uid = config['user_id']
        for key in list(previous):
            if key[0]==uid and key[1]!=config['changed_at']:
                del previous[key]
        marked = False
        for sym in (*watch, *sorted(support_boxes.keys() - watch.keys())):
            q = quotes.get(sym)
            if not q or pd.Timestamp(q['observed_at']) <= pd.Timestamp(config['changed_at']):
                continue
            key = (uid,config['changed_at'],sym,today)
            before = previous.get(key)
            if before and q['observed_at'] <= before[0]:
                continue
            rebound_state, rebound, relative_filter = None, False, False
            bottom = support_boxes.get(sym)
            if bottom and bottom[2]:
                support, ceiling, _ = bottom
                minute = pd.Timestamp(q['observed_at']).floor('min')
                rebound_state, rebound = rules.rebound_signal(
                    before[2] if before else None, minute, q['price'], ceiling, support)
                if rebound and (uid,sym,'하단 반등') not in occupied:
                    relative_filter = qqq_filter_enabled(uid)
                    if relative_filter is True:
                        if minute != now.floor('min'):
                            rebound = False
                        else:
                            for symbol in (sym, "QQQ"):
                                if symbol not in rebound_charts:
                                    rebound_charts[symbol] = fetch_rebound_bars(symbol)
                            opening = CAL.session_open(pd.Timestamp(today))
                            rebound = beats_qqq(rebound_charts[sym], rebound_charts["QQQ"], opening,
                                                minute - pd.Timedelta(minutes=1))
                    elif relative_filter is None:
                        rebound = False
            top = watch.get(sym)
            upper = bool(before and top and top[2][0] and before[1] < top[1]*Decimal('1.02') <= q['price'])
            if upper or rebound:
                for strategy, triggered in (('상단 돌파',upper),('하단 반등',rebound)):
                    if not triggered:
                        continue
                    if (uid,sym,strategy) in occupied:
                        continue
                    if not marked:
                        for pos in client.rows('paper_positions',params={'user_id':'eq.'+uid},service=True):
                            region, symbol = pos['region'],pos['symbol']
                            mark_key = region+':'+symbol
                            if mark_key not in marks:
                                marks[mark_key] = str(Decimal(str(closed_mark(region,symbol,today))) *
                                                      (fx if region=='us' else 1))
                        marked = True
                    reason = f'하단 반등 매수 · D 반복 지지선 · {rules.D_STOP_TAG}' if strategy == '하단 반등' else strategy+' 매수'
                    if strategy == '하단 반등' and relative_filter:
                        reason += ' · QQQ 상대강도 통과'
                    trade(uid,sym,strategy,'buy',reason)
            previous[key] = (q['observed_at'],q['price'],rebound_state)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--log-file', type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, filename=args.log_file, encoding='utf8',
                        format='%(asctime)s %(levelname)s %(message)s')
    client = AccountClient(configuration())
    LOG.info('worker version=%s', rules.RULES_VERSION)
    scanner = Scanner()
    Thread(target=scanner.run,daemon=True).start()
    previous = {}
    heartbeat = 0
    while True:
        try:
            watch_tick(client,scanner,previous)
            if time.monotonic()-heartbeat >= 30:
                client.request('POST','/rest/v1/paper_auto_status',data=scanner.status_payload(),service=True,
                               prefer='resolution=merge-duplicates,return=minimal')
                heartbeat = time.monotonic()
        except Exception:
            LOG.exception('monitor failed')
        time.sleep(5)


if __name__=='__main__':
    main()
