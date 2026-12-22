"""Utilidades comunes: configuración aislada (no toca la real) y archivos de ejemplo generados."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
_tmp_appdata = tempfile.TemporaryDirectory(prefix="pomelo-test-", ignore_cleanup_errors=True)
os.environ["APPDATA"] = _tmp_appdata.name
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication  # noqa: E402

QAPP = QApplication.instance() or QApplication([])

from pomelo import config, registry, utils  # noqa: E402

registry.load_all()


def op(op_id):
    return next(o for o in registry.OPERATIONS if o.id == op_id)


class Caso(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="pomelo-test-", ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name) / "origen"
        self.dir.mkdir()
        self.salida = Path(t.name) / "salida"

    def ctx(self, **extra):
        return registry.Context({**config.load(), "output_dir": str(self.salida), **extra})

    def ejecutar(self, op_id, files, **extra):
        outs, errs = op(op_id).execute([Path(f) for f in files], self.ctx(**extra))
        self.assertEqual(errs, [])
        return [Path(o) for o in outs]

    # --- Archivos de ejemplo ---

    def imagen(self, nombre, size=(320, 200), color=(200, 80, 40)):
        from PIL import Image
        f = self.dir / nombre
        Image.new("RGB", size, color).save(f)
        return f

    def pdf(self, nombre, paginas=3):
        import pymupdf
        f = self.dir / nombre
        with pymupdf.open() as d:
            for i in range(paginas):
                d.new_page().insert_text((72, 72), f"Pagina numero {i + 1}", fontsize=20)
            d.save(f)
        return f

    def video(self, nombre, segundos=2, size="320x240", args=("-c:v", "libx264", "-preset", "ultrafast",
                                                            "-pix_fmt", "yuv420p", "-c:a", "aac")):
        f = self.dir / nombre
        subprocess.run([utils.ffmpeg_exe(), "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=s={size}:r=25:d={segundos}",
                        "-f", "lavfi", "-i", f"sine=d={segundos}", *args, str(f)], check=True)
        return f

    def huella_video(self, f):
        """Hash de los paquetes de vídeo tal cual están guardados: solo coincide si no se ha recomprimido."""
        r = subprocess.run([utils.ffmpeg_exe(), "-loglevel", "error", "-i", str(f), "-map", "0:v:0", "-c", "copy",
                            "-bsf:v", "h264_mp4toannexb", "-f", "h264", "-"], capture_output=True, check=True)
        import hashlib
        return hashlib.sha256(r.stdout).hexdigest()

    def info(self, f):
        return subprocess.run([utils.ffmpeg_exe(), "-hide_banner", "-i", str(f)], capture_output=True).stderr.decode(
            "utf-8", "replace")
