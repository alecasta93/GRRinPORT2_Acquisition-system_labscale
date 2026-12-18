"""Upload dei soli Excel finalizzati: OAuth locale, coda persistente, verifiche hash."""
import configparser
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from datetime import datetime,timezone
from pathlib import Path

FOLDER_ID='1qJq92qrTHdmAti7mbb3Dd3-UMkgM5bkx'
FOLDER_URL='https://drive.google.com/drive/folders/'+FOLDER_ID
REMOTE='grrinport'

def now():return datetime.now(timezone.utc).isoformat(timespec='seconds')

def hashes(path):
    sha=hashlib.sha256();md5=hashlib.md5()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):sha.update(block);md5.update(block)
    return sha.hexdigest(),md5.hexdigest()

def atomic_json(path,value):
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:json.dump(value,f);f.flush();os.fsync(f.fileno())
        os.chmod(tmp,0o600);os.replace(tmp,path)
    finally:Path(tmp).unlink(missing_ok=True)

def binary(directory):
    local=Path(directory)/'bin/rclone'
    return str(local) if local.is_file() and os.access(local,os.X_OK) else shutil.which('rclone')

def authorized(directory):
    path=Path(directory)/'rclone.conf'
    if not path.is_file():return False
    try:
        c=configparser.ConfigParser(interpolation=None);c.read(path)
        return c.has_section(REMOTE) and c.get(REMOTE,'type',fallback='')=='drive' and bool(c.get(REMOTE,'token',fallback='').strip())
    except (OSError,configparser.Error):return False

