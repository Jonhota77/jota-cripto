#!/usr/bin/env python3
"""
cripto.py - Herramientas de trading SPOT para Binance (solo analisis, NUNCA coloca ordenes).

Inspirado en github.com/Jakeschincariol/day-trader-skill (MIT), adaptado a cripto spot.

Subcomandos:
  scan    Escanea pares USDT de Binance spot buscando setups (ruptura, retroceso, rebote).
  plan    Arma el plan de una operacion: stop, objetivo, tamano, comisiones, filtros de
          Binance, chequeo de riesgo (PASA / BLOQUEA) y el ticket para colocarlo a mano.
  sim     Simulador: 10.000 repeticiones del plan con las velas reales del par + historial
          real de cada vez que el mismo setup aparecio. Da las probabilidades honestas.
  backtest Prueba cada setup en muchos pares y marcos de tiempo para ver cual
          gano de verdad en el historial (con comisiones).
  diario  Registra el resultado de una operacion (para el limite diario de perdidas).
  config  Muestra/crea la configuracion (capital, perdida maxima, comisiones...).

Solo usa la libreria estandar (Python 3.8+) y la API PUBLICA de Binance (sin API keys).
Los archivos se guardan en la carpeta --dir (por defecto ./cripto).
"""
import argparse
import json
import math
import os
import random
import sys
import time
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

# En redes moviles IPv6 suele estar roto y urllib se cuelga esperando.
# Forzamos IPv4 (curl ya funcionaba asi): preferimos direcciones AF_INET.
_gai_orig = socket.getaddrinfo
def _gai_ipv4(host, *args, **kwargs):
    res = _gai_orig(host, *args, **kwargs)
    v4 = [r for r in res if r[0] == socket.AF_INET]
    return v4 or res
socket.getaddrinfo = _gai_ipv4

HOSTS = ["https://api.binance.com", "https://data-api.binance.vision"]
UA = "jota-cripto/1.0 (analisis spot, solo lectura)"
COT = timezone(timedelta(hours=-5))  # hora de Colombia

DEFAULT_CONFIG = {
    "capital_usdt": 20.0,          # dinero disponible para operar
    "perdida_max_operacion": 0.40,  # USDT maximos a perder por operacion (2 % de 20)
    "perdida_max_dia": 1.00,        # USDT; si el diario llega aqui, se bloquea el dia
    "operaciones_max_dia": 3,
    "comision": 0.001,              # 0.1 % por lado (Binance spot sin descuento BNB)
    "rr_neto_minimo": 1.5,          # ganancia neta / perdida neta minima
    "posicion_max_pct": 100.0,      # % del capital que puede ir en una sola posicion
    "intervalo": "1h",
    "stop_atr": 1.5,                # stop = entrada - 1.5 x ATR14 si no se da uno
    "objetivo_r": 2.0,              # objetivo = entrada + 2 x riesgo
    "filtro_regimen": True,         # solo operar cuando BTC esta sobre su media de 50
}

EXCLUIR_BASE = {"USDC", "FDUSD", "TUSD", "BUSD", "USDP", "DAI", "EUR", "AEUR", "EURI",
                "USDE", "PAXG", "XUSD", "USD1", "BFUSD", "RLUSD", "PYUSD", "RWUSD"}

# ----------------------------------------------------------------- utilidades

def fmt(x, nd=None):
    if x is None:
        return "-"
    if nd is None:
        ax = abs(x)
        nd = 2 if ax >= 100 else 4 if ax >= 1 else 6 if ax >= 0.01 else 8
    return ("{:,.%df}" % nd).format(x)


def dec_places(step):
    s = ("%.10f" % step).rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


def floor_step(x, step):
    if step <= 0:
        return x
    n = math.floor(x / step + 1e-9)
    return round(n * step, dec_places(step))


def round_step(x, step):
    if step <= 0:
        return x
    return round(round(x / step) * step, dec_places(step))


def ensure_dir(d):
    os.makedirs(d, exist_ok=True)
    return d


def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    ensure_dir(os.path.dirname(os.path.abspath(path)))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def now_utc(args):
    if getattr(args, "now", None):
        return datetime.fromisoformat(args.now).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)

# ----------------------------------------------------------------- datos

class Datos:
    """API publica de Binance, o archivos locales con --offline DIR."""

    def __init__(self, offline=None):
        self.offline = offline
        self._info = None

    def _get(self, path, params):
        if self.offline:
            raise RuntimeError("modo offline: falta el archivo para %s %s" % (path, params))
        qs = urllib.parse.urlencode(params)
        last = None
        for host in HOSTS:
            url = "%s%s?%s" % (host, path, qs)
            for intento in range(3):
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": UA})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        return json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    last = "HTTP %s en %s" % (e.code, url)
                    if e.code in (418, 429):  # limite de peticiones: esperar
                        time.sleep(2 + intento * 3)
                        continue
                    if e.code == 451:  # bloqueado por region: probar el otro host
                        break
                    if 400 <= e.code < 500:
                        raise RuntimeError(last + ": " + e.read().decode("utf-8", "replace")[:200])
                    time.sleep(1)
                except (urllib.error.URLError, TimeoutError, OSError) as e:
                    last = "%s en %s" % (e, url)
                    time.sleep(1)
        raise RuntimeError("No pude leer Binance (%s)" % last)

    def exchange_info(self):
        if self._info is None:
            if self.offline:
                self._info = load_json(os.path.join(self.offline, "exchangeInfo.json"))
                if self._info is None:
                    raise RuntimeError("offline: falta exchangeInfo.json")
            else:
                self._info = self._get("/api/v3/exchangeInfo",
                                       {"permissions": "SPOT", "symbolStatus": "TRADING"})
        return self._info

    def simbolo(self, sym):
        for s in self.exchange_info().get("symbols", []):
            if s["symbol"] == sym:
                return s
        raise RuntimeError("%s no existe o no esta en TRADING en Binance spot" % sym)

    def ticker24(self):
        if self.offline:
            return load_json(os.path.join(self.offline, "ticker24h.json"), [])
        return self._get("/api/v3/ticker/24hr", {"type": "MINI"})

    def velas(self, sym, intervalo, limite, ahora=None):
        if self.offline:
            raw = load_json(os.path.join(self.offline, "klines_%s_%s.json" % (sym, intervalo)))
            if raw is None:
                raise RuntimeError("offline: falta klines_%s_%s.json" % (sym, intervalo))
            raw = raw[-limite:]
        else:
            raw = []
            end = None
            while len(raw) < limite:
                p = {"symbol": sym, "interval": intervalo, "limit": min(1000, limite - len(raw))}
                if end:
                    p["endTime"] = end
                lote = self._get("/api/v3/klines", p)
                if not lote:
                    break
                raw = lote + raw
                end = lote[0][0] - 1
                if len(lote) < p["limit"]:
                    break
        out = [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]),
                "c": float(k[4]), "v": float(k[7] if len(k) > 7 else k[5]), "ct": int(k[6])}
               for k in raw]
        # solo velas CERRADAS
        ms = int((ahora or datetime.now(timezone.utc)).timestamp() * 1000)
        return [x for x in out if x["ct"] < ms]


def filtros(sinfo):
    if sinfo.get("_acciones"):
        # acciones: se compran en unidades enteras, sin minimo de monto, con bracket
        return {"tick": 0.01, "step": 1.0, "min_qty": 1.0, "min_notional": 0.0, "oco": True, "acciones": True}
    f = {"tick": 0.0, "step": 0.0, "min_qty": 0.0, "min_notional": 5.0}
    for x in sinfo.get("filters", []):
        t = x.get("filterType")
        if t == "PRICE_FILTER":
            f["tick"] = float(x["tickSize"])
        elif t == "LOT_SIZE":
            f["step"] = float(x["stepSize"])
            f["min_qty"] = float(x["minQty"])
        elif t in ("NOTIONAL", "MIN_NOTIONAL"):
            f["min_notional"] = float(x.get("minNotional", f["min_notional"]))
    f["oco"] = bool(sinfo.get("ocoAllowed", True))
    return f


