"""Estado de una tarea en marcha: progreso, cancelación, turnos y nombres de salida reservados."""
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

CANCELLED = "Cancelado"
CREATE_NO_WINDOW = 0x08000000
WORKERS = max(2, min(4, os.cpu_count() or 2))

# Cuántos trabajos de cada tipo pueden ir a la vez en toda la app.
# FFmpeg, AVIF y HEIC ya reparten cada archivo entre varios núcleos. MuPDF no admite varios hilos
# y LibreOffice comparte perfil, así que esos van de uno en uno.
SLOTS = {name: threading.BoundedSemaphore(n) for name, n in
         {"light": WORKERS, "image": 2, "video": 2, "pdf": 1, "office": 1}.items()}


class Cancelled(Exception):
    def __init__(self):
        super().__init__(CANCELLED)


class Task:
    def __init__(self, on_progress=None):
        self._on_progress = on_progress
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._procs = set()
        self._parts = [0.0]
        self._last = 0.0

    def start(self, count: int):
        self._parts = [0.0] * max(1, count)

    def step(self, index: int, value: float):
        """Avance (0–1) de un archivo. El total nunca retrocede."""
        with self._lock:
            self._parts[index] = max(self._parts[index], min(1.0, value))
            total = min(1.0, sum(self._parts) / len(self._parts))
            if total - self._last < 0.005 and not (total >= 1.0 > self._last):
                return
            self._last = total
            if self._on_progress:
                self._on_progress(total)

    # --- Cancelación ---

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self):
        if self.cancelled:
            raise Cancelled()

    def cancel(self):
        with self._lock:
            self._event.set()
            procs = list(self._procs)
        for proc in procs:
            _kill(proc)

    @contextmanager
    def process(self, proc):
        """Asocia un proceso externo a la tarea para poder pararlo al cancelar."""
        with self._lock:
            self._procs.add(proc)
            late = self.cancelled
        if late:
            _kill(proc)
        try:
            yield proc
        finally:
            with self._lock:
                self._procs.discard(proc)


def _kill(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":  # soffice.exe lanza un proceso hijo: hay que cerrar el árbol entero
        subprocess.Popen(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    else:
        proc.kill()


@contextmanager
def slot(name, task):
    """Espera turno sin dejar de atender a la cancelación."""
    if name is None:
        yield
        return
    sem = SLOTS[name]
    while not sem.acquire(timeout=0.2):
        task.check()
    try:
        yield
    finally:
        sem.release()


# --- Nombres de salida ---

_names_lock = threading.Lock()
_reserved = set()
_local = threading.local()


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def claim(path) -> bool:
    """Reserva un nombre libre para que dos conversiones simultáneas no escriban en el mismo archivo."""
    with _names_lock:
        if Path(path).exists() or _key(path) in _reserved:
            return False
        mine = getattr(_local, "paths", None)
        if mine is not None:
            _reserved.add(_key(path))
            mine.append(Path(path))
        return True


@contextmanager
def outputs(cleanup: bool):
    """Suelta las reservas al acabar. Si algo falla, borra lo que quedó a medias."""
    previous, _local.paths = getattr(_local, "paths", None), []
    try:
        yield
    except BaseException:
        if cleanup:
            for p in _local.paths:
                _remove(p)
        raise
    finally:
        with _names_lock:
            _reserved.difference_update(_key(p) for p in _local.paths)
        _local.paths = previous


def _remove(path):
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass
