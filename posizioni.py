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

# Come disegnare i frighi nella scheda Dove (stessa grafica dello schema PDF del 26/12/2026).
# Ripiani contati dall'alto. "piedi": bottiglie in piedi invece che sdraiate.
DISEGNO = {
    "1": {"titolo": "Frigo esposizione", "sotto": "È la nostra vetrina: sempre pieno, dritto, etichette verso il cliente.",
          "nota": "Sinistra 5 °C · Rossi a destra 14 °C", "stile": "esposizione",
          "colonne": {
              "sinistra": {1: ("Champagne e bollicine", "#b8742a"),
                           2: ("Macerati e grandi bianchi: fuori dal frigo 20-30 minuti prima di servire", "#c96a1e"),
                           3: ("Bianchi del territorio", "#5f7f2c"),
                           4: ("Altri bianchi e dolci", "#5f7f2c")},
              "destra": {1: ("Grandi rossi", "#7a1a2f"), 2: ("Blazevi: da proporre", "#7a1a2f"),
                         3: ("Rossi del territorio", "#7a1a2f"), 4: ("Pinot nero e merlot", "#7a1a2f")}},
          "regole": [("Due vini per posto", "Cartellino chiaro: vino davanti. Fascia scura: vino dietro. Venduta una bottiglia, rimetti lo stesso vino."),
                     ("Etichetta finita", "Porta avanti il vino dietro. Al suo posto, dietro, metti un vino con la P dello stesso ripiano."),
                     ("Controllo due volte al giorno", "Prima di pranzo e prima di cena: posti, etichette dritte, vetri e luci puliti.")]},
    "2": {"titolo": "Frigo rossi", "sotto": "Solo rossi. Da qui si rabbocca la colonna destra del frigo esposizione.",
          "stile": "rossi", "ripiani": {5: {"nome": "Altri rossi"}, 6: {"nome": "In piedi: tappo a vite", "piedi": True}},
          "come": "Tappo di sughero sdraiato, tappo a vite in piedi in basso. Collo verso la porta, le nuove sotto e le vecchie sopra. Quello che supera il numero sul foglio va in Cantina: quando si libera un posto, rabbocca subito."},
    "3": {"titolo": "Frigo esterno: stock", "sotto": "Bianchi, macerati e bollicine. Da qui si rabbocca il frigo esposizione.",
          "stile": "esterno", "ripiani": {1: {"nome": "Macerati"}, 2: {"nome": "Bianchi"},
                                          3: {"nome": "Champagne e metodo classico", "piedi": True},
                                          4: {"nome": "Rosé e altre bollicine", "piedi": True}},
          "come": "Vini fermi sdraiati, bollicine in piedi su tre file, etichetta verso la porta. Quello che supera il numero sul foglio va in Cantina. Niente sacchetti, porta sempre chiusa: qui batte il sole."},
}

