"""GRRinPORT2 v1.1.5: acquisizione continua, comandi autenticati e supervisione."""
import copy
import logging
import math
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from arduino.app_utils import App, Bridge
from arduino.app_bricks.web_ui import WebUI
from fastapi import Body, Header, HTTPException
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from plotting import PlotCache, Busy
from storage import Archive
from daily import DailyFiles, filename, day_id
from drive_sync import DriveSync
from thermocouple import ThermocoupleBank
from soil import snapshot as soil_snapshot, monitoring, LABELS as SOIL_LABELS
from runtime import Runtime, utc
from control import Controller
from mixing import MixingPause
from auth import Auth, AuthError
from alarms import Alarms
from telegram_notify import Notifications, TelegramError
from public_tunnel import PublicTunnel
from schedule import DEFAULTS, ZONE

directory=Path(os.environ.get('GRR_DATA_DIR',str(Path(__file__).resolve().parent.parent/'data')))
directory.mkdir(parents=True,exist_ok=True)
directory.chmod(0o700)
archive=Archive(directory);archive.path.chmod(0o600)
store=Runtime(directory,archive.session)
if not store.get('legacy_imported',False):
    # Conserva le annotazioni della v0.9; non trasforma automaticamente i vecchi
    # cicli ripetuti in fasce orarie e non riabilita attuatori.
    import json
    with archive.lock:
        legacy=archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='air_settings'").fetchone()
        old=archive.db.execute('SELECT json FROM air_settings WHERE id=1').fetchone() if legacy else None
    if old and store.get('config') is None:
        try:
            previous_config=json.loads(old[0]);candidate=copy.deepcopy(store.config)
            candidate['air']['pressure_bar']=previous_config.get('pressure_bar')
            flows=previous_config.get('flows_l_min',[])
            if len(flows)==4 and all(type(x) in (int,float) and math.isfinite(x) and x>0 for x in flows):
                candidate['air']['flow_l_min']=sum(flows)
            store.save_config(candidate,store.revision)
            store.event('MIGRAZIONE','Annotazioni di portata/pressione aria importate dalla v0.9. Inserire le nuove fasce orarie; uscite in pausa.',False)
        except (ValueError,TypeError):
            store.event('MIGRAZIONE','Vecchie annotazioni aria non valide: conservarle nel backup e riconfigurarle dalla dashboard.',False)
    store.put('legacy_imported',True)
auth=Auth(store)
ui=WebUI()
bridge_lock=threading.Lock()

def rpc(method,*args):
    with bridge_lock:return Bridge.call(method,*args,timeout=0.8)

control=Controller(store,rpc)
mixing=MixingPause(store)
alarms=Alarms(store)
state_lock=threading.RLock()
export_lock=threading.Lock()
plots=PlotCache()
stop=threading.Event()
started=time.monotonic()
environment=None;soil_sample=None;channels={}
last_received=None;last_saved=None;storage_error='';supervisor_error=''
processed_soil={}
daily=DailyFiles(directory,store.event)
drive=DriveSync(directory,daily,store)
free_mb=None
diagnostics={'acquisition_cycles':0,'acquisition_overruns':0,'last_acquisition_s':None,'max_acquisition_s':0.,'last_control_s':None,'max_control_s':0.}
tunnel=PublicTunnel(store)

def on_sample(device_ms:int,temperature:float,humidity:float,valid:bool):
    global environment
    ok=bool(valid) and math.isfinite(temperature) and math.isfinite(humidity) and -40<=temperature<=125 and 0<=humidity<=100
    with mixing.lock,state_lock:
        if mixing.state['active']:return
        environment={'ms':int(device_ms),'temperature':float(temperature) if ok else None,
                     'humidity':float(humidity) if ok else None,'valid':ok,'at':time.monotonic()}

def on_soil(device_ms:int,s1:int,s2:int,s3:int,s4:int):
    global soil_sample
    with mixing.lock,state_lock:
        if mixing.state['active']:return
        soil_sample={'ms':int(device_ms),'values':(s1,s2,s3,s4),'at':time.monotonic()}

