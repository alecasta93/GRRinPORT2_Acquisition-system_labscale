"""Quick Tunnel opzionale, riavvio con attesa e download con SHA-256 ufficiale."""
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

URL_PATTERN=re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com\b')

class PublicTunnel:
    def __init__(self,store):
        self.store=store;self.lock=threading.RLock();self.event=threading.Event()
        self.process=None;self.thread=None;self.url=None;self.message='Disattivato';self.registered=False
        self.public_ok=None;self.health_thread=None

    def _message(self,text):
        with self.lock:self.message=text

    def _binary(self):
        installed=shutil.which('cloudflared')
        if installed:return installed
        if platform.system()!='Linux' or platform.machine().lower() not in ('aarch64','arm64'):
            raise RuntimeError('Download automatico previsto solo per Linux ARM64')
        folder=self.store.directory/'tools';folder.mkdir(exist_ok=True)
        meta=folder/'cloudflared.json'
        if meta.exists():
            record=json.loads(meta.read_text())
            name=record['name']
            if name!=Path(name).name:raise RuntimeError('Metadati eseguibile non validi')
            target=folder/name
            if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()==record['sha256']:
                target.chmod(0o700);return str(target)
        self._message('Scaricamento iniziale di cloudflared con verifica SHA-256…')
        req=urllib.request.Request('https://api.github.com/repos/cloudflare/cloudflared/releases/latest',headers={'User-Agent':'GRRinPORT2/1.0'})
        with urllib.request.urlopen(req,timeout=15) as r:release=json.load(r)
        asset=next(a for a in release['assets'] if a['name']=='cloudflared-linux-arm64')
        digest=asset.get('digest','')
        if not re.fullmatch(r'sha256:[0-9a-f]{64}',digest):
            raise RuntimeError('Checksum ufficiale non disponibile; installare cloudflared da fonte ufficiale')
        url=asset['browser_download_url']
        if not url.startswith('https://github.com/cloudflare/cloudflared/releases/download/'):
            raise RuntimeError('Origine download non valida')
        name='cloudflared-'+re.sub(r'[^0-9A-Za-z.-]','',release['tag_name'])
        target=folder/name;tmp=folder/'cloudflared.download'
        try:
            with urllib.request.urlopen(url,timeout=20) as source,tmp.open('wb') as dest:
                total=0
                while True:
                    block=source.read(1024*256)
                    if not block:break
                    total+=len(block)
                    if total>100*1024*1024:raise RuntimeError('Download troppo grande')
                    dest.write(block)
            if hashlib.sha256(tmp.read_bytes()).hexdigest()!=digest[7:]:raise RuntimeError('Checksum download non valido')
            if tmp.read_bytes()[:4]!=b'\x7fELF':raise RuntimeError('Eseguibile non valido')
            tmp.chmod(0o700);tmp.replace(target)
            meta.write_text(json.dumps({'name':name,'sha256':digest[7:]}))
        finally:tmp.unlink(missing_ok=True)
        return str(target)

    def start(self):
        self.thread=threading.Thread(target=self.run,name='cloudflare',daemon=True);self.thread.start()
        self.health_thread=threading.Thread(target=self.health,name='cloudflare-check',daemon=True);self.health_thread.start()

    def check_public(self):
        with self.lock:
            url=self.url;process=self.process
            if not url or process is None or process.poll() is not None:return None
        try:
            request=urllib.request.Request(url+'/',method='HEAD')
            with urllib.request.urlopen(request,timeout=5) as response:ok=response.status==200
        except Exception:ok=False
        with self.lock:
            if self.url==url and self.process is process:self.public_ok=ok
        return ok

    def health(self):
        while not self.event.is_set():
            self.check_public();self.event.wait(20)

    def run(self):
        while not self.event.is_set():
            if not self.store.config['tunnel_enabled']:
                self._message('Disattivato');self.event.wait(2);continue
            try:
                binary=self._binary()
                with urllib.request.urlopen('http://127.0.0.1:7000/',timeout=3) as r:
                    if r.status!=200:raise RuntimeError('Dashboard non pronta')
                with self.lock:
                    self.process=subprocess.Popen([binary,'tunnel','--url','http://127.0.0.1:7000','--no-autoupdate'],
                        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
                    process=self.process;self.url=None;self.registered=False;self.public_ok=None;self.message='Connessione in corso…'
                notified=False
                for line in process.stdout:
                    match=URL_PATTERN.search(line)
                    with self.lock:
                        if match:self.url=match.group(0)
                        if 'Registered tunnel connection' in line:
                            self.registered=True;self.message='Connesso'
                        if self.registered and self.url and not notified:
                            self.store.event('LINK_DASHBOARD','Dashboard disponibile: '+self.url+' . Visualizzazione pubblica, comandi protetti. Il link temporaneo puo cambiare.')
                            notified=True
                    if self.event.is_set() or not self.store.config['tunnel_enabled']:break
                if process.poll() is None:process.terminate()
                process.wait(timeout=5);process.stdout.close()
                with self.lock:self.url=None;self.registered=False;self.public_ok=None
                self._message('Tunnel interrotto; nuovo tentativo fra 30 secondi')
            except Exception as exc:
                self._message('Tunnel non disponibile ('+type(exc).__name__+'); nuovo tentativo fra 30 secondi')
                with self.lock:
                    process=self.process;self.url=None;self.registered=False;self.public_ok=None
                if process and process.poll() is None:
                    process.terminate()
            self.event.wait(30)

    def reconcile(self):
        if not self.store.config['tunnel_enabled']:
            with self.lock:
                if self.process and self.process.poll() is None:self.process.terminate()

    def status(self):
        with self.lock:
            running=self.process is not None and self.process.poll() is None
            return {'enabled':self.store.config['tunnel_enabled'],'process_running':running,
                    'connected':running and self.registered and self.public_ok is not False,
                    'url':self.url if running and self.registered else None,
                    'message':'Indirizzo pubblico non raggiungibile dal controllo periodico' if running and self.public_ok is False else self.message}

    def stop(self):
        self.event.set()
        with self.lock:process=self.process
        if process and process.poll() is None:
            process.terminate()
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill()
