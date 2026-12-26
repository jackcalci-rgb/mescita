"""Mescita a calice: controllo bottiglie aperte vs calici venduti, collegato a Odoo."""
import csv
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import auth
import posizioni
from categorie import CALICI_PER_BOTTIGLIA, CATEGORIE, stato_durata
from odoo_client import OdooClient

DB_PATH = os.getenv("MESCITA_DB", os.path.join(os.path.dirname(__file__), "mescita.db"))
odoo = OdooClient()
app = FastAPI(title="Mescita")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessioni (
  id INTEGER PRIMARY KEY, data TEXT NOT NULL, aperta_il TEXT NOT NULL, chiusa_il TEXT);
CREATE TABLE IF NOT EXISTS bottiglie (
  id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, nome TEXT NOT NULL,
  categoria TEXT NOT NULL, aperta_il TEXT NOT NULL, calici INTEGER NOT NULL DEFAULT 0,
  stato TEXT NOT NULL DEFAULT 'aperta',          -- aperta | finita | chiusa
  chiusa_il TEXT, giorni_aperta INTEGER, faccina TEXT, scaricata_odoo INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS vendite (
  id INTEGER PRIMARY KEY, bottiglia_id INTEGER NOT NULL, sessione_id INTEGER NOT NULL,
  ts TEXT NOT NULL, calici INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS categoria_prodotto (
  product_id INTEGER PRIMARY KEY, categoria TEXT NOT NULL);
-- (vecchio) quale prodotto POS "calice" corrisponde a quale vino in bottiglia
CREATE TABLE IF NOT EXISTS abbinamenti (
  calice_product_id INTEGER PRIMARY KEY, calice_nome TEXT NOT NULL, vino_product_id INTEGER NOT NULL);
-- abbinamenti manuali produttore -> bottiglia, usati quando quello automatico
-- (nome produttore contenuto nel nome della bottiglia) non basta.
-- calice_product_id = 0 vale per qualsiasi calice; produttore = '' per qualsiasi produttore.
CREATE TABLE IF NOT EXISTS abbinamenti_produttore (
  calice_product_id INTEGER NOT NULL DEFAULT 0, produttore TEXT NOT NULL DEFAULT '',
  descrizione TEXT NOT NULL, vino_product_id INTEGER NOT NULL,
  PRIMARY KEY (calice_product_id, produttore));
-- calici bevuti dal personale, offerti, assaggi o versati: escono dalla bottiglia ma non dalla cassa
-- vini da spingere, decisi dall'amministratore: P = proponi (ne abbiamo tante), V = vende bene (mai senza)
CREATE TABLE IF NOT EXISTS evidenza (product_id INTEGER PRIMARY KEY, segno TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS autoconsumo (
  id INTEGER PRIMARY KEY, bottiglia_id INTEGER NOT NULL, product_id INTEGER NOT NULL, nome TEXT NOT NULL,
  calici INTEGER NOT NULL, motivo TEXT NOT NULL, nota TEXT NOT NULL DEFAULT '', utente TEXT, ts TEXT NOT NULL);
"""


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


with db() as c:
    c.executescript(SCHEMA)
    if "aperta_ts" not in [r["name"] for r in c.execute("PRAGMA table_info(bottiglie)")]:
        c.execute("ALTER TABLE bottiglie ADD COLUMN aperta_ts TEXT")  # ora di apertura, UTC
    auth.init(c)
    for col, tipo in (("aperta_da", "TEXT"), ("chiusa_da", "TEXT"), ("prezzo", "REAL"),
                      ("autoconsumo", "INTEGER NOT NULL DEFAULT 0")):
        if col not in [r["name"] for r in c.execute("PRAGMA table_info(bottiglie)")]:
            c.execute(f"ALTER TABLE bottiglie ADD COLUMN {col} {tipo}")
    if "utente" not in [r["name"] for r in c.execute("PRAGMA table_info(vendite)")]:
        c.execute("ALTER TABLE vendite ADD COLUMN utente TEXT")
    if "scaricata_ts" not in [r["name"] for r in c.execute("PRAGMA table_info(bottiglie)")]:
        c.execute("ALTER TABLE bottiglie ADD COLUMN scaricata_ts TEXT")  # quando Odoo ha confermato lo scarico
    # riallinea i contatori: autoconsumo = somma delle registrazioni, calici mai sotto l'autoconsumo
    # (prima il "−" poteva scendere sotto l'autoconsumo e lasciare numeri incoerenti)
    c.execute("""UPDATE bottiglie SET autoconsumo = COALESCE(
                   (SELECT SUM(calici) FROM autoconsumo a WHERE a.bottiglia_id = bottiglie.id), 0)
                 WHERE stato != 'chiusa'""")
    c.execute("UPDATE bottiglie SET calici = autoconsumo WHERE stato != 'chiusa' AND calici < autoconsumo")
    c.execute("""INSERT OR IGNORE INTO abbinamenti_produttore
                 SELECT calice_product_id, '', calice_nome, vino_product_id FROM abbinamenti""")


# ---------------------------------------------------------------- accesso
PUBBLICI = ("/login", "/api/login", "/static/")
SOGLIA_PREZZO = float(os.getenv("MESCITA_SOGLIA_PREZZO", "45"))


@app.middleware("http")
async def richiedi_login(request: Request, call_next):
    path = request.url.path
    if not path.startswith(PUBBLICI):
        with db() as c:
            u = auth.utente_da_token(c, request.cookies.get(auth.COOKIE))
        if not u:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Accesso richiesto"}, status_code=401)
            return RedirectResponse("/login")
        request.state.utente = dict(u)
    return await call_next(request)


def chi(request: Request):
    return request.state.utente["nome"]


def solo_admin(request: Request):
    if request.state.utente["ruolo"] != "admin":
        raise HTTPException(403, "Solo l'amministratore può farlo")


class Login(BaseModel):
    nome: str
    pin: str


@app.post("/api/login")
def login(l: Login, request: Request):
    with db() as c:
        u = auth.verifica(c, l.nome, l.pin)
        if not u:
            raise HTTPException(401, "Nome o PIN sbagliati")
        r = JSONResponse({"nome": u["nome"], "ruolo": u["ruolo"]})
        r.set_cookie(auth.COOKIE, auth.crea_token(c, u["id"]), max_age=auth.DURATA,
                     httponly=True, samesite="lax", secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https")
        return r


@app.post("/api/logout")
def logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie(auth.COOKIE)
    return r


@app.get("/api/me")
def me(request: Request):
    return request.state.utente


@app.get("/api/utenti")
def lista_utenti(request: Request):
    solo_admin(request)
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, nome, ruolo, attivo, creato_il FROM utenti ORDER BY attivo DESC, nome")]


class NuovoUtente(BaseModel):
    nome: str
    pin: str
    ruolo: str = "dipendente"


def _controlla_pin(pin):
    if not re.fullmatch(r"\d{4,8}", pin or ""):
        raise HTTPException(400, "Il PIN deve avere da 4 a 8 cifre")


@app.post("/api/utenti")
def aggiungi_utente(u: NuovoUtente, request: Request):
    solo_admin(request)
    _controlla_pin(u.pin)
    if not u.nome.strip() or u.ruolo not in ("dipendente", "admin"):
        raise HTTPException(400, "Dati non validi")
    with db() as c:
        if c.execute("SELECT 1 FROM utenti WHERE nome=?", (u.nome.strip(),)).fetchone():
            raise HTTPException(400, "Esiste già un utente con questo nome")
        auth.nuovo_utente(c, u.nome, u.pin, u.ruolo)
    return lista_utenti(request)


class ModificaUtente(BaseModel):
    pin: Optional[str] = None
    ruolo: Optional[str] = None
    attivo: Optional[bool] = None


@app.post("/api/utenti/{uid}")
def modifica_utente(uid: int, m: ModificaUtente, request: Request):
    solo_admin(request)
    with db() as c:
        if uid == request.state.utente["id"] and (m.attivo is False or m.ruolo == "dipendente"):
            raise HTTPException(400, "Non puoi disattivare o declassare te stesso")
        if m.pin is not None:
            _controlla_pin(m.pin)
            auth.imposta_pin(c, uid, m.pin)
        if m.ruolo in ("dipendente", "admin"):
            c.execute("UPDATE utenti SET ruolo=? WHERE id=?", (m.ruolo, uid))
        if m.attivo is not None:
            c.execute("UPDATE utenti SET attivo=? WHERE id=?", (int(m.attivo), uid))
    return lista_utenti(request)


def adesso_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def oggi():
    return os.getenv("MESCITA_OGGI") or date.today().isoformat()  # override per test


def giorni_da(d):
    return (date.fromisoformat(oggi()) - date.fromisoformat(d)).days


def faccina(calici):
    return "sorridente" if calici == CALICI_PER_BOTTIGLIA else "arrabbiata"


def sessione_aperta(c):
    return c.execute("SELECT * FROM sessioni WHERE chiusa_il IS NULL ORDER BY id DESC LIMIT 1").fetchone()


def sessione_corrente(c):
    """La sessione si apre da sola alla prima operazione della giornata."""
    s = sessione_aperta(c)
    if not s:
        c.execute("INSERT INTO sessioni (data, aperta_il) VALUES (?, ?)",
                  (oggi(), datetime.now().isoformat(timespec="seconds")))
        s = sessione_aperta(c)
    return s


def serializza(b):
    d = dict(b)
    g = giorni_da(b["aperta_il"]) if b["stato"] != "chiusa" else b["giorni_aperta"]
    d["giorni"] = g
    d["durata"] = stato_durata(b["categoria"], g)
    d["max_giorni"] = CATEGORIE.get(b["categoria"], {}).get("max")
    d["categoria_nome"] = CATEGORIE.get(b["categoria"], {}).get("nome", b["categoria"])
    d["faccina_prevista"] = faccina(b["calici"])
    d["costosa"] = bool(d.get("prezzo") and d["prezzo"] > SOGLIA_PREZZO)
    return d


# ---------------------------------------------------------------- API
@app.get("/api/info")
def info():
    return {"demo": odoo.demo, "calici_per_bottiglia": CALICI_PER_BOTTIGLIA, "motivi_autoconsumo": MOTIVI_AUTOCONSUMO, "soglia_prezzo": SOGLIA_PREZZO,
            "categorie": CATEGORIE, "oggi": oggi()}


_CAT_POS = {"t": 0, "map": {}}


def categorie_pos():
    """{product_id: categoria POS} letta da Odoo, tenuta in memoria 10 minuti."""
    import time
    if time.time() - _CAT_POS["t"] > 600:
        try:
            _CAT_POS["map"] = {v["id"]: v.get("categoria") or "" for v in odoo.inventario_vini()}
            _CAT_POS["t"] = time.time()
        except Exception:
            pass
    return _CAT_POS["map"]


def indovina_categoria(nome, cat_pos=""):
    """Categoria di durata proposta dal nome del vino e dalla categoria POS (si può cambiare)."""
    n, c = norm(nome), norm(cat_pos)
    def ha(*parole):
        return any(p in n for p in parole)
    if ha("passito", "moscato", "picolit", "verduzzo", "recioto", "vendemmia tardiva", "sauternes",
          "porto", "marsala", "dolce", "late harvest", "ice wine", "tokaji", "ramandolo"):
        return "dolce"
    if "bollicin" in c or ha("spumante", "prosecco", "franciacorta", "champagne", "brut", "cremant",
                              "charmat", "metodo classico", "trento doc", "cava", "sekt", "pas dose", "frizzante"):
        return "spumante"
    if "ross" in c or ha("rosso", "merlot", "cabernet", "refosco", "schioppettino", "pignolo", "teran",
                          "nebbiolo", "barolo", "barbaresco", "sangiovese", "chianti", "brunello", "amarone",
                          "lagrein", "syrah", "primitivo", "aglianico", "montepulciano", "nero d avola"):
        if ha("pinot nero", "pinot noir", "blauburgunder", "schiava", "bardolino", "grignolino",
              "dolcetto", "gamay", "beaujolais", "frappato", "pelaverga"):
            return "rosso_leggero"
        return "rosso_corposo"
    if ha("barrique", "legno", "riserva", "orange", "macerat", "anfora", "skin"):
        return "bianco_corposo"
    return "bianco_leggero"


# ---------------------------------------------------------------- dove sono i vini
_POS = {"chiave": None, "vini": [], "per_id": {}, "per_nome": {}}


def _posizioni():
    """Posizioni nei frighi e in cantina: il CSV caricato dall'admin se c'è, altrimenti
    dati/posizioni-vini.csv. Ritorna (vini, fonte, aggiornato, da)."""
    with db() as c:
        imp = {r["chiave"]: r["valore"] for r in c.execute(
            "SELECT * FROM impostazioni WHERE chiave LIKE 'posizioni_%'")}
    if imp.get("posizioni_csv"):
        testo, fonte, agg, da = imp["posizioni_csv"], "caricato", imp.get("posizioni_ts"), imp.get("posizioni_da")
    else:
        try:
            testo = posizioni.da_file()
        except OSError:
            testo = ""
        fonte, agg, da = "file", None, None
    chiave = hash(testo)
    if _POS["chiave"] != chiave:
        try:
            vini = posizioni.leggi(testo) if testo else []
        except ValueError:
            logging.getLogger("mescita").warning("file delle posizioni non valido", exc_info=True)
            vini = []
        _POS.update(chiave=chiave, vini=vini, per_id={v["product_id"]: v for v in vini},
                    per_nome={norm(v["nome"]): v for v in vini})
    return _POS["vini"], fonte, agg, da


def dove(product_id, nome=""):
    """Posti del vino (lista, vuota se non è nell'elenco). Cerca per id Odoo, poi per nome."""
    _posizioni()
    v = _POS["per_id"].get(product_id) or _POS["per_nome"].get(norm(nome))
    return v["posti"] if v else []


PAROLE_CALICE = {"calice", "calici", "vino", "vini", "bianco", "rosso", "rose", "100ml", "150ml", "125ml",
                 "ml", "cr", "cb", "al", "bicchiere", "mescita", "bollicine", "spumante", "di", "del", "della"}


def dove_per_calice(produttore, prodotto="", vino_product_id=None):
    """Bottiglie da cui viene un calice battuto in cassa, con i loro posti.
    Prima l'abbinamento manuale, poi il produttore scelto in cassa contenuto nel nome
    della bottiglia, poi le parole del nome del calice (es. "Calice Humar Ribolla")."""
    vini, *_ = _posizioni()
    if vino_product_id:
        v = _POS["per_id"].get(vino_product_id)
        return [{"product_id": v["product_id"], "nome": v["nome"], "posti": v["posti"]}] if v else []
    prod = norm(produttore)
    parole = [p for p in norm(re.sub(r"\(.*?\)|\[.*?\]", " ", prodotto or "")).split()
              if p not in PAROLE_CALICE and len(p) > 2 and not p.isdigit()]
    con_parole = lambda vv: [v for v in vv if parole and all(p in norm(v["nome"]).split() for p in parole)]
    cand = [v for v in vini if prod in norm(v["nome"])] if prod else []
    # più vini dello stesso produttore: restringe con il nome del calice (es. "Friulano")
    cand = con_parole(cand) or cand if cand else con_parole(vini)
    return [{"product_id": v["product_id"], "nome": v["nome"], "posti": v["posti"]} for v in cand[:8]]


def segni():
    """{product_id: 'P'|'V'}. Al primo uso parte dai segni dello schema del 26/12/2026."""
    vini, *_ = _posizioni()
    with db() as c:
        if not c.execute("SELECT 1 FROM impostazioni WHERE chiave='evidenza_iniziale'").fetchone() and vini:
            per_nome = {v["nome"]: v["product_id"] for v in vini}
            c.executemany("INSERT OR IGNORE INTO evidenza VALUES (?, ?)",
                          [(per_nome[n], s) for n, s in posizioni.SEGNI_PER_NOME.items() if n in per_nome])
            c.execute("INSERT INTO impostazioni VALUES ('evidenza_iniziale', '1')")
        return {r["product_id"]: r["segno"] for r in c.execute("SELECT * FROM evidenza")}


@app.get("/api/posizioni")
def get_posizioni(request: Request):
    """Elenco dei vini con i loro posti, per la scheda "Dove" (tutti i dipendenti)."""
    vini, fonte, agg, da = _posizioni()
    seg = segni()
    with db() as c:
        aperte = {r["product_id"]: r["n"] for r in c.execute(
            "SELECT product_id, COUNT(*) n FROM bottiglie WHERE stato != 'chiusa' GROUP BY product_id")}
        mapp = {r["product_id"]: r["categoria"] for r in c.execute("SELECT * FROM categoria_prodotto")}
    return {"fonte": fonte, "aggiornato": agg, "da": da, "frighi": posizioni.FRIGHI, "disegno": posizioni.DISEGNO,
            "puo_spostare": puo_spostare(request),
            "vini": [{**v, "aperte": aperte.get(v["product_id"], 0), "segno": seg.get(v["product_id"], ""),
                      "categoria": mapp.get(v["product_id"]) or indovina_categoria(v["nome"])} for v in vini]}


class Evidenza(BaseModel):
    product_id: int
    segno: str = ""


@app.post("/api/evidenza")
def set_evidenza(e: Evidenza, request: Request):
    """L'amministratore decide quali vini spingere (solo nell'app, non su Odoo)."""
    solo_admin(request)
    if e.segno not in ("", "P", "V"):
        raise HTTPException(400, "Segno non valido")
    segni()
    with db() as c:
        if e.segno:
            c.execute("INSERT OR REPLACE INTO evidenza VALUES (?, ?)", (e.product_id, e.segno))
        else:
            c.execute("DELETE FROM evidenza WHERE product_id=?", (e.product_id,))
    return {"product_id": e.product_id, "segno": e.segno}


# Chi può spostare i vini e caricare l'elenco delle posizioni: i nomi in MESCITA_CHI_SPOSTA
# (separati da virgola, es. "Jack"); se è vuoto, gli amministratori.
CHI_SPOSTA = [n.strip().lower() for n in os.getenv("MESCITA_CHI_SPOSTA", "").split(",") if n.strip()]


def puo_spostare(request: Request):
    u = request.state.utente
    if CHI_SPOSTA:
        return u["nome"].strip().lower() in CHI_SPOSTA
    return u["ruolo"] == "admin"


def solo_chi_sposta(request: Request):
    if not puo_spostare(request):
        raise HTTPException(403, "Solo chi gestisce la cantina può spostare i vini")


def _salva_posizioni(c, testo, request):
    # nella tabella impostazioni di auth.py (chiave, valore)
    c.executemany("INSERT OR REPLACE INTO impostazioni VALUES (?, ?)",
                  [("posizioni_csv", testo.lstrip("\ufeff")),
                   ("posizioni_ts", datetime.now().isoformat(timespec="seconds")),
                   ("posizioni_da", chi(request))])


class Sposta(BaseModel):
    product_id: int
    tipo: str                        # esposizione | scorta | togli_esposizione
    frigo: str = ""
    colonna: str = ""
    ripiano: Optional[int] = None
    posto: Optional[int] = None
    fila: str = ""
    bottiglie: Optional[int] = None


@app.post("/api/posizioni/sposta")
def sposta_vino(s: Sposta, request: Request):
    """Sposta un vino nel disegno dei frighi (se il posto è occupato, i due vini si scambiano).
    L'elenco modificato vale al posto del file, come un CSV caricato. Non scrive su Odoo."""
    solo_chi_sposta(request)
    vini, *_ = _posizioni()
    try:
        nuovi = posizioni.sposta(vini, s.product_id, dict(s))
    except ValueError as e:
        raise HTTPException(400, str(e))
    with db() as c:
        _salva_posizioni(c, posizioni.scrivi(nuovi), request)
    return get_posizioni(request)


class CaricaPosizioni(BaseModel):
    csv: str


@app.post("/api/posizioni")
def carica_posizioni(p: CaricaPosizioni, request: Request):
    """Carica un nuovo elenco delle posizioni (CSV). Non scrive su Odoo."""
    solo_chi_sposta(request)
    try:
        vini = posizioni.leggi(p.csv)
    except (ValueError, csv.Error) as e:
        raise HTTPException(400, f"File non valido: {e}")
    with db() as c:
        _salva_posizioni(c, p.csv, request)
    return {"vini": len(vini)}


@app.delete("/api/posizioni")
def ripristina_posizioni(request: Request):
    """Torna all'elenco del repository (dati/posizioni-vini.csv)."""
    solo_chi_sposta(request)
    with db() as c:
        c.execute("DELETE FROM impostazioni WHERE chiave LIKE 'posizioni_%'")
    return {"ok": True}


@app.get("/api/stock")
def stock():
    vini = odoo.vini_in_stock()
    with db() as c:
        mapp = {r["product_id"]: r["categoria"] for r in c.execute("SELECT * FROM categoria_prodotto")}
    pos = categorie_pos() if any(v["id"] not in mapp and not v.get("categ") for v in vini) else {}
    seg = segni()
    for v in vini:
        v["categoria"] = mapp.get(v["id"]) or v.get("categ") or indovina_categoria(v["name"], pos.get(v["id"], ""))
        v["dove"] = dove(v["id"], v["name"])
        v["segno"] = seg.get(v["id"], "")
    return vini


class CambiaCategoria(BaseModel):
    categoria: str


@app.post("/api/bottiglie/{bid}/categoria")
def cambia_categoria(bid: int, cc: CambiaCategoria):
    """Corregge la categoria (e quindi la durata) di una bottiglia aperta; vale anche per le prossime."""
    if cc.categoria not in CATEGORIE:
        raise HTTPException(400, "Categoria non valida")
    with db() as c:
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b:
            raise HTTPException(404, "Bottiglia non trovata")
        c.execute("UPDATE bottiglie SET categoria=? WHERE id=?", (cc.categoria, bid))
        c.execute("INSERT OR REPLACE INTO categoria_prodotto VALUES (?, ?)", (b["product_id"], cc.categoria))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone())


@app.get("/api/sessione")
def get_sessione():
    with db() as c:
        s = sessione_aperta(c)
        return dict(s) if s else None


@app.post("/api/sessione/apri")
def apri_sessione():
    with db() as c:
        if sessione_aperta(c):
            raise HTTPException(400, "C'è già una sessione aperta")
        c.execute("INSERT INTO sessioni (data, aperta_il) VALUES (?, ?)",
                  (oggi(), datetime.now().isoformat(timespec="seconds")))
        return dict(sessione_aperta(c))


@app.get("/api/bottiglie")
def bottiglie_aperte():
    with db() as c:
        rows = c.execute("SELECT * FROM bottiglie WHERE stato != 'chiusa' ORDER BY aperta_il, id").fetchall()
    out = [serializza(r) for r in rows]
    vendita = prezzi_vendita({b["product_id"] for b in out})
    for b in out:
        b["prezzo_vendita"] = vendita.get(b["product_id"])
        b["dove"] = dove(b["product_id"], b["nome"])
    return out


_PREZZI_VENDITA = {"t": 0, "map": {}}


def prezzi_vendita(product_ids):
    """{product_id: prezzo di vendita Odoo}, tenuto in memoria 10 minuti. Solo lettura;
    se Odoo non risponde le bottiglie si vedono comunque, senza prezzo."""
    import time
    cache = _PREZZI_VENDITA
    mancanti = [i for i in product_ids if i not in cache["map"]]
    if time.time() - cache["t"] > 600 or mancanti:
        try:
            cache["map"].update(odoo.prezzi_vendita(list(product_ids)))
            cache["t"] = time.time()
        except Exception:
            logging.getLogger("mescita").warning("prezzi di vendita non letti da Odoo", exc_info=True)
    return cache["map"]


class NuovaBottiglia(BaseModel):
    product_id: int
    nome: str
    categoria: str
    conferma_prezzo: bool = False


@app.post("/api/bottiglie")
def apri_bottiglia(b: NuovaBottiglia, request: Request):
    if b.categoria not in CATEGORIE:
        raise HTTPException(400, "Categoria non valida")
    try:
        prezzo = odoo.prezzi([b.product_id]).get(b.product_id)
    except Exception:
        prezzo = None
    if prezzo and prezzo > SOGLIA_PREZZO and not b.conferma_prezzo:
        # il browser mostra l'avviso e richiama con conferma_prezzo=true
        return JSONResponse({"detail": "conferma_prezzo", "prezzo": prezzo, "soglia": SOGLIA_PREZZO},
                            status_code=409)
    with db() as c:
        sessione_corrente(c)
        c.execute("INSERT OR REPLACE INTO categoria_prodotto VALUES (?, ?)", (b.product_id, b.categoria))
        cur = c.execute("""INSERT INTO bottiglie (product_id, nome, categoria, aperta_il, aperta_ts, aperta_da, prezzo)
                           VALUES (?,?,?,?,?,?,?)""",
                        (b.product_id, b.nome, b.categoria, oggi(), adesso_utc(), chi(request), prezzo))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (cur.lastrowid,)).fetchone())


class Delta(BaseModel):
    delta: int = 1


@app.post("/api/bottiglie/{bid}/calice")
def vendi_calice(bid: int, d: Delta, request: Request):
    with db() as c:
        s = sessione_corrente(c)
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b or b["stato"] == "chiusa":
            raise HTTPException(404, "Bottiglia non trovata")
        nuovi = b["calici"] + d.delta
        if nuovi < (b["autoconsumo"] or 0):
            raise HTTPException(400, "Non puoi scendere sotto i calici in autoconsumo: annullali da Storico → Autoconsumo"
                                if b["autoconsumo"] else "I calici non possono essere negativi")
        c.execute("UPDATE bottiglie SET calici=? WHERE id=?", (nuovi, bid))
        c.execute("INSERT INTO vendite (bottiglia_id, sessione_id, ts, calici, utente) VALUES (?,?,?,?,?)",
                  (bid, s["id"], datetime.now().isoformat(timespec="seconds"), d.delta, chi(request)))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone())


