🇪🇸 [Español](README.md) · 🇬🇧 [English](README.en.md) · 🇫🇷 [Français](README.fr.md) · 🇮🇹 [Italiano](README.it.md) · 🇩🇪 [Deutsch](README.de.md)

# 📚 mcp-rag — biblioteca de documentos local para tu IA

## Qué hace

**DOC** (en la jerga técnica, un «RAG») es la biblioteca de tu IA: le das tus PDF y textos y, antes de contestar, los consulta, como si tuviera los libros abiertos sobre la mesa. Así responde con tus documentos, cita la página y no se inventa la respuesta.

Servidor **MCP** local y multilingüe que convierte tus documentos en una biblioteca consultable por tus modelos de IA.

- Indexa **PDF, TXT y MD**. Los PDF escaneados y las fotos (que convierte a PDF, con recorte automático) pasan por OCR.
- **Búsqueda híbrida**: palabras clave + semántica (bge-m3) con *reranking* opcional. Cada resultado indica su confianza para que el modelo no invente.
- **Interfaz web** propia (solo en tu equipo) para subir documentos, buscar y revisar. Está en español, inglés, francés, italiano y alemán y se integra en el panel 📚 de KASAII.
- Todo es local: tus documentos nunca salen del equipo.

Documentación técnica completa: [docs/referencia.md](docs/referencia.md) (en español).

## Capturas

![Búsqueda en español, francés e italiano (la interfaz sigue el idioma de KASAII).](assets/screens/1-es.png)
![Búsqueda en español, francés e italiano (la interfaz sigue el idioma de KASAII).](assets/screens/2-fr.png)
![Búsqueda en español, francés e italiano (la interfaz sigue el idioma de KASAII).](assets/screens/3-it.png)

## Instalación desde la tienda de KASAII

En KASAII: **Tienda → 📚 DOC · Mis documentos para la IA → Instalar**. La instalación es ligera (código y dependencias, unos minutos) y no pide contraseña ni abre un terminal.

KASAII descarga también el modelo de búsqueda semántica (bge-m3, ~0,6 GB) en la misma cola, con barra de progreso, y no hay nada más que configurar. KASAII arranca y para el servidor; no crea servicios.

Lo que KASAII ejecuta por ti:

```
bash install.sh --home <IA_DIR>/MCP/rag --no-service -y                                       # Linux y macOS
powershell -ExecutionPolicy Bypass -File install.ps1 -Target <IA_DIR>\MCP\rag -NoService      # Windows
```

Se puede reinstalar encima para actualizar: conserva documentos, índice, `config.env` y `mcp.json`.

## Instalación a mano (Linux, macOS y Windows)

Necesitas Python 3.10 o superior. Descarga el repositorio y ejecuta el instalador de tu sistema:

| | |
| --- | --- |
| **Linux** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install.sh` |
| **macOS** | `git clone https://github.com/maxlinux2000/mcp-rag && cd mcp-rag && ./install-macos.command` |
| **Windows** | `git clone https://github.com/maxlinux2000/mcp-rag` · `install-windows.bat` |

- Linux: Instala por ti (con `apt`, pidiendo la contraseña solo aquí) Tesseract y ocrmypdf; con `--no-apt` no toca el sistema.
- macOS: Con Homebrew instala Python, Tesseract, ocrmypdf y llama.cpp si faltan (`--no-brew` lo evita).
- Windows: Doble clic en `install-windows.bat` (usa `winget` para Python, Tesseract y llama.cpp si faltan; `--no-winget` lo evita).

Después abre KASAII o ejecuta `~/IA/MCP/rag/start-mcp-rag.sh` (Windows: `start-mcp-rag.bat`). La web queda en `http://127.0.0.1:10010/` (si el puerto está ocupado, usa el siguiente libre; la dirección real está en `mcp.json`). Desinstalar: `./install.sh --uninstall` (con `--purge` borra también tus datos).

## Configuración inicial

Normalmente no hay nada que hacer: el modelo ya viene descargado. Si falta el motor o el modelo, el servidor lo indica con **⚙ Configuración inicial** (`/setup`):

1. **Motor `llama-server`** (llama.cpp): lo trae KASAII. Se busca en cada arranque (`LLAMA_SERVER` → `KASAII_LLAMA_SERVER` → motor de KASAII → `~/IA/llama.cpp` → PATH) y se detecta solo cuando aparece.
2. **Modelo bge-m3** (~0,6 GB, licencia MIT): si no está en su sitio, el servidor lo descarga solo al arrancar, sin preguntar (con progreso en esa pantalla; si falla, reintenta cada 5 minutos; `RAG_AUTO_DOWNLOAD=0` lo desactiva). El reranker bge-reranker-v2-m3 (~0,6 GB, Apache-2.0) es opcional y solo con GPU: botón «Descargar».
3. Al terminar, el servidor arranca su `llama-server` (en un puerto libre) y la pantalla de configuración desaparece sola.

Mientras tanto la búsqueda por palabras clave ya funciona. Si no quieres búsqueda semántica, pon `RAG_EMBED_MODEL=none` en `config.env`.

**Huella del modelo:** el índice se asocia al modelo que lo creó (tamaño y sha256 del fichero). Si el fichero del modelo cambia (por ejemplo, una versión nueva), el servidor lo avisa, desactiva la búsqueda semántica (la de palabras clave sigue) y ofrece «Recalcular vectores con este modelo», sin repetir el OCR.

## Herramientas

Herramientas MCP que el modelo puede usar:

- `search_knowledge`: busca en la biblioteca y devuelve fragmentos con documento, página y confianza.
- `get_document_sections`: lee secciones o páginas concretas de un documento (o un fragmento y sus vecinos).
- `get_knowledge_index`: lista los documentos indexados.
- `get_status`: estado del servidor, de la búsqueda y del OCR.

## Requisitos

- Sistemas: Linux, macOS y Windows (x64 y ARM64).
- Python 3.10 o superior (KASAII lo aporta con `KASAII_PYTHON`).
- RAM: 4 GB. Disco: ~0,5 GB al instalar y ~2 GB tras la configuración inicial (modelos incluidos).
- Opcional, para un OCR de calidad con tildes: Tesseract y ocrmypdf. Sin ellos se usa RapidOCR (pierde acentos).
- Que requiere permisos de administrador y debes instalar tú (nunca se hace durante la instalación): `sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-fra tesseract-ocr-ita tesseract-ocr-deu` (Debian/Ubuntu); `brew install ocrmypdf tesseract tesseract-lang` (macOS); instalador de Tesseract de UB Mannheim (Windows).

## Licencia

AGPL-3.0-or-later: texto completo en [LICENSE](LICENSE). Es la licencia de PyMuPDF, que este proyecto usa dentro del mismo proceso. Si lo distribuyes o lo ofreces como servicio en red, debes dar el código fuente, con tus cambios, a quien lo use. KASAII solo lo lanza y habla con él por HTTP, así que no queda afectado.

Componentes de terceros y sus licencias: [THIRD_PARTY.md](THIRD_PARTY.md).
