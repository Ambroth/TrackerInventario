# -*- coding: utf-8 -*-
"""Pruebas con datos simulados. Ejecutar: python -m unittest discover -s tests -v"""
import hashlib
import os
import sys
import tempfile
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [RAIZ, os.path.join(RAIZ, "demo")]
import tracker as t                                            # noqa: E402
from generar_demo import ARTS, MINV, escribir, mov, registro   # noqa: E402

D0, D1, D2 = "20260110", "20260111", "20260112"
NOTA = {"user": "0900"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = lambda x: os.path.join(self.tmp.name, x)
        self.m1, self.m2, self.arts, b1, b2 = p("M1.DBF"), p("M2.DBF"), p("ARTS.DBF"), p("1.db"), p("2.db")
        escribir(self.arts, ARTS, [registro(ARTS, [k, "Artículo ñ " + k, 5]) for k in ("001", "0001", "002")])
        self.cfg = {"almacen": "1", "almacen2": "", "codificacion": "cp850", "hora_completa": "25", "minv2": self.m2,
                    "usuario_nota": "900", "tipos_venta2": ["N", "F", "R", "DV"], "dias_pendientes": "7"}
        for b in (b1, b2):
            t.crear_base(b)
        self.l1 = t.Lector(self.cfg, "SAIT 1", self.m1, self.arts, b1)
        self.l2 = t.Lector(self.cfg, "SAIT 2", self.m2, self.arts, b2)
        self.c1, self.c2 = t.conectar(b1), t.conectar(b2)
        self.c1.execute("ATTACH DATABASE ? AS s2", (b2,))
        self.addCleanup(self.c2.close)
        self.addCleanup(self.c1.close)
        self.l1.leer_arts(self.c1)
        self.l2.leer_arts(self.c2)
        self.c1.commit()
        self.c2.commit()

    def leer(self, s1, s2=()):
        escribir(self.m1, MINV, list(s1))
        escribir(self.m2, MINV, list(s2))
        r = self.l1.ciclo(self.c1)
        self.c1.commit()
        self.l2.ciclo(self.c2)
        self.c2.commit()
        return r

    def ver(self, f):
        a = t.articulos(self.c1, "1", f)
        res = t.completar(self.c1, self.cfg, f, a)
        al = t.alertas(self.c1, self.cfg, f, a, res)
        for x in a:             # el flujo del dia siempre termina en la existencia estimada
            fl = t.flujo(self.c1, self.cfg, x["numart"], f)
            self.assertAlmostEqual(fl["filas"][-1]["saldo"] if fl["filas"] else fl["inicio"], x["est"])
        return {x["numart"]: x for x in a}, [x["tipo"] for x in al]


class Lectura(Base):
    def test_existencia_por_fecha_almacen_y_borrados(self):
        self.leer([mov("001", D0, 10, "PR", "1"), mov("0001", D0, 3, "PR", "2"), mov("001", D1, -4, "N", "3"),
                   mov("001", D1, 99, "PR", "4", alm="2"), mov("001", D1, 50, "PR", "5", borrado=True), mov("001", D2, 7, "PR", "6")])
        a, _ = self.ver(D1)
        self.assertEqual((a["001"]["inicio"], a["001"]["final"], a["0001"]["final"]), (10, 6, 3))
        self.assertEqual(a["001"]["descr"], "Artículo ñ 001")

    def test_registro_incompleto_se_relee(self):
        ok = mov("001", D0, 10, "PR", "1")
        self.assertEqual(self.leer([ok, b" " * len(ok)])[4], 1)
        self.assertEqual(self.leer([ok, mov("001", D0, 5, "PR", "2")])[2], 1)
        self.assertEqual(self.ver(D0)[0]["001"]["final"], 15)

    def test_cambio_borrado_y_compactacion(self):
        r = [mov("001", D0, i, "PR", str(i)) for i in range(1, 6)]
        self.leer(r)
        r[4] = mov("001", D0, 5, "PR", "5", borrado=True)
        self.assertEqual(self.leer(r)[3], 1)
        self.assertEqual(self.c1.execute("SELECT COUNT(*) FROM cambio").fetchone()[0], 1)
        self.assertEqual(self.leer(r[:4])[0], "tabla compactada")
        self.assertEqual(self.ver(D0)[0]["001"]["final"], 10)

    def test_no_modifica_sait(self):
        self.leer([mov("001", D0, 1, "PR", "1")])
        h = lambda: [hashlib.sha256(open(p, "rb").read()).digest() for p in (self.m1, self.m2, self.arts)]
        antes = h()
        self.l1.ciclo(self.c1)
        self.l1.leer_arts(self.c1)
        self.assertEqual(antes, h())


class Sait2(Base):
    S1 = [mov("001", D0, 100, "PR", "1"), mov("002", D0, 100, "PR", "2")]
    S2 = [mov("001", D1, -60, "N", "A"), mov("001", D1, 99, "ET", "B"), mov("ABONO", D1, -1, "N", "C")]

    def test_estimada_no_cambia_con_la_nota_global(self):
        self.leer(self.S1, self.S2)
        self.assertEqual(self.ver(D1)[0]["001"]["est"], 40)
        for notas, aviso in (([-60], False), ([-58], True), ([-60, -60], True)):
            self.leer(self.S1 + [mov("001", D1, c, "N", "G%d" % i, **NOTA) for i, c in enumerate(notas)], self.S2)
            a, al = self.ver(D1)
            self.assertEqual(a["001"]["est"], 40)
            self.assertEqual("Nota global distinta a SAIT 2" in al, aviso)

    def test_dia_previo_sin_nota_sigue_pendiente(self):
        self.leer(self.S1, self.S2)
        self.assertEqual(self.ver(D2)[0]["001"]["est"], 40)

    def test_clave_equivocada_en_nota(self):
        self.leer(self.S1 + [mov("002", D1, -60, "N", "G", **NOTA)], self.S2)
        a, al = self.ver(D1)
        self.assertEqual((a["001"]["est"], a["002"]["est"]), (40, 100))
        self.assertEqual(al.count("Nota global distinta a SAIT 2"), 2)


class Avisos(Base):
    def test_negativa_repetida_y_ci_igual_a_st(self):
        self.leer([mov("001", D0, -1, "N", "1"), mov("002", D0, 40, "PR", "2", "0700"), mov("002", D0, 40, "PR", "3", "0705"),
                   mov("002", D0, -5, "ST", "4", cli="S2"), mov("002", D0, -5, "CI", "5")])
        al = self.ver(D0)[1]
        for x in ("Existencia negativa", "Posible PR repetida", "CI igual a un ST"):
            self.assertIn(x, al)


if __name__ == "__main__":
    unittest.main()
