"""Bot Telegram in uscita; pairing privato con codice e coda persistente.

Nessun comando agli attuatori viene accettato da Telegram: si usa la dashboard
autenticata. Non registra token, URL con token, risposte private o eccezioni URL.
"""
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from schedule import ZONE, seconds
from runtime import utc

class TelegramError(ValueError):pass

def call(token, method, payload=None, timeout=6):
    if not re.fullmatch(r'\d{5,15}:[A-Za-z0-9_-]{20,100}',str(token)):
        raise TelegramError('Token Telegram non valido')
    if method not in ('getMe','getUpdates','sendMessage'):
        raise TelegramError('Metodo non consentito')
    request=urllib.request.Request('https://api.telegram.org/bot'+token+'/'+method,
        data=json.dumps(payload or {}).encode(),headers={'Content-Type':'application/json'},method='POST')
    try:
        with urllib.request.urlopen(request,timeout=timeout) as r:
            data=json.loads(r.read(1024*1024))
    except urllib.error.HTTPError as exc:
        raise TelegramError('Telegram HTTP %d: controlla token, chat o limiti di invio' % exc.code) from None
    except Exception:
        raise TelegramError('Telegram non raggiungibile o risposta non valida') from None
    if not data.get('ok'):raise TelegramError('Richiesta Telegram non accettata')
    return data.get('result')

def internet_probe():
    # Un servizio esterno raggiungibile non prova che ogni servizio sia online.
    request=urllib.request.Request('https://api.telegram.org/',method='HEAD')
    try:
        with urllib.request.urlopen(request,timeout=4) as response:return response.status<500
    except urllib.error.HTTPError as exc:return exc.code<500
    except Exception:return False

class Notifications:
    def __init__(self,store,summary,probe=internet_probe):
        self.store,self.summary,self.probe=store,summary,probe
        self.stop_event=threading.Event();self.lock=threading.RLock()
        self.thread=None;self.online=None;self.error='';self.last_sent=None
        self.pair_code=None;self.pair_until=0
        self.pair_lock=threading.Lock()

    def configure(self,token):
        result=call(token,'getMe')
        with self.pair_lock:
            self.store.save_private(telegram_token=token,telegram_chat='')
            self.pair_code=secrets.token_hex(4);self.pair_until=time.monotonic()+600
            return {'username':result['username'],'code':self.pair_code,'expires_s':600}

    def pair(self):
        with self.pair_lock:
            if not self.pair_code or time.monotonic()>self.pair_until:
                raise TelegramError('Codice scaduto: verifica di nuovo il token')
            with self.store.lock:token=self.store.private['telegram_token']
            updates=call(token,'getUpdates',{'timeout':0,'limit':100,'allowed_updates':['message']})
            expected='/start '+self.pair_code
            for update in reversed(updates):
                message=update.get('message',{});chat=message.get('chat',{});sender=message.get('from',{})
                if chat.get('type')=='private' and chat.get('id')==sender.get('id') and message.get('text','').strip()==expected:
                    self.store.save_private(telegram_chat=str(chat['id']))
                    self.pair_code=None
                    self.store.event('TELEGRAM','Telegram associato. Notifiche e riepiloghi attivati; uscite non modificate.')
                    return {'paired':True}
            raise TelegramError('Messaggio non trovato. Apri il tuo bot e invia esattamente /start seguito dal codice mostrato.')

    def test(self):
        with self.store.lock:p=dict(self.store.private)
        if not p.get('telegram_chat'):raise TelegramError('Associa prima la chat privata')
        call(p['telegram_token'],'sendMessage',{'chat_id':p['telegram_chat'],'text':'[GRRinPORT2] Messaggio di prova. Nessuna uscita e stata modificata.'})

    def snapshot(self):
        with self.store.lock:
            configured=bool(self.store.private.get('telegram_token'))
            paired=bool(self.store.private.get('telegram_chat'))
        queued=self.store.queued()
        with self.lock:return {'configured':configured,'paired':paired,'online_probe':self.online,'error':self.error,'queued':queued,'last_sent_utc':self.last_sent}

    def probe_once(self):
        ok=self.probe()
        with self.lock:
            previous=self.online;self.online=ok
        offline=self.store.get('offline_since')
        if not ok and not offline:
            self.store.put('offline_since',utc())
            self.store.event('RETE_ASSENTE','Collegamento al servizio Telegram non disponibile: notifiche in coda. Acquisizione e cicli locali continuano se sani.',False)
        elif ok and offline:
            self.store.event('RETE_RIPRISTINATA','Collegamento al servizio Telegram ripristinato. Interruzione rilevata dal '+offline+'. Gli eventi in coda saranno inviati con il loro orario originale.',False)
            self.store.put('offline_since',None)
        return ok

    def send_once(self):
        with self.store.lock:p=dict(self.store.private)
        if not p.get('telegram_token') or not p.get('telegram_chat'):return False
        row=self.store.pending()
        if row is None:return False
        call(p['telegram_token'],'sendMessage',{'chat_id':p['telegram_chat'],'text':row['message'],'link_preview_options':{'is_disabled':True}})
        self.store.sent(row['id'])
        with self.lock:self.error='';self.last_sent=utc()
        return True

    def report_once(self):
        local=datetime.now(ZONE)
        date=local.date().isoformat()
        c=self.store.config
        if local.hour*3600+local.minute*60+local.second>=seconds(c['report_time']) and self.store.get('last_daily_report')!=date:
            self.store.event('RIEPILOGO','Riepilogo giornaliero '+date+'\n'+self.summary())
            self.store.put('last_daily_report',date)

    def start(self):
        self.thread=threading.Thread(target=self.run,name='telegram',daemon=True);self.thread.start()

    def run(self):
        next_probe=next_report=0.;next_send=0.
        while not self.stop_event.is_set():
            now=time.monotonic()
            try:
                if now>=next_probe:
                    self.probe_once();next_probe=now+20
                if now>=next_report:
                    self.report_once();next_report=now+30
                if now>=next_send and self.online:
                    self.send_once();next_send=now+2
            except TelegramError as exc:
                with self.lock:self.error=str(exc)
                next_send=now+60
            except Exception:
                with self.lock:self.error='Errore del servizio notifiche; controllare memoria e configurazione'
                next_send=now+60
            self.stop_event.wait(1)

    def stop(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=8)
