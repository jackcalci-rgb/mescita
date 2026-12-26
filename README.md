# Mescita a calice

Web app per controllare le bottiglie aperte per la vendita a calice, collegata allo stock di Odoo.

![Schermata](docs/screenshot.png)

## Come funziona
1. **Apri bottiglia**: scegli un vino dallo stock Odoo e la sua categoria (la categoria viene ricordata per le volte successive).
2. **+ calice** a ogni calice venduto (− per correggere). Accanto vedi i calici battuti in cassa.
3. **Bottiglia finita** quando è vuota: compare un riepilogo con calici segnati, calici in cassa e faccina (😊 se 7 calici esatti, 😠 altrimenti). Solo dopo la conferma di una persona la bottiglia viene scaricata subito dall'inventario Odoo.
4. Nello **Storico** ogni bottiglia ha "OK" con data e ora se Odoo ha confermato lo scarico, altrimenti "Non sincronizzata" con il pulsante Riprova.

Le bottiglie non finite restano aperte e si vede da quanti giorni lo sono, con avviso se superano la durata della categoria.

| Categoria | Durata (giorni) |
|---|---|
| Spumanti e Champagne | 1–2 |
| Bianchi leggeri e rosati | 2–3 |
| Bianchi corposi / legno | 2–3 |
| Rossi leggeri | 1–3 |
| Rossi corposi e tannici | 4–5 |
| Dolci, liquorosi, passiti | 7–28 |

Badge: verde = OK, arancione = tra min e max (da finire presto), rosso = oltre la durata massima.
Durate e calici per bottiglia si cambiano in `categorie.py`.

## Dashboard (amministratore)
Calici più venduti (per produttore), media calici per giorno della settimana e calici per settimana, su 4, 8, 12 o 26 settimane. I dati arrivano dalla cassa Odoo; se la cassa non è raggiungibile usa i calici segnati nell'app. Mostra anche le bottiglie finite, i giorni medi di apertura e la percentuale di bottiglie da 7 calici.

![Dashboard](docs/dashboard.png)

## Accesso e dipendenti
Ogni persona entra con **nome e PIN**. Al primo avvio l'app crea l'amministratore `admin` con password uguale a `MESCITA_PASSWORD` del `.env` (o `0000` se vuota): entra, cambia il PIN da "Dipendenti" in fondo alla pagina e aggiungi i dipendenti. L'amministratore può aggiungere, disattivare/riattivare e cambiare il PIN di ognuno. L'app registra chi apre e chi chiude ogni bottiglia e chi segna i calici.

## Avviso bottiglie costose
Se il costo del prodotto in Odoo (`standard_price`, configurabile con `ODOO_CAMPO_PREZZO`) supera `MESCITA_SOGLIA_PREZZO` (45 € di default), prima di aprire la bottiglia l'app chiede una conferma. La bottiglia resta segnata con 💶 e il nome di chi l'ha aperta, anche nello storico.

## Collegamento a Odoo
Usa l'API XML-RPC standard (Odoo 14–18). Legge `stock.quant` per le giacenze e, alla chiusura, fa una rettifica di inventario (−1) sul prodotto. Crea un utente Odoo dedicato con permessi di magazzino e una chiave API. Senza `ODOO_URL` l'app gira in **modalità demo** con un magazzino finto.

## Avvio in locale
```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # e compila
set -a; . ./.env; set +a
uvicorn app:app --port 8765
```

## Installazione sulla VPS (mescita.profumidistria.com)
```bash
sudo mkdir -p /opt/mescita-app && sudo cp -r . /opt/mescita-app && cd /opt/mescita-app
sudo python3 -m venv venv && sudo venv/bin/pip install -r requirements.txt
sudo cp .env.example .env && sudo nano .env          # credenziali Odoo + MESCITA_PASSWORD
sudo chown -R www-data /opt/mescita-app
sudo cp deploy/mescita.service /etc/systemd/system/ && sudo systemctl enable --now mescita
sudo cp deploy/nginx-mescita.conf /etc/nginx/sites-enabled/mescita && sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d mescita.profumidistria.com   # HTTPS
```
Il database è il file `mescita.db` (SQLite): fanne un backup periodico.

## Calici in tempo reale dalla cassa (POS Odoo)
L'app legge le righe d'ordine del POS di Odoo, anche dei conti non ancora pagati, e per ogni bottiglia aperta mostra quanti calici sono stati battuti in cassa dal momento dell'apertura, confrontandoli con i calici segnati nell'app. La tabella "Calici in cassa" elenca ogni ordine con tavolo e stato (conto aperto / pagato) e si aggiorna ogni 30 secondi.

Ogni riga POS di un calice (prodotti della categoria `ODOO_CALICE_CATEGORY`, es. "Mescita") viene assegnata alla bottiglia aperta tramite l'attributo **Produttore** del calice (vale anche per "Produttore Classico" e "Produttore Charmat"): l'app cerca la bottiglia aperta il cui nome contiene il nome del produttore. Se non ne trova nessuna o ne trova più di una, il calice compare in "Calici da abbinare", dove si può scegliere la bottiglia a mano; l'abbinamento viene ricordato.

Un ordine compare appena la cassa lo sincronizza con Odoo: in modalità ristorante succede a ogni invio in cucina, cambio tavolo o pagamento. L'utente Odoo della web app deve poter leggere il Punto Vendita.

I calici battuti in cassa fino a 12 ore prima di premere "Apri bottiglia" contano per quella bottiglia, purché in quel momento non fosse aperta un'altra bottiglia dello stesso vino. Le ore si cambiano con `MESCITA_TOLLERANZA_APERTURA_ORE` nel `.env`.

