"""Pausa intenzionale persistente: gate sui campioni, eventi e intervalli UTC."""
import copy
import json
import secrets
import threading
import time
from collections import deque
from runtime import utc

class MixingPause:
    def __init__(self,store,clock=time.monotonic):
        self.store,self.clock=store,clock
        self.lock=threading.RLock()
        self.state=store.get('mixing_pause',{'active':False,'id':None,'start_utc':None,'end_utc':None})
        self.epoch=0;self.resumed_at=None;self.requests=deque(maxlen=100)

    def snapshot(self):
        with self.lock:return copy.deepcopy(self.state)

    def generation(self):
        with self.lock:return self.epoch

    def accepts(self,epoch):
        # Il chiamante tiene lock fino alla fine del salvataggio.
        return not self.state['active'] and self.epoch==epoch

    def warming_up(self):
        with self.lock:return self.resumed_at is not None and self.clock()-self.resumed_at<10

    def change(self,active,controller,request_id):
        if type(active) is not bool:raise ValueError('Stato pausa non valido')
        if not isinstance(request_id,str) or not 16<=len(request_id)<=80:raise ValueError('Identificativo richiesta mancante')
        with self.lock:
            if request_id in self.requests or self.state['active']==active:return self.snapshot()
            if not active:
                cs=controller.snapshot()
                if cs['mask']!=0 or cs['feedback_age_s'] is None or cs['feedback_age_s']>2:
                    raise ValueError('Attendi il riscontro OFF di entrambe le uscite prima di terminare la pausa')
            stamp=utc()
            candidate=(dict(active=True,id=secrets.token_hex(8),start_utc=stamp,end_utc=None) if active
                       else dict(self.state,active=False,end_utc=stamp))
            # Prima il blocco dei comandi; solo dopo si registra la transizione.
            controller.set_mixing(True)
            try:
                self._persist(candidate,active,stamp)
            except Exception:
                if active:self.state=candidate;self.epoch+=1
                raise
            self.state=candidate;self.epoch+=1
            self.resumed_at=None if active else self.clock()
            if not active:controller.set_mixing(False)
            self.store.event('RIMESCOLAMENTO_INIZIO' if active else 'RIMESCOLAMENTO_FINE',
                'id='+candidate['id']+'; inizio_UTC='+candidate['start_utc']+
                ('; acquisizione sospesa, aria/acqua in pausa' if active else '; fine_UTC='+stamp+'; ripresa letture; controlli in pausa'),False)
            self.requests.append(request_id)
            return self.snapshot()

    def _persist(self,candidate,active,stamp):
        with self.store.db_lock,self.store.db:
            if active:
                self.store.db.execute('INSERT INTO mixing VALUES(?,?,?,?)',(candidate['id'],stamp,None,self.store.session_at(stamp)))
            else:
                self.store.db.execute('UPDATE mixing SET end_utc=? WHERE id=?',(stamp,candidate['id']))
            self.store.db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)',('mixing_pause',json.dumps(candidate)))
