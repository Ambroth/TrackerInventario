# -*- coding: utf-8 -*-
"""Tracker de inventario SAIT - version 0.2.1 (SOLO CONSULTA)
Lee MINV.DBF y ARTS.DBF de SAIT 1 y SAIT 2 abriendolos unicamente en modo lectura ('rb').
Todo lo que guarda queda en la carpeta 'datos' junto a este programa.
Solo usa la biblioteca estandar de Python.
"""
import configparser, csv, hashlib, json, os, sqlite3, struct, sys, threading, time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

AQUI = os.path.dirname(os.path.abspath(__file__))
# Uso opcional: tracker.py --config otra_carpeta/config.ini (los datos quedan junto a esa configuracion)
CONFIG = os.path.abspath(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--config" else os.path.join(AQUI, "config.ini")
DATOS = os.path.join(os.path.dirname(CONFIG), "datos")
BD = os.path.join(DATOS, "tracker.db")
BD2 = os.path.join(DATOS, "tracker_sait2.db")   # SAIT 2 va en su propia base
BITACORA = os.path.join(DATOS, "lecturas_v2.csv")
CANDADO_BITACORA = threading.Lock()
BLOQUE = 20000          # registros por bloque
TRASLAPE = 500          # registros recientes que se releen siempre
CONTROL_CADA = 300      # segundos entre lecturas de control
LENTO_MS = 2000

ahora = lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- lector DBF
class Dbf:
    """Lector minimo de tablas FoxPro. Nunca escribe ni bloquea."""

    def __init__(self, ruta, codificacion):
        self.cod = codificacion
        self.f = open(ruta, "rb", buffering=0)
        try:
            cab = self._leer(0, 32)
            if len(cab) < 32:
                raise ValueError("encabezado incompleto")
            self.n, self.hlen, self.rlen = struct.unpack("<IHH", cab[4:12])
            desc = self._leer(32, self.hlen - 32)
            self.campos, pos, i = {}, 1, 0
            while i + 32 <= len(desc) and desc[i] != 0x0D:
                d = desc[i:i + 32]
                nombre = d[:11].split(b"\0")[0].decode("ascii", "replace").upper()
                self.campos[nombre] = (chr(d[11]), pos, d[16])
                pos += d[16]
                i += 32
            if not self.campos or pos != self.rlen:
                raise ValueError("estructura de tabla no reconocida")
        except Exception:
            self.f.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def _leer(self, pos, largo):
        self.f.seek(pos)
        partes = []
        while largo > 0:
            p = self.f.read(largo)
            if not p:
                break
            partes.append(p)
            largo -= len(p)
        return b"".join(partes)

    def exigir(self, *nombres):
        faltan = [x for x in nombres if x not in self.campos]
        if faltan:
            raise ValueError("faltan campos: " + ", ".join(faltan))

    def registros(self, desde, hasta):
        """Registros desde..hasta (el primero es 1). Omite los incompletos."""
        datos = self._leer(self.hlen + (desde - 1) * self.rlen, (hasta - desde + 1) * self.rlen)
        for k in range(len(datos) // self.rlen):
            r = datos[k * self.rlen:(k + 1) * self.rlen]
            if r[0] in (0x20, 0x2A):
                yield desde + k, r

    def valor(self, r, nombre):
        if nombre not in self.campos:
            return ""
        t, p, l = self.campos[nombre]
        b = r[p:p + l]
        if t in "NF":
            try:
                return float(b.replace(b"\0", b"").strip() or 0)
            except ValueError:
                return None
        if t == "I":
            return struct.unpack("<i", b)[0]
        if t == "B":
            return struct.unpack("<d", b)[0]
        if t == "Y":
            return struct.unpack("<q", b)[0] / 10000
        if t == "T":
            dia, ms = struct.unpack("<ii", b)
            if dia <= 1721425:
                return ""
            x = datetime.fromordinal(dia - 1721425) + timedelta(milliseconds=ms)
            return x.strftime("%Y%m%d%H%M%S")
        return b.replace(b"\0", b"").decode(self.cod, "replace").strip()


def texto(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return "" if v is None else str(v)


# ---------------------------------------------------------------- base propia
def conectar(ruta=BD):
    con = sqlite3.connect(ruta, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def crear_base(ruta):
    os.makedirs(DATOS, exist_ok=True)
    con = conectar(ruta)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS mov(rec INTEGER PRIMARY KEY, huella BLOB, borrado INT, numalm TEXT,
      numart TEXT, fecha TEXT, cant REAL, tipodoc TEXT, numdoc TEXT, numcli TEXT, numuser TEXT,
      fechahora TEXT, visto TEXT);
    CREATE INDEX IF NOT EXISTS i_saldo ON mov(numalm, borrado, fecha, numart, cant);
    CREATE INDEX IF NOT EXISTS i_art ON mov(numart, fecha);
    CREATE TABLE IF NOT EXISTS cambio(cuando TEXT, rec INT, antes TEXT, despues TEXT);
    CREATE TABLE IF NOT EXISTS arts(numart TEXT PRIMARY KEY, descr TEXT, costo REAL);
    CREATE TABLE IF NOT EXISTS estado(k TEXT PRIMARY KEY, v TEXT);
    """)
    con.commit()
    con.close()


def poner(con, **kv):
    con.executemany("INSERT OR REPLACE INTO estado VALUES(?,?)", [(k, str(v)) for k, v in kv.items()])


COLS = "rec,huella,borrado,numalm,numart,fecha,cant,tipodoc,numdoc,numcli,numuser,fechahora,visto"


class Lector(threading.Thread):
    def __init__(self, cfg, nombre, minv, arts, bd, retraso=0):
        super().__init__(daemon=True)
        self.cfg, self.nombre, self.minv, self.arts, self.bd, self.retraso = cfg, nombre, minv, arts, bd, retraso
        self.pedir = threading.Event()
        self.ultimo_control = 0.0
        self.dia_arts = None
        self.dia_completa = None

    def fila(self, t, rec, r, visto):
        fecha = texto(t.valor(r, "FECHA"))[:8]
        cant = t.valor(r, "CANT")
        art = texto(t.valor(r, "NUMART"))
        if cant is None or not art or len(fecha) != 8 or not fecha.isdigit():
            return None       # registro danado o a medio guardar: se relee despues
        h = hashlib.blake2b(r, digest_size=8).digest()
        g = lambda c: texto(t.valor(r, c))
        return (rec, h, int(r[0] == 0x2A), g("NUMALM"), art, fecha, cant, g("TIPODOC"),
                g("NUMDOC"), g("NUMCLI"), g("NUMUSER"), g("FECHAHORA"), visto)

    def cargar(self, con, t, desde, inicial=False, vistos=None):
        """Compara los registros desde..n con la base propia y guarda lo nuevo o distinto."""
        nuevos = cambios = omitidos = 0
        momento = ahora()
        for a in range(desde, t.n + 1, BLOQUE):
            b = min(a + BLOQUE - 1, t.n)
            prev = {} if inicial else dict(con.execute(
                "SELECT rec,huella FROM mov WHERE rec BETWEEN ? AND ?", (a, b)).fetchall())
            filas = []
            leidos = 0
            for rec, r in t.registros(a, b):
                leidos += 1
                h = hashlib.blake2b(r, digest_size=8).digest()
                if prev.get(rec) == h:
                    continue
                visto = None if inicial else momento
                if vistos is not None:
                    visto = vistos.get(h, momento)
                fila = self.fila(t, rec, r, visto)
                if fila is None:
                    omitidos += 1
                    continue
                if rec in prev:
                    cambios += 1
                    v = con.execute("SELECT * FROM mov WHERE rec=?", (rec,)).fetchone()
                    antes = {k: v[k] for k in v.keys() if k != "huella"}
                    desp = dict(zip(COLS.split(","), fila))
                    desp.pop("huella")
                    desp["visto"] = v["visto"]
                    fila = fila[:-1] + (v["visto"],)
                    if antes != desp:
                        con.execute("INSERT INTO cambio VALUES(?,?,?,?)", (
                            momento, rec, json.dumps(antes, ensure_ascii=False),
                            json.dumps(desp, ensure_ascii=False)))
                else:
                    nuevos += 1
                filas.append(fila)
            omitidos += (b - a + 1) - leidos
            con.executemany("INSERT OR REPLACE INTO mov(%s) VALUES(%s)" % (
                COLS, ",".join("?" * 13)), filas)
            if inicial and vistos is None:
                print("  %s, carga inicial: %d de %d" % (self.nombre, b, t.n), flush=True)
        return nuevos, cambios, omitidos

    def leer_arts(self, con):
        with Dbf(self.arts, self.cfg["codificacion"]) as t:
            t.exigir("NUMART", "DESC")
            filas = {}
            for a in range(1, t.n + 1, BLOQUE):
                for _, r in t.registros(a, min(a + BLOQUE - 1, t.n)):
                    k = texto(t.valor(r, "NUMART"))
                    if r[0] == 0x20 and k and k not in filas:
                        filas[k] = (k, t.valor(r, "DESC"), t.valor(r, "ULTCOSTO") or 0)
        con.execute("DELETE FROM arts")
        con.executemany("INSERT INTO arts VALUES(?,?,?)", filas.values())

    def ciclo(self, con):
        hoy = date.today()
        fila = con.execute("SELECT v FROM estado WHERE k='registros'").fetchone()
        previo = int(fila[0]) if fila else 0
        with Dbf(self.minv, self.cfg["codificacion"]) as t:
            t.exigir("NUMART", "FECHA", "CANT", "TIPODOC", "NUMDOC", "NUMALM")
            control = time.monotonic() - self.ultimo_control >= CONTROL_CADA
            completa = (datetime.now().hour == int(self.cfg["hora_completa"])
                        and self.dia_completa != hoy)
            if previo == 0:
                tipo = "inicial"
                res = self.cargar(con, t, 1, inicial=True)
            elif t.n < previo:
                tipo = "tabla compactada"
                vistos = {h: v for h, v in con.execute("SELECT huella,visto FROM mov")}
                con.execute("DELETE FROM mov")
                res = self.cargar(con, t, 1, inicial=True, vistos=vistos)
            elif completa:
                tipo = "completa"
                res = self.cargar(con, t, 1)
            else:
                tipo = "control" if control else "rapida"
                res = self.cargar(con, t, max(1, previo - (BLOQUE if control else TRASLAPE) + 1))
            if tipo != "rapida":
                self.ultimo_control = time.monotonic()
            if completa or tipo in ("inicial", "tabla compactada"):
                self.dia_completa = hoy
            poner(con, registros=t.n)
        return (tipo, t.n) + res

    def run(self):
        time.sleep(self.retraso)            # los dos SAIT no se leen al mismo tiempo
        con = conectar(self.bd)
        base = espera = max(10, int(self.cfg["intervalo"]))
        while True:
            t0 = time.monotonic()
            tipo, n, nuevos, cambios, omitidos, error = "", "", 0, 0, 0, ""
            try:
                if self.arts and self.dia_arts != date.today():
                    self.leer_arts(con)
                    self.dia_arts = date.today()
                tipo, n, nuevos, cambios, omitidos = self.ciclo(con)
                poner(con, ultima=ahora(), error="", tipo=tipo, omitidos=omitidos)
                if nuevos or cambios or tipo == "tabla compactada":
                    poner(con, version=time.time_ns())
                con.commit()
                if tipo in ("inicial", "tabla compactada"):
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception as e:
                con.rollback()
                error = "%s: %s" % (type(e).__name__, e)
                try:
                    poner(con, error=error)
                    con.commit()
                except sqlite3.Error:
                    pass
            ms = int((time.monotonic() - t0) * 1000)
            lento = tipo == "rapida" and ms > LENTO_MS
            espera = min(espera * 2, base * 4) if (error or lento) else base
            try:
                with CANDADO_BITACORA, open(BITACORA, "a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if f.tell() == 0:
                        w.writerow(["hora", "sistema", "lectura", "registros", "nuevos", "cambios", "ms", "error"])
                    w.writerow([ahora(), self.nombre, tipo, n, nuevos, cambios, ms, error])
            except OSError:
                pass          # por ejemplo, la bitacora esta abierta en Excel
            if error or nuevos or cambios:
                print(ahora(), self.nombre, tipo, "nuevos:", nuevos, "cambios:", cambios, "%d ms" % ms, error, flush=True)
            try:
                con.execute("INSERT OR REPLACE INTO estado VALUES('ms',?)", (str(ms),))
                con.commit()
            except sqlite3.Error:
                con.rollback()
            time.sleep(10)                      # nunca dos lecturas en menos de 10 s
            self.pedir.wait(max(0, espera - 10))
            self.pedir.clear()


# ---------------------------------------------------------------- consultas
def articulos(con, alm, f):
    q = """SELECT m.numart, COALESCE(a.descr,'(sin descripcion)') descr,
      SUM(CASE WHEN m.fecha<:f THEN m.cant ELSE 0 END) inicio,
      SUM(CASE WHEN m.fecha=:f AND m.cant>0 THEN m.cant ELSE 0 END) entradas,
      SUM(CASE WHEN m.fecha=:f AND m.cant<0 THEN m.cant ELSE 0 END) salidas,
      SUM(m.cant) final, MAX(m.fecha) ultimo
      FROM mov m LEFT JOIN arts a ON a.numart=m.numart
      WHERE m.numalm=:alm AND m.borrado=0 AND m.fecha<=:f AND m.numart NOT IN ('ABONO','*ABONO')
      GROUP BY m.numart ORDER BY m.numart"""
    r = [dict(x) for x in con.execute(q, {"f": f, "alm": alm})]
    for x in r:
        for k in ("inicio", "entradas", "salidas", "final"):
            x[k] = round(x[k], 3) + 0.0
    return r


def sin_abono(campo="numart"):
    return campo + " NOT IN ('ABONO','*ABONO')"


def tipos_sql(cfg):
    return ",".join("'%s'" % t for t in cfg["tipos_venta2"])


def venta2(con, cfg, f):
    """Venta de SAIT 2 (en positivo) por fecha y articulo, del dia f y los dias previos configurados."""
    ini = (datetime.strptime(f, "%Y%m%d") - timedelta(days=int(cfg["dias_pendientes"]))).strftime("%Y%m%d")
    alm = "AND numalm=:a2" if cfg["almacen2"] else ""
    v = {}
    for d, art, c in con.execute("""SELECT fecha,numart,-SUM(cant) FROM s2.mov WHERE borrado=0 AND fecha BETWEEN :i AND :f
        AND tipodoc IN(%s) AND %s %s GROUP BY fecha,numart""" % (tipos_sql(cfg), sin_abono(), alm),
                                 {"i": ini, "f": f, "a2": cfg["almacen2"]}):
        v.setdefault(d, {})[art] = round(c, 3)
    g = {}
    for d, art, c in con.execute("""SELECT fecha,numart,-SUM(cant) FROM mov WHERE numalm=? AND borrado=0
        AND fecha BETWEEN ? AND ? AND tipodoc='N' AND ltrim(numuser,'0')=? AND %s GROUP BY fecha,numart""" % sin_abono(),
                                 (cfg["almacen"], ini, f, cfg["usuario_nota"])):
        g.setdefault(d, {})[art] = round(c, 3)
    return v, g


def completar(con, cfg, f, arts):
    """Agrega venta de SAIT 2, nota global, pendiente y existencia estimada."""
    v, g = venta2(con, cfg, f)
    vd, gd = v.get(f, {}), g.get(f, {})
    antes, dias = {}, []
    for d in sorted(v):
        if d < f and d not in g:           # dia previo sin nota global: sigue pendiente completo
            dias.append(d)
            for art, c in v[d].items():
                antes[art] = antes.get(art, 0) + c
    hay = {x["numart"] for x in arts}
    desc = dict(con.execute("SELECT numart,descr FROM arts").fetchall())
    for art in sorted((set(vd) | set(antes)) - hay):
        arts.append({"numart": art, "descr": desc.get(art, "(solo en SAIT 2)"), "inicio": 0.0, "entradas": 0.0,
                     "salidas": 0.0, "final": 0.0, "ultimo": f})
    for x in arts:
        k = x["numart"]
        x["venta2"], x["nota"] = vd.get(k, 0), gd.get(k, 0)
        x["antes"] = round(antes.get(k, 0), 3)
        x["pend"] = round(x["venta2"] - x["nota"] + x["antes"], 3)
        x["est"] = round(x["final"] - x["pend"], 3) + 0.0
    return {"dias": dias, "venta": round(sum(vd.values()), 3), "nota": round(sum(gd.values()), 3), "hay_nota": f in g}


def flujo(con, cfg, art, f):
    """Movimientos del dia de los dos sistemas. La nota global se muestra sin efecto: su venta ya se resto por SAIT 2."""
    alm = cfg["almacen"]
    base = con.execute("SELECT COALESCE(SUM(cant),0) FROM mov WHERE numalm=? AND borrado=0 AND numart=? AND fecha<?",
                       (alm, art, f)).fetchone()[0]
    campos = "rec,fecha,fechahora,tipodoc,numdoc,numcli,numuser,cant,visto"
    filas = [dict(x, sis="SAIT 1") for x in con.execute(
        "SELECT %s FROM mov WHERE numalm=? AND borrado=0 AND numart=? AND fecha=?" % campos, (alm, art, f))]
    if cfg["minv2"]:
        v, g = venta2(con, cfg, f)
        base -= sum(v[d].get(art, 0) for d in v if d < f and d not in g)
        extra, par = ("AND numalm=?", (art, f, cfg["almacen2"])) if cfg["almacen2"] else ("", (art, f))
        filas += [dict(x, sis="SAIT 2") for x in con.execute(
            "SELECT %s FROM s2.mov WHERE borrado=0 AND numart=? AND fecha=? AND tipodoc IN(%s) %s" % (campos, tipos_sql(cfg), extra), par)]
    for m in filas:
        h = m["fechahora"]
        m["tarde"] = len(h) >= 8 and h[:8] > m["fecha"]
        m["global"] = bool(cfg["minv2"] and m["sis"] == "SAIT 1" and m["tipodoc"] == "N"
                           and m["numuser"].lstrip("0") == cfg["usuario_nota"])
        m["orden"] = h if len(h) >= 12 and not m["tarde"] else f + "999999"
    filas.sort(key=lambda m: (m["orden"], m["sis"], m["rec"]))
    saldo = base
    for m in filas:
        if not m["global"]:
            saldo += m["cant"]
        m["saldo"] = round(saldo, 3) + 0.0
        del m["orden"]
    return {"inicio": round(base, 3) + 0.0, "filas": filas}


def alertas(con, cfg, f, arts, res):
    alm = cfg["almacen"]
    desc = dict(con.execute("SELECT numart,descr FROM arts").fetchall())
    limite = (datetime.strptime(f, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d")
    out = []
    for x in arts:
        if x.get("est", 0) < 0 <= x["final"]:
            out.append({"tipo": "Negativa al incluir SAIT 2", "numart": x["numart"], "descr": x["descr"],
                        "detalle": "SAIT 1 %g, pendiente de SAIT 2 %g, estimada %g." % (x["final"], x["pend"], x["est"])})
        if x["final"] < 0 and x["ultimo"] >= limite:
            out.append({"tipo": "Existencia negativa", "numart": x["numart"], "descr": x["descr"],
                        "detalle": "Existencia %g. Revisar si falta registrar una entrada." % x["final"]})
    movs = [dict(x) for x in con.execute("""SELECT numart,tipodoc,numdoc,numcli,cant,fechahora FROM mov
        WHERE numalm=? AND borrado=0 AND fecha=? AND tipodoc IN('PR','ST','ET','CI') ORDER BY numart,rec""", (alm, f))]
    def hora(m):
        try:
            return datetime.strptime(m["fechahora"][:14], "%Y%m%d%H%M%S")
        except ValueError:
            return None
    grupos = {}
    for m in movs:
        if m["tipodoc"] != "CI":
            grupos.setdefault((m["numart"], m["tipodoc"], m["numcli"], m["cant"]), []).append(m)
    for (art, tipo, _, cant), g in grupos.items():
        for a, b in zip(g, g[1:]):
            ha, hb = hora(a), hora(b)
            if a["numdoc"] != b["numdoc"] and ha and hb and abs((hb - ha).total_seconds()) <= 600:
                out.append({"tipo": "Posible %s repetida" % tipo, "numart": art, "descr": desc.get(art, ""),
                            "detalle": "%g pz en %s y %s con menos de 10 min de diferencia." % (abs(cant), a["numdoc"], b["numdoc"])})
    st = {}
    for m in movs:
        if m["tipodoc"] == "ST":
            st.setdefault((m["numart"], m["cant"]), m["numdoc"])
    for m in movs:
        k = (m["numart"], m["cant"])
        if m["tipodoc"] == "CI" and k in st:
            out.append({"tipo": "CI igual a un ST", "numart": m["numart"], "descr": desc.get(m["numart"], ""),
                        "detalle": "%g pz en CI %s y ST %s. Posible salida duplicada." % (abs(m["cant"]), m["numdoc"], st[k])})
    if res:
        otros = [x[0] for x in con.execute("SELECT DISTINCT tipodoc FROM s2.mov WHERE borrado=0 AND fecha=? AND tipodoc NOT IN(%s)" % tipos_sql(cfg), (f,))]
        if otros:
            out.append({"tipo": "Tipos no incluidos de SAIT 2", "numart": "", "descr": "", "detalle": ", ".join(otros)
                        + ". No se restan; revisar si alguno es venta, devolucion o cancelacion."})
        d2 = dict(con.execute("SELECT numart,descr FROM s2.arts").fetchall())
        for x in arts:
            k = x["numart"]
            if res["hay_nota"] and abs(x["venta2"] - x["nota"]) > 0.0005:
                out.append({"tipo": "Nota global distinta a SAIT 2", "numart": k, "descr": x["descr"],
                            "detalle": "SAIT 2 vendio %g; nota global %g." % (x["venta2"], x["nota"])})
            if x["venta2"] and k in d2 and k in desc and " ".join(d2[k].lower().split()) != " ".join(desc[k].lower().split()):
                out.append({"tipo": "Clave con nombre distinto", "numart": k, "descr": desc[k],
                            "detalle": "En SAIT 2 se llama: " + d2[k]})
    return out


# ---------------------------------------------------------------- pantalla
def crear_servidor(cfg, lectores):
    alm, puerto = cfg["almacen"], int(cfg["puerto"])
    permitidos = {"127.0.0.1:%d" % puerto, "localhost:%d" % puerto}

    cache, candado = {}, threading.Lock()

    def calcular(con, f, version):
        # Se recalcula solo si entro algo nuevo o si cambia la fecha consultada.
        with candado:
            clave = (f, version, date.today())
            if clave not in cache:
                a = articulos(con, alm, f)
                res = completar(con, cfg, f, a) if cfg["minv2"] else None
                res = (a, alertas(con, cfg, f, a, res), res)
                if len(cache) > 8:
                    cache.clear()
                cache[clave] = res
            return cache[clave]

    class Web(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def enviar(self, codigo, tipo, cuerpo):
            self.send_response(codigo)
            self.send_header("Content-Type", tipo + "; charset=utf-8")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(cuerpo)

        def js(self, x, codigo=200):
            self.enviar(codigo, "application/json", json.dumps(x, ensure_ascii=False).encode())

        def do_POST(self):
            if self.headers.get("Host") not in permitidos or self.headers.get("X-Tracker") != "1":
                return self.js({"error": "no permitido"}, 403)
            if self.path == "/api/actualizar":
                for x in lectores:
                    x.pedir.set()
                return self.js({"ok": True})
            self.js({"error": "no existe"}, 404)

        def do_GET(self):
            if self.headers.get("Host") not in permitidos:
                return self.js({"error": "no permitido"}, 403)
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/":
                with open(os.path.join(AQUI, "pantalla.html"), "rb") as f:
                    return self.enviar(200, "text/html", f.read())
            con = conectar()
            if cfg["minv2"]:
                con.execute("ATTACH DATABASE ? AS s2", (BD2,))
            try:
                f = q.get("fecha", date.today().isoformat()).replace("-", "")
                datetime.strptime(f, "%Y%m%d")
                if u.path == "/api/datos":
                    est = dict(con.execute("SELECT k,v FROM estado").fetchall())
                    est.update(intervalo=cfg["intervalo"], almacen=alm, nombre=cfg["nombre"])
                    e2 = dict(con.execute("SELECT k,v FROM s2.estado").fetchall()) if cfg["minv2"] else None
                    a, al, res = calcular(con, f, (est.get("version"), e2 and e2.get("version"), est.get("ultima") is None))
                    return self.js({"estado": est, "estado2": e2, "resumen2": res, "articulos": a, "alertas": al})
                if u.path == "/api/movimientos":
                    return self.js(flujo(con, cfg, q.get("numart", ""), f))
                self.js({"error": "no existe"}, 404)
            except ValueError as e:
                self.js({"error": str(e)}, 400)
            finally:
                con.close()

    # Solo esta computadora puede abrir la pantalla (127.0.0.1).
    return ThreadingHTTPServer(("127.0.0.1", puerto), Web)


def leer_config():
    c = configparser.ConfigParser(interpolation=None)
    if not c.read(CONFIG, encoding="utf-8-sig") or "tracker" not in c:
        sys.exit("No encuentro la configuracion. Copia config.example.ini como config.ini y llena las rutas.")
    d = {"nombre": "Sucursal", "almacen": "1", "intervalo": "30", "puerto": "8765",
         "codificacion": "cp850", "hora_completa": "3",
         "minv2": "", "arts2": "", "almacen2": "", "usuario_nota": "", "tipos_venta2": "N,F,R,DV", "dias_pendientes": "7"}
    d.update({k: v.strip().strip('"') for k, v in c["tracker"].items()})
    d["usuario_nota"] = d["usuario_nota"].lstrip("0")
    d["tipos_venta2"] = [t.strip().upper() for t in d["tipos_venta2"].split(",") if t.strip().isalnum()]
    if d["minv2"] and not d["usuario_nota"]:
        sys.exit("Falta usuario_nota en config.ini: sin ese dato la venta de SAIT 2 se restaria dos veces.")
    if d["minv2"] and not d["tipos_venta2"]:
        sys.exit("tipos_venta2 esta vacio en config.ini")
    if d["minv2"] and os.path.normcase(os.path.abspath(d["minv2"])) == os.path.normcase(os.path.abspath(d.get("minv", ""))):
        sys.exit("minv y minv2 son el mismo archivo: revisa config.ini")
    for k in ("minv", "arts", "minv2", "arts2"):
        if k.endswith("2") and not d[k]:
            continue
        if not d.get(k) or not os.path.isfile(d[k]):
            sys.exit("No puedo abrir la ruta de '%s' en config.ini: %s" % (k, d.get(k, "(vacia)")))
        if os.path.commonprefix([os.path.normcase(os.path.dirname(os.path.abspath(d[k]))) + os.sep,
                                 os.path.normcase(DATOS) + os.sep]) == os.path.normcase(os.path.dirname(os.path.abspath(d[k]))) + os.sep:
            sys.exit("Pon el tracker fuera de la carpeta de SAIT.")
    return d


def main():
    cfg = leer_config()
    lectores = [Lector(cfg, "SAIT 1", cfg["minv"], cfg["arts"], BD)]
    if cfg["minv2"]:
        lectores.append(Lector(cfg, "SAIT 2", cfg["minv2"], cfg["arts2"], BD2, retraso=5))
    # Cada base propia pertenece a un solo archivo MINV: no mezclar copia y sistema en uso.
    for x in lectores:
        crear_base(x.bd)
        con = conectar(x.bd)
        origen = con.execute("SELECT v FROM estado WHERE k='origen'").fetchone()
        actual = os.path.normcase(os.path.abspath(x.minv))
        if origen and origen[0] != actual:
            sys.exit("La carpeta 'datos' tiene otro MINV para %s (%s).\nCambia el nombre de la carpeta 'datos' y vuelve a iniciar." % (x.nombre, origen[0]))
        poner(con, origen=actual)
        con.commit()
        con.close()
    try:
        srv = crear_servidor(cfg, lectores)
    except OSError:
        sys.exit("El puerto %s esta ocupado. Probablemente el tracker ya esta abierto." % cfg["puerto"])
    for x in lectores:
        x.start()
    print("Tracker de inventario (solo consulta)\nAbre en el navegador: http://127.0.0.1:%s\nPara cerrar: Ctrl + C\n" % cfg["puerto"], flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Tracker cerrado.")


if __name__ == "__main__":
    main()