**Bottiglia aperta per sbaglio (solo admin):** nella finestra di "Finita" c'è "Annulla l'apertura". Cancella la bottiglia dall'app con i suoi calici e l'autoconsumo, senza toccare Odoo.

## Ordini consigliati (solo admin)

La scheda **Ordini** suggerisce cosa ordinare. Le vendite arrivano dai movimenti di magazzino Odoo: bottiglie vendute e bottiglie finite al calice. Le regole sono:

- il livello da raggiungere è la scorta minima (3 bottiglie) più il consumo previsto per le settimane di copertura (2);
- i vini più venduti (i primi 10) si ordinano a casse intere da 6, gli altri a bottiglie singole.

Tutti i parametri si cambiano dalla scheda. La lista si copia o si stampa.

## Autoconsumo

Il pulsante 🎁 sulla scheda di una bottiglia registra i calici che non passano dalla cassa: bevuti dal personale, offerti, assaggi, rotti o versati. Questi calici contano per arrivare ai 7 della bottiglia ma non come venduti. Il riepilogo per motivo e per persona è in **Storico → Autoconsumo**.

## Dove sono i vini (frighi e cantina)

La scheda **Dove**, per tutti, dice dove prendere ogni vino: **Frigo esposizione** (colonna sinistra 5 °C, destra rossi 14 °C, ripiano dall'alto, posto da sinistra, fila davanti o dietro), scorta nel **Frigo rossi** (ripiani in legno) o nel **Frigo esterno**, quello dello stock (bianchi, macerati e bollicine) e bottiglie in Cantina. Si cerca per vino o produttore e si può vedere un frigo ripiano per ripiano. I tre frighi sono **disegnati come lo schema PDF** ma partono dai dati dell'app: Frigo esposizione con i suoi posti (cartellino chiaro = vino davanti, fascia scura = vino dietro), Frigo rossi e Frigo esterno con le bottiglie per ripiano. Le etichette dei ripiani e le regole sono in `posizioni.py` (`DISEGNO`). Il pulsante apre lo schema da stampare (`static/schema-frighi.pdf`).

**Vini da spingere.** L'amministratore tocca un vino nel disegno e sceglie **P** (proponi: ne abbiamo tante), **V** (vende bene: mai senza) o niente. I segni si vedono subito per tutti: nel disegno, nella fila "Da proporre" in cima alla scheda e in "Apri bottiglia". Al primo avvio partono dai segni dello schema del 26/12/2026. Restano nell'app (tabella `evidenza`), non vanno su Odoo.

**Spostare i vini.** Chi gestisce la cantina tocca un vino, preme "Cambia posto in esposizione" e poi tocca il posto nuovo nel disegno, davanti o dietro: se il posto è occupato i due vini si scambiano. Dalla stessa finestra toglie un vino dall'esposizione o cambia la scorta (frigo, ripiano, bottiglie). L'elenco modificato vale al posto del file, come un CSV caricato; "Torna all'elenco originale" lo annulla. Solo gli utenti in `MESCITA_CHI_SPOSTA` del `.env` (nomi separati da virgola) possono spostare i vini e caricare l'elenco; se è vuoto, tutti gli amministratori. Niente va su Odoo. Nel CSV i frighi restano numerati: 1 = esposizione, 2 = rossi, 3 = esterno.

Il posto compare anche nella scelta "Apri bottiglia", sotto ogni bottiglia aperta e, in **Cassa → Calici da abbinare**, accanto ai calici di cui non c'è una bottiglia aperta: l'app cerca la bottiglia con il produttore scelto in cassa (o con l'abbinamento manuale, o con le parole del nome del calice) e dice dove prenderla.

Le posizioni sono in `dati/posizioni-vini.csv` (separatore `;`, UTF-8), colonne: `odoo_product_id; odoo_template_id; nome_odoo; giacenza_<data>; esposizione_frigo; esposizione_colonna; esposizione_ripiano; esposizione_posto; esposizione_fila; esposizione_bottiglie; scorta_frigo; scorta_ripiano; scorta_bottiglie; fuori_frigo_bottiglie; fuori_frigo_luogo`. L'abbinamento con Odoo è per id prodotto (in alternativa per nome uguale). L'amministratore può caricare un CSV nuovo dalla scheda Dove: vale al posto del file finché non preme "Torna all'elenco originale". Le bottiglie per posto sono quelle del giorno dell'elenco; la giacenza vera resta quella di Odoo. Niente di questo scrive su Odoo.

## Guida per lo staff

`/static/guida.html` si apre dal pulsante **?** nell'app.

## Inventario (solo admin)

La scheda **Inventario** mostra tutti i vini con la giacenza letta da Odoo in tempo reale. Si aggiorna da sola ogni minuto. Le bottiglie aperte in mescita sono ancora in giacenza su Odoo, perché si scaricano quando sono finite, quindi vengono tolte dalle disponibili:

```
disponibili = giacenza Odoo − aperte in mescita
```

**Prezzo di vendita e ricarico.** Accanto al costo c'è il prezzo di vendita della bottiglia (campo "Prezzo di vendita", `list_price`, del prodotto in Odoo) e una barra del ricarico (vendita / costo) a fasce: rosso sotto 2×, arancio 2–3×, verde chiaro 3–4×, verde da 4× in su. Il prezzo di vendita compare anche sulle bottiglie aperte e nella scelta "Apri bottiglia"; la barra del ricarico la vede solo l'amministratore. I prezzi si leggono soltanto, l'app non li modifica su Odoo.

I vini sono raggruppati per categoria POS (Vini Bianchi, Vini Rossi, Bollicine…) con i totali per gruppo. La tabella ha la ricerca e il filtro per categoria, si ordina cliccando sulle colonne e mostra il valore a costo. I vini sotto le 3 bottiglie sono segnati in giallo.
