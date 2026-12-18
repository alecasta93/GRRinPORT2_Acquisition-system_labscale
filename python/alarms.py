"""Allarmi con persistenza, ritardo e isteresi; non deduce guasti da T costante."""
import math
import threading
import time
from runtime import utc

def valid(value):
    return type(value) in (int,float) and math.isfinite(value)

def reading(value):return '%.2f' % value if valid(value) else 'non disponibile'

class Alarms:
    def __init__(self,store,clock=time.monotonic):
        self.store,self.clock=store,clock
        self.lock=threading.RLock()
        self.active={k:v for k,v in store.get('active_alarms',{}).items() if k.startswith('group_')}
        self.candidate={};self.reminded={};self.thermal_latched={}

    def condition(self,key,bad,message,delay=10,reminder=3600):
        now=self.clock()
        # Valore ignoto: non annunciare un falso rientro di un allarme fisico.
        if bad is None:
            self.candidate.pop(key,None);return
        if bad and key in self.active:self.active[key]['message']=message
        if bad:
            if key not in self.active:
                self.candidate.setdefault(key,now)
                if now-self.candidate[key]>=delay:
                    self.active[key]={'since_utc':utc(),'message':message}
                    self.reminded[key]=now
                    self.store.put('active_alarms',self.active)
                    self.store.event('ALLARME','ALLARME: '+message)
            elif now-self.reminded.get(key,now)>=reminder:
                self.reminded[key]=now
                self.store.event('PROMEMORIA','Allarme ancora attivo: '+message)
            elif key not in self.reminded:
                self.reminded[key]=now
        else:
            self.candidate.pop(key,None)
            if key in self.active:
                old=self.active.pop(key);self.reminded.pop(key,None)
                self.store.put('active_alarms',self.active)
                self.store.event('RIENTRO','RIENTRO: '+old['message'])

    def _outside(self,key,value,low,high,h):
        if not valid(value):return None
        if key in self.active:
            return value < low+h or value > high-h
        return value<low or value>high

    def _thermal(self,key,value,low,high,h):
        previous=self.thermal_latched.get(key,False)
        bad=value<low+(h if previous else 0) or value>high-(h if previous else 0)
        self.thermal_latched[key]=bad
        return bad

    def evaluate(self,data,config):
        with self.lock:
            paused=data.get('mixing',{}).get('active',False)
            c=config['alarms'];delay=c['delay_s'];reminder=max(60,c['reminder_min'])*60
            env=data['environment'];ambient=env.get('temperature');missing=[];thermal=[];physical_known=True
            age=data['acquisition_age_s'];fresh=age is not None and age<=8
            if not env.get('valid') or not valid(ambient):missing.append('ambiente');physical_known=False
            for key in ('t1','t2','t3','t4'):
                sample=data['channels'].get(key,{});value=sample.get('temperature')
                ok=fresh and sample.get('status')=='OK' and valid(value)
                if not ok:missing.append(key.upper());physical_known=False;continue
                if c['temperature_enabled'] and self._thermal(key+'_temperature',value,c['temperature_min'],c['temperature_max'],c['hysteresis_c']):thermal.append('%s %.1f C [limiti %.1f–%.1f]'%(key.upper(),value,c['temperature_min'],c['temperature_max']))
                if c['delta_enabled'] and env.get('valid') and valid(ambient):
                    delta=value-ambient
                    if self._thermal(key+'_delta',delta,c['delta_min'],c['delta_max'],c['hysteresis_c']):thermal.append('%s delta %.1f C [limiti %.1f–%.1f]'%(key.upper(),delta,c['delta_min'],c['delta_max']))
            if c['ambient_min'] is not None and env.get('valid') and valid(ambient) and ambient<c['ambient_min']+(c['hysteresis_c'] if 'group_temperature' in self.active else 0):thermal.append('ambiente %.1f C sotto minimo %.1f'%(ambient,c['ambient_min']))
            if c['soil_expected'] and not data['soil_fresh']:missing.append('sonde materiale')
            journal=data.get('journal',{});acq=[]
            if data['storage_error']:acq.append('scrittura campioni')
            if data.get('supervisor_error'):acq.append('supervisore')
            if not paused and not data.get('sampling_warming_up',False) and (data['saved_age_s'] is None or data['saved_age_s']>10):acq.append('nessun salvataggio recente')
            if journal.get('error') or journal.get('age_s',0)>10:acq.append('registro attuatori')
            if data['free_mb'] is not None and data['free_mb']<50:acq.append('disco quasi pieno')
            self.condition('group_acquisition',bool(acq),'ACQUISIZIONE: '+', '.join(acq)+'. Uscite sospese; controllare archivio e diagnostica.',5,reminder)
            self.condition('group_sensors',None if paused else bool(missing) and not bool(acq),'SENSORI: dati assenti/non validi per '+', '.join(missing)+'. Controllare collegamenti e stati diagnostici.',30,reminder)
            self.condition('group_temperature',None if paused else True if thermal else False if physical_known else None,'TEMPERATURE: '+('; '.join(thermal) or 'fuori soglia')+'. Verificare condizioni e limiti impostati.',delay,reminder)
            control=data['control'];fault=bool(control['fault']) or control['mask'] is None or bool(control.get('incident'))
            self.condition('group_control',fault and not bool(acq),'CONTROLLO: '+(control.get('incident') or control['fault'] or 'attuatori non confermati')+'. Controllare e confermare con un comando operatore.',15,reminder)
            # Nessun allarme/soglia dedotto dagli ADC. Chiude anche vecchi avvisi a soglia.
            self.condition('group_irrigation',False,'IRRIGAZIONE: controllo a fasce orarie, ADC solo monitoraggio.',10,reminder)
            services=[]
            if data['free_mb'] is not None and 50<=data['free_mb']<c['disk_min_mb']:services.append('spazio disco basso')
            if data.get('drive_error'):services.append('invio Drive in attesa; copia locale conservata')
            if data.get('drive_pending_authorization'):services.append('Drive da autorizzare sulla scheda')
            if data.get('archive_error'):services.append('Excel giornaliero da completare')
            if data.get('telegram_missing'):services.append('notifiche Telegram in attesa di collegamento')
            if data.get('tunnel_missing'):services.append('accesso pubblico non disponibile; acquisizione locale continua')
            self.condition('group_services',bool(services),'SERVIZI: '+', '.join(services)+'. I file locali sono conservati.',120,reminder)

    def snapshot(self):
        with self.lock:return dict(self.active)
