"""Configurazione, registro eventi e coda notifiche persistenti, senza rete."""
import bisect
import copy
import csv
import io
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from journal import Journal
from plotting import reader
from schedule import DEFAULTS, validate, migrate

def utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')

class Runtime:
    def __init__(self, directory, session):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.session = session
        self.lock = threading.RLock()
        self.db_lock = threading.RLock()
        self.path = self.directory / 'controllo.sqlite3'
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=2)
        self.path.chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS config_history(revision INTEGER PRIMARY KEY,utc TEXT,config_json TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,utc TEXT,session TEXT,kind TEXT,message TEXT);
        CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY,utc TEXT,message TEXT,sent_utc TEXT);
        CREATE TABLE IF NOT EXISTS mixing(id TEXT PRIMARY KEY,start_utc TEXT NOT NULL,end_utc TEXT,session TEXT);
        CREATE TABLE IF NOT EXISTS trace(id INTEGER PRIMARY KEY,utc TEXT,session TEXT,channel TEXT,state INTEGER,q REAL,pressure REAL,on_s REAL,litres REAL,unmodelled_s REAL,unknown_s REAL);
        CREATE INDEX IF NOT EXISTS trace_session ON trace(session,utc);
        CREATE INDEX IF NOT EXISTS trace_channel ON trace(channel,id);
        CREATE INDEX IF NOT EXISTS trace_channel_utc ON trace(channel,utc);
        CREATE INDEX IF NOT EXISTS trace_utc ON trace(utc,id);
        CREATE INDEX IF NOT EXISTS events_utc ON events(utc,id);
        CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(id) WHERE sent_utc IS NULL;
        ''')
        self.db.commit()
        original = self.get('config', copy.deepcopy(DEFAULTS))
        self.config = migrate(original)
        self.revision = self.get('revision', 0)
        self.migration_note = ''
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO config_history VALUES(?,?,?)',(self.revision,utc(),json.dumps(original)))
        if original != self.config:
            cleared = any(original.get(k,{}).get('slots') for k in ('air','water')) and not any(self.config[k]['slots'] for k in ('air','water'))
            self.migration_note = ('Passaggio v1.1.2: vecchie fasce incompatibili; reinserire gli orari di aria e acqua. '
                if cleared else 'Passaggio v1.1.2: acqua e aria solo a fasce orarie. ') + 'Uscite in pausa. Originale conservato nella cronologia configurazioni.'
            # Un backup nel database permette anche di recuperare le fasce ignorate dalla vecchia strategia.
            self.put('config_before_schedule_v112', original)
            self.save_config(self.config,self.revision)
            self.put('schedule_migration_note_v112',self.migration_note)
        else:
            self.migration_note = self.get('schedule_migration_note_v112','')
        self.private_path = self.directory / 'private.json'
        if self.private_path.exists():
            self.private = json.loads(self.private_path.read_text())
            self.private_path.chmod(0o600)
        else:
            self.private = {'telegram_token': '', 'telegram_chat': ''}
        self.trace_state = {}
        self.saved_at = {}
        self.journal = Journal(self.path)
        for channel in ('air', 'water'):
            last = self.db.execute('SELECT * FROM trace WHERE channel=? ORDER BY id DESC LIMIT 1', (channel,)).fetchone()
            totals = {k: (float(last[k]) if last else 0.) for k in ('on_s','litres','unmodelled_s','unknown_s')}
            self.trace_state[channel] = dict(totals, state=None, q=None, pressure=None, at=None,
                                              session_litres=0., session_on_s=0., session_unknown_s=0.)
            self.saved_at[channel] = 0.

    def session_at(self, stamp):
        if self.session.startswith(('day_','utc_')):
            from daily import day_id
            return day_id(stamp)
        return self.session

    def get(self, key, default=None):
        with self.db_lock:
            row = self.db.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else copy.deepcopy(default)

    def put(self, key, value):
        with self.db_lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)', (key, json.dumps(value, allow_nan=False)))

    def save_config(self, config, revision):
        config = validate(config)
        with self.db_lock:
            if type(revision) is not int or revision != self.revision:
                raise ValueError('Configurazione cambiata da un altro accesso: ricarica i parametri prima di salvare')
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)', ('config', json.dumps(config)))
                self.db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)', ('revision', json.dumps(self.revision+1)))
                self.db.execute('INSERT INTO config_history VALUES(?,?,?)',(self.revision+1,utc(),json.dumps(config)))
            self.config = config
            self.revision += 1
        return copy.deepcopy(config)

    def save_private(self, **values):
        with self.db_lock:
            new = dict(self.private, **values)
            target = self.private_path.with_suffix('.tmp')
            fd = os.open(str(target), os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(new, f)
                f.flush(); os.fsync(f.fileno())
            target.replace(self.private_path)
            with self.lock:self.private = new

    def event(self, kind, message, notify=True):
        message=str(message)[:3000];stamp=utc()
        operations=[('INSERT INTO events(utc,session,kind,message) VALUES(?,?,?,?)',(stamp,self.session_at(stamp),kind,message))]
        if notify:
            operations += [('INSERT INTO outbox(utc,message) VALUES(?,?)',(stamp,'[GRRinPORT2] '+stamp+'\n'+message)),
                           ('DELETE FROM outbox WHERE sent_utc IS NULL AND id NOT IN (SELECT id FROM outbox WHERE sent_utc IS NULL ORDER BY id DESC LIMIT 1000)',())]
        self.journal.submit(operations)

    def events(self, limit=150):
        db=reader(self.path)
        try:return [dict(r) for r in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT ?',(limit,))]
        finally:db.close()

    def queued(self):
        db=reader(self.path)
        try:return db.execute('SELECT COUNT(*) FROM outbox WHERE sent_utc IS NULL').fetchone()[0]
        finally:db.close()

    def pending(self):
        db=reader(self.path)
        try:return db.execute('SELECT * FROM outbox WHERE sent_utc IS NULL ORDER BY id LIMIT 1').fetchone()
        finally:db.close()

    def sent(self, ident):
        with self.db_lock, self.db:
            self.db.execute('UPDATE outbox SET sent_utc=? WHERE id=?',(utc(),ident))

    def flush(self, timeout=5):return self.journal.flush(timeout)

    def close(self):
        ok=self.journal.close()
        self.db.close()
        return ok

    def observe(self, mask, config, now=None, force=False):
        now = time.monotonic() if now is None else now
        with self.lock:
            operations=[]
            stamp=utc()
            for channel, bit in (('air',1),('water',2)):
                s = self.trace_state[channel]
                previous = s['state']
                dt = 0. if s['at'] is None else max(0., now-s['at'])
                # Non inventa portata/tempo ON durante un buco di feedback.
                if dt > 1.5 or previous is None or mask is None:
                    s['unknown_s'] += dt; s['session_unknown_s'] += dt
                elif previous == 1:
                    s['on_s'] += dt; s['session_on_s'] += dt
                    if s['q'] is None:
                        s['unmodelled_s'] += dt
                    else:
                        value = s['q']*dt/60.
                        s['litres'] += value; s['session_litres'] += value
                state = None if mask is None else int(bool(mask & bit))
                q = config[channel]['flow_l_min']
                pressure = config['air']['pressure_bar'] if channel == 'air' else None
                changed = (previous,s['q'],s['pressure']) != (state,q,pressure)
                s.update(state=state,q=q,pressure=pressure,at=now)
                if force or changed or now-self.saved_at[channel] >= 2:
                    operations.append(('INSERT INTO trace(utc,session,channel,state,q,pressure,on_s,litres,unmodelled_s,unknown_s) VALUES(?,?,?,?,?,?,?,?,?,?)',
                                       (stamp,self.session_at(stamp),channel,state,q,pressure,s['on_s'],s['litres'],s['unmodelled_s'],s['unknown_s'])))
                    self.saved_at[channel] = now
            if operations:self.journal.submit(operations)

    def volumes(self):
        with self.lock:
            return {k: {x:v for x,v in s.items() if x != 'at'} for k,s in self.trace_state.items()}

    def daily_volumes(self,now=None):
        local=datetime.now(timezone.utc) if now is None else datetime.fromtimestamp(now,timezone.utc)
        start=local.replace(hour=0,minute=0,second=0,microsecond=0).astimezone(timezone.utc).isoformat(timespec='milliseconds')
        end=local.astimezone(timezone.utc).isoformat(timespec='milliseconds')
        result={}
        db=reader(self.path)
        try:
            for channel in ('air','water'):
                last=db.execute('SELECT * FROM trace INDEXED BY trace_channel_utc WHERE channel=? AND utc>=? AND utc<=? ORDER BY utc DESC,id DESC LIMIT 1',(channel,start,end)).fetchone()
                baseline=db.execute('SELECT * FROM trace INDEXED BY trace_channel_utc WHERE channel=? AND utc<=? ORDER BY utc DESC,id DESC LIMIT 1',(channel,start)).fetchone()
                result[channel]={key:max(0.,last[key]-(baseline[key] if baseline else 0.)) if last else 0. for key in ('litres','on_s','unmodelled_s','unknown_s')}
        finally:db.close()
        return result

    def trace(self, session, minutes=60):
        if type(minutes) is not int or not 1 <= minutes <= 1440:raise ValueError('Finestra fra 1 e 1440 minuti')
        db=reader(self.path)
        try:
            db.execute('BEGIN')
            end=db.execute('SELECT MAX(utc) FROM trace WHERE session=?',(session,)).fetchone()[0]
            if not end:return []
            from datetime import timedelta
            start=(datetime.fromisoformat(end)-timedelta(minutes=minutes)).isoformat(timespec='milliseconds')
            groups={k:[] for k in ('air','water')}
            previous={};segments=dict.fromkeys(groups,0);volume_segments=dict.fromkeys(groups,0)
            for raw in db.execute('SELECT * FROM trace INDEXED BY trace_session WHERE session=? AND utc>=? ORDER BY id',(session,start)):
                r=dict(raw);k=r['channel']
                if k not in groups:continue
                p=previous.get(k)
                if p:
                    dt=(datetime.fromisoformat(r['utc'])-datetime.fromisoformat(p['utc'])).total_seconds()
                    gap=dt>6 or dt<0 or r['unknown_s']>p['unknown_s']
                    if gap or (r['state'] is None)!=(p['state'] is None):segments[k]+=1
                    if gap or r['unmodelled_s']>p['unmodelled_s'] or (r['state'] is None)!=(p['state'] is None):volume_segments[k]+=1
                r['segment']=segments[k];r['volume_segment']=volume_segments[k]
                previous[k]=r;groups[k].append(r)
        finally:db.close()
        kept=[]
        for group in groups.values():
            if len(group)<=1600:kept+=group;continue
            size=max(1,(len(group)+199)//200);indices=set()
            for i in range(0,len(group),size):
                block=range(i,min(i+size,len(group)))
                indices.update((i,min(i+size,len(group))-1))
                for key in ('state','litres','on_s'):
                    valid=[j for j in block if group[j][key] is not None]
                    if valid:indices.update((min(valid,key=lambda j:group[j][key]),max(valid,key=lambda j:group[j][key])))
            transitions=[i for i in range(1,len(group)) if any(group[i][k]!=group[i-1][k] for k in ('state','q','pressure','segment','volume_segment'))]
            # Conserva transizioni e loro predecessori quando il budget lo permette.
            extra={j for i in transitions for j in (i-1,i)}
            if len(indices|extra)<=4000:indices|=extra
            last=None;extra_segment=0
            for i in sorted(indices):
                r=dict(group[i])
                if last is not None and i>last+1 and bisect.bisect_right(transitions,i)>bisect.bisect_right(transitions,last):extra_segment+=1
                r['segment']+=extra_segment;r['volume_segment']+=extra_segment
                kept.append(r);last=i
        return sorted(kept,key=lambda r:r['id'])

    def mixing_rows(self, session):
        if session.startswith(('day_','utc_')):
            from daily import bounds
            start,end=bounds(session)
            query='SELECT * FROM mixing WHERE start_utc<? AND (end_utc IS NULL OR end_utc>?) ORDER BY start_utc'
            args=(end,start)
        else:
            query='SELECT * FROM mixing WHERE session=? ORDER BY start_utc';args=(session,)
        db=reader(self.path)
        try:
            yield ['id','start_utc','end_utc','session']
            yield from db.execute(query,args)
        finally:db.close()

    def mixing_bands(self, start, end):
        db=reader(self.path)
        try:
            return [dict(channel='mixing',start=round(datetime.fromisoformat(max(start,r['start_utc'])).timestamp()*1000),
                         end=round(datetime.fromisoformat(min(end,r['end_utc'] or end)).timestamp()*1000))
                    for r in db.execute('SELECT * FROM mixing WHERE start_utc<? AND (end_utc IS NULL OR end_utc>?) ORDER BY start_utc',(end,start))]
        finally:db.close()

    def activity_intervals(self, session, start, end):
        """Intervalli ON confermati; mai estendere attraverso un buco o oltre l'ultimo riscontro."""
        start_dt,end_dt=datetime.fromisoformat(start),datetime.fromisoformat(end)
        if end_dt<start_dt or (end_dt-start_dt).total_seconds()>86401:
            raise ValueError('Finestra attivita non valida')
        previous={};bands=[]
        def consume(raw):
            r=dict(raw);k=r['channel']
            if k not in ('air','water'):return
            p=previous.get(k)
            if p is not None:
                a,b=datetime.fromisoformat(p['utc']),datetime.fromisoformat(r['utc'])
                dt=(b-a).total_seconds()
                if p['state']==1 and r['state'] is not None and 0<=dt<=6 and r['unknown_s']==p['unknown_s']:
                    left=max(start_dt,a);right=min(end_dt,b)
                    if right>left:
                        first,last=round(left.timestamp()*1000),round(right.timestamp()*1000)
                        old=last_band.get(k)
                        if old is not None and old['end']==first:old['end']=last
                        else:
                            item=dict(channel=k,start=first,end=last)
                            bands.append(item);last_band[k]=item
            previous[k]=r
        last_band={}
        db=reader(self.path)
        try:
            db.execute('BEGIN')
            for k in ('air','water'):
                seed=db.execute('SELECT * FROM trace INDEXED BY trace_session WHERE session=? AND channel=? AND utc<=? ORDER BY utc DESC,id DESC LIMIT 1',(session,k,start)).fetchone()
                if seed is not None:previous[k]=dict(seed)
            for raw in db.execute('SELECT * FROM trace INDEXED BY trace_session WHERE session=? AND utc>? AND utc<=? ORDER BY utc,id',(session,start,end)):
                consume(raw)
        finally:db.close()
        return sorted(bands,key=lambda x:(x['start'],x['channel']))

    def calibration_rows(self):
        db=reader(self.path)
        try:
            yield ['revisione','utc','configurazione_senza_credenziali']
            yield from db.execute('SELECT revision,utc,config_json FROM config_history ORDER BY revision')
        finally:db.close()

    def table_rows(self, table, session):
        if table not in ('trace','events'):
            raise ValueError('Tabella non valida')
        if not self.flush():raise RuntimeError('Registro non ancora salvato: esportazione annullata, riprovare')
        conn=sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
        try:
            cursor=conn.execute('SELECT * FROM '+table+' WHERE session=? ORDER BY id',(session,))
            yield [col[0] for col in cursor.description]
            yield from cursor
        finally:conn.close()

    def csv(self, table, session):
        stream=io.StringIO();writer=csv.writer(stream,delimiter=';')
        for row in self.table_rows(table,session):
            safe=[]
            for value in row:
                if isinstance(value,str) and value.startswith(('=','+','-','@')):value="'"+value
                if isinstance(value,float):value=str(value).replace('.',',')
                safe.append(value)
            writer.writerow(safe)
        return '\ufeff'+stream.getvalue()