def readings():
    mixing_state=mixing.snapshot()
    with state_lock:
        now=time.monotonic();env=dict(environment) if environment else {}
        fresh=bool(not mixing_state['active'] and env and 0<=now-env['at']<=6)
        if not fresh:env.update(temperature=None,humidity=None,valid=False)
        env.pop('at',None)
        soil=soil_snapshot(None if mixing_state['active'] else soil_sample,now)
        channel_copy=copy.deepcopy(channels)
        acquisition_age=None if last_received is None else now-last_received
        if mixing_state['active'] or acquisition_age is None or acquisition_age>8:
            for sample in channel_copy.values():sample.update(temperature=None,status='NON_AGGIORNATO')
        processed=copy.deepcopy(processed_soil)
        for k,v in processed.items():
            if soil[k]['status']!='LETTO':v.update(fc_pct=None,calibration_status='LETTURA_ASSENTE')
        return {'mixing':mixing_state,'environment':env,'channels':channel_copy,'soil':soil,'processed_soil':processed,
                'soil_fresh':all(s['status']=='LETTO' for s in soil.values()),
                'acquisition_age_s':acquisition_age,'saved_age_s':None if last_saved is None else now-last_saved,
                'storage_error':storage_error,'supervisor_error':supervisor_error,'free_mb':free_mb}

def metadata(channel,bit,cs):
    known=cs['mask'] is not None and cs['feedback_age_s'] is not None and cs['feedback_age_s']<=2
    return {'cmd':int(bool(cs['requested']&bit)), 'out':int(bool(cs['mask']&bit)) if known else None,
            'mode':cs['mode'][channel], 'phase':'ON' if known and cs['mask']&bit else 'OFF' if known else 'IGNOTO'}

def acquire():
    global channels,last_received,last_saved,storage_error,processed_soil
    reader=ThermocoupleBank()
    deadline=time.monotonic()
    previous_serial_error=None
    try:
        while not stop.is_set():
            if mixing.snapshot()['active']:
                stop.wait(.2);deadline=time.monotonic();continue
            epoch=mixing.generation()
            cycle=time.monotonic()
            read_s=None
            try:
                values=reader.sample_all()
                read_s=time.monotonic()-cycle
                serial_error='; '.join(sorted({str(v.get('error','errore lettura')) for v in values.values() if v['status']!='OK'}))
                if serial_error!=previous_serial_error:
                    if serial_error:store.event('ERRORE_RS485',serial_error,False)
                    elif previous_serial_error:store.event('RS485_RIPRISTINATO','Lettura termocoppie nuovamente disponibile',False)
                    previous_serial_error=serial_error
                with mixing.lock:
                    if not mixing.accepts(epoch):continue
                    with state_lock:channels=values;last_received=time.monotonic()
                    data=readings();env=data['environment'];cs=control.snapshot()
                    config,revision=control.processing
                    material=monitoring(data['soil'])
                    with state_lock:processed_soil=material
                    archive.ensure_day();store.session=archive.session
                    archive.append(int((cycle-started)*1000),env.get('temperature') or 0,env.get('humidity') or 0,
                        bool(env.get('valid')),channels=values,
                        thermo_status='NON_AGGIORNATO_O_ASSENTE',soil=data['soil'],
                        air=metadata('air',1,cs),water=metadata('water',2,cs),volumes=store.volumes(),processed_soil=material,calibration_revision=revision)
                    with state_lock:last_saved=time.monotonic();storage_error=''
            except Exception:
                with state_lock:storage_error='Registrazione non riuscita: controllare disco e archivio'
                logging.exception('Errore acquisizione/registrazione')
            duration=time.monotonic()-cycle
            with state_lock:
                diagnostics['acquisition_cycles']+=1
                diagnostics['last_acquisition_s']=round(duration,3)
                diagnostics['last_serial_read_s']=round((read_s if read_s is not None else duration),3)
                diagnostics['max_acquisition_s']=max(diagnostics['max_acquisition_s'],round(duration,3))
                diagnostics['acquisition_overruns']+=int(duration>2)
            if duration>6:
                store.event('RITARDO_ACQUISIZIONE','Ciclo %.3f s; lettura RS485 %.3f s; il campione non viene interpolato' % (duration,(read_s if read_s is not None else duration)),False)
            # Cadenza monotona; nessun recupero in raffica dopo una pausa lunga.
            deadline+=2
            if deadline<=time.monotonic():deadline=time.monotonic()
            stop.wait(max(0.,deadline-time.monotonic()))
    finally:reader.close()