MOTIVI_AUTOCONSUMO = {"personale": "Bevuto dal personale", "offerto": "Offerto al cliente",
                      "assaggio": "Assaggio", "versato": "Rotto o versato"}


class Autoconsumo(BaseModel):
    calici: int = 1
    motivo: str = "personale"
    nota: str = ""


@app.post("/api/bottiglie/{bid}/autoconsumo")
def segna_autoconsumo(bid: int, a: Autoconsumo, request: Request):
    """Calici usciti dalla bottiglia senza passare dalla cassa (personale, offerti, assaggi...).
    Contano tra i calici della bottiglia ma non tra quelli venduti."""
    if a.motivo not in MOTIVI_AUTOCONSUMO:
        raise HTTPException(400, "Motivo non valido")
    if not 1 <= a.calici <= CALICI_PER_BOTTIGLIA:
        raise HTTPException(400, f"Da 1 a {CALICI_PER_BOTTIGLIA} calici")
    with db() as c:
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b or b["stato"] == "chiusa":
            raise HTTPException(404, "Bottiglia non trovata")
        c.execute("""INSERT INTO autoconsumo (bottiglia_id, product_id, nome, calici, motivo, nota, utente, ts)
                     VALUES (?,?,?,?,?,?,?,?)""",
                  (bid, b["product_id"], b["nome"], a.calici, a.motivo, a.nota.strip()[:200], chi(request),
                   datetime.now().isoformat(timespec="seconds")))
        c.execute("UPDATE bottiglie SET calici = calici + ?, autoconsumo = autoconsumo + ? WHERE id=?",
                  (a.calici, a.calici, bid))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone())


@app.get("/api/autoconsumo")
def lista_autoconsumo(dal: Optional[str] = None, al: Optional[str] = None):
    from datetime import timedelta
    al_ = date.fromisoformat(al) if al else date.today()
    dal_ = date.fromisoformat(dal) if dal else al_ - timedelta(days=30)
    with db() as c:
        righe = [dict(r) for r in c.execute(
            "SELECT * FROM autoconsumo WHERE ts >= ? AND ts < ? ORDER BY ts DESC",
            (dal_.isoformat(), (al_ + timedelta(days=1)).isoformat()))]
    per_motivo, per_utente = {}, {}
    for r in righe:
        r["motivo_nome"] = MOTIVI_AUTOCONSUMO.get(r["motivo"], r["motivo"])
        per_motivo[r["motivo"]] = per_motivo.get(r["motivo"], 0) + r["calici"]
        per_utente[r["utente"] or "?"] = per_utente.get(r["utente"] or "?", 0) + r["calici"]
    return {"dal": dal_.isoformat(), "al": al_.isoformat(), "righe": righe, "motivi": MOTIVI_AUTOCONSUMO,
            "totale": sum(r["calici"] for r in righe),
            "per_motivo": [{"motivo": k, "nome": MOTIVI_AUTOCONSUMO.get(k, k), "calici": v} for k, v in per_motivo.items()],
            "per_utente": sorted(({"utente": k, "calici": v} for k, v in per_utente.items()), key=lambda x: -x["calici"])}


