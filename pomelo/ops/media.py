import re
import struct
import subprocess
from functools import lru_cache
from pathlib import Path

from ..registry import register
from ..utils import CREATE_NO_WINDOW, all_ext, ext, ffmpeg_exe, run_ffmpeg

AUDIO_IN = {"mp3", "m4a", "aac", "wav", "flac", "ogg", "oga", "opus", "aiff", "aif", "wma", "amr", "ac3"}
VIDEO_IN = {"mp4", "mov", "mkv", "webm", "avi", "wmv", "m4v", "flv", "mpg", "mpeg", "3gp", "ts", "mts", "m2ts"}
EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
FASTSTART = ["-movflags", "+faststart"]

AUDIO_TARGETS = {
    "mp3": ("MP3", ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]),
    "m4a": ("M4A", ["-vn", "-c:a", "aac", "-b:a", "192k"]),
    "wav": ("WAV", ["-vn", "-c:a", "pcm_s16le"]),
    "flac": ("FLAC", ["-vn", "-c:a", "flac"]),
    "ogg": ("OGG", ["-vn", "-c:a", "libvorbis", "-q:a", "5"]),
    "opus": ("Opus", ["-vn", "-c:a", "libopus", "-b:a", "128k"]),
    "aiff": ("AIFF", ["-vn", "-c:a", "pcm_s16be"]),
    "wma": ("WMA", ["-vn", "-c:a", "wmav2", "-b:a", "192k"]),
}
AUDIO_SAME = {"aiff": {"aif"}, "ogg": {"oga"}}

# MP4, MOV y MKV llevan H.264 (ver to_h264); el resto, sus propios códecs
H264_TARGETS = {"mp4": ("MP4", FASTSTART), "mov": ("MOV", []), "mkv": ("MKV", [])}
VIDEO_TARGETS = {
    "webm": ("WebM", ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-deadline", "good",
                      "-cpu-used", "4", "-row-mt", "1", "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k"]),
    "avi": ("AVI", ["-c:v", "mpeg4", "-q:v", "4", "-vf", EVEN, "-c:a", "libmp3lame", "-q:a", "3"]),
    "wmv": ("WMV", ["-c:v", "wmv2", "-b:v", "3M", "-vf", EVEN, "-c:a", "wmav2", "-b:a", "160k"]),
    "gif": ("GIF", ["-an", "-vf", "fps=12,scale='min(480,iw)':-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
                    "-loop", "0"]),
}
VIDEO_SAME = {"mp4": {"m4v"}, "mpg": {"mpeg"}}


def ffmpeg(src, out, args, ctx=None):
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("No se encontró FFmpeg")
    try:
        run_ffmpeg([exe, "-hide_banner", "-y", "-i", src, *args, out], ctx)
    except BaseException:
        Path(out).unlink(missing_ok=True)  # FFmpeg deja el archivo a medias
        raise
    return out


# --- H.264: copia directa, gráfica o procesador ---

def _gpu_args(encoder, crf):
    crf += 7 if crf >= 28 else 3  # medido con NVENC: peso y fidelidad parecidos a x264 con el crf original
    return {
        "h264_nvenc": ["-preset", "p5", "-rc", "vbr", "-cq", str(crf), "-b:v", "0"],
        "h264_qsv": ["-global_quality", str(crf)],
        "h264_amf": ["-quality", "balanced", "-rc", "cqp", "-qp_i", str(crf), "-qp_p", str(crf)],
    }.get(encoder, [])


@lru_cache(maxsize=1)
def gpu_encoder():
    """Codificador H.264 de la gráfica que funciona de verdad en este equipo, o None."""
    for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
        cmd = [ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i", "color=s=320x240:d=0.2",
               "-c:v", enc, *_gpu_args(enc, 23), "-pix_fmt", "yuv420p", "-f", "null", "-"]
        try:
            if subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                              creationflags=CREATE_NO_WINDOW).returncode == 0:
                return enc
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _atoms(fh, end):
    """Recorre los átomos de un MP4/MOV desde la posición actual: (tipo, inicio del contenido, fin)."""
    while (start := fh.tell()) + 8 <= end:
        size, kind = struct.unpack(">I4s", fh.read(8))
        body = start + 8
        if size == 1:
            size, body = struct.unpack(">Q", fh.read(8))[0], start + 16
        elif size == 0:
            size = end - start
        if size < body - start or start + size > end:
            raise ValueError("átomo no válido")
        yield kind, body, start + size
        fh.seek(start + size)


