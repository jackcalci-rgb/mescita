"""Collegamento a Odoo via XML-RPC (funziona con Odoo 14-18, Community ed Enterprise).

Se ODOO_URL non è impostato, usa un magazzino finto (modalità demo).
"""
import logging
import os
import xmlrpc.client

log = logging.getLogger("mescita.odoo")


class OdooClient:
    def __init__(self):
        self.url = os.getenv("ODOO_URL", "").rstrip("/")
        self.db = os.getenv("ODOO_DB", "")
        self.user = os.getenv("ODOO_USER", "")
        self.password = os.getenv("ODOO_API_KEY", "")
        # ID della posizione di magazzino (es. "WH/Stock" del ristorante)
        self.location_id = int(os.getenv("ODOO_LOCATION_ID", "0") or 0)
        # Categoria prodotto Odoo che contiene i vini (opzionale)
        self.categ_name = os.getenv("ODOO_WINE_CATEGORY", "")
        # Categoria prodotto Odoo dei calici venduti al POS (es. "Mescita")
        self.calice_categ = os.getenv("ODOO_CALICE_CATEGORY", "")
        # Attributo del calice che indica il produttore (vale anche per
        # "Produttore Classico" e "Produttore Charmat")
        self.attr_produttore = os.getenv("ODOO_ATTRIBUTO_PRODUTTORE", "Produttore")
        self.demo = not self.url
        self._uid = None
        self._demo_stock = {
            1: {"id": 1, "prezzo": 28, "prezzo_vendita": 65, "name": "Franciacorta Brut", "qty": 6, "categ": "spumante"},
            2: {"id": 2, "prezzo": 14, "prezzo_vendita": 52, "name": "Vermentino di Gallura", "qty": 10, "categ": "bianco_leggero"},
            3: {"id": 3, "prezzo": 32, "prezzo_vendita": 70, "name": "Chardonnay barrique", "qty": 4, "categ": "bianco_corposo"},
            4: {"id": 4, "prezzo": 24, "prezzo_vendita": 55, "name": "Pinot Nero Alto Adige", "qty": 5, "categ": "rosso_leggero"},
            5: {"id": 5, "prezzo": 55, "prezzo_vendita": 240, "name": "Barolo DOCG", "qty": 3, "categ": "rosso_corposo"},
            6: {"id": 6, "prezzo": 48, "prezzo_vendita": 85, "name": "Passito di Pantelleria", "qty": 2, "categ": "dolce"},
        }
        # ordini POS finti per la demo (calici con attributo produttore)
        self._demo_pos = [
            {"ordine": "Ristorante/0001", "tavolo": "T3", "stato": "paid", "product_id": 900, "prodotto": "[CR] Nebbiolo 100ML (Barolo)", "produttore": "Barolo", "qty": 2, "data": "2000-01-01 00:00:00"},
            {"ordine": "Ristorante/0002", "tavolo": "T5", "stato": "draft", "product_id": 900, "prodotto": "[CR] Nebbiolo 100ML (Barolo)", "produttore": "Barolo", "qty": 3, "data": "2000-01-01 00:00:00"},
            {"ordine": "Ristorante/0002", "tavolo": "T5", "stato": "draft", "product_id": 901, "prodotto": "Calice Bollicine", "produttore": "Franciacorta", "qty": 1, "data": "2000-01-01 00:00:00"},
        ]

    # --- connessione -------------------------------------------------------
    def _uid_get(self):
        if self._uid is None:
            common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
            self._uid = common.authenticate(self.db, self.user, self.password, {})
            if not self._uid:
                raise RuntimeError("Login Odoo fallito: controlla utente e API key")
        return self._uid

    def _call(self, model, method, *args, **kw):
        models = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", allow_none=True)
        return models.execute_kw(self.db, self._uid_get(), self.password, model, method, list(args), kw)

    # --- filtro categorie -----------------------------------------------
    def _campo_pos_categ(self):
        """Nome del campo categoria POS sul prodotto (cambia tra versioni di Odoo)."""
        if not hasattr(self, "_pos_field"):
            campi = self._call("product.product", "fields_get", attributes=["type"])
            self._pos_field = next((f for f in ("pos_categ_ids", "pos_categ_id") if f in campi), None)
        return self._pos_field

    def _filtro_categorie(self, testo: str, prefisso: str = ""):
        """Dominio Odoo per una o più categorie separate da virgola.

        Ogni nome viene cercato sia tra le categorie prodotto (sottocategorie incluse)
        sia tra le categorie del POS (es. "Vini Bianchi", "Mescita").
        """
        nomi = [n.strip() for n in (testo or "").split(",") if n.strip()]
        if not nomi:
            return []
        pos = self._campo_pos_categ()
        termini = []
        for n in nomi:
            t = [(f"{prefisso}categ_id.complete_name", "ilike", n)]
            if pos:
                t.append((f"{prefisso}{pos}.name", "ilike", n))
            termini.append(t)
        dom = []
        tutti = [x for t in termini for x in t]
        dom += ["|"] * (len(tutti) - 1)
        return dom + tutti

    # --- lettura stock ----------------------------------------------------
    def vini_in_stock(self):
        """Ritorna [{id, name, qty, categ}] dei vini con giacenza > 0."""
        if self.demo:
            return [dict(v) for v in self._demo_stock.values() if v["qty"] > 0]
        domain = [("quantity", ">", 0), ("product_id.type", "in", ["product", "consu"])]
        if self.location_id:
            domain.append(("location_id", "child_of", self.location_id))
        else:
            domain.append(("location_id.usage", "=", "internal"))
        domain += self._filtro_categorie(self.categ_name, "product_id.")
        quants = self._call("stock.quant", "search_read", domain,
                            fields=["product_id", "quantity"])
        tot = {}
        for q in quants:
            pid, pname = q["product_id"]
            tot.setdefault(pid, {"id": pid, "name": pname, "qty": 0, "categ": None})
            tot[pid]["qty"] += q["quantity"]
        prezzi = self.prezzi(list(tot))
        vendita = self.prezzi_vendita(list(tot))
        for pid, v in tot.items():
            v["prezzo"] = prezzi.get(pid)
            v["prezzo_vendita"] = vendita.get(pid)
        return sorted(tot.values(), key=lambda v: v["name"])

    def catalogo_vini(self):
        """Tutti i vini attivi delle categorie scelte, anche con giacenza zero.
        Ritorna [{id, name, qty, prezzo}]."""
        if self.demo:
            return [{"id": v["id"], "name": v["name"], "qty": v["qty"], "prezzo": v["prezzo"]}
                    for v in self._demo_stock.values()]
        campo = os.getenv("ODOO_CAMPO_PREZZO", "standard_price")
        dom = [("type", "in", ["product", "consu"])] + self._filtro_categorie(self.categ_name)
        ctx = {"location": self.location_id} if self.location_id else {}
        prodotti = self._call("product.product", "search_read", dom,
                              fields=["display_name", "qty_available", campo], context=ctx)
        return sorted(({"id": p["id"], "name": p["display_name"], "qty": p["qty_available"],
                        "prezzo": p.get(campo)} for p in prodotti), key=lambda v: v["name"])

    def immagine_prodotto(self, product_id):
        """Foto del prodotto (256 px) come bytes, oppure None se manca (o in demo)."""
        if self.demo:
            return None
        import base64
        r = self._call("product.product", "read", [product_id], fields=["image_256"])
        b = r and r[0].get("image_256")
        return base64.b64decode(b) if b else None

    def inventario_vini(self):
        """Inventario completo dei vini con giacenza, categoria (POS o prodotto), costo e prezzo di vendita.
        Ritorna [{id, name, qty, prezzo, prezzo_vendita, categoria, ordinabile}]."""
        if self.demo:
            nomi = {"spumante": "Bollicine", "bianco_leggero": "Vini Bianchi", "bianco_corposo": "Vini Bianchi",
                    "rosso_leggero": "Vini Rossi", "rosso_corposo": "Vini Rossi", "dolce": "Vini Dolci"}
            return [{"id": v["id"], "name": v["name"], "qty": v["qty"], "prezzo": v["prezzo"],
                     "prezzo_vendita": v.get("prezzo_vendita"),
                     "categoria": nomi.get(v["categ"], "")} for v in self._demo_stock.values()]
        campo = os.getenv("ODOO_CAMPO_PREZZO", "standard_price")
        pos = self._campo_pos_categ()
        # list_price: prezzo di vendita (senza IVA), per la carta vini del sito
        campi = ["display_name", "qty_available", campo, "list_price", "categ_id"] + ([pos] if pos else [])
        # "Disponibile nell'ordine fai da te" (Odoo 17+): se il campo esiste lo passiamo al sito
        try:
            ordc = "self_order_available" if "self_order_available" in self._call("product.product", "fields_get", attributes=["type"]) else None
        except Exception:
            ordc = None
        if ordc:
            campi = campi + [ordc]
        dom = [("type", "in", ["product", "consu"])] + self._filtro_categorie(self.categ_name)
        ctx = {"location": self.location_id} if self.location_id else {}
        prodotti = self._call("product.product", "search_read", dom, fields=campi, context=ctx)
        # nomi delle categorie POS (many2many in Odoo 17+, many2one prima)
        ids_pos = {i for p in prodotti for i in (p.get(pos) or []) if isinstance(i, int)} if pos == "pos_categ_ids" else set()
        nomi_pos = {c["id"]: c["name"] for c in self._call("pos.category", "read", list(ids_pos), fields=["name"])} if ids_pos else {}
        filtro = [n.strip().lower() for n in (self.categ_name or "").split(",") if n.strip()]

        def categoria(p):
            if pos == "pos_categ_ids":
                nomi = [nomi_pos.get(i, "") for i in (p.get(pos) or [])]
            elif pos and p.get(pos):
                nomi = [p[pos][1]]
            else:
                nomi = []
            # preferisci la categoria POS che corrisponde al filtro (es. "Vini Rossi")
            scelta = next((n for n in nomi if any(f in n.lower() for f in filtro)), nomi[0] if nomi else "")
            return scelta or (p["categ_id"][1] if p.get("categ_id") else "")

        return sorted(({"id": p["id"], "name": p["display_name"], "qty": p["qty_available"],
                        "prezzo": p.get(campo), "prezzo_vendita": p.get("list_price"), "categoria": categoria(p),
                        "ordinabile": bool(p.get("self_order_available", True))} for p in prodotti),
                      key=lambda v: (v["categoria"], v["name"]))

    def uscite_vini(self, product_ids, dal_utc: str):
        """Bottiglie uscite dal magazzino da dal_utc: vendute (POS/fatture) o scaricate
        (bottiglie finite al calice). Ritorna {product_id: bottiglie}."""
        if self.demo:
            return {1: 9, 2: 5, 4: 7, 5: 2, 3: 1}
        if not product_ids:
            return {}
        dom = [("product_id", "in", list(product_ids)), ("state", "=", "done"), ("date", ">=", dal_utc),
               ("location_id.usage", "=", "internal"),
               ("location_dest_id.usage", "in", ["customer", "inventory"])]
        if self.location_id:
            dom.append(("location_id", "child_of", self.location_id))
        out = {}
        for m in self._call("stock.move", "search_read", dom, fields=["product_id", "product_uom_qty"]):
            out[m["product_id"][0]] = out.get(m["product_id"][0], 0) + m["product_uom_qty"]
        return out

    def prezzi(self, product_ids):
        """{product_id: costo} dal campo costo del prodotto (standard_price) in Odoo."""
        if self.demo:
            return {i: self._demo_stock[i]["prezzo"] for i in product_ids if i in self._demo_stock}
        if not product_ids:
            return {}
        campo = os.getenv("ODOO_CAMPO_PREZZO", "standard_price")
        return {p["id"]: p.get(campo) for p in
                self._call("product.product", "read", list(product_ids), fields=[campo])}

    def prezzi_vendita(self, product_ids):
        """{product_id: prezzo di vendita} dal campo list_price del prodotto in Odoo (solo lettura)."""
        if self.demo:
            return {i: self._demo_stock[i].get("prezzo_vendita") for i in product_ids if i in self._demo_stock}
        if not product_ids:
            return {}
        return {p["id"]: p.get("list_price") for p in
                self._call("product.product", "read", list(product_ids), fields=["list_price"])}

    # --- scarico a fine sessione -----------------------------------------
    def scarica_bottiglia(self, product_id: int, quante: int = 1):
        """Toglie `quante` bottiglie dall'inventario con una rettifica di inventario."""
        if self.demo:
            self._demo_stock[product_id]["qty"] -= quante
            return True
        domain = [("product_id", "=", product_id), ("quantity", ">", 0)]
        if self.location_id:
            domain.append(("location_id", "child_of", self.location_id))
        else:
            domain.append(("location_id.usage", "=", "internal"))
        quants = self._call("stock.quant", "search_read", domain,
                            fields=["id", "quantity"], limit=1, order="quantity desc")
        if not quants:
            raise RuntimeError(f"Nessuna giacenza trovata per il prodotto {product_id}")
        q = quants[0]
        atteso = q["quantity"] - quante
        self._call("stock.quant", "write", [q["id"]], {"inventory_quantity": atteso})
        try:
            self._call("stock.quant", "action_apply_inventory", [q["id"]])
        except Exception as e:
            # Odoo applica la rettifica ma action_apply_inventory restituisce None, che
            # XML-RPC non sa trasmettere ("cannot marshal None"): non è un vero errore.
            # Qualunque sia l'errore, se la giacenza è davvero scesa lo scarico è riuscito.
            testo = getattr(e, "faultString", str(e)).strip().splitlines()[-1:] or [repr(e)]
            log.warning("action_apply_inventory prodotto %s quant %s: %s", product_id, q["id"], testo[0])
            try:
                ok = self._giacenza_scesa(product_id, q["id"], atteso, q["quantity"] - atteso)
            except Exception as e2:
                log.exception("verifica giacenza fallita")
                raise RuntimeError(f"Odoo ha risposto: {testo[0]} (verifica giacenza fallita: {e2})")
            if not ok:
                raise RuntimeError(f"Odoo ha risposto: {testo[0]}")
            log.info("scarico prodotto %s confermato dalla giacenza", product_id)
        return True

    def _giacenza_scesa(self, product_id, quant_id, atteso, quante):
        """True se la rettifica è stata applicata: il quant ha la quantità attesa,
        oppure (se Odoo ha ricreato/unito i quant) esiste una rettifica appena fatta."""
        r = self._call("stock.quant", "search_read", [("id", "=", quant_id)],
                       fields=["quantity", "inventory_quantity_set"])
        if not r:                      # quant svuotato e rimosso da Odoo
            return atteso <= 0
        if abs(r[0]["quantity"] - atteso) < 0.001:
            return True
        # in alternativa: movimento di rettifica di questo prodotto negli ultimi 2 minuti
        from datetime import datetime, timedelta, timezone
        da = (datetime.now(timezone.utc) - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
        mosse = self._call("stock.move", "search_read",
                           [("product_id", "=", product_id), ("state", "=", "done"), ("date", ">=", da),
                            ("is_inventory", "=", True)], fields=["id"], limit=1)
        return bool(mosse)

    # --- POS: calici venduti in tempo reale --------------------------------
    def prodotti_pos(self):
        """Prodotti vendibili al POS (per abbinare 'Calice X' alla bottiglia X)."""
        if self.demo:
            return [{"id": 900, "name": "Calice Rosso"}, {"id": 901, "name": "Calice Bollicine"}]
        domain = [("available_in_pos", "=", True)]
        domain += self._filtro_categorie(self.calice_categ)
        return self._call("product.product", "search_read", domain,
                          fields=["id", "name"], order="name")

    def _produttori_di(self, ptav_ids):
        """{ptav_id: nome valore} solo per gli attributi 'Produttore...'."""
        if not ptav_ids:
            return {}
        vals = self._call("product.template.attribute.value", "read", list(ptav_ids),
                          fields=["name", "attribute_id"])
        return {v["id"]: v["name"] for v in vals
                if v.get("attribute_id") and self.attr_produttore.lower() in v["attribute_id"][1].lower()}

    def righe_pos(self, product_ids, dal_utc: str):
        """Righe d'ordine POS (anche ordini non ancora pagati) per i prodotti dati.

        dal_utc: 'YYYY-MM-DD HH:MM:SS' in UTC (come le date di Odoo).
        Ritorna [{ordine, tavolo, stato, product_id, prodotto, produttore, qty, data}].
        Il produttore arriva dall'attributo "Produttore" / "Produttore Classico" /
        "Produttore Charmat" del calice, sia come variante sia come attributo senza variante.
        Nota: un ordine compare qui appena la cassa lo sincronizza con Odoo
        (in modalità ristorante: a ogni invio in cucina / cambio tavolo / pagamento).
        """
        if not product_ids:
            return []
        if self.demo:
            from datetime import datetime, timezone
            ora = max(dal_utc, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
            return [{**r, "data": ora} for r in self._demo_pos if r["product_id"] in product_ids]
        dom = [("product_id", "in", list(product_ids)), ("create_date", ">=", dal_utc),
               ("order_id.state", "!=", "cancel")]
        campi = ["order_id", "product_id", "qty", "create_date"]
        try:
            righe = self._call("pos.order.line", "search_read", dom, fields=campi + ["attribute_value_ids"])
        except Exception:  # versioni senza attributi sulle righe POS
            righe = self._call("pos.order.line", "search_read", dom, fields=campi)
        # attributi delle varianti (se il produttore crea varianti di prodotto)
        pids = list({r["product_id"][0] for r in righe})
        var_ptav = {}
        if pids:
            for p in self._call("product.product", "read", pids, fields=["product_template_attribute_value_ids"]):
                var_ptav[p["id"]] = p.get("product_template_attribute_value_ids") or []
        tutti = {x for r in righe for x in (r.get("attribute_value_ids") or [])}
        tutti |= {x for v in var_ptav.values() for x in v}
        produttori = self._produttori_di(tutti)

        ordini = {}
        ids = list({r["order_id"][0] for r in righe})
        if ids:
            campi_o = ["id", "name", "state"]
            try:
                info = self._call("pos.order", "read", ids, fields=campi_o + ["table_id"])
            except Exception:  # POS senza modulo ristorante: niente tavoli
                info = self._call("pos.order", "read", ids, fields=campi_o)
            ordini = {o["id"]: o for o in info}
        out = []
        for r in righe:
            o = ordini.get(r["order_id"][0], {})
            tav = o.get("table_id")
            pid = r["product_id"][0]
            prod = next((produttori[x] for x in (r.get("attribute_value_ids") or []) + var_ptav.get(pid, [])
                         if x in produttori), "")
            out.append({"ordine": o.get("name", r["order_id"][1]),
                        "tavolo": tav[1] if tav else None,
                        "stato": o.get("state", "draft"),
                        "product_id": pid, "prodotto": r["product_id"][1],
                        "produttore": prod,
                        "qty": r["qty"], "data": r["create_date"]})
        return out