@app.delete("/api/autoconsumo/{aid}")
def annulla_autoconsumo(aid: int, request: Request):
    """Annulla una registrazione sbagliata: chi l'ha fatta (finché la bottiglia è aperta) o l'admin."""
    with db() as c:
        a = c.execute("SELECT * FROM autoconsumo WHERE id=?", (aid,)).fetchone()
        if not a:
            raise HTTPException(404, "Registrazione non trovata")
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (a["bottiglia_id"],)).fetchone()
        admin = request.state.utente["ruolo"] == "admin"
        if not admin and (a["utente"] != chi(request) or not b or b["stato"] == "chiusa"):
            raise HTTPException(403, "Puoi annullare solo le tue registrazioni su bottiglie ancora aperte")
        c.execute("DELETE FROM autoconsumo WHERE id=?", (aid,))
        if b and b["stato"] != "chiusa":
            c.execute("UPDATE bottiglie SET calici = MAX(0, calici - ?), autoconsumo = MAX(0, autoconsumo - ?) WHERE id=?",
                      (a["calici"], a["calici"], b["id"]))
    return {"ok": True}


class Finita(BaseModel):
    finita: bool = True


@app.post("/api/bottiglie/{bid}/finita")
def segna_finita(bid: int, f: Finita):
    """Segna la bottiglia come vuota. Lo scarico da Odoo avviene solo con 'Chiudi sessione'."""
    with db() as c:
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b or b["stato"] == "chiusa":
            raise HTTPException(404, "Bottiglia non trovata")
        c.execute("UPDATE bottiglie SET stato=? WHERE id=?", ("finita" if f.finita else "aperta", bid))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone())


