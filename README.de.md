🇪🇸 [Español](README.md) · 🇬🇧 [English](README.en.md) · 🇫🇷 [Français](README.fr.md) · 🇮🇹 [Italiano](README.it.md) · 🇩🇪 [Deutsch](README.de.md)

# 📚 mcp-rag — eine lokale Dokumentenbibliothek für Ihre KI

## Was es tut

**DOC** (fachsprachlich ein „RAG“) ist die Bibliothek Ihrer KI: Sie geben ihr Ihre PDFs und Texte, und bevor sie antwortet, schlägt sie darin nach – als läge der Stapel Bücher aufgeschlagen auf dem Tisch. So antwortet sie mit Ihren Dokumenten, nennt die Seite und erfindet nichts.

Ein lokaler, mehrsprachiger **MCP**-Server, der Ihre Dokumente in eine Bibliothek verwandelt, die Ihre KI-Modelle abfragen können.

- Indexiert **PDF-, TXT- und MD**-Dateien. Gescannte PDFs und Fotos (die automatisch zugeschnitten und in PDF umgewandelt werden) laufen durch die OCR.
- **Hybride Suche**: Stichwörter + Semantik (bge-m3) mit optionalem *Reranking*. Jedes Ergebnis nennt seine Konfidenz, damit das Modell nichts erfindet.
- Eigene **Weboberfläche** (nur auf Ihrem Rechner) zum Hochladen, Suchen und Prüfen. Sie ist auf Spanisch, Englisch, Französisch, Italienisch und Deutsch verfügbar und fügt sich in das 📚-Panel von KASAII ein.
- Alles bleibt lokal: Ihre Dokumente verlassen Ihren Rechner nie.

Vollständige technische Dokumentation: [docs/referencia.md](docs/referencia.md) (auf Spanisch).

## Screenshots

![Suche auf Spanisch, Französisch und Italienisch (die Oberfläche folgt der Sprache von KASAII).](assets/screens/1-es.png)
![Suche auf Spanisch, Französisch und Italienisch (die Oberfläche folgt der Sprache von KASAII).](assets/screens/2-fr.png)
![Suche auf Spanisch, Französisch und Italienisch (die Oberfläche folgt der Sprache von KASAII).](assets/screens/3-it.png)

## Installation über den KASAII-Store

In KASAII: **Store → 📚 DOC · Meine Dokumente für die KI → Installieren**. Die Installation ist leicht (Code und Abhängigkeiten, wenige Minuten) und fragt nie nach einem Passwort oder öffnet ein Terminal.

KASAII lädt in derselben Warteschlange auch das Modell für die semantische Suche (bge-m3, ~0,6 GB) mit Fortschrittsbalken herunter: Es gibt nichts weiter einzurichten. KASAII startet und stoppt den Server; es legt keine Dienste an.

Was KASAII für Sie ausführt:

```
bash install.sh --home <IA_DIR>/MCP/rag --no-service -y                                       # Linux und macOS
powershell -ExecutionPolicy Bypass -File install.ps1 -Target <IA_DIR>\MCP\rag -NoService      # Windows
```

Zum Aktualisieren können Sie einfach darüber neu installieren: Dokumente, Index, `config.env` und `mcp.json` bleiben erhalten.

## Manuelle Installation (Linux, macOS und Windows)

Sie benötigen Python 3.10 oder höher. Laden Sie das Repository herunter und führen Sie das Installationsskript Ihres Systems aus:

| | |
| --- | --- |
| **Linux** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install.sh` |
| **macOS** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install-macos.command` |
| **Windows** | `git clone https://github.com/maxlinux2000/mcp-rag` · `install-windows.bat` |

- Linux: Installiert Tesseract und ocrmypdf für Sie (mit `apt`; das Passwort wird nur dort abgefragt); mit `--no-apt` wird das System nicht angerührt.
- macOS: Mit Homebrew werden Python, Tesseract, ocrmypdf und llama.cpp installiert, falls sie fehlen (`--no-brew` verhindert das).
- Windows: Doppelklick auf `install-windows.bat` (nutzt `winget` für Python, Tesseract und llama.cpp, falls sie fehlen; `--no-winget` verhindert das).

