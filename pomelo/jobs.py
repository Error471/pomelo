import itertools

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal

from .tasks import Task


class _Signals(QObject):
    progress = Signal(int, float)
    finished = Signal(int, object, list, list)


class _Job(QRunnable):
    def __init__(self, job_id, op, files, ctx):
        super().__init__()
        self.job_id, self.op, self.files = job_id, op, files
        self.signals = _Signals()
        self.task = Task(lambda v: self.signals.progress.emit(job_id, v))
        self.ctx = ctx.for_task(self.task)

    def run(self):
        outputs, errors = self.op.execute(self.files, self.ctx)
        self.signals.finished.emit(self.job_id, self.op, outputs, errors)


class JobManager(QObject):
    started = Signal(int, object, list)
    progress = Signal(int, float)
    done = Signal(int, object, list, list)
    busy_changed = Signal(int)

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.pool = QThreadPool.globalInstance()
        # El reparto real lo hacen los turnos de tasks.SLOTS; aquí solo se evita que una tarea
        # rápida espere detrás de varios vídeos largos.
        self.pool.setMaxThreadCount(32)
        self.active = 0
        self._ids = itertools.count(1)
        self._jobs = {}

    def submit(self, op, files):
        files = list(files)
        job_id = next(self._ids)
        self.started.emit(job_id, op, files)
        self._set_active(self.active + 1)
        if op.main_thread:
            QTimer.singleShot(0, lambda: self._finish(job_id, op, *op.execute(files, self.ctx)))
            return job_id
        job = _Job(job_id, op, files, self.ctx)
        job.setAutoDelete(False)
        self._jobs[job_id] = job
        job.signals.progress.connect(self._progress)
        job.signals.finished.connect(self._finish)
        self.pool.start(job)
        return job_id

    def cancel(self, job_id):
        job = self._jobs.get(job_id)
        if job:
            job.task.cancel()

    def _progress(self, job_id, value):
        self.progress.emit(job_id, value)

    def _finish(self, job_id, op, outputs, errors):
        self._jobs.pop(job_id, None)
        self._set_active(self.active - 1)
        self.done.emit(job_id, op, outputs, errors)

    def _set_active(self, n):
        self.active = max(0, n)
        self.busy_changed.emit(self.active)