@app.post("/api/bottiglie/{bid}/chiudi")
def chiudi_bottiglia(bid: int, request: Request, senza_odoo: bool = False):
    """Bottiglia finita, confermata da una persona: la scarica subito da Odoo e la chiude.
    Se lo scarico su Odoo non riesce, la bottiglia resta aperta e si può riprovare.
    senza_odoo=true (solo admin): chiude senza scaricare, per le bottiglie già scalate a mano su Odoo."""
    if senza_odoo:
        solo_admin(request)
    with db() as c:
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b or b["stato"] == "chiusa":
            raise HTTPException(404, "Bottiglia non trovata")
        if not senza_odoo:
            try:
                odoo.scarica_bottiglia(b["product_id"], 1)
            except Exception as e:
                logging.getLogger("mescita").exception("scarico bottiglia %s fallito", bid)
                raise HTTPException(502, f"Odoo non ha scaricato la bottiglia: {e}. "
                                         "Controlla su Odoo prima di riprovare.")
        c.execute("""UPDATE bottiglie SET stato='chiusa', chiusa_il=?, giorni_aperta=?,
                     faccina=?, scaricata_odoo=1, scaricata_ts=?, chiusa_da=? WHERE id=?""",
                  (oggi(), giorni_da(b["aperta_il"]), faccina(b["calici"]),
                   datetime.now().isoformat(timespec="minutes"), chi(request), bid))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone())


@app.delete("/api/bottiglie/{bid}")
def annulla_apertura(bid: int, request: Request):
    """Solo admin: cancella una bottiglia aperta per sbaglio nell'app, come se non fosse mai
    stata aperta. Non tocca Odoo e toglie anche i calici e l'autoconsumo segnati."""
    solo_admin(request)
    with db() as c:
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b or b["stato"] == "chiusa":
            raise HTTPException(404, "Bottiglia non trovata o già chiusa")
        c.execute("DELETE FROM vendite WHERE bottiglia_id=?", (bid,))
        c.execute("DELETE FROM autoconsumo WHERE bottiglia_id=?", (bid,))
        c.execute("DELETE FROM bottiglie WHERE id=?", (bid,))
    logging.getLogger("mescita").info("apertura annullata: bottiglia %s (%s) da %s", bid, b["nome"], chi(request))
    return {"ok": True}


@app.post("/api/bottiglie/{bid}/sincronizza")
def risincronizza(bid: int):
    """Riprova lo scarico su Odoo di una bottiglia chiusa ma non ancora scaricata."""
    with db() as c:
        b = c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone()
        if not b or b["stato"] != "chiusa" or b["scaricata_odoo"]:
            raise HTTPException(400, "Niente da sincronizzare")
        try:
            odoo.scarica_bottiglia(b["product_id"], 1)
        except Exception as e:
            raise HTTPException(502, f"Odoo non ha scaricato la bottiglia, riprova: {e}")
        c.execute("UPDATE bottiglie SET scaricata_odoo=1, scaricata_ts=? WHERE id=?",
                  (datetime.now().isoformat(timespec="minutes"), bid))
        return serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (bid,)).fetchone())