class DriveSync:
    def __init__(self,directory,files,store):
        self.directory=Path(directory);self.files=files;self.store=store
        self.ledger_path=self.directory/'drive_uploaded.json'
        try:self.ledger=json.loads(self.ledger_path.read_text()) if self.ledger_path.exists() else {}
        except (ValueError,OSError):self.ledger={}
        if not isinstance(self.ledger,dict):self.ledger={}
        self.enabled=bool(store.get('drive_upload_enabled',True))
        self.lock=threading.Lock();self.stop_event=threading.Event();self.wake=threading.Event();self.thread=None
        self.state='Autorizzazione Google necessaria';self.error='';self.pending=0;self.last_success=None;self.uploading=None
        self.verified=set();self.spool=self.directory/'upload_tmp';self.spool.mkdir(mode=0o700,exist_ok=True)

    def snapshot(self):
        with self.lock:return dict(enabled=self.enabled,folder_url=FOLDER_URL,folder_id=FOLDER_ID,state=self.state,error=self.error,pending=self.pending,last_success_utc=self.last_success,uploading=self.uploading,authorized=authorized(self.directory),installed=bool(binary(self.directory)))

    def enable(self,value):
        if type(value) is not bool:raise ValueError('Opzione upload non valida')
        self.store.put('drive_upload_enabled',value)
        with self.lock:self.enabled=value
        self.wake.set()

    def _run(self,args,timeout=90):
        tool=binary(self.directory)
        if not tool:raise ValueError('Strumento Drive non installato: eseguire la configurazione iniziale')
        config=self.directory/'rclone.conf';config.chmod(0o600)
        env={k:v for k,v in os.environ.items() if not k.startswith('RCLONE_')}
        command=[tool,*args,'--config',str(config),'--drive-root-folder-id',FOLDER_ID,'--drive-import-formats','','--retries','1','--contimeout','10s','--timeout','45s','--log-level','ERROR']
        with tempfile.TemporaryFile(dir=self.spool) as out:
            process=subprocess.Popen(command,stdout=out,stderr=subprocess.DEVNULL,env=env,umask=0o077)
            deadline=time.monotonic()+timeout
            while process.poll() is None:
                if self.stop_event.wait(.2) or not self.enabled or time.monotonic()>deadline:
                    process.terminate()
                    try:process.wait(timeout=2)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
                    raise ValueError('Invio Drive sospeso o scaduto; file locale conservato')
            if process.returncode:raise ValueError('Drive non raggiungibile o accesso negato: verificare rete e autorizzazione della cartella')
            out.seek(0);data=out.read(1024*1024+1)
            if len(data)>1024*1024:raise ValueError('Risposta Drive oltre il limite')
            return data

    def _stat(self,name):
        result=json.loads(self._run(['lsjson',REMOTE+':'+name,'--stat','--hash']))
        if not isinstance(result,dict):raise ValueError('Riscontro Drive non valido')
        return result

    @staticmethod
    def _matches(info,size,md5):
        return bool(re.fullmatch('[a-f0-9]{32}',md5.lower())) and info.get('Size')==size and info.get('Hashes',{}).get('MD5','').lower()==md5.lower()

    def candidates(self):
        from daily import upload_filename
        result=[]
        for item in self.files.snapshot()['files']:
            p=self.files.file(item['name']);meta=p.with_suffix('.json')
            # Il JSON viene pubblicato soltanto a conclusione dell'Excel.
            if not meta.is_file():continue
            try:record=json.loads(meta.read_text())
            except (OSError,ValueError):continue
            digest=record.get('sha256','')
            if not re.fullmatch('[a-f0-9]{64}',digest):continue
            stat=p.stat();remote_name=upload_filename(p.name);key=FOLDER_ID+'/'+remote_name;saved=self.ledger.get(key,{})
            unchanged=saved.get('sha256')==digest and saved.get('source_size')==stat.st_size and saved.get('source_mtime_ns')==stat.st_mtime_ns
            if unchanged and key in self.verified:continue
            result.append((p,key,record,stat,unchanged,remote_name))
        return result

    def tick(self):
        if not self.enabled:self.state='Invio in pausa';return
        items=self.candidates();self.pending=len(items)
        if not binary(self.directory) or not authorized(self.directory):
            self.state='Autorizzazione Google necessaria';self.error='';return
        if not items:self.state='Tutti gli Excel finalizzati risultano inviati e verificati';self.error='';return
        for p,key,meta,stat,unchanged,remote_name in items[:3]:
            if self.stop_event.is_set() or not self.enabled:return
            self.uploading=remote_name;self.state='Verifica/invio '+remote_name
            saved=self.ledger.get(key,{})
            if unchanged:
                try:
                    if self._matches(self._stat(remote_name),stat.st_size,saved.get('md5','')):
                        self.verified.add(key);self.pending-=1;continue
                except (ValueError,OSError):pass
            # Copia immutabile per evitare una sostituzione del file durante l'upload.
            fd,tmp=tempfile.mkstemp(suffix='.xlsx',dir=self.spool);os.close(fd);tmp=Path(tmp)
            try:
                shutil.copyfile(p,tmp);digest,md5=hashes(tmp)
                if digest!=meta['sha256']:raise ValueError('Excel cambiato durante la preparazione: invio rinviato')
                self._run(['copyto',str(tmp),REMOTE+':'+remote_name,'--checksum'])
                info=self._stat(remote_name)
                if not self._matches(info,tmp.stat().st_size,md5):raise ValueError('Drive: verifica dimensione/hash fallita, nuovo tentativo necessario')
                # Conferma persistente solo dopo il riscontro remoto; nessun file locale eliminato.
                self.ledger[key]=dict(sha256=digest,md5=md5,source_size=stat.st_size,source_mtime_ns=stat.st_mtime_ns,uploaded_utc=now(),remote_id=info.get('ID'))
                atomic_json(self.ledger_path,self.ledger);self.verified.add(key);self.pending-=1;self.last_success=now()
            finally:tmp.unlink(missing_ok=True);self.uploading=None
        self.error='';self.state='Copia verificata; altri file in coda' if self.pending else 'Tutti gli Excel finalizzati risultano inviati e verificati'

    def run(self):
        retry=60
        while not self.stop_event.is_set():
            try:self.tick();retry=60
            except Exception:
                self.uploading=None;self.error='Invio Drive non completato: file locali conservati, nuovo tentativo automatico';self.state='Invio in attesa';retry=min(1800,max(60,retry*2))
            self.wake.wait(retry);self.wake.clear()

    def start(self):
        self.thread=threading.Thread(target=self.run,name='upload-drive',daemon=True);self.thread.start()

    def stop(self):
        self.stop_event.set();self.wake.set()
        if self.thread:self.thread.join(timeout=4)

