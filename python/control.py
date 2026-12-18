"""Orchestratore non bloccante, fasce separate e riscontro elettrico MCU."""
import copy
import logging
import secrets
import threading
import time
from collections import deque
from schedule import CHANNELS, GUARD_S, occurrence, windows, validate

class Controller:
    def __init__(self, store, rpc, clock=time.monotonic, wall=time.time):
        self.store,self.rpc,self.clock,self.wall=store,rpc,clock,wall
        self.lock=threading.RLock()
        self.config=copy.deepcopy(store.config)
        self.processing=(self.config,store.revision)
        self.moisture_note='Sonde B1–B4: solo monitoraggio ADC; acqua e aria secondo fasce orarie'
        self.mixing=bool(store.get('mixing_pause',{}).get('active',False))
        self.command_key=None
        self.recovery=None
        self.recovery_attempts=deque()
        self.last_control_error=''
        self.recovery_count=0
        self.recovery_by_channel={k:0 for k in CHANNELS}
        self.pending=None
        self.mode={k:'PAUSA' for k in CHANNELS}
        self.armed_at={k:float('inf') for k in CHANNELS}
        self.manual_until={k:0. for k in CHANNELS}
        self.manual_duration={k:0 for k in CHANNELS}
        self.manual_started={k:False for k in CHANNELS}
        self.manual_request_at={k:0. for k in CHANNELS}
        self.active={k:None for k in CHANNELS}
        self.served={k:deque(maxlen=1000) for k in CHANNELS}
        self.token=0;self.mask=None;self.requested=0;self.last_feedback=None
        self.incident='';self.fault='';self.note='Avvio: uscite in pausa, ripresa manuale richiesta'
        self.last_step=None;self.last_wall=None
        self.requests=deque(maxlen=100)
        self.last_transition=self.clock()-GUARD_S
        self._publish()

    def _pause(self, target, reason, notify=False):
        channels=CHANNELS if target=='all' else (target,)
        for k in channels:
            self.mode[k]='PAUSA';self.active[k]=None;self.manual_until[k]=0.
            self.manual_started[k]=False
        self.note=reason
        self.store.event('STOP',reason,notify)

    def fail(self, reason):
        self.recovery=None
        if reason!=self.fault:
            self._pause('all',reason)
        self.incident=reason;self.fault=reason;self.token=0

    def set_mixing(self, active):
        with self.lock:
            self.mixing=bool(active);self.recovery=None
            self._pause('all','Pausa rimescolamento: uscite sospese' if active else 'Rimescolamento terminato: ripresa controlli manuale richiesta')
            self._publish()

    def save(self, candidate, revision):
        candidate=validate(candidate)
        self.store.save_config(candidate,revision)
        self.store.migration_note=''
        self.store.put('schedule_migration_note_v112','')
        with self.lock:
            if self.mask not in (None,0) or any(v=='MANUALE' for v in self.mode.values()):
                self.pending=candidate
                message='Parametri salvati; applicazione dopo la fine dell’impulso attuale e conferma OFF'
            else:
                self._apply(candidate)
                message='Parametri salvati e applicati. Le fasce gia iniziate non vengono recuperate.'
            self.store.event('CONFIG',message,False)
            self._publish()
            return message

    def _apply(self, config):
        self.recovery=None
        self.config=copy.deepcopy(config);self.pending=None
        self.processing=(self.config,self.store.revision)
        for k in CHANNELS:
            self.active[k]=None
            self.armed_at[k]=self.wall()
        self.store.event('CONFIG_APPLICATA','Configurazione applicata; volumi precedenti non ricalcolati',False)

    def action(self, action, target, seconds=None, request_id=None):
        if target not in (*CHANNELS,'all') or action not in ('stop','resume','pulse'):
            raise ValueError('Comando o uscita non validi')
        if not isinstance(request_id,str) or not 16<=len(request_id)<=80:
            raise ValueError('Identificativo richiesta mancante')
        with self.lock:
            if request_id in self.requests:return
            if self.mixing and action!='stop':raise ValueError('Pausa rimescolamento attiva: termina prima la pausa')
            now=self.wall();mono=self.clock()
            if action=='stop':
                self.recovery=None
                self._pause(target,'Arresto operatore: '+target)
            elif action=='resume':
                if self.fault or self.mask is None or self.last_feedback is None or mono-self.last_feedback>2:
                    raise ValueError('Risolvere prima l’errore di controllo e attendere un riscontro MCU recente')
                targets=CHANNELS if target=='all' else (target,)
                configured=[k for k in targets if self.config[k]['slots']]
                if not configured:raise ValueError('Prima imposta almeno una fascia oraria')
                if self.pending:raise ValueError('Attendi l’applicazione dei parametri in sospeso')
                if any(v=='MANUALE' for v in self.mode.values()):raise ValueError('Attendi la fine dell’impulso manuale')
                for k in configured:
                    if self.mode[k]!='AUTO':
                        self.mode[k]='AUTO';self.armed_at[k]=now;self.active[k]=None
                self.store.event('RIPRESA','Controlli abilitati: '+', '.join(configured)+'. Acqua e aria secondo fasce orarie. Nessun recupero arretrato.',False)
            else:
                if target=='all':raise ValueError('Scegli aria oppure acqua per l’impulso')
                if self.fault or self.mask is None or self.last_feedback is None or mono-self.last_feedback>2:
                    raise ValueError('Controllo MCU non pronto')
                if self.pending:raise ValueError('Attendi i parametri in sospeso')
                if self.mode[target]!='PAUSA':raise ValueError('Metti prima in pausa questa uscita')
                if type(seconds) is not int or seconds<1:raise ValueError('Durata impulso: intero positivo in secondi')
                if self.mask!=0 or any(v=='MANUALE' for v in self.mode.values()):raise ValueError('Attendi che entrambe le uscite siano OFF')
                other='water' if target=='air' else 'air'
                if self.mode[other]=='AUTO':
                    for slot in self.config[other]['slots']:
                        if any(max(now,a)<min(now+seconds+GUARD_S,b+GUARD_S) for a,b,_ in windows(slot,now)):
                            raise ValueError('Impulso incompatibile con una fascia dell’altra uscita; cambiare orario o mettere l’altra uscita in pausa')
                if mono-self.last_transition<GUARD_S:raise ValueError('Attendi 2 secondi dall’ultimo cambio uscita')
                self.mode[target]='MANUALE';self.manual_until[target]=0.
                self.manual_duration[target]=seconds;self.manual_started[target]=False;self.manual_request_at[target]=mono
                self.store.event('IMPULSO','Impulso manuale %s, %d secondi' % (target,seconds),False)
            self.incident=''
            self.requests.append(request_id)
            self._publish()

    @staticmethod
    def _driver_detail(flags):
        if flags > -1000:return 'riscontro '+str(flags)
        packed=-flags-1000;code,register=divmod(packed,256)
        names={1:'scrittura I2C non confermata',2:'lettura I2C non confermata',
               3:'registro uscita diverso dal comando',4:'direzione GPIO non confermata',
               5:'livello pin pompa non confermato'}
        return '%s; registro 0x%02X'%(names.get(code,'errore firmware '+str(code)),register)

    def _feedback_failed(self,exc,stage,mono,wall):
        detail='%s: %s: %s'%(stage,type(exc).__name__,str(exc)[:350])
        previous=self.recovery
        automatic={k:dict(armed_at=self.armed_at[k],active=copy.deepcopy(self.active[k]))
                   for k in CHANNELS if self.mode[k]=='AUTO'}
        can_recover=(previous is not None or (bool(automatic) and
            not any(v=='MANUALE' for v in self.mode.values()) and self.mask in (0,1,2)))
        # Conserva solo l'intento AUTO; nuovi consensi dopo OFF verificato.
        original=previous or dict(start=mono,channels=automatic,good=0)
        if detail!=self.last_control_error:
            self.store.event('ERRORE_CONTROLLO_DETTAGLIO',detail,False)
            logging.error('Controllo attuatori: %s',detail)
        self.last_control_error=detail
        while self.recovery_attempts and mono-self.recovery_attempts[0]>600:self.recovery_attempts.popleft()
        if previous is None and can_recover:
            if len(self.recovery_attempts)>=3:can_recover=False
            else:self.recovery_attempts.append(mono)
        self.fail('Comunicazione o driver attuatori non disponibili: uscite sospese')
        if can_recover and mono-original['start']<8:
            original['good']=0;self.recovery=original
            self.note='Controlli sospesi: verifica automatica OFF e stabilita del controllo'
            if previous is None:self.store.event('VERIFICA_RIPRESA_AUTO','Aria/acqua gia AUTO: verifica OFF; massimo 8 s, almeno 3 riscontri validi e 2 s OFF. Impulsi manuali non ripresi.',False)
        elif can_recover or (previous is None and len(self.recovery_attempts)>=3):
            self.incident='Controllo non stabile: ripresa automatica bloccata; verifica e Riprendi manuale richiesti'
        self.mask=None

    def _recover_auto(self,mono,wall):
        r=self.recovery
        if r is None:return
        if mono-r['start']>=8:
            self.recovery=None
            self.incident='Verifica controllo scaduta: uscite in PAUSA, intervento operatore richiesto'
            self.note=self.incident
            self.store.event('RIPRESA_AUTO_BLOCCATA',self.incident)
            return
        r['good']+=1
        if r['good']<3 or mono-self.last_transition<2:return
        if self.mask!=0 or self.pending is not None:return
        # Ogni canale mantiene l'OFF originale: niente recupero delle dosi perse.
        for channel,saved in r['channels'].items():
            self.mode[channel]='AUTO';self.armed_at[channel]=saved['armed_at'];self.active[channel]=None
            active=saved['active']
            if active and wall<active[1]:self.active[channel]=active
            elif active is None:
                for i,slot in enumerate(self.config[channel]['slots']):
                    occ=occurrence(slot,wall)
                    if occ and occ[0]>=saved['armed_at']:
                        first,last,key=occ;key=str(i)+':'+key
                        if key not in self.served[channel]:
                            self.served[channel].append(key);self.active[channel]=(key,last)
                        break
            self.recovery_by_channel[channel]+=1
        self.recovery=None;self.fault='';self.incident='';self.token=0
        self.recovery_count+=1
        channels=', '.join(r['channels'])
        self.note='AUTO ripristinato ('+channels+') dopo conferme OFF stabili; nessun recupero di fasce scadute'
        self.store.event('RIPRESA_AUTO_VERIFICATA',self.note,False)

    def _desired(self, mono, wall):
        mask=0
        for channel,bit in (('air',1),('water',2)):
            if self.mode[channel]=='MANUALE':
                if not self.manual_started[channel] and mono-self.manual_request_at[channel]>1.5:
                    self.mode[channel]='PAUSA'
                    self.store.event('IMPULSO_ANNULLATO','Avvio impulso ritardato: comando annullato per '+channel,False)
                elif not self.manual_started[channel] or mono<self.manual_until[channel]:mask|=bit
                else:
                    self.mode[channel]='PAUSA'
                    self.store.event('IMPULSO_FINITO','Impulso manuale terminato: '+channel,False)
            elif self.mode[channel]=='AUTO':
                active=self.active[channel]
                if active and wall>=active[1]:self.active[channel]=None;active=None
                if not active:
                    for i,slot in enumerate(self.config[channel]['slots']):
                        occ=occurrence(slot,wall)
                        if not occ:continue
                        first,last,key=occ;key=str(i)+':'+key
                        if key in self.served[channel]:continue
                        # Non avvia in mezzo a una fascia dopo pausa o sospensione.
                        if first<self.armed_at[channel] or wall-first>1.5:
                            self.served[channel].append(key)
                            continue
                        self.served[channel].append(key)
                        self.active[channel]=(key,last)
                        active=self.active[channel]
                        break
                if active:mask|=bit
        if mask==3:
            self.fail('Conflitto operativo aria/acqua: entrambe sospese, verifica le fasce')
            return 0
        return mask

    def step(self, healthy=True, reason=''):
        with self.lock:
            mono,wall=self.clock(),self.wall()
            if self.last_step is not None:
                if mono-self.last_step>2:
                    self.fail('Interruzione del ciclo di controllo: ripresa manuale richiesta')
                if abs((wall-self.last_wall)-(mono-self.last_step))>5:
                    self.fail('Orologio di sistema modificato: controllare orari e riprendere manualmente')
            self.last_step,self.last_wall=mono,wall
            if not healthy:self.fail(reason or 'Acquisizione/registrazione non disponibile')
            if self.pending and self.mask==0 and not any(v=='MANUALE' for v in self.mode.values()):self._apply(self.pending)
            desired=self._desired(mono,wall) if healthy and not self.mixing else 0
            channel='air' if desired==1 else 'water'
            key=(channel,self.active[channel][0] if self.mode[channel]=='AUTO' and self.active[channel] else self.manual_request_at[channel]) if desired else None
            if desired and self.mask==desired and self.command_key!=key:desired=0
            if self.mask not in (None,0) and desired not in (0,self.mask):desired=0
            if desired and self.mask==0 and mono-self.last_transition<GUARD_S:desired=0
            self.requested=desired
            # Il supervisore continua ogni 400 ms: STOP e transizioni non attendono
            # il riscontro periodico. In stato stabile, un solo RPC ogni >=1 s.
            if (healthy and self.recovery is None and not self.fault and
                    desired==self.mask and self.last_feedback is not None and
                    mono-self.last_feedback<1.0):
                self.store.observe(self.mask,self.config,mono)
                self._publish()
                return
            stage='OFF' 
            try:
                if desired and not self.token:
                    stage='consenso MCU'
                    token=secrets.randbelow(2**30-1)+1
                    flags=int(self.rpc('control_arm',token))
                    if flags!=12:raise RuntimeError('Consenso MCU non confermato: '+self._driver_detail(flags))
                    self.token=token
                sent_at=self.clock()
                if desired:
                    channel='air' if desired==1 else 'water'
                    if self.mode[channel]=='MANUALE':
                        remaining=self.manual_until[channel]-sent_at if self.manual_started[channel] else self.manual_duration[channel]
                    else:remaining=self.active[channel][1]-self.wall()
                    duration=max(1,int(remaining*1000))
                    # -1: durata oltre il singolo frame int32; sempre protetta dal consenso di 3 s.
                    if duration>2147483647:duration=-1
                    stage='comando temporizzato'
                    flags=int(self.rpc('control_timed',desired,self.token,duration))
                    if flags>=0 and flags&16:
                        # La scadenza locale ha gia portato OFF: nessuna nuova attivazione.
                        if self.mode[channel]=='MANUALE':
                            self.mode[channel]='PAUSA';self.manual_until[channel]=0.
                            self.store.event('IMPULSO_FINITO','Impulso terminato dal timer MCU: '+channel,False)
                        self.active[channel]=None
                        self.token=0;desired=0;self.requested=0;flags &= ~16
                    elif flags<0 or flags&12!=12:raise RuntimeError('Comando MCU non confermato: '+self._driver_detail(flags))
                else:
                    flags=int(self.rpc('control_command',0,0))
                    self.token=0
                if flags<8 or flags>15 or flags&3==3:raise RuntimeError('Riscontro driver non valido: '+self._driver_detail(flags))
                actual=flags&3
                if actual!=desired:raise RuntimeError('Comando non confermato dal microcontrollore')
                if self.mask!=actual:
                    self.last_transition=mono
                    self.store.event('USCITA','Riscontro elettrico: aria=%s acqua=%s' % ('ON' if actual&1 else 'OFF','ON' if actual&2 else 'OFF'),False)
                self.mask=actual;self.last_feedback=sent_at
                self.command_key=key if actual else None
                for channel,bit in (('air',1),('water',2)):
                    if actual&bit and self.mode[channel]=='MANUALE' and not self.manual_started[channel]:
                        self.manual_started[channel]=True
                        self.manual_until[channel]=sent_at+self.manual_duration[channel]
                if self.recovery is not None:
                    self._recover_auto(self.clock(),self.wall())
                if healthy and self.recovery is None and self.fault and all(v=='PAUSA' for v in self.mode.values()):
                    self.fault=''
                    self.store.event('CONTROLLO_RIPRISTINATO','Controllo MCU ripristinato. Uscite in pausa: ripresa manuale richiesta.',False)
            except Exception as exc:
                self._feedback_failed(exc,stage,mono,wall)
                try:self.rpc('control_command',0,0)
                except Exception:pass
            self.store.observe(self.mask,self.config,self.clock())
            self._publish()

    def _publish(self):
        # Un lettore non attende RPC, I2C o registrazione: copia uno snapshot immutabile.
        self._published={'mixing':self.mixing,'mode':dict(self.mode),'mask':self.mask,'requested':self.requested,
                         'fault':self.fault,'incident':self.incident,'note':self.note,'pending':self.pending is not None,
                         'recovery':self.recovery is not None,'recovery_count':self.recovery_count,'recovery_by_channel':dict(self.recovery_by_channel),
                         'last_control_error':self.last_control_error,
                         'moisture_note':self.moisture_note,'feedback_at':self.last_feedback,'manual_until':dict(self.manual_until)}

    def snapshot(self):
        result=copy.deepcopy(self._published)
        at=result.pop('feedback_at');until=result.pop('manual_until');now=self.clock()
        result['feedback_age_s']=None if at is None else round(now-at,2)
        result['manual_remaining_s']={k:max(0,round(until[k]-now,1)) if result['mode'][k]=='MANUALE' else 0 for k in CHANNELS}
        return result
