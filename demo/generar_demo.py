# -*- coding: utf-8 -*-
"""Genera tablas FoxPro SIMULADAS de SAIT 1 y SAIT 2 para probar el tracker sin datos reales."""
import os
import shutil
import struct
from datetime import date, timedelta

AQUI = os.path.dirname(os.path.abspath(__file__))
MINV = [("NUMALM", "C", 2, 0), ("NUMART", "C", 20, 0), ("FECHA", "D", 8, 0), ("CANT", "N", 14, 4),
        ("TIPODOC", "C", 2, 0), ("NUMDOC", "C", 10, 0), ("NUMCLI", "C", 5, 0), ("NUMUSER", "C", 5, 0),
        ("FECHAHORA", "C", 14, 0)]
ARTS = [("NUMART", "C", 20, 0), ("DESC", "C", 40, 0), ("ULTCOSTO", "N", 12, 4)]
USUARIO_NOTA = "0900"          # usuario ficticio de la nota global


def registro(campos, valores, borrado=False):
    r = b"*" if borrado else b" "
    for (_, tipo, largo, dec), v in zip(campos, valores):
        t = "%*.*f" % (largo, dec, v) if tipo == "N" else str(v).ljust(largo)
        r += t.encode("cp850")[:largo]
    return r


def escribir(ruta, campos, registros):
    """registros: lista de bytes creados con registro()."""
    rlen = 1 + sum(c[2] for c in campos)
    hlen = 32 + 32 * len(campos) + 1 + 263
    cab = struct.pack("<BBBBIHH20x", 0x30, 26, 1, 1, len(registros), hlen, rlen)
    pos = 1
    for nombre, tipo, largo, dec in campos:
        cab += nombre.encode().ljust(11, b"\0") + tipo.encode() + struct.pack("<I", pos) + bytes([largo, dec]) + b"\0" * 14
        pos += largo
    with open(ruta, "wb") as f:
        f.write(cab + b"\r" + b"\0" * 263 + b"".join(registros))


def mov(art, fecha, cant, tipo, doc, hora="1200", user="0100", cli="0", alm="1", capturado=None, borrado=False):
    return registro(MINV, [alm, art, fecha, cant, tipo, doc, cli, user, (capturado or fecha) + hora + "00"], borrado)


def main():
    dia = lambda n: (date.today() - timedelta(days=n)).strftime("%Y%m%d")
    hoy, ayer, antier = dia(0), dia(1), dia(2)
    for x in ("sait1", "sait2", "datos"):
        shutil.rmtree(os.path.join(AQUI, x), ignore_errors=True)
    os.makedirs(os.path.join(AQUI, "sait1"))
    os.makedirs(os.path.join(AQUI, "sait2"))
    articulos = [("A01", "Pan blanco"), ("A02", "Pan dulce"), ("A03", "Empanada de piña"),
                 ("A04", "Empanada de manzana"), ("A05", "Pastel de chocolate"), ("A06", "Refresco 600 ml")]
    arts = [registro(ARTS, [k, n, 10]) for k, n in articulos]
    for x in ("sait1", "sait2"):
        escribir(os.path.join(AQUI, x, "ARTS.DBF"), ARTS, arts)
    g = {"user": USUARIO_NOTA}
    escribir(os.path.join(AQUI, "sait1", "MINV.DBF"), MINV, [
        *[mov(k, antier, 60, "EA", "D%d" % i, "0600") for i, (k, _) in enumerate(articulos)],
        mov("A01", ayer, 200, "PR", "D10", "0700"), mov("A01", ayer, -80, "N", "D11", "1600"),
        # Nota global de ayer: 2 piezas de A04 se descargaron como A03
        mov("A01", ayer, -90, "N", "G1", "0900", capturado=hoy, **g), mov("A03", ayer, -12, "N", "G1", "0900", capturado=hoy, **g),
        mov("A04", ayer, -8, "N", "G1", "0900", capturado=hoy, **g),
        mov("A01", hoy, 180, "PR", "D20", "0700"), mov("A02", hoy, 40, "PR", "D21", "0710"),
        mov("A02", hoy, 40, "PR", "D22", "0713"),                               # produccion repetida
        mov("A02", hoy, -15, "ST", "D23", "0900", cli="S2"), mov("A02", hoy, -15, "CI", "D24", "0930"),   # CI = ST
        mov("A06", hoy, -64, "N", "D25", "1500"), mov("A01", hoy, -35, "N", "D26", "1530"),
    ])
    escribir(os.path.join(AQUI, "sait2", "MINV.DBF"), MINV, [
        mov("A01", ayer, -90, "N", "B1", "1000"), mov("A03", ayer, -10, "N", "B2", "1100"), mov("A04", ayer, -10, "N", "B3", "1130"),
        mov("A01", hoy, -70, "N", "B4", "0815"), mov("A01", hoy, 5, "DV", "B5", "0840"), mov("A03", hoy, -9, "N", "B6", "1010"),
    ])
    with open(os.path.join(AQUI, "config.ini"), "w", encoding="utf-8") as f:
        f.write("[tracker]\nnombre = Demostracion\npuerto = 8766\nintervalo = 10\nusuario_nota = %s\n" % USUARIO_NOTA)
        for k, x, t in (("minv", "sait1", "MINV"), ("arts", "sait1", "ARTS"), ("minv2", "sait2", "MINV"), ("arts2", "sait2", "ARTS")):
            f.write("%s = %s\n" % (k, os.path.join(AQUI, x, t + ".DBF")))
    print("Demostracion lista en", AQUI)


if __name__ == "__main__":
    main()
