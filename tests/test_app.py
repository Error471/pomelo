"""La app arrancada como la abre el usuario ofrece todas las opciones, no solo las que carga antes algún módulo."""
import json
import subprocess
import sys
import unittest

from base import RAIZ, Caso, registry

CODIGO = """
import json
from PySide6.QtWidgets import QApplication
q = QApplication([])
import pomelo.app as app
app.SERVER_NAME = "Pomelo-prueba"
a = app.PomeloApp(q, start_in_tray=True)
a.tray.hide()
print(json.dumps([o.id for o in app.registry.OPERATIONS]), flush=True)
import os; os._exit(0)
"""


class App(Caso):
    def test_la_app_registra_todas_las_opciones(self):
        r = subprocess.run([sys.executable, "-B", "-c", CODIGO], cwd=RAIZ, capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout or "[]"), [o.id for o in registry.OPERATIONS], r.stderr)


if __name__ == "__main__":
    unittest.main()
