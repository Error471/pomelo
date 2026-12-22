"""Lo que NO puede cambiar: opciones ofrecidas, nombres de salida y originales intactos."""
import json
import unittest
from pathlib import Path

from base import Caso, registry

OPCIONES = Path(__file__).with_name("opciones.json")


def tabla(carpeta):
    """Opciones que ofrece Pomelo para cada extensión, con uno y con dos archivos."""
    from pomelo.ops import archives, documents, images, media
    exts = sorted(images.IMAGE_IN | media.AUDIO_IN | media.VIDEO_IN | documents.WORD_IN | documents.TEXT_IN
                  | documents.HTML_IN | documents.SHEET_IN | documents.SLIDE_IN | documents.SUB_IN
                  | archives.ARCH_IN | {"pdf", "xyz"})
    res = {}
    for e in exts:
        a, b = carpeta / f"a.{e}", carpeta / f"b.{e}"
        a.touch()
        b.touch()
        res[e] = {str(len(fs)): {m: [o.id for o in registry.operations_for(m, fs)] for m in registry.MODES}
                  for fs in ([a], [a, b])}
    return res


class Conservar(Caso):
    def test_mismas_opciones_para_cada_formato(self):
        self.assertEqual(tabla(self.dir), json.loads(OPCIONES.read_text(encoding="utf-8")))

    def test_imagenes_se_abren_y_conservan_tamano(self):
        from PIL import Image
        src = self.imagen("foto.png")
        antes = src.read_bytes()
        for t in ("jpg", "webp", "avif", "heic", "bmp", "tiff", "gif"):
            with self.subTest(t):
                out, = self.ejecutar(f"img.{t}", [src])
                self.assertEqual(out.name, f"foto.{t}")
                with Image.open(out) as im:
                    self.assertEqual(im.size, (320, 200))
        self.assertEqual(src.read_bytes(), antes)

    def test_nunca_sobrescribe(self):
        src = self.imagen("foto.png")
        a, = self.ejecutar("img.jpg", [src])
        antes = a.read_bytes()
        b, = self.ejecutar("img.jpg", [src])
        self.assertEqual((a.name, b.name), ("foto.jpg", "foto (1).jpg"))
        self.assertEqual(a.read_bytes(), antes)

    def test_pdf_a_imagenes_en_orden(self):
        carpeta, = self.ejecutar("pdf.png", [self.pdf("doc.pdf", 12)])
        self.assertEqual(sorted(p.name for p in carpeta.iterdir()), [f"doc - {i:02d}.png" for i in range(1, 13)])

    def test_pdf_a_pptx_y_txt(self):
        from pptx import Presentation
        src = self.pdf("doc.pdf", 3)
        pptx, = self.ejecutar("pdf.pptx", [src])
        self.assertEqual(len(Presentation(str(pptx)).slides), 3)
        txt, = self.ejecutar("pdf.txt", [src])
        texto = txt.read_text(encoding="utf-8")
        self.assertLess(texto.index("numero 1"), texto.index("numero 3"))

    def test_csv_a_xlsx_conserva_tipos(self):
        import openpyxl
        src = self.dir / "d.csv"
        src.write_text("id;precio;codigo\n1;2,5;007\n", encoding="utf-8")
        out, = self.ejecutar("sheet.xlsx", [src])
        filas = list(openpyxl.load_workbook(out).active.iter_rows(values_only=True))
        self.assertEqual(filas, [("id", "precio", "codigo"), (1, 2.5, "007")])


if __name__ == "__main__":
    unittest.main()
