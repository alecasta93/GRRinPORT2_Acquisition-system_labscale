"""Scrittura eventi/tracce fuori dal ciclo di controllo, coda finita e verificabile."""
import queue
import sqlite3
import threading
import time


class Journal:
    def __init__(self, path):
        self.path = path
        self.queue = queue.Queue(maxsize=4096)
        self.lock = threading.Lock()
        self.error = ''
        self.overflow = False
        self.oldest = None
        self.closed = False
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name='registro-disco', daemon=True)
        self.thread.start()

    def submit(self, operations):
        with self.lock:
            if self.closed:
                self.error = 'Registro chiuso: scrittura rifiutata'
                return False
            try: self.queue.put_nowait((time.monotonic(), operations))
            except queue.Full:
                self.overflow = True
                self.error = 'Coda registro piena: dati operativi non salvati; riavvio richiesto'
                return False
        return True

    def status(self):
        # Include anche il primo elemento già prelevato ma non ancora confermato.
        with self.queue.mutex:
            queued_at = self.queue.queue[0][0] if self.queue.queue else None
            pending = self.queue.unfinished_tasks
        with self.lock:
            first = min(x for x in (self.oldest, queued_at) if x is not None) if self.oldest is not None or queued_at is not None else None
            return {'pending': pending, 'age_s': 0. if first is None else time.monotonic()-first,
                    'error': self.error, 'overflow': self.overflow}

    def run(self):
        db = sqlite3.connect(self.path, timeout=.5)
        db.execute('PRAGMA synchronous=FULL')
        batch = []
        try:
            while not self.stop.is_set() or batch or not self.queue.empty():
                if not batch:
                    try: batch.append(self.queue.get(timeout=.1))
                    except queue.Empty: continue
                while len(batch) < 128:
                    try: batch.append(self.queue.get_nowait())
                    except queue.Empty: break
                with self.lock: self.oldest = batch[0][0]
                try:
                    with db:
                        for _, operations in batch:
                            for sql, args in operations: db.execute(sql, args)
                    for _ in batch: self.queue.task_done()
                    batch.clear()
                    with self.lock:
                        self.oldest = None
                        if not self.overflow: self.error = ''
                except sqlite3.Error:
                    with self.lock: self.error = 'Scrittura registro eventi/tracce non riuscita'
                    # Nessun lock del controllore viene trattenuto durante il ritentativo.
                    if self.stop.wait(.5): break
        finally:
            db.close()

    def flush(self, timeout=5):
        deadline = time.monotonic()+timeout
        while self.queue.unfinished_tasks and time.monotonic()<deadline:
            time.sleep(.005)
        return not self.queue.unfinished_tasks

    def close(self):
        with self.lock: self.closed = True
        ok = self.flush()
        self.stop.set()
        self.thread.join(timeout=2)
        return ok and not self.thread.is_alive()
