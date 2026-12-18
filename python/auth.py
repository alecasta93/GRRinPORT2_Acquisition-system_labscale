"""Password persistente con scrypt; sessioni operatore solo in memoria."""
import hashlib
import secrets
import threading
import time

class AuthError(ValueError):
    pass

class Auth:
    def __init__(self, store, clock=time.monotonic):
        self.store, self.clock = store, clock
        self.lock=threading.Lock()
        self.sessions={};self.failures=[]
        if not store.get('admin_hash'):
            password=secrets.token_urlsafe(18)
            self._set(password)
            print('PASSWORD OPERATORE v1.0 (solo console locale, conservala): '+password,flush=True)
        else:
            print('Password operatore gia configurata. Se dimenticata usare la procedura locale nel README.',flush=True)

    def _set(self, password):
        if not isinstance(password,str) or not 12<=len(password)<=128:
            raise AuthError('Password da 12 a 128 caratteri')
        salt=secrets.token_hex(16)
        digest=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
        self.store.put('admin_hash',{'salt':salt,'hash':digest})
        self.sessions={}

    def login(self, password):
        now=self.clock()
        with self.lock:
            self.failures=[t for t in self.failures if now-t<60]
            if len(self.failures)>=5:
                raise AuthError('Troppi tentativi: attendi un minuto')
            if not isinstance(password,str) or not 1<=len(password)<=128:
                self.failures.append(now);raise AuthError('Password errata')
            record=self.store.get('admin_hash')
            digest=hashlib.scrypt(password.encode(),salt=bytes.fromhex(record['salt']),n=16384,r=8,p=1).hex()
            if not secrets.compare_digest(digest,record['hash']):
                self.failures.append(now);raise AuthError('Password errata')
            token=secrets.token_urlsafe(32)
            self.sessions={k:v for k,v in self.sessions.items() if v>now}
            if len(self.sessions)>=20:self.sessions.pop(next(iter(self.sessions)))
            self.sessions[token]=now+8*3600
            return token

    def require(self, authorization):
        token=authorization[7:] if isinstance(authorization,str) and authorization.startswith('Bearer ') else ''
        with self.lock:
            if not token or self.sessions.get(token,0)<=self.clock():
                raise AuthError('Accedi come operatore per eseguire modifiche')

    def logout(self, authorization):
        with self.lock:self.sessions.pop(authorization[7:],None)

    def change(self,password):
        with self.lock:self._set(password)