def run_control():
    global supervisor_error
    last_log=0.;sampling_sent=None
    while not stop.is_set():
        cycle=time.monotonic()
        try:
            data=readings()
            persistence=store.journal.status()
            reason=''
            if data['storage_error']:reason='Errore scrittura campioni: uscite sospese'
            elif not data['mixing']['active'] and not mixing.warming_up() and (data['saved_age_s'] is None or data['saved_age_s']>10):
                if time.monotonic()-started>=15:reason='Nessun nuovo campione salvato da oltre 10 s: uscite sospese'
            if data['free_mb'] is not None and data['free_mb']<50:reason='Spazio disco inferiore a 50 MB: uscite sospese'
            if persistence['error'] or persistence['age_s']>10:reason='Registro eventi/tracce non salvato o in ritardo: uscite sospese'
            control.step(not reason,reason)
            wanted=int(not data['mixing']['active'])
            if sampling_sent!=wanted:
                if int(rpc('control_sampling',wanted))!=wanted:raise RuntimeError('Pausa acquisizione MCU non confermata: aggiornare lo sketch')
                sampling_sent=wanted
            with state_lock:supervisor_error=''
        except Exception:
            # Anche un errore del database di controllo deve portare a OFF.
            with control.lock:
                control.recovery=None
                control.mode={'air':'PAUSA','water':'PAUSA'};control.token=0;control.mask=None;control._publish()
            try:rpc('control_command',0,0)
            except Exception:pass
            with state_lock:supervisor_error='Supervisore non operativo: uscite sospese'
            if time.monotonic()-last_log>10:
                logging.exception('Errore supervisore, tentativo OFF');last_log=time.monotonic()
        duration=time.monotonic()-cycle
        with state_lock:
            diagnostics['last_control_s']=round(duration,3)
            diagnostics['max_control_s']=max(diagnostics['max_control_s'],round(duration,3))
        if duration>2:store.event('RITARDO_CONTROLLO','Ciclo controllo %.3f s; verificare comunicazione e carico della scheda' % duration,False)
        stop.wait(max(0.,.4-duration))

def summary():
    data=readings();cs=control.snapshot();v=store.daily_volumes()
    values=['Giorno dati UTC: '+datetime.now(timezone.utc).date().isoformat()]
    for k in ('t1','t2','t3','t4'):
        x=data['channels'].get(k,{}).get('temperature')
        values.append(k.upper()+': '+('%.1f °C'%x if x is not None else 'non disponibile'))
    values.append('Ambiente: '+str(data['environment'].get('temperature'))+' °C')
    values.append('Modalita: aria '+cs['mode']['air']+', acqua '+cs['mode']['water'])
    values.append('Acqua stimata registrata oggi UTC: %.3f L totali, %.3f L/biopila (ripartizione teorica uguale).' % (v['water']['litres'],v['water']['litres']/4))
    values.append('Aria stimata registrata oggi UTC: %.3f L totali.' % v['air']['litres'])
    values.append('Oggi UTC acqua ON senza portata configurata: %.1f s; intervalli ignoti: %.1f s. In presenza di questi intervalli, i litri sono una stima parziale.' % (v['water']['unmodelled_s'],v['water']['unknown_s']))
    values.append('Allarmi attivi: '+str(len(alarms.snapshot())))
    url=tunnel.status()['url']
    if url:values.append('Dashboard: '+url)
    return '\n'.join(values)