# Segni "P" (proponi: ne abbiamo tante) e "V" (vende bene: mai senza) dello schema del 26/12/2026.
# Servono solo al primo avvio: poi li decide l'amministratore dall'app.
SEGNI_PER_NOME = {
    "Sinefinis Rosè Vino Spumante": "P", "Piedimont Classico Cuvée Piè di Mont Millesimato 33 mesi": "P",
    "Primosic RiBolla Noir": "P", "Pinot Grigio Valleris 2023 Macerato": "P",
    "Ribolla Gialla Valleris 2024 Macerato": "P", "Sauvignon Valleris 2023 Macerato": "P",
    "Gradis'ciutta Sveti Nikolaj Rebula 2022": "V", "Blazevi Malvazja": "P",
    "Humar Collio Friulano DOC": "V", "Primosic Malvasia DOC - Alc. 13,50%": "V",
    "Primosic Pinot grigio doc - Alc. 13,00%": "P", "Blazevi Sivi Pinot": "P", "Osvaldo Bianco 2023": "P",
    "Osvaldo Blanc dal Gigi": "V", 'Primosic Collio rosso "Metamorfosis" doc - Alc. 14,50%': "P",
    "Blazevi Cabernernet Franc": "P", "Blazevi Cabernernet Sauvignon": "P", 'Blazevi Merlot "Reserve"': "P",
    "Osvaldo Rosso D'O": "P",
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


COLONNE = ["odoo_product_id", "odoo_template_id", "nome_odoo", "giacenza_file",
           "esposizione_frigo", "esposizione_colonna", "esposizione_ripiano", "esposizione_posto",
           "esposizione_fila", "esposizione_bottiglie", "scorta_frigo", "scorta_ripiano", "scorta_bottiglie",
           "fuori_frigo_bottiglie", "fuori_frigo_luogo"]


def scrivi(vini, col_giacenza="giacenza_file"):
    """Il contrario di leggi(): rimette l'elenco in CSV (stesso formato, separatore ';')."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\n")
    w.writerow([col_giacenza if c == "giacenza_file" else c for c in COLONNE])
    for v in vini:
        e = next((p for p in v["posti"] if p["tipo"] == "esposizione"), None)
        s = next((p for p in v["posti"] if p["tipo"] == "scorta"), None)
        f = next((p for p in v["posti"] if p["tipo"] == "fuori"), None)
        val = lambda x: "" if x is None else x
        w.writerow([v["product_id"], val(v.get("template_id")), v["nome"], val(v.get("giacenza_file")),
                    *(e and [e["frigo"], e.get("colonna", ""), val(e.get("ripiano")), val(e.get("posto")),
                             e.get("fila", ""), e.get("bottiglie") or 1] or ["", "", "", "", "", 0]),
                    *(s and [s["frigo"], val(s.get("ripiano")), s.get("bottiglie") or 0] or ["", "", 0]),
                    f["bottiglie"] if f else 0, f["luogo"] if f else ""])
    return out.getvalue()


def sposta(vini, product_id, dove):
    """Sposta un vino e ritorna la lista aggiornata (non tocca l'originale).

    dove = {"tipo": "esposizione", "frigo", "colonna", "ripiano", "posto", "fila"}: se il posto è
           occupato i due vini si scambiano (l'altro va dove era questo, o resta senza esposizione);
           {"tipo": "scorta", "frigo", "ripiano", "bottiglie"}: cambia la scorta (frigo vuoto = nessuna);
           {"tipo": "togli_esposizione"}: il vino esce dall'esposizione.
    """
    import copy
    vini = copy.deepcopy(vini)
    v = next((x for x in vini if x["product_id"] == product_id), None)
    if not v:
        raise ValueError("Vino non trovato nell'elenco delle posizioni")
    def esp(x):
        return next((p for p in x["posti"] if p["tipo"] == "esposizione"), None)
    def metti(x, p, tipo="esposizione"):
        x["posti"] = [q for q in x["posti"] if q["tipo"] != tipo] + ([p] if p else [])
    tipo = dove.get("tipo")
    if tipo == "esposizione":
        nuovo = {"tipo": "esposizione", "frigo": str(dove.get("frigo") or "1"), "colonna": dove.get("colonna") or "",
                 "ripiano": _int(dove.get("ripiano")), "posto": _int(dove.get("posto")),
                 "fila": dove.get("fila") or "davanti", "bottiglie": 1}
        if not nuovo["ripiano"] or not nuovo["posto"]:
            raise ValueError("Ripiano e posto sono obbligatori")
        chiave = lambda p: (p["frigo"], p.get("colonna", ""), p.get("ripiano"), p.get("posto"), p.get("fila") or "davanti")
        vecchio = esp(v)
        altro = next((x for x in vini if x is not v and esp(x) and chiave(esp(x)) == chiave(nuovo)), None)
        if vecchio:
            nuovo["bottiglie"] = vecchio.get("bottiglie") or 1
        if altro:
            pa = esp(altro)
            metti(altro, {**vecchio, "bottiglie": pa.get("bottiglie") or 1} if vecchio else None)
        metti(v, nuovo)
    elif tipo == "scorta":
        frigo = str(dove.get("frigo") or "").strip()
        if frigo:
            vecchia = next((p for p in v["posti"] if p["tipo"] == "scorta"), {})
            b = _int(dove.get("bottiglie"))
            metti(v, tipo="scorta", p={"tipo": "scorta", "frigo": frigo, "ripiano": _int(dove.get("ripiano")),
                      "bottiglie": b if b is not None else vecchia.get("bottiglie", 0)})
        else:
            v["posti"] = [q for q in v["posti"] if q["tipo"] != "scorta"]
    elif tipo == "togli_esposizione":
        v["posti"] = [q for q in v["posti"] if q["tipo"] != "esposizione"]
    else:
        raise ValueError("Spostamento non valido")
    ordine = {"esposizione": 0, "scorta": 1, "fuori": 2}
    for x in vini:
        x["posti"].sort(key=lambda p: ordine[p["tipo"]])
        for p in x["posti"]:
            p["testo"] = testo_posto(p)
    return vini
