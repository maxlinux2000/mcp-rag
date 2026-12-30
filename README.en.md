🇪🇸 [Español](README.md) · 🇬🇧 [English](README.en.md) · 🇫🇷 [Français](README.fr.md) · 🇮🇹 [Italiano](README.it.md) · 🇩🇪 [Deutsch](README.de.md)

# 📚 mcp-rag — a local document library for your AI

## What it does

**DOC** (technically a "RAG") is your AI's library: you give it your PDFs and texts and, before answering, it looks them up, as if it had the books open on the desk. It answers from your documents, cites the page and does not make things up.

A local, multilingual **MCP** server that turns your documents into a library your AI models can query.

- Indexes **PDF, TXT and MD** files. Scanned PDFs and photos (converted to PDF, with automatic cropping) go through OCR.
- **Hybrid search**: keywords + semantic (bge-m3) with optional *reranking*. Every result reports its confidence so the model does not make things up.
- Its own **web interface** (on your machine only) to upload documents, search and review. It is available in Spanish, English, French, Italian and German and fits into KASAII's 📚 panel.
- Everything is local: your documents never leave your computer.

Full technical documentation: [docs/referencia.md](docs/referencia.md) (in Spanish).

## Screenshots

![Search in Spanish, French and Italian (the interface follows KASAII's language).](assets/screens/1-es.png)
![Search in Spanish, French and Italian (the interface follows KASAII's language).](assets/screens/2-fr.png)
![Search in Spanish, French and Italian (the interface follows KASAII's language).](assets/screens/3-it.png)

## Install from the KASAII store

In KASAII: **Store → 📚 DOC · My documents for the AI → Install**. The install is light (code and dependencies, a few minutes) and never asks for a password or opens a terminal.

KASAII also downloads the semantic search model (bge-m3, ~0.6 GB) in the same queue, with a progress bar, so there is nothing else to set up. KASAII starts and stops the server; it creates no services.

What KASAII runs for you:

```
bash install.sh --home <IA_DIR>/MCP/rag --no-service -y                                       # Linux and macOS
powershell -ExecutionPolicy Bypass -File install.ps1 -Target <IA_DIR>\MCP\rag -NoService      # Windows
```

You can reinstall over it to update: documents, index, `config.env` and `mcp.json` are kept.

## Manual install (Linux, macOS and Windows)

You need Python 3.10 or later. Get the repository and run the installer for your system:

| | |
| --- | --- |
| **Linux** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install.sh` |
| **macOS** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install-macos.command` |
| **Windows** | `git clone https://github.com/maxlinux2000/mcp-rag` · `install-windows.bat` |

- Linux: It installs Tesseract and ocrmypdf for you (with `apt`, asking for your password only there); `--no-apt` leaves the system alone.
- macOS: With Homebrew it installs Python, Tesseract, ocrmypdf and llama.cpp if missing (`--no-brew` skips that).
- Windows: Double-click `install-windows.bat` (it uses `winget` for Python, Tesseract and llama.cpp if missing; `--no-winget` skips that).

Then open KASAII or run `~/IA/MCP/rag/start-mcp-rag.sh` (Windows: `start-mcp-rag.bat`). The web interface is at `http://127.0.0.1:10010/` (if that port is busy it takes the next free one; the real address is in `mcp.json`). Uninstall: `./install.sh --uninstall` (add `--purge` to delete your data too).

## Initial setup

Normally there is nothing to do: the model is already downloaded. If the engine or the model is missing, the server says so with **⚙ Initial setup** (`/setup`):

1. **`llama-server` engine** (llama.cpp): KASAII provides it. It is looked up on every start (`LLAMA_SERVER` → `KASAII_LLAMA_SERVER` → KASAII's engine → `~/IA/llama.cpp` → PATH) and picked up automatically once it appears.
2. **bge-m3 model** (~0.6 GB, MIT license): if it is not in place, the server downloads it by itself at start-up, without asking (with progress on that screen; on failure it retries every 5 minutes; `RAG_AUTO_DOWNLOAD=0` turns it off). The bge-reranker-v2-m3 reranker (~0.6 GB, Apache-2.0) is optional and GPU-only: a "Download" button.
3. When done, the server starts its `llama-server` (on a free port) and the setup screen goes away by itself.

Keyword search already works in the meantime. If you do not want semantic search, set `RAG_EMBED_MODEL=none` in `config.env`.

**Model fingerprint:** the index is tied to the model that built it (file size and sha256). If the model file changes (a new release, say), the server says so, turns semantic search off (keyword search stays on) and offers "Recompute vectors with this model", without repeating OCR.

## Tools

MCP tools the model can use:

- `search_knowledge`: searches the library and returns passages with document, page and confidence.
- `get_document_sections`: reads specific sections or pages of a document (or a passage and its neighbours).
- `get_knowledge_index`: lists the indexed documents.
- `get_status`: server, search and OCR status.

## Requirements

- Systems: Linux, macOS and Windows (x64 and ARM64).
- Python 3.10 or later (KASAII provides it through `KASAII_PYTHON`).
- RAM: 4 GB. Disk: ~0.5 GB when installed and ~2 GB after the initial setup (models included).
- Optional, for good OCR with accents: Tesseract and ocrmypdf. Without them RapidOCR is used (it loses accents).
- Needs administrator rights, so you install it yourself (it is never done during installation): `sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-fra tesseract-ocr-ita tesseract-ocr-deu` (Debian/Ubuntu); `brew install ocrmypdf tesseract tesseract-lang` (macOS); the UB Mannheim Tesseract installer (Windows).

## License

AGPL-3.0-or-later: full text in [LICENSE](LICENSE). It is PyMuPDF's license, and this project uses PyMuPDF in the same process. If you distribute it or offer it as a network service, you must give the source code, including your changes, to whoever uses it. KASAII only launches it and talks to it over HTTP, so it is not affected.

Third-party components and their licenses: [THIRD_PARTY.md](THIRD_PARTY.md).