@app.post("/api/sessione/chiudi")
def chiudi_sessione():
    with db() as c:
        s = sessione_corrente(c)
        riepilogo = {"finite": [], "restano_aperte": [], "errori": []}
        for b in c.execute("SELECT * FROM bottiglie WHERE stato='finita'").fetchall():
            try:
                odoo.scarica_bottiglia(b["product_id"], 1)
                scaricata = 1
            except Exception as e:  # la bottiglia si chiude comunque, ma segnaliamo l'errore
                scaricata = 0
                riepilogo["errori"].append(f"{b['nome']}: {e}")
            g = giorni_da(b["aperta_il"])
            c.execute("""UPDATE bottiglie SET stato='chiusa', chiusa_il=?, giorni_aperta=?,
                         faccina=?, scaricata_odoo=? WHERE id=?""",
                      (oggi(), g, faccina(b["calici"]), scaricata, b["id"]))
            if scaricata:
                c.execute("UPDATE bottiglie SET scaricata_ts=? WHERE id=?",
                          (datetime.now().isoformat(timespec="minutes"), b["id"]))
            riepilogo["finite"].append(serializza(c.execute("SELECT * FROM bottiglie WHERE id=?", (b["id"],)).fetchone()))
        for b in c.execute("SELECT * FROM bottiglie WHERE stato='aperta'").fetchall():
            riepilogo["restano_aperte"].append(serializza(b))
        c.execute("UPDATE sessioni SET chiusa_il=? WHERE id=?",
                  (datetime.now().isoformat(timespec="seconds"), s["id"]))
        riepilogo["calici_sessione"] = c.execute(
            "SELECT COALESCE(SUM(calici),0) FROM vendite WHERE sessione_id=?", (s["id"],)).fetchone()[0]
        return riepilogo


@app.get("/api/storico")
def storico(limit: int = 100):
    with db() as c:
        rows = c.execute("SELECT * FROM bottiglie WHERE stato='chiusa' ORDER BY chiusa_il DESC, id DESC LIMIT ?",
                         (limit,)).fetchall()
        return [serializza(r) for r in rows]


# ---------------------------------------------------------------- POS in tempo reale
@app.get("/api/pos/prodotti")
def pos_prodotti():
    return odoo.prodotti_pos()


def norm(t):
    return " ".join(re.sub(r"[^\w]+", " ", (t or "").lower()).split())


@app.get("/api/abbinamenti")
def get_abbinamenti():
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM abbinamenti_produttore ORDER BY descrizione")]


class Abbinamento(BaseModel):
    calice_product_id: int = 0
    produttore: str = ""
    descrizione: str
    vino_product_id: int


@app.post("/api/abbinamenti")
def set_abbinamento(a: Abbinamento):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO abbinamenti_produttore VALUES (?,?,?,?)",
                  (a.calice_product_id, norm(a.produttore), a.descrizione, a.vino_product_id))
    return get_abbinamenti()


@app.delete("/api/abbinamenti")
def del_abbinamento(calice_product_id: int = 0, produttore: str = ""):
    with db() as c:
        c.execute("DELETE FROM abbinamenti_produttore WHERE calice_product_id=? AND produttore=?",
                  (calice_product_id, norm(produttore)))
    return get_abbinamenti()


@app.get("/api/pos/calici")
def pos_calici():
    """Calici battuti in cassa (anche su conti ancora aperti), assegnati alle bottiglie aperte
    tramite l'attributo Produttore del calice, e confrontati con i calici segnati nell'app."""
    with db() as c:
        bott = c.execute("SELECT * FROM bottiglie WHERE stato != 'chiusa'").fetchall()
        abb = {(a["calice_product_id"], a["produttore"]): a["vino_product_id"]
               for a in c.execute("SELECT * FROM abbinamenti_produttore")}
    vini = {}
    for b in bott:
        v = vini.setdefault(b["product_id"], {"vino_product_id": b["product_id"], "nome": b["nome"],
                                              "calici_app": 0, "dal": None, "bottiglie": 0,
                                              "calici_cassa": 0, "calici_aperti": 0})
        v["calici_app"] += max(0, b["calici"] - (b["autoconsumo"] or 0))   # l'autoconsumo non passa dalla cassa
        v["autoconsumo"] = v.get("autoconsumo", 0) + (b["autoconsumo"] or 0)
        v["bottiglie"] += 1
        dal = b["aperta_ts"] or f"{b['aperta_il']} 00:00:00"
        v["dal"] = min(v["dal"] or dal, dal)
    # Calici battuti poco prima di premere "Apri bottiglia" (succede spesso a servizio pieno):
    # contano per la bottiglia se nelle ore prima nessun'altra bottiglia dello stesso vino era aperta.
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(os.getenv("MESCITA_TZ", "Europe/Rome"))
    try:
        ore = max(0.0, float(os.getenv("MESCITA_TOLLERANZA_APERTURA_ORE", "12")))
    except ValueError:
        ore = 12.0
    fmt = "%Y-%m-%d %H:%M:%S"
    with db() as c:
        chiusure = {}
        for r in c.execute("SELECT product_id, MAX(COALESCE(scaricata_ts, chiusa_il)) ts FROM bottiglie "
                           "WHERE stato = 'chiusa' GROUP BY product_id"):
            if r["ts"]:
                try:
                    t = datetime.fromisoformat(r["ts"])
                    t = (t if t.tzinfo else t.replace(tzinfo=tz)).astimezone(timezone.utc)
                    chiusure[r["product_id"]] = t.strftime(fmt)
                except ValueError:
                    pass
    for pid, v in vini.items():
        v["conta_dal"] = v["dal"]
        try:
            prima = (datetime.strptime(v["dal"], fmt) - timedelta(hours=ore)).strftime(fmt)
        except ValueError:
            continue
        chiusa = chiusure.get(pid)
        if chiusa and chiusa >= v["dal"]:
            continue          # c'era ancora un'altra bottiglia aperta: i calici prima sono suoi
        v["conta_dal"] = max(prima, chiusa) if chiusa else prima
    righe = []
    if vini:
        calici_ids = {p["id"] for p in odoo.prodotti_pos()} | {k[0] for k in abb if k[0]}
        righe = odoo.righe_pos(calici_ids, min(v["conta_dal"] for v in vini.values()))

    def assegna(r):
        """Ritorna (vino_product_id | None, esito)."""
        pid, prod = r["product_id"], norm(r.get("produttore"))
        for k in ((pid, prod), (0, prod), (pid, "")):
            if k in abb and (k[1] or k[0]):
                return (abb[k], "manuale") if abb[k] in vini else (None, "bottiglia non aperta")
        if not prod:
            return None, "senza produttore"
        cand = [v for v in vini.values() if prod in norm(v["nome"])]
        if len(cand) == 1:
            return cand[0]["vino_product_id"], "automatico"
        return None, "più bottiglie aperte" if cand else "nessuna bottiglia aperta"

    ordini, da_abbinare = {}, {}
    for r in righe:
        vid, esito = assegna(r)
        v = vini.get(vid)
        if v and r["data"] < v["conta_dal"]:
            v, esito = None, "venduto prima dell'apertura"
        if v:
            v["calici_cassa"] += r["qty"]
            if r["stato"] == "draft":
                v["calici_aperti"] += r["qty"]
        else:
            k = (r["product_id"], norm(r.get("produttore")))
            if k not in da_abbinare:
                manuale = next((abb[x] for x in ((r["product_id"], k[1]), (0, k[1]), (r["product_id"], ""))
                                if x in abb and (x[0] or x[1])), None)
                da_abbinare[k] = {"calice_product_id": r["product_id"], "prodotto": r["prodotto"],
                                  "produttore": r.get("produttore") or "", "qty": 0, "esito": esito,
                                  "dove": dove_per_calice(r.get("produttore"), r["prodotto"], manuale)}
            d = da_abbinare[k]
            d["qty"] += r["qty"]
        o = ordini.setdefault(r["ordine"], {"ordine": r["ordine"], "tavolo": r["tavolo"],
                                           "stato": r["stato"], "righe": []})
        o["righe"].append({"calice": r["prodotto"], "produttore": r.get("produttore") or "",
                           "vino": v["nome"] if v else None, "esito": esito, "qty": r["qty"]})
    per_vino = [{**v, "differenza": v["calici_cassa"] - v["calici_app"]} for v in vini.values()]
    return {"per_vino": per_vino, "ordini": sorted(ordini.values(), key=lambda o: o["ordine"]),
            "da_abbinare": list(da_abbinare.values())}


