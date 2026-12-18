"""Proiezioni limitate per il browser; i campioni originali non vengono modificati."""
import math
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import datetime

MAX_POINTS = 800                 # per curva, indipendente dalla durata richiesta
BUCKETS = MAX_POINTS // 4
GAP_S = 6.


def reader(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    # Una richiesta non deve occupare indefinitamente una connessione WAL.
    deadline = time.monotonic() + 8
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    return db


class Envelope:
    """Primo, ultimo, minimo e massimo di ogni fascia temporale e curva.

    Il segmento deriva da TUTTI i campioni: due rappresentanti lontani si
    collegano soltanto se fra loro non esiste alcuna interruzione reale.
    """
    def __init__(self, keys, start, end):
        self.keys = keys
        self.start, self.width = start, max(.001, (end-start)/BUCKETS)
        self.bins = {k: {} for k in keys}
        self.segment = dict.fromkeys(keys, 0)
        self.valid = dict.fromkeys(keys, None)
        self.previous = None
        self.count = self.gaps = 0
        self.max_gap = 0.

    def add(self, row):
        stamp = datetime.fromisoformat(row['utc']).timestamp()
        gap = self.previous is not None and (stamp-self.previous > GAP_S or stamp < self.previous)
        if self.previous is not None:
            self.max_gap = max(self.max_gap, stamp-self.previous)
        self.gaps += bool(gap)
        bucket = max(0, min(BUCKETS-1, int((stamp-self.start)/self.width)))
        for key in self.keys:
            value = row.get(key)
            valid = isinstance(value, (int,float)) and math.isfinite(value)
            if gap or (self.valid[key] is not None and valid != self.valid[key]):
                self.segment[key] += 1
            self.valid[key] = valid
            if not valid:
                continue
            point = {'x': round(stamp*1000), 'y': value, 'segment': self.segment[key]}
            b = self.bins[key].get(bucket)
            if b is None:
                self.bins[key][bucket] = [point, point, point, point]
            else:
                b[1] = point
                if value < b[2]['y']: b[2] = point
                if value > b[3]['y']: b[3] = point
        self.previous = stamp
        self.count += 1

    def result(self):
        result = {}
        for key, buckets in self.bins.items():
            points = {}
            for b in buckets.values():
                for p in b:
                    points[(p['x'], p['segment'])] = p
            result[key] = sorted(points.values(), key=lambda p:p['x'])
        return result


class Busy(ValueError):
    pass


class PlotCache:
    """Una sola elaborazione storica alla volta e cache limitata, condivisa dai client."""
    def __init__(self, ttl=10, maximum=4):
        self.ttl, self.maximum = ttl, maximum
        self.lock = threading.Lock()
        self.cache = OrderedDict()
        self.working = False
        self.generation = 0

    def clear(self):
        with self.lock:
            self.cache.clear()
            self.generation += 1

    def get(self, key, build):
        with self.lock:
            now = time.monotonic()
            hit = self.cache.get(key)
            if hit and now-hit[0] < self.ttl:
                self.cache.move_to_end(key)
                return hit[1]
            if self.working:
                raise Busy('Storico in elaborazione: riprova fra qualche secondo')
            self.working = True
            generation = self.generation
        try:
            value = build()
            with self.lock:
                if generation == self.generation:
                    self.cache[key] = (time.monotonic(), value)
                    self.cache.move_to_end(key)
                    while len(self.cache) > self.maximum: self.cache.popitem(last=False)
            return value
        finally:
            with self.lock: self.working = False