Öffnen Sie danach KASAII oder führen Sie `~/IA/MCP/rag/start-mcp-rag.sh` aus (Windows: `start-mcp-rag.bat`). Die Weboberfläche liegt unter `http://127.0.0.1:10010/` (ist der Port belegt, wird der nächste freie genutzt; die tatsächliche Adresse steht in `mcp.json`). Deinstallieren: `./install.sh --uninstall` (mit `--purge` werden auch Ihre Daten gelöscht).

## Ersteinrichtung

Normalerweise ist nichts zu tun: Das Modell ist bereits heruntergeladen. Fehlen die Engine oder das Modell, meldet der Server das mit **⚙ Ersteinrichtung** (`/setup`):

1. **Engine `llama-server`** (llama.cpp): wird von KASAII bereitgestellt. Sie wird bei jedem Start gesucht (`LLAMA_SERVER` → `KASAII_LLAMA_SERVER` → KASAII-Engine → `~/IA/llama.cpp` → PATH) und automatisch erkannt, sobald sie auftaucht.
2. **Modell bge-m3** (~0,6 GB, MIT-Lizenz): Liegt es nicht an seinem Platz, lädt der Server es beim Start selbst herunter, ohne zu fragen (mit Fortschritt auf dieser Seite; schlägt es fehl, wird alle 5 Minuten neu versucht; `RAG_AUTO_DOWNLOAD=0` schaltet das ab). Der Reranker bge-reranker-v2-m3 (~0,6 GB, Apache-2.0) ist optional und nur mit GPU gedacht: Schaltfläche „Herunterladen“.
3. Am Ende startet der Server seinen eigenen `llama-server` (auf einem freien Port), und die Einrichtungsseite verschwindet von selbst.

In der Zwischenzeit funktioniert die Stichwortsuche bereits. Möchten Sie keine semantische Suche, setzen Sie `RAG_EMBED_MODEL=none` in `config.env`.

**Modell-Fingerabdruck:** Der Index ist an das Modell gebunden, das ihn erstellt hat (Größe und sha256 der Datei). Ändert sich die Modelldatei (z. B. durch eine neue Version), meldet der Server das, schaltet die semantische Suche ab (die Stichwortsuche bleibt aktiv) und bietet „Vektoren mit diesem Modell neu berechnen“ an, ohne die OCR zu wiederholen.

## Werkzeuge

MCP-Werkzeuge, die das Modell nutzen kann:

- `search_knowledge`: durchsucht die Bibliothek und liefert Textstellen mit Dokument, Seite und Konfidenz.
- `get_document_sections`: liest bestimmte Abschnitte oder Seiten eines Dokuments (oder eine Textstelle samt Nachbarn).
- `get_knowledge_index`: listet die indexierten Dokumente auf.
- `get_status`: Status von Server, Suche und OCR.

## Voraussetzungen

- Systeme: Linux, macOS und Windows (x64 und ARM64).
- Python 3.10 oder höher (KASAII liefert es über `KASAII_PYTHON`).
- RAM: 4 GB. Speicher: ~0,5 GB bei der Installation und ~2 GB nach der Ersteinrichtung (inklusive Modelle).
- Optional, für gute OCR-Qualität mit Akzenten: Tesseract und ocrmypdf. Ohne sie wird RapidOCR verwendet (verliert Akzente).
- Erfordert Administratorrechte, daher installieren Sie es selbst (das passiert nie während der Installation): `sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-fra tesseract-ocr-ita tesseract-ocr-deu` (Debian/Ubuntu); `brew install ocrmypdf tesseract tesseract-lang` (macOS); das Tesseract-Installationsprogramm von UB Mannheim (Windows).

## Lizenz

AGPL-3.0-or-later: Volltext in [LICENSE](LICENSE). Es ist die Lizenz von PyMuPDF, das dieses Projekt im selben Prozess verwendet. Wenn Sie es weitergeben oder als Netzwerkdienst anbieten, müssen Sie denjenigen, die es nutzen, den Quellcode samt Ihren Änderungen zur Verfügung stellen. KASAII startet es lediglich und spricht per HTTP mit ihm und ist daher nicht betroffen.

Drittkomponenten und ihre Lizenzen: [THIRD_PARTY.md](THIRD_PARTY.md).
