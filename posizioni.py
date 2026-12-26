"""Dove si trova ogni vino: frighi e cantina.

I dati arrivano da un CSV (separatore ";", UTF-8 con o senza BOM) con le colonne
odoo_product_id; odoo_template_id; nome_odoo; giacenza_<data>;
esposizione_frigo; esposizione_colonna; esposizione_ripiano; esposizione_posto;
esposizione_fila; esposizione_bottiglie; scorta_frigo; scorta_ripiano; scorta_bottiglie;
fuori_frigo_bottiglie; fuori_frigo_luogo.

Il file del repository è dati/posizioni-vini.csv. L'amministratore può caricarne uno
nuovo dall'app: quello caricato resta nel database e vale al posto del file.
Solo lettura: niente di tutto questo scrive su Odoo.
"""
import csv
import io
import os

FILE = os.path.join(os.path.dirname(__file__), "dati", "posizioni-vini.csv")

# Nel CSV i frighi sono numerati: qui i nomi che vede lo staff.
NOMI_FRIGO = {"1": "Frigo esposizione", "2": "Frigo rossi", "3": "Frigo esterno"}
FRIGHI = {
    "1": "Frigo esposizione: la vetrina (sinistra 5 °C, rossi a destra 14 °C)",
    "2": "Frigo rossi: scorta dei rossi, ripiani in legno",
    "3": "Frigo esterno: lo stock di bianchi, macerati e bollicine",
}

OBBLIGATORIE = ("odoo_product_id", "nome_odoo", "esposizione_frigo", "scorta_frigo", "fuori_frigo_luogo")


def _int(v):
    try:
        return int(float(str(v).strip().replace(",", ".")))
    except (TypeError, ValueError):
        return None


def leggi(testo):
    """Ritorna la lista dei vini con le loro posizioni. Solleva ValueError se il file non va."""
    testo = testo.lstrip("\ufeff")
    righe = list(csv.DictReader(io.StringIO(testo), delimiter=";"))
    if not righe:
        raise ValueError("Il file è vuoto")
    mancano = [c for c in OBBLIGATORIE if c not in righe[0]]
    if mancano:
        raise ValueError("Mancano le colonne: " + ", ".join(mancano))
    col_giac = next((c for c in righe[0] if c.startswith("giacenza")), None)
    out = []
    for r in righe:
        pid = _int(r.get("odoo_product_id"))
        if not pid:
            continue
        g = lambda k: (r.get(k) or "").strip()
        posti = []
        if g("esposizione_frigo"):
            posti.append({"tipo": "esposizione", "frigo": g("esposizione_frigo"),
                          "colonna": g("esposizione_colonna"), "ripiano": _int(g("esposizione_ripiano")),
                          "posto": _int(g("esposizione_posto")), "fila": g("esposizione_fila"),
                          "bottiglie": _int(g("esposizione_bottiglie")) or 0})
        if g("scorta_frigo"):
            posti.append({"tipo": "scorta", "frigo": g("scorta_frigo"), "ripiano": _int(g("scorta_ripiano")),
                          "bottiglie": _int(g("scorta_bottiglie")) or 0})
        fuori = _int(g("fuori_frigo_bottiglie")) or 0
        if fuori or g("fuori_frigo_luogo"):
            posti.append({"tipo": "fuori", "luogo": g("fuori_frigo_luogo") or "Fuori frigo", "bottiglie": fuori})
        for p in posti:
            p["testo"] = testo_posto(p)
        out.append({"product_id": pid, "template_id": _int(r.get("odoo_template_id")),
                    "nome": g("nome_odoo"), "giacenza_file": _int(r.get(col_giac)) if col_giac else None,
                    "posti": posti})
    if not out:
        raise ValueError("Nessun vino con id prodotto Odoo")
    return out


def testo_posto(p):
    """Frase breve per lo staff, es. 'Frigo esposizione sinistra · ripiano 3 · posto 5 · davanti'."""
    if p["tipo"] == "fuori":
        return p["luogo"]
    pezzi = [NOMI_FRIGO.get(p["frigo"], "Frigo " + p["frigo"]) + (" " + p["colonna"] if p.get("colonna") else "")]
    if p.get("ripiano"):
        pezzi.append(f"ripiano {p['ripiano']}")
    if p.get("posto"):
        pezzi.append(f"posto {p['posto']}")
    if p.get("fila"):
        pezzi.append(p["fila"])
    return " · ".join(pezzi)


def da_file():
    with open(FILE, encoding="utf-8-sig") as f:
        return f.read()