def _is_trimmed(src) -> bool:
    """¿El MP4/MOV lleva dentro material recortado que el reproductor no enseña?

    Los recortes rápidos (móvil, editores) solo cambian la lista de edición. Copiar el vídeo tal cual
    sacaría a la luz lo recortado. Ante la duda se responde que sí, y entonces se recomprime.
    """
    try:
        with open(src, "rb") as fh:
            def children(body, end):
                fh.seek(body)
                return {k: (b, e) for k, b, e in _atoms(fh, end)}

            def times(body):  # mvhd y mdhd: escala de tiempo y duración
                fh.seek(body)
                if fh.read(1) == b"\x01":
                    fh.seek(body + 20)
                    return struct.unpack(">IQ", fh.read(12))
                fh.seek(body + 12)
                return struct.unpack(">II", fh.read(8))

            size = Path(src).stat().st_size
            start, end = children(0, size)[b"moov"]
            movie_scale, _ = times(children(start, end)[b"mvhd"][0])
            fh.seek(start)
            traks = [(b, e) for k, b, e in _atoms(fh, end) if k == b"trak"]
            for trak in traks:
                parts = children(*trak)
                if b"edts" not in parts:
                    continue
                scale, duration = times(children(*parts[b"mdia"])[b"mdhd"][0])
                fh.seek(children(*parts[b"edts"])[b"elst"][0])
                version, count = struct.unpack(">B3xI", fh.read(8))
                fmt = ">Qq4x" if version == 1 else ">Ii4x"
                edits = [struct.unpack(fmt, fh.read(struct.calcsize(fmt))) for _ in range(count)]
                edits = [(length / movie_scale, at / scale) for length, at in edits if at >= 0]
                if len(edits) != 1:
                    return True
                length, at = edits[0]
                # Unas décimas son normales: retardo de los fotogramas B y del códec de audio
                if at > 0.2 or (length and duration / scale - at - length > 0.2):
                    return True
        return False
    except (OSError, ValueError, KeyError, struct.error, ZeroDivisionError):
        return True


def _copy_args(src, target, audio):
    """Argumentos para pasar el vídeo tal cual al nuevo contenedor, o None si hay que recomprimir.

    Solo se copia si ya es H.264 de 8 bits, lo mismo que se generaría.
    """
    if ext(src) not in ("mp4", "m4v", "mov", "mkv", "flv"):
        return None
    if ext(src) in ("mp4", "m4v", "mov") and _is_trimmed(src):
        return None
    info = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(src)], stdin=subprocess.DEVNULL,
                          capture_output=True, creationflags=CREATE_NO_WINDOW).stderr.decode("utf-8", "replace")
    videos = re.findall(r"Stream #.*?: Video: (.*)", info)
    if len(videos) != 1 or not re.match(r"h264\b.*\byuv420p\b", videos[0]):
        return None
    if target == "mkv" and "displaymatrix" in info:  # muchos reproductores ignoran el giro en MKV
        return None
    codecs = re.findall(r"Stream #.*?: Audio: (\w+)", info)
    return ["-c:v", "copy", *(["-c:a", "copy"] if all(a == "aac" for a in codecs) else audio)]


def to_h264(src, ctx, target, suffix="", crf=23, vf=EVEN, audio="160k", extra=(), copy=False):
    out = ctx.out(src, target, suffix)
    sound = ["-c:a", "aac", "-b:a", audio]
    direct = _copy_args(src, target, sound) if copy else None
    if direct:
        try:
            return ffmpeg(src, out, [*direct, *extra], ctx)
        except RuntimeError:
            pass
    common = ["-pix_fmt", "yuv420p", "-vf", vf, *sound, *extra]
    with ctx.slot("video"):
        encoder = gpu_encoder() if ctx.config.get("gpu_video", True) else None
        if encoder:
            try:
                return ffmpeg(src, out, ["-c:v", encoder, *_gpu_args(encoder, crf), *common], ctx)
            except RuntimeError:
                pass  # tamaño no admitido, controlador antiguo…: se hace con el procesador
        return ffmpeg(src, out, ["-c:v", "libx264", "-crf", str(crf), "-preset", "medium", *common], ctx)


