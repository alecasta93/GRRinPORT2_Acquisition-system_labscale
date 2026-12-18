"""Archivio persistente ed esportazioni; indipendente dall'hardware."""
import csv
import io
import math
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from uuid import uuid4
from plotting import Envelope, reader, MAX_POINTS
from daily import day_id, bounds, basis, ZONE
from soil import KEYS as SOIL_KEYS, decode as decode_soil

HEADERS = ["progressivo", "sessione", "ricezione_utc", "tempo_dispositivo_ms",
           "temperatura_aria_C", "umidita_relativa_pct", "stato",
           "T1_corrente_mA", "T1_temperatura_C", "T1_stato", "modulino_stato"]
for channel in range(2, 5):
    HEADERS += ["T%d_corrente_mA" % channel, "T%d_temperatura_C" % channel, "T%d_stato" % channel]
CHANNELS = ("t1", "t2", "t3", "t4")
MAX_XLSX_ROWS = 1048576
HEADERS += ["aria_comune_comando", "aria_comune_uscita_mcu", "aria_comune_modalita", "aria_comune_fase"]
for i in range(1, 5):
    HEADERS += ['S%d_ADC_14bit' % i, 'S%d_tensione_nominale_V' % i, 'S%d_stato_lettura' % i]
HEADERS += ['pompa_comando','pompa_uscita_mcu','pompa_modalita','pompa_fase',
            'aria_portata_ipotizzata_L_min','acqua_portata_misurata_L_min',
            'aria_stimata_totale_L','acqua_stimata_totale_L']
HEADERS += ['T%d_meno_ambiente_C' % i for i in range(1,5)]
HEADERS += ['S%d_capacita_campo_pct'%i for i in range(1,5)]
HEADERS += ['S%d_stato_calibrazione'%i for i in range(1,5)]
HEADERS += ['revisione_calibrazione','id_avvio','ricezione_Europe_Rome','timestamp_unix_ms','offset_Italia_min','tempo_monotono_da_avvio_ms']
VALUE_KEYS=('temperature','humidity')+tuple(k+'_temperature' for k in CHANNELS)+tuple(k+'_delta' for k in CHANNELS)+tuple('soil%d_%s'%(i,s) for s in ('raw','fc') for i in range(1,5))


def enrich(row):
    row=dict(row)
    for key in CHANNELS:
        t=row.get(key+'_temperature');ambient=row.get('temperature')
        row[key+'_delta']=t-ambient if t is not None and ambient is not None else None
    return row