notifications=Notifications(store,summary)

def supervise():
    global free_mb
    last_heartbeat=0.
    while not stop.is_set():
        try:
            free_mb=round(shutil.disk_usage(directory).free/1024**2)
            data=readings();data['control']=control.snapshot()
            files=daily.snapshot()
            data.update(sampling_warming_up=mixing.warming_up(),journal=store.journal.status(),archive_error=files['error'],telegram_missing=notifications.online is False and bool(store.private.get('telegram_chat')),drive_error=drive.snapshot()['error'],drive_pending_authorization=drive.snapshot()['enabled'] and not drive.snapshot()['authorized'],tunnel_missing=store.config['tunnel_enabled'] and not tunnel.status()['connected'])
            alarms.evaluate(data,store.config)
            tunnel.reconcile()
            if time.monotonic()-last_heartbeat>=10:
                store.put('last_heartbeat',utc());last_heartbeat=time.monotonic()
        except Exception:logging.exception('Errore controlli periodici')
        stop.wait(2)

def authorize(authorization):
    try:auth.require(authorization)
    except AuthError as exc:raise HTTPException(status_code=401,detail=str(exc)) from None

def login(payload:dict=Body(...)):
    try:return {'token':auth.login(payload.get('password')),'expires_hours':8}
    except AuthError as exc:raise HTTPException(status_code=401,detail=str(exc)) from None

def logout(authorization:str=Header(default='')):
    auth.logout(authorization);return {'ok':True}

def password(payload:dict=Body(...),authorization:str=Header(default='')):
    authorize(authorization)
    try:auth.change(payload.get('password'))
    except AuthError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None
    store.event('PASSWORD','Password operatore cambiata; tutte le sessioni di modifica disconnesse',False)
    return {'ok':True}

def status():
    data=readings();env=data['environment']
    data.update(version='1.1.5',session=archive.session,started_utc=archive.started,
        board_time=datetime.now(timezone.utc).isoformat(timespec='seconds'),timezone='UTC',schedule_timezone='Europe/Rome',
        control=control.snapshot(),volumes=store.volumes(),alarms=alarms.snapshot(),
        telegram=notifications.snapshot(),tunnel=tunnel.status(),daily=daily.snapshot(),drive=drive.snapshot(),calibration_ready=False,soil_monitoring_only=True,soil_labels=SOIL_LABELS,
        migration_note=store.migration_note,
        config=copy.deepcopy(store.config),revision=store.revision,
        diagnostics=dict(diagnostics),journal=store.journal.status())
    return data

def save_config(payload:dict=Body(...),authorization:str=Header(default='')):
    authorize(authorization)
    try:return {'message':control.save(payload.get('config'),payload.get('revision')),'revision':store.revision}
    except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None

def action(payload:dict=Body(...),authorization:str=Header(default='')):
    authorize(authorization)
    if payload.get('action')!='stop':
        if mixing.snapshot()['active']:raise HTTPException(status_code=409,detail='Termina prima la pausa rimescolamento')
        data=readings()
        if data['storage_error'] or data['saved_age_s'] is None or data['saved_age_s']>10:
            raise HTTPException(status_code=409,detail='Acquisizione non pronta: attendi la registrazione dei campioni')
    try:control.action(payload.get('action'),payload.get('target'),payload.get('seconds'),payload.get('request_id'))
    except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None
    return control.snapshot()

def mixing_action(payload:dict=Body(...),authorization:str=Header(default='')):
    global environment,soil_sample,channels,last_received,last_saved,processed_soil
    authorize(authorization)
    try:
        with mixing.lock:
            epoch=mixing.epoch
            result=mixing.change(payload.get('active'),control,payload.get('request_id'))
            if mixing.epoch!=epoch:
                with state_lock:
                    environment=None;soil_sample=None;channels={};processed_soil={};last_received=None;last_saved=None
            plots.clear()
            return result
    except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None