def _audio_job(target, args, suffix=""):
    return lambda src, ctx: ffmpeg(src, ctx.out(src, target, suffix), args, ctx)


def _video_job(target, args):
    def run(src, ctx):
        with ctx.slot("video"):
            return ffmpeg(src, ctx.out(src, target), args, ctx)
    return run


def _not_same(files, target, same):
    s = same.get(target, set()) | {target}
    return not all(ext(f) in s for f in files)


# --- Conversiones ---

for _t, (_label, _args) in AUDIO_TARGETS.items():
    register(id=f"audio.{_t}", label=_label, mode="convert", group="audio", requires=("ffmpeg",),
             accepts=lambda f, t=_t: all_ext(f, AUDIO_IN) and _not_same(f, t, AUDIO_SAME),
             func=_audio_job(_t, _args))

for _t, (_label, _args) in {**H264_TARGETS, **VIDEO_TARGETS}.items():
    _in = VIDEO_IN | ({"gif"} if _t in ("mp4", "webm") else set())
    register(id=f"video.{_t}", label=_label, mode="convert", group="video", requires=("ffmpeg",), slot=None,
             accepts=lambda f, t=_t, i=_in: all_ext(f, i) and _not_same(f, t, VIDEO_SAME),
             func=(lambda src, ctx, t=_t, x=_args: to_h264(src, ctx, t, extra=x, copy=True))
             if _t in H264_TARGETS else _video_job(_t, _args))

for _t in ("mp3", "m4a", "wav"):
    _label, _args = AUDIO_TARGETS[_t]
    register(id=f"video.audio.{_t}", label=f"{_label} (audio)", mode="convert", group="audio",
             requires=("ffmpeg",), accepts=lambda f: all_ext(f, VIDEO_IN), func=_audio_job(_t, _args))


# --- Herramientas ---

def _audio_args(path):
    e = {"aif": "aiff", "oga": "ogg"}.get(ext(path), ext(path))
    return (e, AUDIO_TARGETS[e][1]) if e in AUDIO_TARGETS else ("m4a", AUDIO_TARGETS["m4a"][1])


def compress_video(src, ctx):
    return to_h264(src, ctx, "mp4", " (comprimido)", crf=28, vf="scale='trunc(min(1920,iw)/2)*2':-2",
                   audio="128k", extra=FASTSTART)


def to_720p(src, ctx):
    return to_h264(src, ctx, "mp4", " (720p)", vf="scale=-2:'trunc(min(720,ih)/2)*2'", extra=FASTSTART)


def mute(src, ctx):
    return ffmpeg(src, ctx.out(src, ext(src), " (sin audio)"), ["-c:v", "copy", "-an"], ctx)


def normalize(src, ctx):
    e, args = _audio_args(src)
    return ffmpeg(src, ctx.out(src, e, " (normalizado)"), ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11", *args], ctx)


def mono(src, ctx):
    e, args = _audio_args(src)
    return ffmpeg(src, ctx.out(src, e, " (mono)"), ["-ac", "1", *args], ctx)


def compress_audio(src, ctx):
    return ffmpeg(src, ctx.out(src, "mp3", " (comprimido)"), ["-vn", "-c:a", "libmp3lame", "-b:a", "128k"], ctx)


_video = lambda f: all_ext(f, VIDEO_IN)  # noqa: E731
_audio = lambda f: all_ext(f, AUDIO_IN)  # noqa: E731
register(id="video.compress", label="Comprimir vídeo", mode="tools", group="video", slot=None,
         requires=("ffmpeg",), accepts=_video, func=compress_video)
register(id="video.720", label="Reducir a 720p", mode="tools", group="video", slot=None,
         requires=("ffmpeg",), accepts=_video, func=to_720p)
register(id="video.mute", label="Quitar audio", mode="tools", group="video",
         requires=("ffmpeg",), accepts=_video, func=mute)
register(id="audio.normalize", label="Normalizar volumen", mode="tools", group="audio",
         requires=("ffmpeg",), accepts=_audio, func=normalize)
register(id="audio.mono", label="Pasar a mono", mode="tools", group="audio",
         requires=("ffmpeg",), accepts=_audio, func=mono)
register(id="audio.compress", label="Comprimir audio", mode="tools", group="audio",
         requires=("ffmpeg",), accepts=_audio, func=compress_audio)
