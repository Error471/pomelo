from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import tasks

from .utils import requirement_label, requirement_ok, stem, unique_path

MODES = ("convert", "tools", "actions")
MODE_LABELS = {"convert": "Convertir", "tools": "Herramientas", "actions": "Acciones"}


@dataclass
class Context:
    config: dict
    task: tasks.Task = field(default_factory=tasks.Task)
    index: int = 0

    def for_task(self, task, index=0):
        return replace(self, task=task, index=index)

    def progress(self, value: float):
        """Avance (0–1) del archivo en curso; de paso, corta si se ha cancelado."""
        self.task.check()
        self.task.step(self.index, value)

    def slot(self, name):
        return tasks.slot(name, self.task)

    def folder_for(self, src) -> Path:
        custom = self.config.get("output_dir") or ""
        folder = Path(custom) if custom else Path(src).parent
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def out(self, src, new_ext: str, suffix: str = "") -> Path:
        return unique_path(self.folder_for(src) / f"{stem(src)}{suffix}.{new_ext}")

    @property
    def quality(self) -> int:
        return int(self.config.get("image_quality", 90))


@dataclass
class Operation:
    id: str
    label: str
    mode: str
    group: str
    accepts: Callable[[list], bool]
    func: Callable
    per_file: bool = True
    requires: tuple = ()
    main_thread: bool = False
    notify: bool = True
    slot: str = "light"  # turno que ocupa (tasks.SLOTS); None si la función pide el suyo

    def missing(self) -> list:
        return [requirement_label(r) for r in self.requires if not requirement_ok(r)]

    @property
    def available(self) -> bool:
        return not self.missing()

    def execute(self, files, ctx):
        missing = self.missing()
        if missing:
            return [], [(None, f"Necesitas instalar: {', '.join(missing)}")]
        batches = [[f] for f in files] if self.per_file else [list(files)]
        task = ctx.task
        task.start(len(batches))

        def run(i):
            return self._run_batch(batches[i], ctx.for_task(task, i))

        if self.main_thread or len(batches) == 1:
            results = [run(i) for i in range(len(batches))]
        else:
            with ThreadPoolExecutor(min(tasks.WORKERS, len(batches))) as pool:
                results = list(pool.map(run, range(len(batches))))
        outputs = [o for outs, _ in results for o in outs]
        errors = [(b[0] if self.per_file else None, msg) for b, (_, msg) in zip(batches, results)
                  if msg and msg != tasks.CANCELLED]
        if any(msg == tasks.CANCELLED for _, msg in results):
            errors.insert(0, (None, tasks.CANCELLED))
        return outputs, errors

    def _run_batch(self, batch, ctx):
        actions = self.mode == "actions"
        try:
            with tasks.slot(None if self.main_thread else self.slot, ctx.task), tasks.outputs(cleanup=not actions):
                ctx.task.check()
                res = self.func(batch[0] if self.per_file else batch, ctx)
                ctx.task.check()
            ctx.task.step(ctx.index, 1.0)
        except Exception as exc:  # noqa: BLE001
            return [], str(exc) or exc.__class__.__name__
        if res is None:
            return [], None
        return (list(res) if isinstance(res, (list, tuple)) else [res]), None


OPERATIONS: list = []


def register(**kw) -> Operation:
    op = Operation(**kw)
    OPERATIONS.append(op)
    return op


def operations_for(mode: str, files) -> list:
    files = [Path(f) for f in files]
    result = []
    for op in OPERATIONS:
        if op.mode != mode:
            continue
        try:
            if op.accepts(files):
                result.append(op)
        except Exception:
            pass
    return result


def load_all():
    # Sin atajos: cada módulo se registra solo una vez, y alguno puede estar ya importado
    from .ops import images, media, documents, archives, actions  # noqa: F401
