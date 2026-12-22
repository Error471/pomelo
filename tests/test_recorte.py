"""Un vídeo recortado guarda dentro lo que se quitó: al convertirlo no puede volver a aparecer."""
import subprocess
import unittest

from base import Caso, utils


class Recorte(Caso):
    def fotogramas(self, f, *opciones):
        r = subprocess.run([utils.ffmpeg_exe(), "-loglevel", "error", *opciones, "-i", str(f), "-map", "0:v",
                            "-f", "framemd5", "-"], capture_output=True, text=True, check=True)
        return sum(not ln.startswith("#") for ln in r.stdout.splitlines())

    def test_no_reaparece_lo_recortado(self):
        largo = self.video("largo.mp4", segundos=8)
        corto = self.dir / "corto.mp4"
        subprocess.run([utils.ffmpeg_exe(), "-loglevel", "error", "-ss", "5", "-i", str(largo), "-t", "2",
                        "-c", "copy", str(corto)], check=True)
        visibles = self.fotogramas(corto)
        self.assertGreater(self.fotogramas(corto, "-ignore_editlist", "1"), visibles + 25)  # hay material oculto
        for t in ("mkv", "mov"):
            with self.subTest(t):
                out, = self.ejecutar(f"video.{t}", [corto])
                extra = ["-ignore_editlist", "1"] if t == "mov" else []
                self.assertLessEqual(self.fotogramas(out, *extra), visibles + 3)


if __name__ == "__main__":
    unittest.main()
