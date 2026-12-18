"""Giorni UTC di 24 ore; compatibilita con i giorni Europe/Rome precedenti; esportazione Excel in processo separato."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ZONE=ZoneInfo('Europe/Rome')
FILE=re.compile(r'(?:GRRinPORT2_Hydrochar_\d{2}_\d{2}_\d{4}_(?:UTC|EuropeRome)|GRRinPORT_\d{4}-\d{2}-\d{2})\.xlsx')

def day_id(stamp=None):
    now=datetime.now(timezone.utc) if stamp is None else datetime.fromisoformat(stamp) if isinstance(stamp,str) else stamp
    if now.tzinfo is None:raise ValueError('Timestamp senza fuso non ammesso')
    return 'utc_'+now.astimezone(timezone.utc).strftime('%Y%m%d')

def basis(session):
    if re.fullmatch(r'utc_\d{8}',session):return 'UTC'
    if re.fullmatch(r'day_\d{8}',session):return 'Europe/Rome'
    raise ValueError('Giorno non valido')

def bounds(session):
    zone=timezone.utc if basis(session)=='UTC' else ZONE
    start=datetime.strptime(session[4:],'%Y%m%d').replace(tzinfo=zone)
    return start.astimezone(timezone.utc).isoformat(timespec='milliseconds'),(start+timedelta(days=1)).astimezone(timezone.utc).isoformat(timespec='milliseconds')

def filename(session):
    date=datetime.strptime(session[4:],'%Y%m%d')
    return 'GRRinPORT2_Hydrochar_'+date.strftime('%d_%m_%Y')+('_UTC' if basis(session)=='UTC' else '_EuropeRome')+'.xlsx'

def file_info(name):
    if not FILE.fullmatch(name):raise ValueError('Nome archivio non valido')
    if name.startswith('GRRinPORT2_Hydrochar_'):
        match=re.fullmatch(r'GRRinPORT2_Hydrochar_(\d{2}_\d{2}_\d{4})_(UTC|EuropeRome)\.xlsx',name)
        date=datetime.strptime(match[1],'%d_%m_%Y').date().isoformat();zone='UTC' if match[2]=='UTC' else 'Europe/Rome'
    else:
        date=datetime.strptime(name[10:-5],'%Y-%m-%d').date().isoformat();zone='Europe/Rome'
    return date,zone

def upload_filename(name):
    date,zone=file_info(name)
    date=datetime.strptime(date,'%Y-%m-%d')
    return 'GRRinPORT2_Hydrochar_'+date.strftime('%d_%m_%Y')+('_UTC' if zone=='UTC' else '_EuropeRome')+'.xlsx'

def target_for(folder,session):
    # Non rinomina né cambia il significato dei file gia completati in ora italiana.
    legacy=folder/('GRRinPORT_'+datetime.strptime(session[4:],'%Y%m%d').strftime('%Y-%m-%d')+'.xlsx')
    if session.startswith('day_') and legacy.exists():return legacy
    return folder/filename(session)

class DayTables:
    def __init__(self,path,session):self.path,self.session=path,session
    def calibration_rows(self):
        db=sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True)
        try:
            yield ['revisione','utc','configurazione_senza_credenziali']
            yield from db.execute('SELECT revision,utc,config_json FROM config_history ORDER BY revision')
        finally:db.close()

    def table_rows(self,table,session):
        if table not in ('trace','events'):raise ValueError('Tabella non valida')
        start,end=bounds(session);db=sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True)
        try:
            cur=db.execute('SELECT * FROM '+table+' WHERE utc>=? AND utc<? ORDER BY id',(start,end))
            yield [c[0] for c in cur.description]
            yield from cur
        finally:db.close()

def export_day(directory,session):
    from storage import Archive
    directory=Path(directory);target_dir=directory/'archivio_giornaliero';target_dir.mkdir(exist_ok=True)
    start,end=bounds(session)
    date=datetime.strptime(session[4:],'%Y%m%d').date().isoformat()
    target=target_for(target_dir,session);temp=target.with_suffix('.tmp.xlsx')
    # Non istanzia Archive: nessuna nuova sessione o migrazione da un processo export.
    archive=Archive.__new__(Archive);archive.path=directory/'acquisizioni.sqlite3'
    tables=DayTables(directory/'controllo.sqlite3',session)
    db=sqlite3.connect(archive.path.resolve().as_uri()+'?mode=ro',uri=True)
    fingerprint=db.execute('SELECT COUNT(*),MAX(id),MAX(utc),MIN(utc) FROM samples WHERE session=?',(session,)).fetchone();db.close()
    try:
        trace_db=sqlite3.connect(tables.path.resolve().as_uri()+'?mode=ro',uri=True)
        last_trace=trace_db.execute('SELECT MAX(id) FROM trace WHERE utc>=? AND utc<?',(start,end)).fetchone()[0]
        last_event=trace_db.execute('SELECT MAX(id) FROM events WHERE utc>=? AND utc<?',(start,end)).fetchone()[0];trace_db.close()
        archive.write_xlsx(session,temp,tables)
        with temp.open('rb') as f:os.fsync(f.fileno())
        temp.replace(target)
        meta={'last_trace_id':last_trace,'last_event_id':last_event,'session':session,'day':date,'timezone':basis(session),'start_utc':start,'end_utc_exclusive':end,
              'sample_period_s':2,'first_utc':fingerprint[3],'count':fingerprint[0],'last_id':fingerprint[1],'last_utc':fingerprint[2],
              'nominal_day_hours':(datetime.fromisoformat(end)-datetime.fromisoformat(start)).total_seconds()/3600,
              'sha256':hashlib.sha256(target.read_bytes()).hexdigest()}
        m=target.with_suffix('.json');tmp=m.with_suffix('.tmp');tmp.write_text(json.dumps(meta,indent=2));tmp.replace(m)
    finally:temp.unlink(missing_ok=True)

class DailyFiles:
    def __init__(self,directory,event):
        self.directory=Path(directory);self.folder=self.directory/'archivio_giornaliero';self.folder.mkdir(exist_ok=True)
        self.event=event;self.stop_event=threading.Event();self.lock=threading.Lock()
        self.error='';self.job=None;self.thread=None
        self.items=[]

    def snapshot(self):
        with self.lock:return {'files':list(self.items),'error':self.error,'exporting':self.job is not None}

    def file(self,name):
        if not FILE.fullmatch(name):raise ValueError('Nome archivio non valido')
        p=self.folder/name
        if not p.is_file():raise ValueError('Archivio non trovato')
        return p

    def refresh(self):
        items=[]
        for p in self.folder.glob('*.xlsx'):
            if not FILE.fullmatch(p.name):continue
            date,zone=file_info(p.name);items.append({'name':p.name,'day':date,'timezone':zone,'bytes':p.stat().st_size})
        items.sort(key=lambda i:(i['day'],i['timezone']),reverse=True)
        with self.lock:self.items=items

    def tick(self):
        if self.job:
            code=self.job.poll()
            if code is None:return
            self.job=None
            if code:raise ValueError('Excel giornaliero non creato: nuovo tentativo automatico; dettagli in data/archivio_export.log')
            self.error=''
        db=sqlite3.connect((self.directory/'acquisizioni.sqlite3').resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)
        try:days=db.execute("SELECT id,sample_count FROM sessions WHERE (id LIKE 'utc_%' OR id LIKE 'day_%') AND sample_count>0 ORDER BY started_utc").fetchall()
        finally:db.close()
        for session,count in days:
            start,end=bounds(session)
            if (datetime.now(timezone.utc)-datetime.fromisoformat(end)).total_seconds()<120:continue
            date=datetime.strptime(session[4:],'%Y%m%d').date().isoformat()
            meta=target_for(self.folder,session).with_suffix('.json')
            if meta.exists():
                try:
                    saved=json.loads(meta.read_text())
                    if saved.get('count')==count and meta.with_suffix('.xlsx').is_file():
                        db=sqlite3.connect((self.directory/'controllo.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)
                        trace_id=db.execute('SELECT MAX(id) FROM trace WHERE utc>=? AND utc<?',(start,end)).fetchone()[0]
                        event_id=db.execute('SELECT MAX(id) FROM events WHERE utc>=? AND utc<?',(start,end)).fetchone()[0];db.close()
                        if trace_id==saved.get('last_trace_id') and event_id==saved.get('last_event_id'):continue
                except (ValueError,OSError):pass
            with (self.directory/'archivio_export.log').open('wb') as log:
                self.job=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),str(self.directory),session],stdout=subprocess.DEVNULL,stderr=log)
            return
        self.refresh()

    def run(self):
        while not self.stop_event.is_set():
            try:self.tick()
            except Exception as exc:self.error=str(exc)
            self.stop_event.wait(15 if self.job else 60)

    def start(self):
        self.refresh();self.thread=threading.Thread(target=self.run,name='archivi-giornalieri',daemon=True);self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=2)
        if self.job and self.job.poll() is None:
            self.job.terminate()
            try:self.job.wait(timeout=3)
            except subprocess.TimeoutExpired:self.job.kill();self.job.wait()

if __name__=='__main__':
    try:
        if hasattr(os,'nice'):os.nice(10)
    except OSError:pass  # Alcuni contenitori non consentono nemmeno la riduzione di priorita.
    export_day(sys.argv[1],sys.argv[2])
