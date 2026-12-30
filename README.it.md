🇪🇸 [Español](README.md) · 🇬🇧 [English](README.en.md) · 🇫🇷 [Français](README.fr.md) · 🇮🇹 [Italiano](README.it.md) · 🇩🇪 [Deutsch](README.de.md)

# 📚 mcp-rag — una biblioteca di documenti locale per la tua IA

## Cosa fa

**DOC** (in gergo tecnico, un «RAG») è la biblioteca della tua IA: le dai i tuoi PDF e testi e, prima di rispondere, li consulta, come se avesse i libri aperti sulla scrivania. Risponde con i tuoi documenti, cita la pagina e non inventa.

Un server **MCP** locale e multilingue che trasforma i tuoi documenti in una biblioteca interrogabile dai tuoi modelli di IA.

- Indicizza file **PDF, TXT e MD**. I PDF scansionati e le foto (convertite in PDF, con ritaglio automatico) passano per l'OCR.
- **Ricerca ibrida**: parole chiave + semantica (bge-m3) con *reranking* opzionale. Ogni risultato indica la sua affidabilità, così il modello non inventa.
- **Interfaccia web** propria (solo sul tuo computer) per caricare documenti, cercare e controllare. È in spagnolo, inglese, francese, italiano e tedesco e si integra nel pannello 📚 di KASAII.
- Tutto è locale: i tuoi documenti non lasciano mai il computer.

Documentazione tecnica completa: [docs/referencia.md](docs/referencia.md) (in spagnolo).

## Schermate

![Ricerca in spagnolo, francese e italiano (l'interfaccia segue la lingua di KASAII).](assets/screens/1-es.png)
![Ricerca in spagnolo, francese e italiano (l'interfaccia segue la lingua di KASAII).](assets/screens/2-fr.png)
![Ricerca in spagnolo, francese e italiano (l'interfaccia segue la lingua di KASAII).](assets/screens/3-it.png)

## Installazione dallo store di KASAII

In KASAII: **Store → 📚 DOC · I miei documenti per l'IA → Installa**. L'installazione è leggera (codice e dipendenze, pochi minuti) e non chiede mai una password né apre un terminale.

KASAII scarica anche il modello di ricerca semantica (bge-m3, ~0,6 GB) nella stessa coda, con barra di avanzamento: non c'è altro da configurare. KASAII avvia e ferma il server; non crea servizi.

Cosa esegue KASAII per te:

```
bash install.sh --home <IA_DIR>/MCP/rag --no-service -y                                       # Linux e macOS
powershell -ExecutionPolicy Bypass -File install.ps1 -Target <IA_DIR>\MCP\rag -NoService      # Windows
```

Si può reinstallare sopra per aggiornare: documenti, indice, `config.env` e `mcp.json` vengono conservati.

## Installazione manuale (Linux, macOS e Windows)

Serve Python 3.10 o superiore. Scarica il repository ed esegui l'installatore del tuo sistema:

| | |
| --- | --- |
| **Linux** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install.sh` |
| **macOS** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install-macos.command` |
| **Windows** | `git clone https://github.com/maxlinux2000/mcp-rag` · `install-windows.bat` |

- Linux: Installa per te Tesseract e ocrmypdf (con `apt`, chiedendo la password solo lì); con `--no-apt` non tocca il sistema.
- macOS: Con Homebrew installa Python, Tesseract, ocrmypdf e llama.cpp se mancano (`--no-brew` lo evita).
- Windows: Doppio clic su `install-windows.bat` (usa `winget` per Python, Tesseract e llama.cpp se mancano; `--no-winget` lo evita).

Poi apri KASAII o esegui `~/IA/MCP/rag/start-mcp-rag.sh` (Windows: `start-mcp-rag.bat`). L'interfaccia web è su `http://127.0.0.1:10010/` (se la porta è occupata usa la prossima libera; l'indirizzo reale è in `mcp.json`). Disinstallare: `./install.sh --uninstall` (con `--purge` cancella anche i tuoi dati).

## Configurazione iniziale

Di norma non c'è nulla da fare: il modello è già scaricato. Se mancano il motore o il modello, il server lo segnala con **⚙ Configurazione iniziale** (`/setup`):

1. **Motore `llama-server`** (llama.cpp): lo fornisce KASAII. Viene cercato a ogni avvio (`LLAMA_SERVER` → `KASAII_LLAMA_SERVER` → motore di KASAII → `~/IA/llama.cpp` → PATH) e rilevato da solo appena compare.
2. **Modello bge-m3** (~0,6 GB, licenza MIT): se non è al suo posto, il server lo scarica da solo all'avvio, senza chiedere (con l'avanzamento su quella schermata; se fallisce riprova ogni 5 minuti; `RAG_AUTO_DOWNLOAD=0` lo disattiva). Il reranker bge-reranker-v2-m3 (~0,6 GB, Apache-2.0) è facoltativo e solo con GPU: pulsante «Scarica».
3. Alla fine il server avvia il suo `llama-server` (su una porta libera) e la schermata di configurazione scompare da sola.

Nel frattempo la ricerca per parole chiave funziona già. Se non vuoi la ricerca semantica, imposta `RAG_EMBED_MODEL=none` in `config.env`.

**Impronta del modello:** l'indice è legato al modello che l'ha creato (dimensione e sha256 del file). Se il file del modello cambia (una nuova versione, ad esempio), il server lo segnala, disattiva la ricerca semantica (quella per parole chiave resta attiva) e propone «Ricalcola i vettori con questo modello», senza ripetere l'OCR.

## Strumenti

Strumenti MCP che il modello può usare:

- `search_knowledge`: cerca nella biblioteca e restituisce passaggi con documento, pagina e affidabilità.
- `get_document_sections`: legge sezioni o pagine specifiche di un documento (o un passaggio e i suoi vicini).
- `get_knowledge_index`: elenca i documenti indicizzati.
- `get_status`: stato del server, della ricerca e dell'OCR.

## Requisiti

- Sistemi: Linux, macOS e Windows (x64 e ARM64).
- Python 3.10 o superiore (KASAII lo fornisce con `KASAII_PYTHON`).
- RAM: 4 GB. Disco: ~0,5 GB all'installazione e ~2 GB dopo la configurazione iniziale (modelli inclusi).
- Facoltativo, per un OCR di qualità con gli accenti: Tesseract e ocrmypdf. Senza, si usa RapidOCR (perde gli accenti).
- Richiede i permessi di amministratore, quindi lo installi tu (non viene mai fatto durante l'installazione): `sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-fra tesseract-ocr-ita tesseract-ocr-deu` (Debian/Ubuntu); `brew install ocrmypdf tesseract tesseract-lang` (macOS); l'installatore di Tesseract di UB Mannheim (Windows).

## Licenza

AGPL-3.0-or-later: testo completo in [LICENSE](LICENSE). È la licenza di PyMuPDF, che questo progetto usa nello stesso processo. Se lo distribuisci o lo offri come servizio di rete, devi fornire il codice sorgente, con le tue modifiche, a chi lo usa. KASAII si limita ad avviarlo e a parlarci via HTTP, quindi non ne è interessato.

Componenti di terze parti e relative licenze: [THIRD_PARTY.md](THIRD_PARTY.md).