def install(directory):
    """Installazione per utente, da CLI sulla UNO Q; nessun sudo e nessuna esecuzione remota."""
    found=binary(directory)
    if found:return found
    if platform.system()!='Linux' or platform.machine() not in ('aarch64','arm64'):raise ValueError('Installazione automatica prevista per UNO Q Linux ARM64')
    def fetch(url,limit):
        with urllib.request.urlopen(url,timeout=45) as r:
            b=r.read(limit+1)
            if len(b)>limit:raise ValueError('Download oltre il limite')
            return b
    version=fetch('https://downloads.rclone.org/version.txt',200).decode().strip()
    match=re.fullmatch(r'rclone v(\d+\.\d+\.\d+)',version)
    if not match:raise ValueError('Versione rclone non riconosciuta')
    version=match[1];name=f'rclone-v{version}-linux-arm64.zip';url=f'https://downloads.rclone.org/v{version}/'
    sums=fetch(url+'SHA256SUMS',1024*1024).decode();expected=None
    for line in sums.splitlines():
        parts=line.split()
        if len(parts)==2 and parts[1].lstrip('*')==name:expected=parts[0]
    if expected is None:raise ValueError('Checksum ufficiale non disponibile')
    data=fetch(url+name,120*1024*1024)
    if hashlib.sha256(data).hexdigest()!=expected:raise ValueError('Checksum rclone non valido')
    import io
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        member=f'rclone-v{version}-linux-arm64/rclone'
        if z.getinfo(member).file_size>250*1024*1024:raise ValueError('Eseguibile oltre il limite')
        tool=z.read(member)
    target=Path(directory)/'bin/rclone';target.parent.mkdir(mode=0o700,exist_ok=True)
    tmp=target.with_suffix('.tmp');tmp.write_bytes(tool);tmp.chmod(0o700);tmp.replace(target)
    return str(target)

def setup(directory):
    directory=Path(directory).resolve();directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    tool=install(directory);config=directory/'rclone.conf'
    print('Destinazione: '+FOLDER_URL,flush=True)
    print('Apri sul Mac il link localhost:53682 mostrato qui sotto, mantenendo il tunnel SSH aperto.',flush=True)
    if not authorized(directory):
        env={k:v for k,v in os.environ.items() if not k.startswith('RCLONE_')}
        # --no-output evita di stampare il file con i token dopo il consenso.
        result=subprocess.run([tool,'config','create',REMOTE,'drive','scope','drive','root_folder_id',FOLDER_ID,'config_is_local','true','--config',str(config),'--no-output'],env=env,umask=0o077)
        if result.returncode or not authorized(directory):raise ValueError('Autorizzazione non completata')
    config.chmod(0o600)
    check=subprocess.run([tool,'lsjson',REMOTE+':','--stat','--config',str(config),'--drive-root-folder-id',FOLDER_ID,'--log-level','ERROR'],capture_output=True,timeout=60,umask=0o077)
    if check.returncode:raise ValueError('Consenso salvato, ma cartella non accessibile: verificare account Google e permessi')
    print('Autorizzazione salvata. Avvia la app e verifica lo stato Drive dalla dashboard.',flush=True)

if __name__=='__main__':
    if len(sys.argv)>2 and sys.argv[1]=='setup':setup(sys.argv[2])
    else:raise SystemExit('Uso: python3 drive_sync.py setup /percorso/app/data')