# Universo de acciones de EE. UU. liquidas (se puede ampliar con --symbols)
UNIVERSO_ACCIONES = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AMD", "NFLX", "INTC",
    "BA", "DIS", "KO", "PEP", "MCD", "NKE", "SBUX", "WMT", "COST", "JPM",
    "BAC", "V", "MA", "PYPL", "XOM", "CVX", "PFE", "JNJ", "MRNA", "T",
    "F", "GM", "UBER", "ABNB", "COIN", "PLTR", "SHOP", "SQ", "SNAP", "ORCL",
]


class DatosAcciones:
    """Datos diarios de acciones de EE. UU. desde Stooq (CSV gratis, sin clave)."""

    def __init__(self, offline=None):
        self.offline = offline

    def simbolo(self, sym):
        return {"_acciones": True, "symbol": sym.upper(), "ocoAllowed": True}

    def _stooq(self, sym):
        s = sym.lower()
        if not s.endswith(".us"):
            s += ".us"
        url = "https://stooq.com/q/d/l/?s=%s&i=d" % s
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            texto = r.read().decode("utf-8", "replace")
        lineas = [l for l in texto.strip().splitlines() if l]
        if len(lineas) < 2 or not lineas[0].lower().startswith("date"):
            raise RuntimeError("sin datos de Stooq")
        out = []
        for ln in lineas[1:]:
            p = ln.split(",")
            if len(p) < 5:
                continue
            try:
                y, m, d = (int(z) for z in p[0].split("-"))
                o, h, lo, c = float(p[1]), float(p[2]), float(p[3]), float(p[4])
                vol = float(p[5]) if len(p) > 5 and p[5] not in ("", "N/D") else 0.0
            except ValueError:
                continue
            t = int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)
            out.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": vol, "ct": t + 86400000 - 1})
        return out

    def _yahoo(self, sym):
        url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=5y&interval=1d"
               % sym.upper())
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode("utf-8"))
        res = (d.get("chart", {}).get("result") or [None])[0]
        if not res:
            raise RuntimeError("sin datos de Yahoo")
        ts = res.get("timestamp") or []
        q = (res.get("indicators", {}).get("quote") or [{}])[0]
        op, hi, lo, cl, vo = (q.get(k) or [] for k in ("open", "high", "low", "close", "volume"))
        out = []
        for i in range(len(ts)):
            if None in (op[i] if i < len(op) else None, hi[i] if i < len(hi) else None,
                        lo[i] if i < len(lo) else None, cl[i] if i < len(cl) else None):
                continue
            t = int(ts[i]) * 1000
            # alinear al dia UTC (Yahoo marca la apertura del mercado)
            t = t - (t % 86400000)
            out.append({"t": t, "o": float(op[i]), "h": float(hi[i]), "l": float(lo[i]),
                        "c": float(cl[i]), "v": float(vo[i] or 0), "ct": t + 86400000 - 1})
        if len(out) < 2:
            raise RuntimeError("sin datos de Yahoo")
        return out

    def velas(self, sym, intervalo, limite, ahora=None):
        # acciones: siempre diario (intervalo se ignora)
        if self.offline:
            import glob as _g
            cand = [os.path.join(self.offline, "stooq_%s.csv" % sym.upper()),
                    os.path.join(self.offline, "yahoo_%s.json" % sym.upper())]
            path = next((c for c in cand if os.path.exists(c)), None)
            if path is None:
                raise RuntimeError("offline: falta stooq_%s.csv o yahoo_%s.json" % (sym.upper(), sym.upper()))
            if path.endswith(".json"):
                d = load_json(path)
                res = d["chart"]["result"][0]
                ts = res["timestamp"]; q = res["indicators"]["quote"][0]
                out = [{"t": (int(ts[i]) * 1000) - ((int(ts[i]) * 1000) % 86400000),
                        "o": float(q["open"][i]), "h": float(q["high"][i]), "l": float(q["low"][i]),
                        "c": float(q["close"][i]), "v": float(q["volume"][i] or 0),
                        "ct": (int(ts[i]) * 1000) - ((int(ts[i]) * 1000) % 86400000) + 86400000 - 1}
                       for i in range(len(ts)) if q["close"][i] is not None]
            else:
                with open(path, "r", encoding="utf-8") as fh:
                    out = self._parse_csv(fh.read(), sym)
        else:
            errs = []
            out = None
            for fn in (self._stooq, self._yahoo):
                try:
                    out = fn(sym)
                    break
                except Exception as e:
                    errs.append("%s" % e)
            if out is None:
                raise RuntimeError("No pude leer datos de %s (Stooq y Yahoo fallaron: %s)" % (sym, "; ".join(errs)))
        out.sort(key=lambda x: x["t"])
        out = out[-limite:]
        ms = int((ahora or datetime.now(timezone.utc)).timestamp() * 1000)
        return [x for x in out if x["ct"] < ms]

    def _parse_csv(self, texto, sym):
        lineas = [l for l in texto.strip().splitlines() if l]
        if len(lineas) < 2 or not lineas[0].lower().startswith("date"):
            raise RuntimeError("sin datos de Stooq para %s" % sym)
        out = []
        for ln in lineas[1:]:
            p = ln.split(",")
            if len(p) < 5:
                continue
            try:
                y, m, d = (int(z) for z in p[0].split("-"))
                o, h, lo, c = float(p[1]), float(p[2]), float(p[3]), float(p[4])
                vol = float(p[5]) if len(p) > 5 and p[5] not in ("", "N/D") else 0.0
            except ValueError:
                continue
            t = int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)
            out.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": vol, "ct": t + 86400000 - 1})
        return out


def crear_datos(a):
    """Devuelve el proveedor de datos segun --mercado."""
    if getattr(a, "mercado", "cripto") == "acciones":
        return DatosAcciones(a.offline)
    return Datos(a.offline)


def info_mercado(a):
    """(intervalo_forzado, simbolo_regimen, nombre_regimen). Acciones: diario y SPY."""
    if getattr(a, "mercado", "cripto") == "acciones":
        return "1d", "SPY", "SPY (S&P 500)"
    return None, "BTCUSDT", "BTC"

# ----------------------------------------------------------------- indicadores