def telegram_config(payload:dict=Body(...),authorization:str=Header(default='')):
    authorize(authorization)
    try:return notifications.configure(payload.get('token'))
    except TelegramError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None

def telegram_pair(authorization:str=Header(default='')):
    authorize(authorization)
    try:return notifications.pair()
    except TelegramError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None

def telegram_test(authorization:str=Header(default='')):
    authorize(authorization)
    try:notifications.test();return {'ok':True}
    except TelegramError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None

def check_session(session):
    if not archive.has_session(session):raise HTTPException(status_code=404,detail='Sessione non trovata')

def plot_data(session:str,minutes:int=60):
    check_session(session)
    if not 1<=minutes<=1440:raise HTTPException(status_code=422,detail='Finestra da 1 a 1440 minuti')
    try:
        def build():
            h=archive.history(session,minutes)
            bands=(store.activity_intervals(session,h['window_start'],h['window_end'])+store.mixing_bands(h['window_start'],h['window_end'])) if h.get('window_start') and h.get('window_end') else []
            return dict(history=h,trace=store.trace(session,minutes),activity=bands)
        return plots.get((session,minutes),build)
    except (Busy,sqlite3.OperationalError):
        raise HTTPException(status_code=503,detail='Storico temporaneamente occupato: nuovo tentativo automatico',headers={'Retry-After':'10'}) from None

def history(session:str,minutes:int=60):return plot_data(session,minutes)['history']
def trace(session:str,minutes:int=60):return plot_data(session,minutes)['trace']

def drive_enable(payload:dict=Body(...),authorization:str=Header(default='')):
    authorize(authorization)
    try:drive.enable(payload.get('enabled'))
    except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from None
    return drive.snapshot()

