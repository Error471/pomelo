"""Lo que tiene que mejorar. Comprueba el comportamiento, no cronómetros: así no falla en un PC más lento."""
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from base import RAIZ, Caso, op, registry, utils


def operacion(func, **kw):
    return registry.Operation(id="t", label="t", mode="tools", group="file", accepts=bool, func=func, **kw)


class Lotes(Caso):
    def test_varios_archivos_a_la_vez(self):
        barrera = threading.Barrier(2)

        def func(f, ctx):
            barrera.wait(timeout=3)  # solo se supera si hay dos archivos en marcha a la vez
            return f
        files = [Path("a"), Path("b")]
        self.assertEqual(operacion(func).execute(files, self.ctx()), (files, []))

    def test_un_fallo_no_para_el_resto_y_se_respeta_el_orden(self):
        def func(f, ctx):
            if f.name == "2":
                raise RuntimeError("roto")
            return f
        files = [Path(str(i)) for i in range(6)]
        outs, errs = operacion(func).execute(files, self.ctx())
        self.assertEqual([o.name for o in outs], ["0", "1", "3", "4", "5"])
        self.assertEqual(errs, [(files[2], "roto")])

    def test_mismo_nombre_de_salida_no_se_pisa(self):
        files = [self.imagen(f"foto.{e}", color=c) for e, c in
                 (("png", (255, 0, 0)), ("bmp", (0, 255, 0)), ("tiff", (0, 0, 255)))]
        outs = self.ejecutar("img.webp", files)
        self.assertEqual(sorted(o.name for o in outs), ["foto (1).webp", "foto (2).webp", "foto.webp"])
        from PIL import Image
        colores = []
        for o in outs:
            with Image.open(o) as im:
                r = im.convert("RGB").getpixel((5, 5))
            colores.append(r.index(max(r)))
        self.assertEqual(colores, [0, 1, 2])  # cada salida sale de su original


class Video(Caso):
    def test_mp4_a_mkv_y_mov_no_recomprime(self):
        src = self.video("v.mp4")
        for t in ("mkv", "mov"):
            with self.subTest(t):
                out, = self.ejecutar(f"video.{t}", [src])
                self.assertEqual(self.huella_video(out), self.huella_video(src))
                self.assertIn("Audio: aac", self.info(out))

    def test_codec_no_compatible_si_se_recomprime(self):
        src = self.video("v.avi", args=("-c:v", "mpeg4", "-c:a", "libmp3lame"))
        out, = self.ejecutar("video.mp4", [src])
        self.assertIn("Video: h264", self.info(out))
        self.assertIn("yuv420p", self.info(out))

    def test_sin_gpu_usa_el_procesador(self):
        out, = self.ejecutar("video.compress", [self.video("v.mp4")], gpu_video=False)
        self.assertIn(b"x264 - core", out.read_bytes())

    def test_con_gpu_usa_la_grafica(self):
        from pomelo.ops import media
        if not media.gpu_encoder():
            self.skipTest("este equipo no tiene codificador por GPU")
        out, = self.ejecutar("video.compress", [self.video("v.mp4")], gpu_video=True)
        self.assertIn("Video: h264", self.info(out))
        self.assertNotIn(b"x264 - core", out.read_bytes())

    def test_si_la_gpu_falla_sigue_con_el_procesador(self):
        from pomelo.ops import media
        with mock.patch.object(media, "gpu_encoder", return_value="h264_no_existe"):
            out, = self.ejecutar("video.compress", [self.video("v.mp4")], gpu_video=True)
        self.assertIn(b"x264 - core", out.read_bytes())

    def test_un_error_no_deja_archivos_a_medias(self):
        from pomelo.ops import media
        src = self.video("v.mp4")
        out = self.dir / "mal.ogg"
        with self.assertRaises(RuntimeError):
            media.ffmpeg(src, out, ["-c", "copy"])  # H.264 no cabe en un OGG
        self.assertFalse(out.exists())


class Interfaz(Caso):
    def test_arranque_sin_cargar_los_motores(self):
        code = ("import sys; import pomelo.app; from pomelo import registry; registry.load_all();"
                "print([m for m in ('PIL','pillow_heif','numpy','pymupdf','openpyxl') if m in sys.modules])")
        r = subprocess.run([sys.executable, "-c", code], cwd=RAIZ, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "[]", r.stderr)

    def test_dibujar_la_rueda_no_busca_programas_en_disco(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QPixmap
        from pomelo.overlay import WheelOverlay
        w = WheelOverlay(self.ctx().config)
        w.show_for_files([self.pdf("doc.pdf", 1)], "convert", QPoint(400, 400))
        self.addCleanup(w.dismiss)
        w.hover = 0
        pm = QPixmap(w.size())
        with mock.patch.object(registry, "requirement_ok", return_value=True) as req:
            for _ in range(5):
                w.render(pm)
        self.assertEqual(req.call_count, 0)


class ProgresoYCancelar(Caso):
    def _lanzar(self, al_progresar):
        from PySide6.QtCore import QEventLoop, QTimer
        from pomelo.jobs import JobManager
        src = self.video("largo.mp4", segundos=20, size="1280x720")
        jm = JobManager(self.ctx(gpu_video=False))
        visto, fin = [], []
        bucle = QEventLoop()

        def progreso(job_id, v):
            visto.append(v)
            al_progresar(jm, job_id)

        def hecho(_id, _op, outs, errs):
            fin.append((outs, errs))
            bucle.quit()
        jm.progress.connect(progreso)
        jm.done.connect(hecho)
        jm.submit(op("video.compress"), [src])
        QTimer.singleShot(60000, bucle.quit)
        bucle.exec()
        self.assertTrue(fin, "la tarea no terminó")
        return visto, fin[0]

    def test_informa_del_progreso(self):
        visto, (outs, errs) = self._lanzar(lambda *_: None)
        self.assertEqual((len(outs), errs), (1, []))
        self.assertGreater(len(visto), 2)
        self.assertEqual(visto, sorted(visto))
        self.assertTrue(all(0 <= v <= 1 for v in visto))

    def test_cancelar_para_y_no_deja_restos(self):
        visto, (outs, errs) = self._lanzar(lambda jm, job_id: jm.cancel(job_id))
        self.assertEqual(outs, [])
        self.assertEqual(errs[0][1], "Cancelado")
        self.assertLess(max(visto), 0.9)
        self.assertEqual([p for p in self.salida.rglob("*") if p.is_file()], [])


if __name__ == "__main__":
    unittest.main()