# ---------------------------------------------------------------- dashboard
GIORNI = ["Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom"]


@app.get("/api/dashboard")
def dashboard(settimane: int = 8, dal: Optional[str] = None, al: Optional[str] = None):
    """Calici più venduti e frequenza settimanale nel periodo scelto (dal/al, date incluse,
    oppure le ultime N settimane). Usa le righe della cassa Odoo; se la cassa non è
    raggiungibile usa i calici segnati nell'app."""
    from collections import Counter, defaultdict
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(os.getenv("MESCITA_TZ", "Europe/Rome"))
    oggi_ = datetime.now(tz).date()
    try:
        d_al = date.fromisoformat(al) if al else oggi_
        d_dal = date.fromisoformat(dal) if dal else d_al - timedelta(weeks=max(1, min(settimane, 52)))
    except ValueError:
        raise HTTPException(400, "Date non valide (formato AAAA-MM-GG)")
    if d_dal > d_al:
        d_dal, d_al = d_al, d_dal
    d_dal = max(d_dal, d_al - timedelta(days=731))          # al massimo due anni
    inizio = datetime.combine(d_dal, datetime.min.time(), tz).astimezone(timezone.utc)
    fine = datetime.combine(d_al + timedelta(days=1), datetime.min.time(), tz).astimezone(timezone.utc)
    giorni_periodo = (d_al - d_dal).days + 1
    settimane = giorni_periodo / 7
    with db() as c:
        bott = c.execute("SELECT product_id, nome, categoria, aperta_ts, aperta_il FROM bottiglie "
                         "ORDER BY COALESCE(aperta_ts, aperta_il) DESC").fetchall()
        abb = {(a["calice_product_id"], a["produttore"]): a["vino_product_id"]
               for a in c.execute("SELECT * FROM abbinamenti_produttore")}

    def nome_calice(nome):
        """Nome del prodotto calice senza codice interno [..] e senza variante (..)."""
        nome = re.sub(r"^\s*\[[^\]]*\]\s*", "", nome or "")
        return re.sub(r"\s*\([^)]*\)\s*$", "", nome).strip()

    def tipo_di(categoria):
        return CATEGORIE.get(categoria, {}).get("nome", "")

    def vino_della_riga(r):
        """Bottiglia (anche già chiusa) a cui appartiene un calice venduto, per mostrarne nome e tipo."""
        pid, prod = r["product_id"], norm(r.get("produttore"))
        vid = next((abb[k] for k in ((pid, prod), (0, prod), (pid, "")) if k in abb and (k[1] or k[0])), None)
        if vid is not None:
            cand = [b for b in bott if b["product_id"] == vid]
        else:
            cand = [b for b in bott if prod and prod in norm(b["nome"])]
            if len({b["product_id"] for b in cand}) > 1:   # stesso produttore, vini diversi: prendi quello aperto prima della vendita
                prima = [b for b in cand if (b["aperta_ts"] or b["aperta_il"]) <= r["data"]]
                cand = prima[:1] or cand[:1]
        return cand[0] if cand else None

    vendite, fonte = [], "cassa"
    try:
        ids = {p["id"] for p in odoo.prodotti_pos()}
        for r in odoo.righe_pos(ids, inizio.strftime("%Y-%m-%d %H:%M:%S")):
            quando = datetime.strptime(r["data"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            b = vino_della_riga(r)
            produttore = r.get("produttore") or ""
            calice = nome_calice(r.get("prodotto"))   # es. "Merlot 100ML" (categoria Mescita)
            voce = (produttore or calice or "?", calice if produttore else "",
                    tipo_di(b["categoria"]) if b else "")
            if quando < fine:
                vendite.append((quando.astimezone(tz), voce, r["qty"]))
    except Exception:
        fonte = "app"
    if fonte == "app" or not vendite:
        fonte, vendite = "app", []
        with db() as c:
            for r in c.execute("""SELECT v.ts, v.calici, b.nome, b.categoria FROM vendite v
                                  JOIN bottiglie b ON b.id = v.bottiglia_id WHERE v.ts >= ? AND v.ts < ?""",
                               (inizio.astimezone(tz).replace(tzinfo=None).isoformat(),
                                fine.astimezone(tz).replace(tzinfo=None).isoformat())):
                vendite.append((datetime.fromisoformat(r["ts"]).replace(tzinfo=tz),
                                (r["nome"], "", tipo_di(r["categoria"])), r["calici"]))
    top, giorno, settimana = Counter(), defaultdict(float), Counter()
    for quando, voce, q in vendite:
        top[voce] += q
        giorno[quando.weekday()] += q
        lun = (quando - timedelta(days=quando.weekday())).date()
        settimana[lun.isoformat()] += q
    primo_lun = d_dal - timedelta(days=d_dal.weekday())
    sett = [(primo_lun + timedelta(weeks=i)).isoformat() for i in range((d_al - primo_lun).days // 7 + 1)]
    quanti = Counter((d_dal + timedelta(days=i)).weekday() for i in range(giorni_periodo))  # es. quanti lunedì
    with db() as c:
        chiuse = c.execute("""SELECT COUNT(*) n, SUM(faccina='sorridente') ok, AVG(giorni_aperta) gg,
                              SUM(CASE WHEN prezzo > ? THEN 1 ELSE 0 END) care
                              FROM bottiglie WHERE stato='chiusa' AND chiusa_il >= ? AND chiusa_il <= ?""",
                           (SOGLIA_PREZZO, d_dal.isoformat(), d_al.isoformat())).fetchone()
    totale = sum(q for _, _, q in vendite)
    return {
        "fonte": fonte, "dal": d_dal.isoformat(), "al": d_al.isoformat(), "giorni": giorni_periodo,
        "totale": totale,
        "media_settimana": round(totale / max(1, settimane), 1),
        "top": [{"nome": n, "vino": v, "tipo": t, "calici": q}
                for (n, v, t), q in top.most_common(10) if q > 0],
        "per_giorno": [{"giorno": GIORNI[i], "media": round(giorno[i] / max(1, quanti[i]), 1)} for i in range(7)],
        "per_settimana": [{"settimana": d, "calici": settimana.get(d, 0)} for d in sett],
        "bottiglie": {"chiuse": chiuse["n"] or 0, "sorridenti": chiuse["ok"] or 0,
                      "giorni_medi": round(chiuse["gg"] or 0, 1), "costose": chiuse["care"] or 0},
    }


# ---------------------------------------------------------------- inventario
@app.get("/api/inventario")
def inventario(request: Request):
    """Inventario vini da Odoo in tempo reale. Le bottiglie aperte in mescita sono ancora
    in giacenza su Odoo (si scaricano quando sono finite), quindi qui vengono tolte:
    disponibili = giacenza Odoo - aperte in mescita."""
    solo_admin(request)
    vini = odoo.inventario_vini()
    with db() as c:
        aperte = {r["product_id"]: r["n"] for r in c.execute(
            "SELECT product_id, COUNT(*) n FROM bottiglie WHERE stato != 'chiusa' GROUP BY product_id")}
    righe = []
    for v in vini:
        giacenza = v["qty"] or 0
        in_mescita = aperte.get(v["id"], 0)
        disp = max(0, giacenza - in_mescita)
        if not giacenza and not in_mescita:
            continue
        righe.append({"id": v["id"], "nome": v["name"], "categoria": v["categoria"] or "Senza categoria",
                      "giacenza_odoo": giacenza, "in_mescita": in_mescita, "disponibili": disp,
                      "ordinabile": v.get("ordinabile", True),
                      "prezzo": v.get("prezzo"), "prezzo_vendita": v.get("prezzo_vendita"), "valore": round(disp * (v.get("prezzo") or 0), 2)})
    return {"aggiornato": datetime.now().isoformat(timespec="seconds"), "righe": righe,
            "bottiglie": sum(r["disponibili"] for r in righe),
            "in_mescita": sum(r["in_mescita"] for r in righe),
            "valore": round(sum(r["valore"] for r in righe), 2),
            "vini": sum(1 for r in righe if r["disponibili"] > 0),
            "esauriti": sum(1 for r in righe if r["disponibili"] == 0)}


# ---------------------------------------------------------------- foto prodotto (per il sito)
@app.get("/api/immagine/{product_id}")
def immagine(product_id: int):
    """Foto del prodotto da Odoo, usata dalla carta vini del sito."""
    dati = odoo.immagine_prodotto(product_id)
    if not dati:
        raise HTTPException(404, "Nessuna immagine")
    tipo = "image/png" if dati[:4] == b"\x89PNG" else "image/jpeg"
    return Response(dati, media_type=tipo, headers={"Cache-Control": "private, max-age=3600"})


# ---------------------------------------------------------------- ordini consigliati
@app.get("/api/ordini")
def ordini_consigliati(request: Request, settimane: int = 8, copertura: int = 2, top: int = 10,
                       minimo: int = 3, cassa: int = 6):
    """Suggerisce cosa ordinare. Regole:
    - scorta minima: non scendere mai sotto `minimo` bottiglie (3);
    - livello da raggiungere = minimo + consumo previsto per `copertura` settimane;
    - i `top` vini più venduti si ordinano a casse intere da `cassa` bottiglie (6),
      gli altri a bottiglie singole."""
    solo_admin(request)
    import math
    from datetime import timedelta
    settimane, copertura = max(1, min(settimane, 52)), max(0, min(copertura, 12))
    minimo, cassa, top = max(0, minimo), max(1, cassa), max(0, top)
    dal = datetime.now(timezone.utc) - timedelta(weeks=settimane)
    vini = odoo.catalogo_vini()
    ids = [v["id"] for v in vini]
    try:
        uscite, fonte = odoo.uscite_vini(ids, dal.strftime("%Y-%m-%d %H:%M:%S")), "magazzino"
    except Exception:
        with db() as c:
            uscite = {r["product_id"]: r["n"] for r in c.execute(
                "SELECT product_id, COUNT(*) n FROM bottiglie WHERE stato='chiusa' AND chiusa_il >= ? GROUP BY product_id",
                (dal.date().isoformat(),))}
        fonte = "app"
    with db() as c:
        aperte = {r["product_id"]: r["n"] for r in c.execute(
            "SELECT product_id, COUNT(*) n FROM bottiglie WHERE stato != 'chiusa' GROUP BY product_id")}
    for v in vini:
        v["uscite"] = round(uscite.get(v["id"], 0), 1)
        v["a_settimana"] = round(v["uscite"] / settimane, 2)
    classifica = sorted((v for v in vini if v["uscite"] > 0), key=lambda v: -v["uscite"])
    piu_venduti = {v["id"] for v in classifica[:top]}
    righe = []
    for v in vini:
        qty = max(0, int(v["qty"] or 0))
        if not qty and not v["uscite"]:
            continue                                   # mai venduto e finito: probabilmente fuori listino
        livello = minimo + math.ceil(v["a_settimana"] * copertura)
        manca = max(0, livello - qty)
        tipo = "cassa" if v["id"] in piu_venduti else "bottiglie"
        ordina = math.ceil(manca / cassa) * cassa if (manca and tipo == "cassa") else manca
        if qty < minimo:
            motivo = f"sotto la scorta minima di {minimo}"
        elif manca:
            motivo = f"finisce in meno di {copertura} settimane"
        else:
            motivo = ""
        righe.append({"id": v["id"], "nome": v["name"], "giacenza": qty, "aperte": aperte.get(v["id"], 0),
                      "uscite": v["uscite"], "a_settimana": v["a_settimana"],
                      "settimane_scorta": round(qty / v["a_settimana"], 1) if v["a_settimana"] else None,
                      "piu_venduto": v["id"] in piu_venduti, "livello": livello,
                      "ordina": ordina, "casse": ordina // cassa if tipo == "cassa" else 0,
                      "prezzo": v.get("prezzo"), "costo": round(ordina * (v.get("prezzo") or 0), 2),
                      "motivo": motivo})
    righe.sort(key=lambda r: (-r["ordina"] if r["ordina"] else 1, -r["uscite"], r["nome"]))
    da_ordinare = [r for r in righe if r["ordina"]]
    return {"fonte": fonte, "settimane": settimane, "copertura": copertura, "top": top,
            "minimo": minimo, "cassa": cassa, "righe": righe,
            "totale_bottiglie": sum(r["ordina"] for r in da_ordinare),
            "totale_costo": round(sum(r["costo"] for r in da_ordinare), 2),
            "vini_da_ordinare": len(da_ordinare)}


app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")


@app.get("/login")
def pagina_login():
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "login.html"))


@app.get("/")
def home():
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "index.html"))