def daily_download(name:str):
    try:path=daily.file(name)
    except ValueError as exc:raise HTTPException(status_code=404,detail=str(exc)) from None
    return FileResponse(path,filename=path.name,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

def event_list():
    return store.events(150)

def export(session,kind):
    check_session(session)
    if not export_lock.acquire(blocking=False):raise HTTPException(status_code=409,detail='Esportazione gia in corso')
    target=None
    try:
        fd,target=tempfile.mkstemp(suffix='.'+kind);os.close(fd)
        if kind=='csv':archive.write_csv(session,target)
        else:archive.write_xlsx(session,target,store)
        name=filename(session).removesuffix('.xlsx') if session.startswith(('utc_','day_')) else 'GRRinPORT2_Hydrochar_sessione_'+session[:12]
        if session==day_id():name+='_IN_CORSO'
        return FileResponse(target,filename=name+'.'+kind,
            media_type='text/csv; charset=utf-8' if kind=='csv' else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            background=BackgroundTask(Path(target).unlink,missing_ok=True))
    except Exception:
        if target:Path(target).unlink(missing_ok=True)
        raise
    finally:export_lock.release()

def export_csv(session:str):return export(session,'csv')
def export_xlsx(session:str):return export(session,'xlsx')
def trace_csv(session:str):
    check_session(session)
    return Response(store.csv('trace',session),media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="GRRinPORT_aria_acqua.csv"'})
def events_csv(session:str):
    check_session(session)
    return Response(store.csv('events',session),media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="GRRinPORT_eventi.csv"'})

def reset(payload:dict=Body(...),authorization:str=Header(default='')):
    authorize(authorization)
    if payload.get('confirmation')!='ELIMINA':raise HTTPException(status_code=422,detail='Scrivi ELIMINA')
    if not export_lock.acquire(blocking=False):raise HTTPException(status_code=409,detail='Attendi il download')
    try:
        with control.lock:
            if any(v!='PAUSA' for v in control.mode.values()) or control.mask!=0:
                raise HTTPException(status_code=409,detail='Premi Ferma tutto e attendi OFF confermato prima del reset')
            if int(rpc('control_command',0,0))!=8:raise HTTPException(status_code=503,detail='OFF non confermato: reset annullato')
            if not store.flush():raise HTTPException(status_code=503,detail='Registro non ancora salvato: reset annullato')
            with archive.lock,store.lock,store.db_lock:
                result=archive.reset()
                plots.clear()
                store.session=archive.session
                with store.db:store.db.execute('DELETE FROM trace')
                for s in store.trace_state.values():
                    for key in ('on_s','litres','unmodelled_s','unknown_s','session_litres','session_on_s','session_unknown_s'):s[key]=0.
                    s.update(at=None,state=None)
                store.event('RESET','Archivio acquisizioni e stime volumetriche azzerati dall’operatore. Parametri e registro operativo conservati.')
                return result
    finally:export_lock.release()

for method,path,handler in [
 ('POST','/api/login',login),('POST','/api/logout',logout),('POST','/api/password',password),
 ('GET','/api/status',status),('POST','/api/config',save_config),('POST','/api/action',action),
 ('POST','/api/telegram/config',telegram_config),('POST','/api/telegram/pair',telegram_pair),('POST','/api/telegram/test',telegram_test),
 ('POST','/api/mixing',mixing_action),('GET','/api/sessions',archive.sessions),('GET','/api/history',history),('GET','/api/trace',trace),
 ('POST','/api/drive/enabled',drive_enable),('GET','/api/daily',daily.snapshot),('GET','/api/daily/download',daily_download),('GET','/api/plots',plot_data),('GET','/api/events',event_list),('GET','/api/export.csv',export_csv),('GET','/api/export.xlsx',export_xlsx),
 ('GET','/api/trace.csv',trace_csv),('GET','/api/events.csv',events_csv),('POST','/api/archive/reset',reset)]:
    ui.expose_api(method,path,handler)
Bridge.provide('record_sample',on_sample);Bridge.provide('record_soil',on_soil)

previous=store.get('last_heartbeat');clean=store.get('clean_shutdown',True)
try:boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
except OSError:boot_id='non_disponibile'
previous_boot=store.get('boot_id')
message='Avvio GRRinPORT2 v1.1.5. Acquisizione attiva; aria e acqua in pausa. Ripresa solo dalla dashboard autenticata.'
if previous:
    message+=' Ultimo segnale registrato: '+previous+'.'
    if not clean:message+=' Arresto precedente non concluso regolarmente: possibile interruzione o crash, causa non misurata.'
    if previous_boot and previous_boot!=boot_id:message+=' Rilevato riavvio del sistema Linux.'
store.put('clean_shutdown',False);store.put('boot_id',boot_id);store.put('last_heartbeat',utc())
store.event('AVVIO',message)
print(message,flush=True)
print('Fasce giornaliere Europe/Rome; durata ON definita dagli orari, senza limite di 600 s; nessun comando automatico al primo avvio.',flush=True)
print('Archivio: '+str(archive.path)+' | Controllo: '+str(store.path),flush=True)
workers=[threading.Thread(target=target,name=name,daemon=True) for target,name in
         ((acquire,'acquisizione'),(run_control,'controllo'),(supervise,'supervisione'))]
for worker in workers:worker.start()
notifications.start();tunnel.start();daily.start();drive.start()
try:App.run()
finally:
    stop.set()
    for worker in workers:worker.join(timeout=4)
    try:
        with control.lock:
            control._pause('all','Chiusura applicazione richiesta')
            flags=int(rpc('control_command',0,0));control.mask=0 if flags==8 else None;control.token=0
            store.observe(control.mask,control.config,force=True)
        persisted=store.flush()
        store.put('clean_shutdown',flags==8 and persisted)
    except Exception:logging.exception('Arresto non confermato: togliere alimentazione agli attuatori')
    notifications.stop();tunnel.stop();daily.stop();drive.stop()
    store.close();archive.close()