class Archive:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "acquisizioni.sqlite3"
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, started_utc TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT NOT NULL, utc TEXT NOT NULL, device_ms INTEGER NOT NULL,
            temperature REAL, humidity REAL, status TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS samples_session ON samples(session, id);
          CREATE INDEX IF NOT EXISTS samples_session_utc ON samples(session, utc);
        ''')
        # Migrazione additiva: conserva campioni e sessioni delle versioni precedenti.
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(samples)")}
        for name, kind in (("t1_current_ma", "REAL"), ("t1_temperature", "REAL"),
                           ("t1_status", "TEXT"), ("thermo_status", "TEXT")):
            if name not in columns:
                self.db.execute("ALTER TABLE samples ADD COLUMN %s %s" % (name, kind))
        for channel in CHANNELS[1:]:
            for suffix, kind in (("current_ma", "REAL"), ("temperature", "REAL"), ("status", "TEXT")):
                name = channel + "_" + suffix
                if name not in columns:
                    self.db.execute("ALTER TABLE samples ADD COLUMN %s %s" % (name, kind))
            self.db.execute("UPDATE samples SET %s_status='NON_CONFIGURATO' WHERE %s_status IS NULL" % (channel, channel))
        self.db.execute("UPDATE samples SET thermo_status=status WHERE thermo_status IS NULL")
        self.db.execute("UPDATE samples SET t1_status='NON_CONFIGURATO' WHERE t1_status IS NULL")
        for name, kind in (("air_cmd", "INTEGER"), ("air_out", "INTEGER"),
                           ("air_mode", "TEXT"), ("air_phase", "TEXT")):
            if name not in columns:
                self.db.execute("ALTER TABLE samples ADD COLUMN %s %s" % (name, kind))
        for key in SOIL_KEYS:
            for suffix, kind in (('raw', 'INTEGER'), ('voltage', 'REAL'), ('status', 'TEXT')):
                name = key + '_' + suffix
                if name not in columns:
                    self.db.execute("ALTER TABLE samples ADD COLUMN %s %s" % (name, kind))
        for name,kind in (('water_cmd','INTEGER'),('water_out','INTEGER'),('water_mode','TEXT'),('water_phase','TEXT'),
                          ('air_q','REAL'),('water_q','REAL'),('air_litres','REAL'),('water_litres','REAL')):
            if name not in columns:self.db.execute('ALTER TABLE samples ADD COLUMN %s %s' % (name,kind))
        for i in range(1,5):
            for suffix,kind in (('fc','REAL'),('cal_status','TEXT')):
                name='soil%d_%s'%(i,suffix)
                if name not in columns:self.db.execute('ALTER TABLE samples ADD COLUMN '+name+' '+kind)
        if 'calibration_revision' not in columns:self.db.execute('ALTER TABLE samples ADD COLUMN calibration_revision INTEGER')
        if 'run_id' not in columns:self.db.execute('ALTER TABLE samples ADD COLUMN run_id TEXT')
        session_columns = {r[1] for r in self.db.execute('PRAGMA table_info(sessions)')}
        if 'sample_count' not in session_columns:
            self.db.execute('ALTER TABLE sessions ADD COLUMN sample_count INTEGER')
        self.db.execute('UPDATE sessions SET sample_count=(SELECT COUNT(*) FROM samples WHERE samples.session=sessions.id) WHERE sample_count IS NULL')
        self.db.commit()
        self.run_id=uuid4().hex
        self.ensure_day()

    def ensure_day(self,stamp=None):
        session=day_id(stamp)
        if getattr(self,'session',None)==session:return session
        with self.lock:
            self.started=bounds(session)[0]
            self.db.execute('INSERT OR IGNORE INTO sessions(id,started_utc,sample_count) VALUES(?,?,0)',(session,self.started))
            self.db.commit()
            self.session=session
        return session

    def append(self, device_ms, temperature, humidity, valid, t1=None, thermo_status=None, channels=None, air=None, soil=None, water=None, volumes=None, processed_soil=None, calibration_revision=None):
        temperature, humidity = float(temperature), float(humidity)
        ok = bool(valid) and math.isfinite(temperature) and math.isfinite(humidity)
        ok = ok and -40 <= temperature <= 125 and 0 <= humidity <= 100
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        thermo_status = ("OK" if ok else thermo_status or "ERRORE_SENSORE")
        if channels is not None:
            t1 = channels["t1"]
        state = ("OK" if ok else "ERRORE_SENSORE") if t1 is None else t1["status"]
        t1 = t1 or {"current_ma": None, "temperature": None, "status": "NON_CONFIGURATO"}
        extra = []
        for key in CHANNELS[1:]:
            sample = (channels or {}).get(key, {"current_ma": None, "temperature": None, "status": "NON_CONFIGURATO"})
            extra.extend((sample["current_ma"], sample["temperature"], sample["status"]))
        if channels is not None:
            state = "OK" if all(channels[key]["status"] == "OK" for key in CHANNELS) else "ERRORE_TERMOCOPPIA"
        if state=='OK' and not ok:state='ERRORE_AMBIENTE'
        air = air or {}
        air_values = (air.get("cmd"), air.get("out"), air.get("mode"), air.get("phase"))
        water=water or {};volumes=volumes or {}
        control_values=(water.get('cmd'),water.get('out'),water.get('mode'),water.get('phase'),
                        volumes.get('air',{}).get('q'),volumes.get('water',{}).get('q'),
                        volumes.get('air',{}).get('litres'),volumes.get('water',{}).get('litres'))
        soil_values = []
        for key in SOIL_KEYS:
            sample = (soil or {}).get(key)
            if sample is None:
                value = dict(raw=None, voltage=None, status='NON_CONFIGURATO')
            elif sample.get('raw') is None:
                value = dict(raw=None, voltage=None, status=sample.get('status', 'ASSENTE'))
            else:
                value = decode_soil(sample.get('raw'))
            soil_values.extend((value['raw'], value['voltage'], value['status']))
        with self.lock:
            if day_id(timestamp)!=self.session:self.ensure_day(timestamp)
            try:
                self.db.execute("INSERT INTO samples(session,utc,device_ms,temperature,humidity,status,"
                                "t1_current_ma,t1_temperature,t1_status,thermo_status,"
                                "t2_current_ma,t2_temperature,t2_status,t3_current_ma,t3_temperature,t3_status,"
                                "t4_current_ma,t4_temperature,t4_status,air_cmd,air_out,air_mode,air_phase,"
                                "soil1_raw,soil1_voltage,soil1_status,soil2_raw,soil2_voltage,soil2_status,"
                                "soil3_raw,soil3_voltage,soil3_status,soil4_raw,soil4_voltage,soil4_status,"
                                "water_cmd,water_out,water_mode,water_phase,air_q,water_q,air_litres,water_litres) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (self.session, timestamp, int(device_ms),
                                temperature if ok else None, humidity if ok else None, state,
                                t1["current_ma"], t1["temperature"], t1["status"], thermo_status, *extra, *air_values, *soil_values, *control_values))
                processed_soil=processed_soil or {}
                extra_values=[]
                extra_columns=[]
                for i in range(1,5):
                    sample=processed_soil.get('soil%d'%i,{})
                    for suffix,key in (('fc','fc_pct'),('cal_status','calibration_status')):
                        extra_columns.append('soil%d_%s'%(i,suffix));extra_values.append(sample.get(key))
                extra_columns.extend(('calibration_revision','run_id'));extra_values.extend((calibration_revision,self.run_id))
                self.db.execute('UPDATE samples SET '+','.join(c+'=?' for c in extra_columns)+' WHERE id=last_insert_rowid()',extra_values)
                self.db.execute("UPDATE sessions SET sample_count=sample_count+1 WHERE id=?", (self.session,))
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def reset(self):
        """Cancella solo campioni/sessioni dell'app e ricompatta il database.
        Il lock impedisce che il worker inserisca dati nella vecchia sessione.
        """
        with self.lock:
            new_session = day_id()
            started = datetime.now(timezone.utc).isoformat(timespec="seconds")
            try:
                with self.db:
                    self.db.execute("DELETE FROM samples")
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='air_events'").fetchone():
                        self.db.execute("DELETE FROM air_events")
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='air_trace'").fetchone():
                        self.db.execute("DELETE FROM air_trace")
                    self.db.execute("DELETE FROM sessions")
                    self.db.execute("DELETE FROM sqlite_sequence WHERE name='samples'")
                    self.db.execute("INSERT INTO sessions(id,started_utc,sample_count) VALUES (?,?,0)", (new_session, started))
            except Exception:
                self.db.rollback()
                raise
            self.session, self.started = new_session, started
            warning = ""
            try:
                self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self.db.execute("VACUUM")
                self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                warning = "Dati cancellati; compattazione rinviata. Chiudi i download attivi e ripeti il reset."
            return {"session": self.session, "warning": warning}

    def has_session(self, session):
        db=reader(self.path)
        try:return db.execute('SELECT 1 FROM sessions WHERE id=?',(session,)).fetchone() is not None
        finally:db.close()

    def sessions(self):
        db=reader(self.path)
        try:
            return [dict(r) for r in db.execute('SELECT id,started_utc,sample_count AS count FROM sessions ORDER BY started_utc DESC,rowid DESC LIMIT 1000')]
        finally:db.close()

    def history(self, session, minutes=60):
        if type(minutes) is not int or not 1 <= minutes <= 1440:
            raise ValueError('La finestra deve essere tra 1 e 1440 minuti')
        db=reader(self.path)
        try:
            # Snapshot WAL su connessione di sola lettura, senza archive.lock.
            db.execute('BEGIN')
            latest=db.execute('SELECT * FROM samples WHERE session=? ORDER BY id DESC LIMIT 1',(session,)).fetchone()
            count_row=db.execute('SELECT sample_count FROM sessions WHERE id=?',(session,)).fetchone()
            count=count_row[0] if count_row else 0
            if latest is None:
                return dict(rows=[],series={},count=count,recent=[],latest=None,window_start=None,window_end=None,window_count=0,gap_count=0,max_gap_s=0,point_limit=MAX_POINTS)
            end=datetime.fromisoformat(latest['utc']);start=end-timedelta(minutes=minutes)
            keys=VALUE_KEYS
            envelope=Envelope(keys,start.timestamp(),end.timestamp())
            from collections import deque
            recent=deque(maxlen=10)
            for raw in db.execute('SELECT * FROM samples INDEXED BY samples_session_utc WHERE session=? AND utc>=? AND utc<=? ORDER BY id',(session,start.isoformat(timespec='milliseconds'),latest['utc'])):
                row=enrich(raw)
                envelope.add(row);recent.append(row)
            return dict(rows=list(recent),series=envelope.result(),count=count,recent=list(recent),latest=enrich(latest),window_count=envelope.count,
                        window_start=start.isoformat(),window_end=end.isoformat(),gap_count=envelope.gaps,max_gap_s=envelope.max_gap,point_limit=MAX_POINTS,
                        detail_s=max(2.,minutes*60/200))
        finally:db.close()

    def export_rows(self, session):
        # Connessione dedicata: il download non blocca la registrazione.
        conn = sqlite3.connect(str(self.path), timeout=10)
        try:
            maximum = conn.execute("SELECT COALESCE(MAX(id),0) FROM samples WHERE session=?", (session,)).fetchone()[0]
            cursor = conn.execute("SELECT id,session,utc,device_ms,temperature,humidity,status,t1_current_ma,t1_temperature,t1_status,thermo_status,"
                                  "t2_current_ma,t2_temperature,t2_status,t3_current_ma,t3_temperature,t3_status,"
                                  "t4_current_ma,t4_temperature,t4_status,air_cmd,air_out,air_mode,air_phase,"
                                  "soil1_raw,soil1_voltage,soil1_status,soil2_raw,soil2_voltage,soil2_status,"
                                  "soil3_raw,soil3_voltage,soil3_status,soil4_raw,soil4_voltage,soil4_status,"
                                  "water_cmd,water_out,water_mode,water_phase,air_q,water_q,air_litres,water_litres,"
                                  "soil1_fc,soil2_fc,soil3_fc,soil4_fc,"
                                  "soil1_cal_status,soil2_cal_status,soil3_cal_status,soil4_cal_status,calibration_revision,run_id FROM samples "
                                  "WHERE session=? AND id<=? ORDER BY id", (session, maximum))
            for row in cursor:
                delta=tuple(row[i]-row[4] if row[i] is not None and row[4] is not None else None for i in (8,12,15,18))
                yield tuple(row[:44]) + delta + tuple(row[44:]) + (datetime.fromisoformat(row[2]).astimezone(ZONE).isoformat(timespec="milliseconds"),round(datetime.fromisoformat(row[2]).timestamp()*1000),int(datetime.fromisoformat(row[2]).astimezone(ZONE).utcoffset().total_seconds()/60),row[3])
        finally:
            conn.close()

    def csv_chunks(self, session):
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=";")
        yield "\ufeff"
        writer.writerow(HEADERS)
        yield buffer.getvalue()
        for row in self.export_rows(session):
            buffer.seek(0)
            buffer.truncate(0)
            # Virgola decimale per l'apertura con Excel in italiano.
            writer.writerow([str(x).replace(".", ",") if isinstance(x, float) else x for x in row])
            yield buffer.getvalue()

    def write_csv(self, session, target):
        # Tutta la generazione nello stesso thread, poi si invia il file finito.
        with open(target, "w", encoding="utf-8", newline="") as dest:
            for chunk in self.csv_chunks(session):
                dest.write(chunk)

    def write_xlsx(self, session, target, runtime=None):
        from openpyxl import Workbook
        workbook = Workbook(write_only=True)
        sheet = None
        row_number = 0
        sheet_number = 0
        for row in self.export_rows(session):
            if sheet is None or row_number >= MAX_XLSX_ROWS:
                sheet_number += 1
                sheet = workbook.create_sheet("Dati_%d" % sheet_number)
                sheet.freeze_panes = "A2"
                sheet.append(HEADERS)
                row_number = 1
            sheet.append(list(row))
            row_number += 1
        if sheet is None:
            workbook.create_sheet("Dati_1").append(HEADERS)
        def append_table(rows,title):
            iterator=iter(rows)
            headers=next(iterator)
            extra=workbook.create_sheet(title);extra.freeze_panes='A2';extra.append(headers)
            count=1;part=1
            for row in iterator:
                if count>=MAX_XLSX_ROWS:
                    part+=1;extra=workbook.create_sheet(title+'_'+str(part));extra.freeze_panes='A2';extra.append(headers);count=1
                extra.append([("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v) for v in row]);count+=1
        if runtime:
            for table,title in (('trace','Aria_acqua'),('events','Eventi')):
                append_table(runtime.table_rows(table,session),title)
            if hasattr(runtime,'calibration_rows'):append_table(runtime.calibration_rows(),'Configurazioni')
            if hasattr(runtime,'mixing_rows'):append_table(runtime.mixing_rows(session),'Rimescolamenti')
        # Tabelle storiche v0.9 conservate nella migrazione: non si perdono
        # le stime aria e gli eventi della vecchia sessione esportata.
        conn=sqlite3.connect(str(self.path),timeout=10)
        try:
            for table,title in (('air_trace','Aria_v09'),('air_events','Eventi_aria_v09')):
                if not conn.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():continue
                cursor=conn.execute('SELECT * FROM '+table+' WHERE session=? ORDER BY id',(session,))
                def legacy_rows():
                    yield [col[0] for col in cursor.description]
                    yield from cursor
                append_table(legacy_rows(),title)
        finally:conn.close()
        if session.startswith(('day_','utc_')):
            start,end=bounds(session)
            meta=workbook.create_sheet('Metadati')
            for pair in [('giorno_riferimento',session[4:]),('fuso_giorno',basis(session)),('riferimento_temporale_dati','UTC / GMT+00:00'),('fuso_fasce_comando','Europe/Rome'),('convenzione_periodo','inizio incluso; fine esclusa'),('ore_giorno',(datetime.fromisoformat(end)-datetime.fromisoformat(start)).total_seconds()/3600),('identificazione_tempo','UTC ISO8601 + timestamp Unix ms; durata su monotono, distinto per id_avvio'),('inizio_utc',start),('fine_utc_esclusa',end),('passo_nominale_s',2),('nota','Campioni originali, nessuna interpolazione. Nessun calcolo di evaporazione o differenza fra umidita aria e sedimento.')]:meta.append(pair)
        workbook.save(target)

    def close(self):
        self.db.close()