def ema(vals, n):
    out = [None] * len(vals)
    if len(vals) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(vals[:n]) / n
    out[n - 1] = e
    for i in range(n, len(vals)):
        e = vals[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        g += max(d, 0)
        l += max(-d, 0)
    g /= n
    l /= n
    out[n] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l = (l * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
    return out


def atr(v, n=14):
    out = [None] * len(v)
    if len(v) <= n:
        return out
    tr = [v[0]["h"] - v[0]["l"]]
    for i in range(1, len(v)):
        tr.append(max(v[i]["h"] - v[i]["l"], abs(v[i]["h"] - v[i - 1]["c"]),
                      abs(v[i]["l"] - v[i - 1]["c"])))
    a = sum(tr[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(v)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def macd(closes, rapida=12, lenta=26, senal=9):
    """Devuelve (linea_macd, linea_senal, histograma), cada uno lista alineada a closes."""
    ef, el = ema(closes, rapida), ema(closes, lenta)
    linea = [ (ef[i] - el[i]) if (ef[i] is not None and el[i] is not None) else None
              for i in range(len(closes)) ]
    vals = [x for x in linea if x is not None]
    off = len(linea) - len(vals)
    sig_compact = ema(vals, senal) if vals else []
    sig = [None] * len(linea)
    for j, s in enumerate(sig_compact):
        sig[off + j] = s
    hist = [ (linea[i] - sig[i]) if (linea[i] is not None and sig[i] is not None) else None
             for i in range(len(linea)) ]
    return linea, sig, hist


class Ind:
    def __init__(self, v):
        c = [x["c"] for x in v]
        self.v = v
        self.ema20, self.ema50, self.ema200 = ema(c, 20), ema(c, 50), ema(c, 200)
        self.rsi = rsi(c, 14)
        self.atr = atr(v, 14)
        self.macd, self.macd_sig, self.macd_hist = macd(c)


SETUPS = ("ruptura", "retroceso", "rebote")
RANGO = 24  # velas para el rango de la ruptura


def setups_en(ind, i):
    """Setups que dispararon al CIERRE de la vela i."""
    v = ind.v
    out = []
    if i < 200 or ind.atr[i] is None:
        return out
    x = v[i]
    # 1) Ruptura: cierra sobre el maximo de las ultimas 24 velas, con volumen 1.5x el promedio
    techo = max(y["h"] for y in v[i - RANGO:i])
    vol_prom = sum(y["v"] for y in v[i - 20:i]) / 20
    if x["c"] > techo and x["v"] > 1.5 * vol_prom and x["c"] > x["o"]:
        out.append("ruptura")
    # 2) Retroceso en tendencia: EMA20 > EMA50 > EMA200, toca la EMA20 y cierra arriba
    e20, e50, e200 = ind.ema20[i], ind.ema50[i], ind.ema200[i]
    if e20 and e50 and e200 and e20 > e50 > e200 and x["l"] <= e20 * 1.003 \
            and x["c"] > e20 and x["c"] > x["o"]:
        out.append("retroceso")
    # 3) Rebote: RSI14 vuelve a cruzar 30 hacia arriba con vela verde
    r0, r1 = ind.rsi[i - 1], ind.rsi[i]
    if r0 is not None and r1 is not None and r0 < 30 <= r1 and x["c"] > x["o"]:
        out.append("rebote")
    return out

# ----------------------------------------------------------------- config / diario

def cfg_path(d=None):
    # una sola configuracion para todo (tambien para --dir practica)
    return os.environ.get("CRIPTO_CONFIG", os.path.join("cripto", "config.json"))


def cargar_config(d, crear=True):
    c = load_json(cfg_path(d))
    if c is None:
        c = dict(DEFAULT_CONFIG)
        if crear:
            save_json(cfg_path(d), c)
    for k, val in DEFAULT_CONFIG.items():
        c.setdefault(k, val)
    return c


def diario_hoy(d, ahora):
    j = load_json(os.path.join(d, "diario.json"), [])
    hoy = ahora.astimezone(COT).date().isoformat()
    ops = [x for x in j if x.get("fecha") == hoy]
    perdida = -sum(x.get("pnl", 0) for x in ops if x.get("pnl", 0) < 0)
    return ops, perdida

# ----------------------------------------------------------------- scan

def seleccionar_pares(datos, a):
    if a.symbols:
        return [{"symbol": s.strip().upper(), "quoteVolume": 0} for s in a.symbols.split(",") if s.strip()]
    if getattr(a, "mercado", "cripto") == "acciones":
        return [{"symbol": t, "quoteVolume": 0} for t in UNIVERSO_ACCIONES]
    info = datos.exchange_info()
    validos = {}
    for s in info.get("symbols", []):
        if s.get("status") != "TRADING" or s.get("quoteAsset") != a.quote:
            continue
        if not s.get("isSpotTradingAllowed", True):
            continue
        b = s["baseAsset"]
        if b in EXCLUIR_BASE or b.endswith(("UP", "DOWN", "BULL", "BEAR")):
            continue
        validos[s["symbol"]] = s
    tick = [t for t in datos.ticker24() if t.get("symbol") in validos]
    tick.sort(key=lambda t: float(t.get("quoteVolume", 0)), reverse=True)
    return [t for t in tick if float(t.get("quoteVolume", 0)) >= a.min_vol][:a.top]


def es_estable(v, ind, i):
    """Stablecoin que no esta en la lista: precio ~1 y casi sin movimiento."""
    return ind.atr[i] is not None and abs(v[i]["c"] - 1) < 0.02 and ind.atr[i] / v[i]["c"] < 0.001


def regimen_btc(datos, sym, iv, limite, ahora):
    """Regimen del mercado: indice de referencia (BTC o SPY) por encima de su SMA50 = a favor.
    Devuelve (dict {timestamp_vela: True/False}, estado_actual_bool, precio, sma)."""
    try:
        v = datos.velas(sym, iv, max(limite, 260), ahora)
    except RuntimeError:
        return None, None, None, None
    if len(v) < 60:
        return None, None, None, None
    c = [x["c"] for x in v]
    sma = [None] * len(c)
    for i in range(49, len(c)):
        sma[i] = sum(c[i - 49:i + 1]) / 50
    estado = {v[i]["t"]: (sma[i] is not None and c[i] > sma[i]) for i in range(len(v))}
    i = len(v) - 1
    return estado, (sma[i] is not None and c[i] > sma[i]), c[i], sma[i]


def cmd_scan(a):
    cfg = cargar_config(a.dir)
    iv_forzado, regimen_sym, regimen_nombre = info_mercado(a)
    iv = iv_forzado or a.intervalo or cfg["intervalo"]
    es_acciones = getattr(a, "mercado", "cripto") == "acciones"
    datos = crear_datos(a)
    ahora = now_utc(a)
    tick = seleccionar_pares(datos, a)
    fee_rt = 2 * cfg["comision"]
    filas, errores = [], []
    for idx, t in enumerate(tick, 1):
        sym = t["symbol"]
        if not a.offline:
            sys.stderr.write("\r  revisando %d/%d  %-10s   " % (idx, len(tick), sym))
            sys.stderr.flush()
        try:
            v = datos.velas(sym, iv, 260, ahora)
        except (RuntimeError, Exception) as e:
            errores.append("%s: %s" % (sym, e))
            continue
        if len(v) < 210:
            continue
        ind = Ind(v)
        i = len(v) - 1
        if not es_acciones and es_estable(v, ind, i):
            continue
        hits = setups_en(ind, i)
        if a.setup:
            hits = [h for h in hits if h == a.setup]
        if hits:
            hits_hist = [setups_en(ind, j) if 200 <= j < i else [] for j in range(len(v))]
            Hh = HORIZONTE_DEF.get(iv, 48)
        for h in hits:
            px = v[i]["c"]
            at = ind.atr[i]
            stop = px - cfg["stop_atr"] * at
            riesgo_pct = (px - stop) / px
            nota = ""
            if riesgo_pct < 3 * fee_rt:
                nota = "movimiento chico vs comisiones"
            ops = operaciones(v, ind, hits_hist, h, cfg["stop_atr"], cfg["objetivo_r"], Hh, cfg["comision"])
            nh = len(ops)
            obj = sum(1 for o in ops if o[1] == "objetivo")
            stp = sum(1 for o in ops if o[1] == "stop")
            hist = {"n": nh, "objetivo": obj, "stop": stp,
                    "gana_pct": round(obj / (obj + stp) * 100, 1) if obj + stp else 0.0,
                    "r_prom": round(sum(o[2] for o in ops) / nh, 3) if nh else None}
            filas.append({
                "simbolo": sym, "setup": h, "precio": px,
                "vela_cierre_cot": datetime.fromtimestamp((v[i]["ct"] + 1) / 1000, COT).strftime("%Y-%m-%d %H:%M"),
                "atr_pct": round(at / px * 100, 3), "rsi": round(ind.rsi[i], 1),
                "stop_sugerido": stop, "riesgo_pct": round(riesgo_pct * 100, 2),
                "vol24h_usdt": float(t.get("quoteVolume", 0)), "nota": nota, "historial": hist,
            })
        if not a.offline:
            time.sleep(0.05)
    if not a.offline:
        sys.stderr.write("\r" + " " * 40 + "\r")
    # respaldo del backtest para la combinacion configurada
    bt = load_json(os.path.join("cripto", "backtest.json"))
    cands = None
    if bt is not None:
        cands = {(c[0], c[1], round(float(c[2]), 3), round(float(c[3]), 3)) for c in bt.get("candidatas", [])}
    ops_hoy, perdida_hoy = diario_hoy(a.dir, ahora)
    _, btc_ok, btc_px, btc_sma = regimen_btc(datos, regimen_sym, iv, 260, ahora) if cfg.get("filtro_regimen", True) else (None, None, None, None)
    for r in filas:
        try:
            f = filtros(datos.simbolo(r["simbolo"]))
            p = calcular_plan(cfg, f, r["simbolo"], r["setup"], r["precio"], r["stop_sugerido"], cfg["objetivo_r"])
            motivos = chequear(cfg, p, ops_hoy, perdida_hoy, solo_senales=a.senales)
        except RuntimeError as e:
            p, motivos = None, [str(e)]
        if cands is None:
            respaldo = "sin backtest"
        elif (iv, r["setup"], round(float(cfg["stop_atr"]), 3), round(float(cfg["objetivo_r"]), 3)) in cands:
            respaldo = "si"
        else:
            respaldo = "no"
            motivos = motivos + ["El setup %s en velas %s (stop %g ATR, objetivo %gR) NO fue candidato en tu "
                                 "backtest: historicamente no tiene ventaja." % (
                                     r["setup"], iv, cfg["stop_atr"], cfg["objetivo_r"])]
        h = r.get("historial", {})
        nh, rp = h.get("n", 0), h.get("r_prom")
        if nh < a.min_hist:
            motivos = motivos + ["Pocos antecedentes de %s en %s (%d operaciones, minimo %d): no hay como "
                                 "saber si funciona en esta moneda." % (r["setup"], r["simbolo"], nh, a.min_hist)]
        elif rp is not None and rp <= 0:
            motivos = motivos + ["La %s en %s ha perdido en el historial: %d/%d llegaron al objetivo, "
                                 "R neto promedio %+.2f. En esta moneda la senal no tiene ventaja." % (
                                     r["setup"], r["simbolo"], h.get("objetivo", 0),
                                     h.get("objetivo", 0) + h.get("stop", 0), rp)]
        if btc_ok is False:
            motivos = motivos + ["Mercado en contra: %s esta por debajo de su media de 50 (precio %s, media %s). "
                                 "Las rupturas rinden peor cuando el mercado general cae." % (regimen_nombre, fmt(btc_px), fmt(btc_sma))]
        r["plan"] = p
        r["motivos"] = motivos
        r["veredicto"] = "BLOQUEA" if motivos else "PASA"
        r["respaldo_backtest"] = respaldo
    orden = {"ruptura": 0, "retroceso": 1, "rebote": 2}
    filas.sort(key=lambda r: (r["nota"] != "", orden[r["setup"]], -r["vol24h_usdt"]))
    res = {"generado_utc": ahora.isoformat(), "intervalo": iv, "pares_escaneados": len(tick),
           "senales": filas, "errores": errores}
    save_json(os.path.join(a.dir, "scan.json"), res)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    fuente = "acciones EE.UU." if es_acciones else ("Binance spot " + a.quote)
    print("Escaneo %s | velas %s cerradas | %d pares | %s (hora Colombia)" % (
        fuente, iv, len(tick), ahora.astimezone(COT).strftime("%Y-%m-%d %H:%M")))
    if btc_ok is not None:
        print("Mercado (%s vs media 50): %s" % (regimen_nombre, "A FAVOR, por encima" if btc_ok else "EN CONTRA, por debajo"))
    if not filas:
        print("Ninguna senal ahora. Eso tambien es informacion: no forzar operaciones.")
    else:
        print("%-12s %-10s %14s %6s %14s %8s %13s  %s" % (
            "PAR", "SETUP", "PRECIO", "RSI", "STOP SUG.", "RIESGO%", "HIST(gana/R)", "NOTA"))
        for r in filas:
            h = r.get("historial", {})
            hs = "%d: %s/%s R%+.2f" % (h.get("n", 0), h.get("objetivo", 0), h.get("stop", 0), h["r_prom"]) if h.get("r_prom") is not None else "%d ops" % h.get("n", 0)
            print("%-12s %-10s %14s %6.1f %14s %8.2f %13s  %s" % (
                r["simbolo"], r["setup"], fmt(r["precio"]), r["rsi"],
                fmt(r["stop_sugerido"]), r["riesgo_pct"], hs, r["nota"]))
    if filas:
        print()
        if a.senales:
            print("SENALES (stop %g ATR, objetivo %gR; cantidad y dinero los decides tu y el equipo):" % (
                cfg["stop_atr"], cfg["objetivo_r"]))
        else:
            print("QUE HACER (stop %g ATR, objetivo %gR, perdida max %s %s):" % (
                cfg["stop_atr"], cfg["objetivo_r"], fmt(cfg["perdida_max_operacion"], 2),
                "USD" if es_acciones else "USDT"))
        pasan = 0
        for r in filas:
            p = r["plan"]
            if r["veredicto"] == "PASA":
                pasan += 1
                base = p["simbolo"][:-4] if p["simbolo"].endswith("USDT") else p["simbolo"]
                mon = "USDT" if not es_acciones else "USD"
                aviso = "" if r["respaldo_backtest"] == "si" else "  (Aviso: aun no corres backtest.)"
                print()
                if a.senales:
                    salida = "venta OCO" if not es_acciones else "orden bracket"
                    print(">> %s (%s): COMPRA a %s" % (base if es_acciones else p["simbolo"], r["setup"], fmt(p["entrada"])))
                    print("   VENDE en %s (ganancia, +%.1f %%) o en %s (stop, -%.1f %%) con una %s.%s" % (
                        fmt(p["objetivo"]), (p["objetivo"] - p["entrada"]) / p["entrada"] * 100,
                        fmt(p["stop"]), (p["entrada"] - p["stop"]) / p["entrada"] * 100, salida, aviso))
                elif es_acciones:
                    print(">> %s (%s): COMPRA %s acciones de %s a %s (~%s USD) con orden LIMITE." % (
                        base, r["setup"], int(p["cantidad"]), base, fmt(p["entrada"]), fmt(p["nocional"], 2)))
                    print("   Pon una orden BRACKET (venta con dos salidas) de %s acciones:" % int(p["cantidad_venta"]))
                    print("     toma de ganancia %s | stop %s | limite del stop %s" % (
                        fmt(p["objetivo"]), fmt(p["stop"]), fmt(p["stop_limite"])))
                    print("   Si sale mal pierdes ~%s %s; si sale bien ganas ~%s %s netos.%s" % (
                        fmt(p["perdida_en_stop"], 2), mon, fmt(p["ganancia_en_objetivo"], 2), mon, aviso))
                else:
                    print(">> %s (%s): COMPRA %s %s a %s (~%s USDT) con orden LIMITE." % (
                        p["simbolo"], r["setup"], p["cantidad"], base, fmt(p["entrada"]), fmt(p["nocional"], 2)))
                    print("   Cuando se llene, pon una VENTA OCO de %s %s:" % (p["cantidad_venta"], base))
                    print("     toma de ganancia %s | stop %s | limite del stop %s" % (
                        fmt(p["objetivo"]), fmt(p["stop"]), fmt(p["stop_limite"])))
                    print("   Si sale mal pierdes ~%s %s; si sale bien ganas ~%s %s netos.%s" % (
                        fmt(p["perdida_en_stop"], 2), mon, fmt(p["ganancia_en_objetivo"], 2), mon, aviso))
            else:
                print()
                print(">> %s (%s): NO OPERAR." % (r["simbolo"], r["setup"]))
                for m in r["motivos"]:
                    print("   - " + m)
        if pasan:
            print("\nRecuerda: la senal no es garantia. Revisa el simulador: python cripto.py plan PAR y luego sim")
    if errores:
        print("\n%d pares con error (ver scan.json)." % len(errores))
    print("\nGuardado en %s" % os.path.join(a.dir, "scan.json"))
    return 0

# ----------------------------------------------------------------- plan

def calcular_plan(cfg, f, sym, setup, entrada, stop, objetivo_r, objetivo=None):
    fee = cfg["comision"]
    entrada = round_step(entrada, f["tick"])
    stop = floor_step(stop, f["tick"])
    riesgo_u = entrada - stop
    if objetivo is None:
        objetivo = entrada + objetivo_r * riesgo_u
    objetivo = round_step(objetivo, f["tick"])
    perdida_u = riesgo_u + fee * (entrada + stop)          # por unidad, con comisiones
    ganancia_u = (objetivo - entrada) - fee * (entrada + objetivo)
    qty_riesgo = cfg["perdida_max_operacion"] / perdida_u if perdida_u > 0 else 0
    qty_caja = cfg["capital_usdt"] * cfg["posicion_max_pct"] / 100.0 / (entrada * (1 + fee))
    qty = floor_step(min(qty_riesgo, qty_caja), f["step"])
    if f.get("acciones"):
        qty_venta = qty          # en acciones vendes las mismas unidades que compraste
    else:
        # cripto: la comision de la compra se descuenta en la moneda base, se vende un poco menos
        qty_venta = floor_step(qty * (1 - fee), f["step"])
    p = {
        "simbolo": sym, "setup": setup, "entrada": entrada, "stop": stop, "objetivo": objetivo,
        "stop_limite": floor_step(stop * 0.998, f["tick"]),
        "cantidad": qty, "cantidad_venta": qty_venta,
        "nocional": round(qty * entrada, 4),
        "perdida_en_stop": round(qty * perdida_u, 4),
        "ganancia_en_objetivo": round(qty * ganancia_u, 4),
        "rr_neto": round(ganancia_u / perdida_u, 2) if perdida_u > 0 else 0,
        "limita": "riesgo" if qty_riesgo < qty_caja else "capital",
        "filtros": f,
    }
    return p


def chequear(cfg, p, ops_hoy, perdida_hoy, solo_senales=False):
    """Motivos para NO operar. En modo solo_senales se omiten los limites de dinero
    (capital, minimos del exchange, perdida maxima, limite diario): solo quedan los
    filtros de calidad de la senal, que no dependen de cuanto inviertas."""
    f = p["filtros"]
    motivos = []
    if not (p["stop"] < p["entrada"] < p["objetivo"]):
        motivos.append("El orden de precios debe ser stop < entrada < objetivo.")
    if not solo_senales:
        if f.get("acciones"):
            if p["cantidad"] < 1:
                motivos.append("No alcanza ni para 1 accion con tu limite de perdida: la accion es muy cara "
                               "o el stop muy ancho para tu riesgo. Sube el capital o baja el objetivo.")
        else:
            if p["cantidad"] <= 0 or p["cantidad"] < f["min_qty"]:
                motivos.append("La cantidad (%s) es menor al minimo de Binance (%s)." % (p["cantidad"], f["min_qty"]))
            if p["nocional"] < f["min_notional"]:
                motivos.append("La compra vale %s USDT y Binance exige minimo %s USDT." % (
                    fmt(p["nocional"], 2), fmt(f["min_notional"], 2)))
            if p["cantidad_venta"] * p["stop"] < f["min_notional"]:
                motivos.append("La venta en el stop valdria %s USDT, menos que el minimo de %s USDT: "
                               "la orden OCO seria rechazada." % (fmt(p["cantidad_venta"] * p["stop"], 2),
                                                                  fmt(f["min_notional"], 2)))
        if p["perdida_en_stop"] > cfg["perdida_max_operacion"] + 1e-9:
            motivos.append("Perderias %s USDT en el stop; tu limite es %s." % (
                fmt(p["perdida_en_stop"], 2), fmt(cfg["perdida_max_operacion"], 2)))
        if len(ops_hoy) >= cfg["operaciones_max_dia"]:
            motivos.append("Ya hiciste %d operaciones hoy (limite %d)." % (len(ops_hoy), cfg["operaciones_max_dia"]))
        if perdida_hoy + p["perdida_en_stop"] > cfg["perdida_max_dia"] + 1e-9:
            motivos.append("Hoy llevas -%s USDT; con esta podrias llegar a -%s (limite -%s)." % (
                fmt(perdida_hoy, 2), fmt(perdida_hoy + p["perdida_en_stop"], 2), fmt(cfg["perdida_max_dia"], 2)))
    if p["rr_neto"] < cfg["rr_neto_minimo"]:
        motivos.append("Relacion ganancia/riesgo neta %.2f, menor a tu minimo %.2f." % (
            p["rr_neto"], cfg["rr_neto_minimo"]))
    dist = (p["entrada"] - p["stop"]) / p["entrada"]
    if dist < 3 * 2 * cfg["comision"]:
        motivos.append("El stop esta a %.2f %%: muy cerca, las comisiones (%.2f %% ida y vuelta) "
                       "se comen la operacion." % (dist * 100, 2 * cfg["comision"] * 100))
    if not f.get("oco", True):
        motivos.append("Este par no permite ordenes OCO; tendrias que vigilar stop y objetivo a mano.")
    return motivos


def ticket_texto(p, cfg):
    acc = p.get("filtros", {}).get("acciones")
    base = p["simbolo"][:-4] if p["simbolo"].endswith("USDT") else p["simbolo"]
    unidad = "acciones" if acc else base
    l = []
    if acc:
        l.append("TICKET (para colocar A MANO en tu broker de acciones):")
        l.append("  1) COMPRA LIMITE  %s %s de %s a %s  (= %s USD)" % (
            int(p["cantidad"]), unidad, base, fmt(p["entrada"]), fmt(p["nocional"], 2)))
        l.append("  2) Pon una orden BRACKET (venta con dos salidas) de %s %s:" % (int(p["cantidad_venta"]), unidad))
    else:
        l.append("TICKET (para colocar A MANO en Binance > Spot):")
        l.append("  1) COMPRA LIMITE  %s %s a %s  (= %s USDT)" % (
            p["cantidad"], base, fmt(p["entrada"]), fmt(p["nocional"], 2)))
        l.append("  2) Cuando se llene, VENTA OCO de %s %s:" % (p["cantidad_venta"], base))
    moneda = "USD" if acc else "USDT"
    l.append("       - Limite (toma de ganancia): %s" % fmt(p["objetivo"]))
    l.append("       - Stop: %s   Limite del stop: %s" % (fmt(p["stop"]), fmt(p["stop_limite"])))
    l.append("  Si toca el stop: pierdes ~%s %s (con comisiones)." % (fmt(p["perdida_en_stop"], 2), moneda))
    l.append("  Si toca el objetivo: ganas ~%s %s netos.  R:R neto %.2f" % (
        fmt(p["ganancia_en_objetivo"], 2), moneda, p["rr_neto"]))
    l.append("  Nota: en caidas bruscas el stop puede llenarse a peor precio; vigila la posicion.")
    return "\n".join(l)


def cmd_plan(a):
    cfg = cargar_config(a.dir)
    iv_forzado, regimen_sym, regimen_nombre = info_mercado(a)
    es_acciones = getattr(a, "mercado", "cripto") == "acciones"
    datos = crear_datos(a)
    ahora = now_utc(a)
    sym = a.simbolo.upper()
    if not es_acciones and not sym.endswith("USDT"):
        sym += "USDT"
    iv = iv_forzado or a.intervalo or cfg["intervalo"]
    f = filtros(datos.simbolo(sym))
    v = datos.velas(sym, iv, 260, ahora)
    ind = Ind(v)
    i = len(v) - 1
    setup = a.setup
    if not setup:
        hits = setups_en(ind, i)
        setup = hits[0] if hits else "manual"
    entrada = a.entrada if a.entrada else v[i]["c"]
    at = ind.atr[i]
    stop_atr = a.stop_atr if a.stop_atr else cfg["stop_atr"]
    stop = a.stop if a.stop else entrada - stop_atr * at
    r = a.r if a.r else cfg["objetivo_r"]
    p = calcular_plan(cfg, f, sym, setup, entrada, stop, r, a.objetivo)
    p.update({"intervalo": iv, "atr": at, "stop_atr": stop_atr, "objetivo_r": r,
              "precio_actual": v[i]["c"], "generado_utc": ahora.isoformat()})
    ops, perdida = diario_hoy(a.dir, ahora)
    motivos = chequear(cfg, p, ops, perdida, solo_senales=getattr(a, "senales", False))
    btc_ok = btc_px = btc_sma = None
    if cfg.get("filtro_regimen", True):
        _, btc_ok, btc_px, btc_sma = regimen_btc(datos, regimen_sym, iv, 260, ahora)
        if btc_ok is False:
            motivos = motivos + ["Mercado en contra: %s esta por debajo de su media de 50. " % regimen_nombre +
                                 "Las rupturas rinden peor cuando el mercado general cae."]
    p["btc_a_favor"] = btc_ok
    p["veredicto"] = "BLOQUEA" if motivos else "PASA"
    p["motivos"] = motivos
    save_json(os.path.join(a.dir, "plan.json"), p)
    if a.json:
        print(json.dumps(p, ensure_ascii=False, indent=2))
        return 0
    print("PLAN %s (%s, velas %s) | precio actual %s | ATR14 %s (%.2f %%)" % (
        sym, setup, iv, fmt(v[i]["c"]), fmt(at), at / v[i]["c"] * 100))
    print("  Entrada %s | Stop %s (-%.2f %%) | Objetivo %s (+%.2f %%, %.1fR)" % (
        fmt(p["entrada"]), fmt(p["stop"]), (p["entrada"] - p["stop"]) / p["entrada"] * 100,
        fmt(p["objetivo"]), (p["objetivo"] - p["entrada"]) / p["entrada"] * 100, r))
    mon = "USD" if es_acciones else "USDT"
    print("  Capital %s %s | perdida max/operacion %s | tamano limitado por: %s" % (
        fmt(cfg["capital_usdt"], 2), mon, fmt(cfg["perdida_max_operacion"], 2), p["limita"]))
    print("  Hoy: %d operaciones, -%s %s" % (len(ops), fmt(perdida, 2), mon))
    if btc_ok is not None:
        print("  Mercado (%s vs media 50): %s" % (regimen_nombre, "A FAVOR" if btc_ok else "EN CONTRA"))
    print()
    print("RIESGO: %s" % p["veredicto"])
    for m in motivos:
        print("  - " + m)
    print()
    if not motivos:
        print(ticket_texto(p, cfg))
    else:
        print("No hay ticket: corrige lo de arriba (otro stop, otro objetivo o ajusta config.json).")
    print("\nGuardado en %s" % os.path.join(a.dir, "plan.json"))
    return 0

# ----------------------------------------------------------------- sim

def recorrer(barras, entrada, stop, objetivo):
    """Devuelve ('objetivo'|'stop'|'abierta', precio_final, idx)."""
    for k, b in enumerate(barras):
        if b[2] <= stop:          # si una vela toca ambos, cuenta como stop (conservador)
            return "stop", stop, k
        if b[1] >= objetivo:
            return "objetivo", objetivo, k
    return "abierta", barras[-1][3] if barras else entrada, len(barras)


def r_neto(res, final, entrada, stop, fee):
    perdida_u = (entrada - stop) + fee * (entrada + stop)
    if res == "stop":
        return -1.0
    return ((final - entrada) - fee * (entrada + final)) / perdida_u


def cmd_sim(a):
    cfg = cargar_config(a.dir)
    iv_forzado, _, _ = info_mercado(a)
    es_acciones = getattr(a, "mercado", "cripto") == "acciones"
    datos = crear_datos(a)
    ahora = now_utc(a)
    plan = load_json(os.path.join(a.dir, "plan.json"), {}) if not a.simbolo else {}
    sym = (a.simbolo or plan.get("simbolo") or "").upper()
    if not sym:
        print("Falta el par: usa --simbolo o corre primero 'plan'.")
        return 2
    if not es_acciones and not sym.endswith("USDT"):
        sym += "USDT"
    iv = iv_forzado or a.intervalo or plan.get("intervalo") or cfg["intervalo"]
    v = datos.velas(sym, iv, a.historia, ahora)
    if len(v) < 300:
        print("Muy pocas velas (%d) para simular." % len(v))
        return 2
    entrada = a.entrada or plan.get("entrada") or v[-1]["c"]
    stop = a.stop or plan.get("stop")
    objetivo = a.objetivo or plan.get("objetivo")
    ind = Ind(v)
    stop_atr = plan.get("stop_atr", cfg["stop_atr"])
    obj_r = plan.get("objetivo_r", cfg["objetivo_r"])
    if not stop:
        stop = entrada - stop_atr * ind.atr[-1]
    if not objetivo:
        objetivo = entrada + obj_r * (entrada - stop)
    setup = a.setup or plan.get("setup", "manual")
    fee = cfg["comision"]
    H = a.horizonte or HORIZONTE_DEF.get(iv, 48)
    # --- 1) Monte Carlo por bloques con las velas propias del par
    rat = []
    for j in range(1, len(v)):
        pc = v[j - 1]["c"]
        rat.append((v[j]["o"] / pc, v[j]["h"] / pc, v[j]["l"] / pc, v[j]["c"] / pc))
    rnd = random.Random(a.seed)
    B = 4
    cnt = {"objetivo": 0, "stop": 0, "abierta": 0}
    rs, finales = [], []
    for _ in range(a.repeticiones):
        px = entrada
        barras = []
        while len(barras) < H:
            s = rnd.randrange(0, len(rat) - B)
            for q in rat[s:s + B]:
                if len(barras) >= H:
                    break
                barras.append((px * q[0], px * q[1], px * q[2], px * q[3]))
                px = px * q[3]
        res, fin, _ = recorrer(barras, entrada, stop, objetivo)
        cnt[res] += 1
        rs.append(r_neto(res, fin, entrada, stop, fee))
        finales.append(barras[-1][3])
    n = float(a.repeticiones)
    finales.sort()
    # --- 2) Historial real: cada vez que el mismo setup disparo
    hist = {"objetivo": 0, "stop": 0, "abierta": 0}
    hist_r = []
    if setup in SETUPS:
        i = 200
        while i < len(v) - 1:
            if setup in setups_en(ind, i) and ind.atr[i]:
                e = v[i]["c"]
                s_ = e - stop_atr * ind.atr[i]
                o_ = e + obj_r * (e - s_)
                fut = [(x["o"], x["h"], x["l"], x["c"]) for x in v[i + 1:i + 1 + H]]
                if len(fut) < H:
                    break
                res, fin, k = recorrer(fut, e, s_, o_)
                hist[res] += 1
                hist_r.append(r_neto(res, fin, e, s_, fee))
                i += max(k, 1) + 1   # no contar senales mientras la operacion seguia abierta
                continue
            i += 1
    # --- veredicto
    perdida_u = (entrada - stop) + fee * (entrada + stop)
    ganancia_u = (objetivo - entrada) - fee * (entrada + objetivo)
    equilibrio = perdida_u / (perdida_u + ganancia_u) if ganancia_u > 0 else 1.0
    resueltas = cnt["objetivo"] + cnt["stop"]
    gana = cnt["objetivo"] / resueltas if resueltas else 0
    dif = (gana - equilibrio) * 100
    if ganancia_u <= 0:
        veredicto = "El objetivo no cubre las comisiones: no tiene sentido."
    elif abs(dif) < 5:
        veredicto = "Cerca del punto de equilibrio: no hay ventaja clara."
    elif dif >= 15:
        veredicto = "Inclinada fuertemente hacia el objetivo."
    elif dif >= 5:
        veredicto = "Se inclina hacia el objetivo."
    elif dif <= -15:
        veredicto = "Inclinada fuertemente hacia el stop."
    else:
        veredicto = "Se inclina hacia el stop."
    out = {
        "simbolo": sym, "setup": setup, "intervalo": iv, "horizonte_velas": H,
        "entrada": entrada, "stop": stop, "objetivo": objetivo, "semilla": a.seed,
        "repeticiones": a.repeticiones, "velas_historia": len(v),
        "mc": {"objetivo_pct": round(cnt["objetivo"] / n * 100, 1),
               "stop_pct": round(cnt["stop"] / n * 100, 1),
               "abierta_pct": round(cnt["abierta"] / n * 100, 1),
               "r_promedio": round(sum(rs) / n, 3),
               "precio_final_p10_p50_p90": [finales[int(n * 0.1)], finales[int(n * 0.5)], finales[int(n * 0.9)]]},
        "historial": dict(hist, r_promedio=round(sum(hist_r) / len(hist_r), 3) if hist_r else None),
        "equilibrio_pct": round(equilibrio * 100, 1),
        "objetivo_entre_resueltas_pct": round(gana * 100, 1),
        "veredicto": veredicto,
    }
    save_json(os.path.join(a.dir, "sim.json"), out)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    horas = {"1m": 1 / 60., "5m": 5 / 60., "15m": .25, "30m": .5, "1h": 1, "2h": 2, "4h": 4, "1d": 24}.get(iv)
    hz = (" (~%g horas)" % (H * horas)) if horas else ""
    print("SIMULADOR %s | entrada %s stop %s objetivo %s | %d velas %s%s" % (
        sym, fmt(entrada), fmt(stop), fmt(objetivo), H, iv, hz))
    print("  %d repeticiones con las ultimas %d velas del par (semilla %d):" % (a.repeticiones, len(v), a.seed))
    print("    Objetivo primero %5.1f %%" % out["mc"]["objetivo_pct"])
    print("    Stop primero     %5.1f %%" % out["mc"]["stop_pct"])
    print("    Sigue abierta    %5.1f %%" % out["mc"]["abierta_pct"])
    print("    R neto promedio  %+.2f  (despues de comisiones)" % out["mc"]["r_promedio"])
    p10, p50, p90 = out["mc"]["precio_final_p10_p50_p90"]
    print("    Precio al final: p10 %s | mediana %s | p90 %s" % (fmt(p10), fmt(p50), fmt(p90)))
    tot = sum(hist.values())
    if setup in SETUPS:
        print("  Historial real del setup '%s' en estas velas: %d veces -> %d objetivo, %d stop, %d abiertas%s" % (
            setup, tot, hist["objetivo"], hist["stop"], hist["abierta"],
            ("  (R neto prom. %+.2f)" % out["historial"]["r_promedio"]) if hist_r else ""))
        if tot < 10:
            print("    (menos de 10 casos: muestra pequena, no concluyente)")
    print("  Equilibrio: necesitas que el objetivo gane %.1f %% de las resueltas; la simulacion da %.1f %%." % (
        out["equilibrio_pct"], out["objetivo_entre_resueltas_pct"]))
    print("  VEREDICTO: " + veredicto)
    print("  Es una simulacion con el pasado del par, no una prediccion.")
    print("\nGuardado en %s" % os.path.join(a.dir, "sim.json"))
    return 0

# ----------------------------------------------------------------- backtest

HORIZONTE_DEF = {"15m": 96, "30m": 96, "1h": 48, "2h": 36, "4h": 30, "6h": 24, "12h": 20, "1d": 20}


def operaciones(v, ind, hits, setup, stop_atr, R, H, fee):
    """Opera la regla sobre todo el historial, sin solapar operaciones.
    Devuelve [(timestamp, resultado, R_neto)]."""
    ops = []
    i, n = 200, len(v)
    while i < n - 1:
        if setup in hits[i] and ind.atr[i]:
            e = v[i]["c"]
            s = e - stop_atr * ind.atr[i]
            if s <= 0:
                i += 1
                continue
            o = e + R * (e - s)
            fut = [(x["o"], x["h"], x["l"], x["c"]) for x in v[i + 1:i + 1 + H]]
            if len(fut) < H:
                break
            res, fin, k = recorrer(fut, e, s, o)
            ops.append((v[i]["t"], res, r_neto(res, fin, e, s, fee)))
            i += max(k, 1) + 1
            continue
        i += 1
    return ops


def cmd_backtest(a):
    cfg = cargar_config(a.dir)
    iv_forzado, regimen_sym, _ = info_mercado(a)
    datos = crear_datos(a)
    ahora = now_utc(a)
    fee = cfg["comision"]
    ivs = [iv_forzado] if iv_forzado else [x.strip() for x in a.intervalos.split(",") if x.strip()]
    rs = [float(x) for x in a.rs.split(",")]
    sas = [float(x) for x in a.stop_atrs.split(",")]
    setups = [a.setup] if a.setup else list(SETUPS)
    tick = seleccionar_pares(datos, a)
    combos = {}   # (iv, setup, stop_atr, R) -> {"ops": [...], "pares": {sym: [r,...]}}
    velas_info = {}
    estado_iv = {}   # iv -> regimen BTC {timestamp: bool}
    errores = []
    total = len(tick) * len(ivs)
    hecho = 0
    for iv in ivs:
        H = a.horizonte or HORIZONTE_DEF.get(iv, 48)
        estado_iv[iv] = regimen_btc(datos, regimen_sym, iv, a.historia, ahora)[0]
        for t in tick:
            sym = t["symbol"]
            hecho += 1
            if not a.json:
                sys.stderr.write("\r  descargando %d/%d  %-14s %s   " % (hecho, total, sym, iv))
                sys.stderr.flush()
            try:
                v = datos.velas(sym, iv, a.historia, ahora)
            except RuntimeError as e:
                errores.append("%s %s: %s" % (sym, iv, e))
                continue
            if len(v) < 300:
                continue
            ind = Ind(v)
            if getattr(a, "mercado", "cripto") != "acciones" and es_estable(v, ind, len(v) - 1):
                continue
            velas_info.setdefault(iv, []).append(len(v))
            hits = [setups_en(ind, i) if i >= 200 else [] for i in range(len(v))]
            for st in setups:
                for sa in sas:
                    for R in rs:
                        ops = operaciones(v, ind, hits, st, sa, R, H, fee)
                        c = combos.setdefault((iv, st, sa, R), {"ops": [], "pares": {}, "H": H})
                        c["ops"].extend(ops)
                        if ops:
                            c["pares"][sym] = [o[2] for o in ops]
            if not a.offline:
                time.sleep(0.05)
    if not a.json:
        sys.stderr.write("\r" + " " * 60 + "\r")
    filas = []
    for (iv, st, sa, R), c in combos.items():
        ops = c["ops"]
        n = len(ops)
        if n == 0:
            filas.append({"intervalo": iv, "setup": st, "stop_atr": sa, "r": R, "n": 0})
            continue
        ops.sort(key=lambda o: o[0])
        mitad = n // 2
        prim = [o[2] for o in ops[:mitad]] or [0]
        seg = [o[2] for o in ops[mitad:]] or [0]
        obj = sum(1 for o in ops if o[1] == "objetivo")
        stp = sum(1 for o in ops if o[1] == "stop")
        rsum = sum(o[2] for o in ops)
        pares_pos = sum(1 for lst in c["pares"].values() if sum(lst) > 0)
        est = estado_iv.get(iv)
        ops_btc = [o for o in ops if est and est.get(o[0])] if est else []
        n_btc = len(ops_btc)
        r_prom_btc = round(sum(o[2] for o in ops_btc) / n_btc, 3) if n_btc else None
        filas.append({
            "intervalo": iv, "setup": st, "stop_atr": sa, "r": R, "horizonte": c["H"], "n": n,
            "objetivo": obj, "stop": stp, "abiertas": n - obj - stp,
            "gana_pct": round(obj / (obj + stp) * 100, 1) if obj + stp else 0.0,
            "r_prom": round(rsum / n, 3), "r_total": round(rsum, 2),
            "r_prom_1ra_mitad": round(sum(prim) / len(prim), 3),
            "r_prom_2da_mitad": round(sum(seg) / len(seg), 3),
            "n_btc": n_btc, "r_prom_btc": r_prom_btc,
            "pares": len(c["pares"]), "pares_positivos": pares_pos,
            "mejores_pares": sorted(((s, round(sum(l), 2), len(l)) for s, l in c["pares"].items()),
                                    key=lambda x: -x[1])[:5],
        })
    filas.sort(key=lambda f: (f["n"] < a.min_ops, -f.get("r_prom", -9)))
    candidatas = [f for f in filas if f["n"] >= a.min_ops and f["r_prom"] > 0
                  and f["r_prom_1ra_mitad"] > 0 and f["r_prom_2da_mitad"] > 0]
    res = {"generado_utc": ahora.isoformat(), "pares": len(tick), "historia_velas": a.historia,
           "comision": fee, "min_ops": a.min_ops, "combinaciones": filas,
           "candidatas": [(f["intervalo"], f["setup"], f["stop_atr"], f["r"]) for f in candidatas],
           "errores": errores}
    save_json(os.path.join(a.dir, "backtest.json"), res)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    fuente_bt = "acciones EE.UU." if getattr(a, "mercado", "cripto") == "acciones" else "Binance spot"
    print("BACKTEST %s | %d pares | intervalos %s | stop %s ATR | objetivos %s R | comision %.2f %%/lado" % (
        fuente_bt, len(tick), ",".join(ivs), ",".join("%g" % x for x in sas), ",".join("%g" % x for x in rs), fee * 100))
    for iv in ivs:
        if velas_info.get(iv):
            print("  %s: hasta %d velas por par, sin solapar operaciones, max %d velas por operacion" % (
                iv, max(velas_info[iv]), HORIZONTE_DEF.get(iv, 48) if not a.horizonte else a.horizonte))
    reg_nom = "SPY" if getattr(a, "mercado", "cripto") == "acciones" else "BTC"
    print()
    print("%-4s %-10s %4s %4s %5s %6s %8s %8s %8s %10s %9s" % (
        "INT", "SETUP", "STOP", "R", "OPS", "GANA%", "R PROM", "1RA MIT", "2DA MIT", reg_nom + "+(ops/R)", "PARES +"))
    for f in filas:
        if f["n"] == 0:
            print("%-4s %-10s %4g %4g %5d   (sin senales)" % (f["intervalo"], f["setup"], f["stop_atr"], f["r"], 0))
            continue
        marca = "  <- candidata" if f in candidatas else ("  (pocas ops)" if f["n"] < a.min_ops else "")
        bc = "%d/%+.2f" % (f["n_btc"], f["r_prom_btc"]) if f.get("r_prom_btc") is not None else "-"
        print("%-4s %-10s %4g %4g %5d %6.1f %+8.3f %+8.3f %+8.3f %10s %4d/%-4d%s" % (
            f["intervalo"], f["setup"], f["stop_atr"], f["r"], f["n"], f["gana_pct"], f["r_prom"],
            f["r_prom_1ra_mitad"], f["r_prom_2da_mitad"], bc, f["pares_positivos"], f["pares"], marca))
    print()
    print("R PROM = ganancia promedio por operacion en unidades de riesgo, ya con comisiones")
    print("(+0.10 con riesgo de 0.40 USDT = +0.04 USDT por operacion). 1RA/2DA MIT = la mitad")
    print("mas antigua y la mas reciente del periodo: una regla solida gana en las dos.")
    print("%s+ = las mismas operaciones pero SOLO cuando %s estaba sobre su media 50 (mercado a" % (reg_nom, reg_nom))
    print("favor). Si ese R es mejor que el R PROM, el filtro de regimen ayuda.")
    print()
    if candidatas:
        f = candidatas[0]
        print("MEJOR CANDIDATA: %s %s, stop %g ATR, objetivo %gR -> %+.3f R por operacion en %d operaciones." % (
            f["intervalo"], f["setup"], f["stop_atr"], f["r"], f["r_prom"], f["n"]))
        print("  Pares donde mas sumo: " + ", ".join("%s (%+.2fR en %d)" % x for x in f["mejores_pares"]))
        print("  Cuidado: probar muchas combinaciones y quedarse con la mejor exagera la ventaja.")
        print("  Confirmala en practica antes de usar dinero real.")
    else:
        print("NINGUNA combinacion gano de forma consistente (R prom > 0 en ambas mitades, con %d+ operaciones)." % a.min_ops)
        print("Con estas reglas y estas comisiones, lo honesto es no operar estas senales.")
    if errores:
        print("\n%d descargas con error (ver backtest.json)." % len(errores))
    print("\nGuardado en %s" % os.path.join(a.dir, "backtest.json"))
    return 0

# ----------------------------------------------------------------- diario / config

def cmd_diario(a):
    path = os.path.join(a.dir, "diario.json")
    j = load_json(path, [])
    ahora = now_utc(a)
    if a.pnl is not None:
        j.append({"fecha": ahora.astimezone(COT).date().isoformat(),
                  "hora": ahora.astimezone(COT).strftime("%H:%M"),
                  "simbolo": (a.simbolo or "").upper(), "pnl": a.pnl, "nota": a.nota or ""})
        save_json(path, j)
        print("Registrado: %s %+.4f USDT" % ((a.simbolo or "").upper(), a.pnl))
    ops, perdida = diario_hoy(a.dir, ahora)
    tot = sum(x.get("pnl", 0) for x in j)
    print("Hoy: %d operaciones, resultado %+.4f USDT (perdidas %.4f). Total historico %+.4f USDT en %d operaciones." % (
        len(ops), sum(x.get("pnl", 0) for x in ops), perdida, tot, len(j)))
    return 0


def cmd_config(a):
    cfg = cargar_config(a.dir)
    cambios = {}
    for kv in a.set or []:
        k, _, val = kv.partition("=")
        if k not in DEFAULT_CONFIG:
            print("Clave desconocida: %s" % k)
            return 2
        if isinstance(DEFAULT_CONFIG[k], bool):
            cambios[k] = val.strip().lower() in ("1", "true", "si", "sí", "yes", "on")
        else:
            cambios[k] = type(DEFAULT_CONFIG[k])(val)
    if cambios:
        cfg.update(cambios)
        save_json(cfg_path(a.dir), cfg)
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
    print("Archivo: %s" % os.path.abspath(cfg_path(a.dir)))
    return 0

# ----------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Analisis spot Binance (no coloca ordenes).")
    ap.add_argument("--dir", default="cripto", help="carpeta de trabajo (config, plan, diario)")
    ap.add_argument("--offline", help="carpeta con JSON guardados en vez de la API")
    ap.add_argument("--now", help="fijar la hora UTC, ej. 2026-11-18T15:00")
    ap.add_argument("--json", action="store_true")
    sp = ap.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("scan")
    s.add_argument("--intervalo")
    s.add_argument("--quote", default="USDT")
    s.add_argument("--top", type=int, default=60, help="pares con mas volumen a revisar")
    s.add_argument("--min-vol", type=float, default=5e6, help="volumen 24h minimo en USDT")
    s.add_argument("--setup", choices=SETUPS)
    s.add_argument("--symbols", help="lista fija, ej. BTCUSDT,SOLUSDT")
    s.add_argument("--min-hist", type=int, default=8, help="antecedentes minimos del setup en el par")
    s.add_argument("--mercado", choices=["cripto", "acciones"], default="cripto")
    s.add_argument("--senales", action="store_true", help="modo senales: sin limites de dinero, solo que comprar y vender")
    s.set_defaults(fn=cmd_scan)

    p = sp.add_parser("plan")
    p.add_argument("simbolo")
    p.add_argument("--entrada", type=float)
    p.add_argument("--stop", type=float)
    p.add_argument("--objetivo", type=float)
    p.add_argument("--r", type=float, help="objetivo en multiplos del riesgo")
    p.add_argument("--stop-atr", type=float)
    p.add_argument("--setup")
    p.add_argument("--intervalo")
    p.add_argument("--mercado", choices=["cripto", "acciones"], default="cripto")
    p.add_argument("--senales", action="store_true", help="modo senales: sin limites de dinero")
    p.set_defaults(fn=cmd_plan)

    m = sp.add_parser("sim")
    m.add_argument("--simbolo")
    m.add_argument("--entrada", type=float)
    m.add_argument("--stop", type=float)
    m.add_argument("--objetivo", type=float)
    m.add_argument("--setup")
    m.add_argument("--intervalo")
    m.add_argument("--horizonte", type=int, help="velas maximas que dura la operacion (48 en 1h, 30 en 4h, 20 en 1d)")
    m.add_argument("--historia", type=int, default=1500, help="velas pasadas a usar")
    m.add_argument("--repeticiones", type=int, default=10000)
    m.add_argument("--seed", type=int, default=19)
    m.add_argument("--mercado", choices=["cripto", "acciones"], default="cripto")
    m.set_defaults(fn=cmd_sim)

    b = sp.add_parser("backtest")
    b.add_argument("--intervalos", default="1h,4h")
    b.add_argument("--rs", default="1.5,2,3", help="objetivos a probar, en R")
    b.add_argument("--stop-atrs", default="1.5", help="stops a probar, en ATR (ej. 1,1.5,2)")
    b.add_argument("--setup", choices=SETUPS)
    b.add_argument("--quote", default="USDT")
    b.add_argument("--top", type=int, default=60)
    b.add_argument("--min-vol", type=float, default=5e6)
    b.add_argument("--symbols")
    b.add_argument("--historia", type=int, default=1500, help="velas por par e intervalo")
    b.add_argument("--horizonte", type=int, help="velas maximas por operacion (por defecto 48 en 1h, 30 en 4h)")
    b.add_argument("--min-ops", type=int, default=30, help="operaciones minimas para confiar en una fila")
    b.add_argument("--mercado", choices=["cripto", "acciones"], default="cripto")
    b.set_defaults(fn=cmd_backtest)

    d = sp.add_parser("diario")
    d.add_argument("--simbolo")
    d.add_argument("--pnl", type=float, help="resultado en USDT (negativo si perdiste)")
    d.add_argument("--nota")
    d.set_defaults(fn=cmd_diario)

    c = sp.add_parser("config")
    c.add_argument("--set", nargs="*", help="clave=valor, ej. capital_usdt=20")
    c.set_defaults(fn=cmd_config)

    a = ap.parse_args(argv)
    ensure_dir(a.dir)
    try:
        return a.fn(a)
    except RuntimeError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
