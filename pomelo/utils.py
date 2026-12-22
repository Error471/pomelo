import importlib.util
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

from .tasks import claim

IS_WIN = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0
MULTI_EXT = ("tar.gz", "tar.bz2", "tar.xz")


# --- Nombres y rutas ---

def ext(p) -> str:
    name = Path(p).name.lower()
    for m in MULTI_EXT:
        if name.endswith("." + m):
            return m
    return Path(p).suffix.lower().lstrip(".")


def stem(p) -> str:
    p = Path(p)
    if p.is_dir():
        return p.name
    e = ext(p)
    return p.name[: -(len(e) + 1)] if e else p.name


def unique_path(path, is_dir: bool = False) -> Path:
    path = Path(path)
    if claim(path):
        return path
    if is_dir:
        base, suf = path.name, ""
    else:
        e = ext(path)
        base, suf = (path.name[: -(len(e) + 1)], f".{e}") if e else (path.name, "")
    i = 1
    while True:
        cand = path.with_name(f"{base} ({i}){suf}")
        if claim(cand):
            return cand
        i += 1


def all_ext(files, exts) -> bool:
    return bool(files) and all(f.is_file() and ext(f) in exts for f in files)


# --- Procesos externos ---

def _popen(cmd):
    return subprocess.Popen([str(c) for c in cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)


def _fail(code, lines):
    raise RuntimeError("\n".join(lines[-4:]) or f"El proceso terminó con código {code}")


def run_cmd(cmd, ctx):
    with _popen(cmd) as proc, ctx.task.process(proc):
        _, err = proc.communicate()
    ctx.task.check()
    if proc.returncode != 0:
        _fail(proc.returncode, err.decode("utf-8", "replace").strip().splitlines())


_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_LEVEL = re.compile(r"\[(?:error|fatal|panic)\] ")


def run_ffmpeg(cmd, ctx=None):
    """Ejecuta FFmpeg informando del avance: la duración sale por stderr y el tiempo procesado por stdout."""
    if ctx is None:
        from .registry import Context
        ctx = Context({})
    cmd = [cmd[0], "-loglevel", "level+info", "-nostats", "-progress", "pipe:1", *cmd[1:]]
    errors, duration = [], [0.0]

    def read_log(stream):
        for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip()
            if _LEVEL.search(line):
                errors.append(_LEVEL.sub("", line))
            elif not duration[0] and (m := _DURATION.search(line)):
                duration[0] = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])

    with _popen(cmd) as proc, ctx.task.process(proc):
        reader = threading.Thread(target=read_log, args=(proc.stderr,), daemon=True)
        reader.start()
        for raw in proc.stdout:
            key, _, value = raw.decode("ascii", "replace").strip().partition("=")
            if key == "out_time_us" and duration[0] and value.lstrip("-").isdigit():
                ctx.task.step(ctx.index, max(0.0, min(0.99, int(value) / 1e6 / duration[0])))
        proc.wait()
        reader.join()
    ctx.task.check()
    if proc.returncode != 0:
        _fail(proc.returncode, errors)


def _bundled_ffmpeg():
    # Se busca a mano porque imageio_ffmpeg ejecuta «ffmpeg -version» cada vez y retrasa el arranque
    spec = importlib.util.find_spec("imageio_ffmpeg")
    for folder in (spec.submodule_search_locations or ()) if spec else ():
        for cand in sorted(Path(folder, "binaries").glob("ffmpeg*.exe" if IS_WIN else "ffmpeg*")):
            return str(cand)
    return None


@lru_cache(maxsize=1)
def ffmpeg_exe():
    if found := os.environ.get("IMAGEIO_FFMPEG_EXE") or _bundled_ffmpeg():
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


# --- LibreOffice ---

CUSTOM_SOFFICE = ""
_soffice_cache = None
_soffice_checked = 0.0


def _registry_soffice():
    import winreg
    keys = (
        (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\soffice.exe", False),
        (r"SOFTWARE\LibreOffice\UNO\InstallPath", True),
    )
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for sub, is_dir in keys:
                try:
                    with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | view) as k:
                        value, _ = winreg.QueryValueEx(k, "")
                except OSError:
                    continue
                cand = Path(str(value).strip('"'))
                if is_dir:
                    cand = cand / "soffice.exe"
                if cand.is_file():
                    return str(cand)
    return None


def _fixed_drives():
    import ctypes
    import string
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        root = f"{letter}:\\"
        if mask >> i & 1 and ctypes.windll.kernel32.GetDriveTypeW(root) == 3:
            yield Path(root)


def _find_soffice():
    if CUSTOM_SOFFICE and Path(CUSTOM_SOFFICE).is_file():
        return CUSTOM_SOFFICE
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    if not IS_WIN:
        return None
    try:
        found = _registry_soffice()
        if found:
            return found
    except Exception:
        pass
    bases = [Path(os.environ[v]) for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA")
             if os.environ.get(v)]
    try:
        for drive in _fixed_drives():
            bases += [drive / "Program Files", drive / "Program Files (x86)", drive]
    except Exception:
        pass
    for base in bases:
        for pattern in ("LibreOffice*/program/soffice.exe", "Programs/LibreOffice*/program/soffice.exe"):
            for cand in base.glob(pattern):
                if cand.is_file():
                    return str(cand)
    return None


def soffice_exe(refresh: bool = False):
    """Ruta a soffice.exe. Si no está, se vuelve a buscar cada pocos segundos (detecta instalaciones nuevas)."""
    global _soffice_cache, _soffice_checked
    if _soffice_cache and not refresh:
        if Path(_soffice_cache).is_file():
            return _soffice_cache
        _soffice_cache = None
    now = time.monotonic()
    if refresh or now - _soffice_checked > 10:
        _soffice_checked = now
        _soffice_cache = _find_soffice()
    return _soffice_cache


def set_custom_soffice(path: str):
    global CUSTOM_SOFFICE, _soffice_cache
    CUSTOM_SOFFICE = path or ""
    _soffice_cache = None
    soffice_exe(refresh=True)


@lru_cache(maxsize=None)
def has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


REQUIREMENT_LABELS = {"ffmpeg": "FFmpeg", "libreoffice": "LibreOffice"}


def requirement_ok(req: str) -> bool:
    if req == "ffmpeg":
        return ffmpeg_exe() is not None
    if req == "libreoffice":
        return soffice_exe() is not None
    if req.startswith("py:"):
        return has_module(req[3:])
    return True


def requirement_label(req: str) -> str:
    return REQUIREMENT_LABELS.get(req, req[3:] if req.startswith("py:") else req)


# --- Sistema ---

def reveal_in_explorer(path):
    path = Path(path)
    if IS_WIN:
        subprocess.Popen(f'explorer /select,"{path}"')
    else:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent if path.is_file() else path)))


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel
