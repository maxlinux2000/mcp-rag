> Referencia técnica completa (solo en español). Resumen en [README.md](../README.md) · [English](../README.en.md) · [Français](../README.fr.md) · [Italiano](../README.it.md).

# rag-mcp — DOC (Mis documentos para la IA): servidor MCP RAG local y multiidioma para PDFs

Un único servicio Python que:

1. **Vigila `inbox/`**, espera a que el PDF/TXT/MD termine de copiarse, extrae el texto (OCR con `ocrmypdf` si está
   escaneado), limpia cabeceras/pies/créditos, detecta encabezados, trocea por párrafos, detecta el idioma por
   fragmento, genera embeddings (bge-m3 vía llama.cpp) y los indexa en SQLite (FTS5 con raíces + vectores).
2. Mueve el PDF a `processed/` (o a `failed/` con un `.log`). El `doc_id` es un hash del contenido: un duplicado
   no se reindexa.
3. Expone un **servidor MCP por HTTP streaming** en `http://127.0.0.1:10007/mcp`.

## Estructura (`~/IA`)

```
~/IA/
├── llama.cpp/                 ← compilado por ti (se usa build/bin/llama-server)
├── Modelos/
│   ├── bge-m3/                ← bge-m3-Q8_0.gguf            (embeddings)
│   └── bge-reranker-v2-m3/    ← bge-reranker-v2-m3-Q8_0.gguf (reranking; solo si se activa)
├── MCP/rag/                   ← .venv + start-mcp-rag.sh/.bat + config.env + mcp.json + inbox/ processed/ failed/ photos/ db/
└── scripts/                   ← rag-embed-server.sh y rag-rerank-server.sh (lanzadores de llama-server)
```

## KASAII: arranque y parada (contrato de servidores MCP)

Desde KASAII 2.3 es KASAII quien arranca y para los servidores de `~/IA/MCP/`, así que rag-mcp **ya no instala
servicios** (systemd, launchd ni tareas). Cómo cumple el contrato:

| Requisito | Qué hace rag-mcp |
|---|---|
| Carpeta `~/IA/MCP/rag/` (o `$IA_DIR/MCP/rag/`) | El instalador respeta `IA_DIR` (y `IA_HOME`). |
| Lanzadores `start-mcp-rag.sh` / `.bat` | Los copia el instalador. Primer plano: `exec ./.venv/bin/python -X utf8 -m rag_mcp --config ./config.env stack`; sin `&`, `nohup`, `setsid`, `start`, `pause` ni `pythonw`. |
| Entorno virtual propio | `.venv/` (antes `venv/`; se elimina el antiguo). |
| Puerto abierto y **después** `mcp.json` | Se reserva y se pone a escuchar el socket y luego se reescribe `mcp.json` (siempre, aunque no cambie: KASAII espera a que cambie) con la `url` real. Primero espera (máx. 15 s) a que respondan los llama-server auxiliares. |
| Conservar `enabled` y claves ajenas | Sí; escritura atómica (temporal + `os.replace`). Añade `web_url` con la dirección de la interfaz web. |
| Puerto ocupado → otro | Ver «Puerto y descubrimiento». Evita también los puertos de los demás `mcp.json` (la web se aparta del 10010 si lo usa otro servidor). |
| Una sola instancia | Bloqueo de proceso (`rag-mcp.lock`): un segundo arranque sale con el error «Ya hay otra instancia». |
| SIGTERM / `taskkill /T /F` | uvicorn atiende SIGTERM; los llama-server son hijos suyos (sin `setsid`) y se terminan al salir. |
| Registro por stdout/stderr | Sí (KASAII lo guarda en `~/IA/logs/mcp-rag.log`); los llama-server escriben en `~/IA/MCP/rag/logs/`. |
| Configuración en ficheros de la carpeta | `config.env` (no variables de unidad systemd). |
| Sin servicio por defecto | `--service` es opcional; `--no-service` se acepta y no hace nada. **Migración**: el instalador desactiva y borra `rag-mcp`, `rag-embed` y `rag-rerank` (systemd), el LaunchAgent, la tarea programada y el script de Inicio de versiones anteriores, y los viejos `~/IA/scripts/rag-*-server.sh`. |

`rag-mcp stack` es el proceso que ejecuta el lanzador: MCP + web + llama-server de embeddings y reranker (como hijos,
con reinicio automático) en un solo grupo de procesos. Sin `llama-server` o sin modelos arranca solo con búsqueda por palabras clave.
Desinstalar (`--uninstall`) conserva modelos, documentos e índice a propósito (el contrato pide borrar la carpeta:
con `--uninstall --purge` se borra entera, incluidos inbox, índice y documentos).

Prueba rápida: `maple mcp list` (debe decir `"managed": true`), `maple mcp start rag`, `tail -f ~/IA/logs/mcp-rag.log`,
`maple mcp stop rag` y `pgrep -fa "MCP/rag"` sin resultados.

## Idiomas (es · en · fr · it)

La interfaz web, los mensajes del instalador y la CLI están en **español, inglés, francés e italiano**; cualquier otro
idioma cae al inglés. **Lo que habla con el modelo (descripciones de las herramientas MCP, instrucciones del servidor,
`warning`, `confidence`, errores y `get_status`) está siempre en inglés**, sea cual sea el idioma de KASAII: los modelos
pequeños siguen mejor las instrucciones en inglés y responden igualmente en el idioma del usuario. Los textos viven en
`rag_mcp/locales/{es,en,fr,it}.json` (una sola tabla por idioma, mismas claves y marcadores en los cuatro).

El idioma se decide así, en este orden:

| Dónde | Origen |
|---|---|
| Servidor y instalador | `KASAII_LANG` → `RAG_LANG` → idioma del sistema (`LC_ALL`/`LANG`) → inglés |
| Cada llamada MCP | cabecera `X-Kasaii-Lang`, si no `Accept-Language` (p. ej. `de,fr;q=0.8` → `fr`) |
| Interfaz web (también incrustada en KASAII) | `?lang=xx` en la URL y, en caliente, `postMessage({type:'kasaii:lang', lang})` desde la ventana padre (solo se acepta de un origen loopback) |

Las descripciones de las herramientas que lee el modelo no cambian de idioma. `display_name` y `description` de
`mcp.json` son tablas por idioma (`{"es":…,"en":…,"fr":…,"it":…}`); si pones ahí tu propio texto, se respeta.
Para añadir o cambiar un texto: edita los cuatro JSON a la vez (hay una prueba que comprueba que las claves y los
marcadores `{x}` coinciden).

## Instalación desde el catálogo de KASAII

`kasaii.json` (en la raíz) describe el servidor para la tienda; `assets/icon.svg` (y `icon.png`, 256 px) es el icono y
`assets/screens/` tres capturas 16:10. KASAII ejecuta el instalador sin terminal, así que:

```
bash install.sh --home <IA_DIR>/MCP/<carpeta> --no-service -y                      # Linux / macOS (macOS: install-macos.command, mismos argumentos)
powershell -ExecutionPolicy Bypass -File install.ps1 -Target <carpeta> -NoService   # Windows
```

- Es **no interactivo**: sin preguntas ni `sudo` (con `KASAII=1` o `-y`; `install.sh` omite `apt` y, si falta Tesseract,
  imprime la orden exacta que debes ejecutar tú). En Windows no se lanza `winget` en este modo.
- Lee `KASAII_TARGET`, `KASAII_LANG` (idioma de los mensajes) e `IA_DIR`; si `--home` cuelga de `…/MCP/`, los modelos van
  a `…/Modelos/` (compartidos con otros servidores).
- Se puede **reinstalar encima**: conserva `config.env`, `mcp.json` (con tus cambios), el token y los datos.
- Termina con código 0 solo si todo ha ido bien; si no, el último mensaje dice por qué.
- **Dependencias del sistema que piden permisos** (instálalas tú): `ocrmypdf tesseract-ocr tesseract-ocr-<idioma>
  ghostscript` (Debian/Ubuntu) y `llama.cpp` (`llama-server`). Sin Tesseract funciona con RapidOCR (pierde tildes);
  sin `llama-server`, solo con búsqueda por palabras clave.
- **Instalación ligera**: no descarga modelos. Si falta el motor `llama-server` o el modelo de embeddings (~0,6 GB; el
  reranker, ~0,6 GB más, solo con GPU), el servidor escribe `setup_url` en `mcp.json` y la web ofrece una «Configuración
  inicial» con el botón de descarga y su progreso (ver «Motor y modelos»). Al terminar, quita `setup_url` solo.
- Versiones: etiqueta de git `v0.20.0` = `version` de `kasaii.json` = `pyproject.toml`.

## macOS y Windows

El servidor es Python puro (no depende de systemd ni de bash): funciona en **Linux, macOS y Windows** con Python
3.10+. Extrae `mcp-rag.tar.gz` y, dentro de la carpeta `mcp-rag/`:

| Sistema | Instalador | Qué prepara antes de `install.py` |
|---|---|---|
| macOS | `./install-macos.command` (o doble clic) | Con Homebrew: `python@3.12` si falta, `tesseract`, `ocrmypdf`, `llama.cpp`. `--no-brew` lo omite. |
| Windows | `install-windows.bat` (doble clic; llama a `install.ps1`) | Con winget: Python 3.12, Tesseract OCR (UB-Mannheim) y llama.cpp si faltan. `--no-winget` lo omite. |
| Linux | `./install.sh` | apt: `ocrmypdf`, `tesseract-ocr` e idiomas, `ghostscript` (ver «Motores de OCR»). |

Todos aceptan las opciones de `install.py`: `--models --service --with-reranker --no-reranker --no-web
--uninstall [--purge]`. Sin Homebrew/winget basta Python 3.10+ y `python3 install.py` (macOS) / `py install.py` (Windows);
entonces el OCR usa RapidOCR, que pierde tildes, y `llama-server` hay que instalarlo a mano.

`install.py` hace lo mismo que `install.sh` (misma estructura `~/IA`, modelos, `mcp.json`, `config.env`, detección de GPU
para el reranker) y deja los lanzadores `start-mcp-rag.sh` / `start-mcp-rag.bat`. **No crea ningún servicio** (ver
«KASAII»); con `--service` crea uno nativo que ejecuta `rag-mcp stack` (para usarlo sin KASAII): LaunchAgent en macOS o
tarea programada en Windows (al iniciar sesión, `pythonw`, sin ventana).

**Idiomas de OCR**: igual que en Linux, se usan los de `RAG_OCR_LANGS` (por defecto `spa+cat+eng`) más el idioma del
sistema. Como el Tesseract de Windows solo trae inglés, `install.py` descarga de *tessdata_fast* (GitHub) los que falten
a `~/IA/MCP/rag/tessdata/` y fija `TESSDATA_PREFIX` en `config.env`. `llama-server` se busca como en Linux (ver «Motor y modelos»); en macOS con Apple Silicon ve la GPU Metal y se activa el reranker. Sin `llama-server` o sin
modelos, todo sigue funcionando solo con búsqueda por palabras clave.

`config.env` lo lee el propio programa (no hace falta bash; las variables del entorno ganan) desde `--config RUTA`,
`RAG_CONFIG`, `<RAG_HOME>/config.env` o `~/IA/MCP/rag/config.env`. Comando: `~/IA/MCP/rag/rag-mcp` (`.cmd` en
Windows): `status`, `search`, `docs`, `stack`, `serve`. Si no hay `RAG_HOME`, los datos van a
`~/Library/Application Support/rag-mcp` (macOS) o `%LOCALAPPDATA%\rag-mcp` (Windows).
En Windows los nombres de fichero subidos se sanean (`<>:"|?*`, `CON`…); los puertos se reservan con uso exclusivo.
**Estado de las pruebas**: la lógica común y los generadores de LaunchAgent/tarea se han probado en Linux; la
instalación real en macOS y Windows no se ha podido ejecutar aquí: si algo falla, el log está en `~/IA/MCP/rag/logs/`.

## Instalación (Debian 12 / 13)

    sudo apt install python3 python3-venv curl      # si no los tienes
    ./install.sh

`install.sh`:
- crea `~/IA/MCP/rag/.venv`, instala el código (necesita acceso a PyPI) y copia los lanzadores `start-mcp-rag.sh`/`.bat`;
- **descarga los modelos** desde Hugging Face a `~/IA/Modelos/bge-m3/` y, si procede, `~/IA/Modelos/bge-reranker-v2-m3/`
  (si ya los tenías en `~/IA/<modelo>/`, los mueve en lugar de descargarlos de nuevo)
  (~640 MB cada uno; con fuente alternativa para el reranker; valida que el fichero sea un GGUF);
- **decide solo si activar el reranker**: en CPU un cross-encoder sobre ~60 fragmentos añade segundos por búsqueda,
  así que solo se activa si `llama-server --list-devices` ve una GPU dedicada con ≥ 1536 MiB libres
  (`RERANK_MIN_VRAM_MIB`). Se descartan renderizadores por software (llvmpipe), iGPUs habituales y aceleradores
  BLAS/AMX; con llama.cpp antiguo (sin `--list-devices`) se exige backend de GPU compilado y hardware presente.
  Si se desactiva, no descarga su modelo;
- comprueba si hay `llama-server` (solo para decidir lo del reranker): **no guarda su ruta**, se busca en cada arranque
  (ver «Motor y modelos»); el servidor lo lanza como hijo, cada uno en un **puerto libre** (prefiere 10008 / 10009);
- **bge-m3 se baja siempre que falte, sin preguntar**, salvo con `KASAII=1` (lo descarga KASAII por `downloads` de `kasaii.json`) o `--no-models`; el reranker solo con `--models`. Si aun así falta al arrancar, el propio servidor lo descarga (reintenta cada 5 min; `RAG_AUTO_DOWNLOAD=0` lo desactiva);
- **no crea servicios ni arranca nada** (lo hace KASAII; ver su sección) y **elimina los servicios de versiones
  anteriores** (`rag-mcp`, `rag-embed`, `rag-rerank`);
- es idempotente: puedes reejecutarlo (p. ej. después de compilar llama.cpp) y reconfigura lo que falte.

Opciones: `--models` (baja también el reranker), `--no-models`, `--service` (servicio systemd opcional, solo sin KASAII), `--with-reranker` / `--no-reranker`
(fuerzan la decisión), `--uninstall` (conserva modelos, datos y `config.env`; con `--purge` borra todo).
Variables: `IA_DIR`/`IA_HOME`, `LLAMA_SERVER`, `EMBED_PORT`, `RERANK_PORT`, `HF_ENDPOINT`, `HF_TOKEN`.
Si falta `llama-server` o un modelo, rag-mcp sigue funcionando con palabras clave (BM25) y la web te lo muestra.

### Motor y modelos (`llama-server`)

`llama-server` se busca **en cada arranque** (KASAII borra la versión anterior del motor al actualizarlo, así que una
ruta guardada dejaría de existir). Orden: `LLAMA_SERVER` (si la pusiste tú y existe) → `KASAII_LLAMA_SERVER` (la que pasa
KASAII) → `MAPLE_ENGINE_DIR` → `bin_dir` de `IA_DIR/engine/current.json` → `IA_DIR/llama.cpp/build/bin` (y `bin`) → PATH.
Cada llama-server hijo (embeddings y reranker) elige un **puerto libre** al arrancar (prefiere `EMBED_PORT` / `RERANK_PORT`,
10008 / 10009) y escucha solo en 127.0.0.1; su URL real se guarda en memoria, no en `config.env`.

Mientras falte el motor o un modelo que `config.env` pide, el servidor: arranca igualmente; escribe
`"setup_url": "http://127.0.0.1:<web>/setup"` en `mcp.json` (KASAII muestra la pestaña con ⚙); y la web enseña la
«Configuración inicial» (motor encontrado o pista para instalarlo, botón «Descargar» con barra de progreso y reintento).
Cada 10 s vuelve a comprobarlo: cuando aparece el motor o termina la descarga, arranca el hijo y quita `setup_url` sin
reiniciar. Si no quieres búsqueda semántica, pon `RAG_EMBED_MODEL=none` en `config.env`. Los modelos se bajan de
`HF_ENDPOINT` (por defecto huggingface.co; `HF_TOKEN` opcional).

    ~/IA/MCP/rag/start-mcp-rag.sh                   # arranque a mano en primer plano (KASAII hace esto por ti)
    # OCR (opcional):
    sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-cat tesseract-ocr-eng

## Puerto y descubrimiento (`mcp.json`)

`~/IA/MCP/rag/mcp.json` es la **única fuente del puerto del MCP**: lo leen el servidor Python, los scripts de bash y
la GUI; nadie lo tiene escrito a mano. Mismo formato que el resto de servidores de `~/IA/MCP/`:

```json
{ "schema": 1, "name": "rag", "display_name": "RAG", "description": "…", "enabled": true,
  "transport": "streamable-http", "port": 10007, "path": "/mcp",
  "url": "http://127.0.0.1:10007/mcp", "auth": { "type": "none" } }
```

- **Editable**: `port` (1024-65535) y `enabled`. **Lo genera el instalador**: `url` (se recalcula siempre a partir de
  `port` y `path`) y `auth` (`none`: el RAG no tiene token). El host es **siempre `127.0.0.1`** y no va en el JSON.
- **Cambiar el puerto** = editar `port` y volver a ejecutar `./install.sh` (recalcula `url` y reinicia el servicio).
  El instalador **nunca pisa** lo que ya hay en el fichero (puerto, `enabled`, textos, campos propios); si está
  ilegible guarda una copia `mcp.json.bak` y lo regenera; si el puerto no es válido avisa y usa 10007.
- **Autodescubrimiento de puerto**: el servidor lee el puerto de `mcp.json` (por defecto **10007**) y lo **reserva
  antes de arrancar**. Si está ocupado busca el primero libre **a partir del 10008** (hasta 200 puertos), saltándose
  los de los modelos (10008/10009 y los configurados), el de la web y los que declaren otros servidores en
  `~/IA/MCP/*/mcp.json` aunque estén parados; entonces **reescribe `port` y `url` de `mcp.json`** (de forma atómica,
  conservando el resto de campos) y lo avisa en el log. Como el socket queda reservado hasta que uvicorn lo usa, no
  hay carreras. La interfaz web hace lo mismo con su puerto (solo en el log, no hay JSON).
  Quien consuma `mcp.json` (la GUI) debe **releerlo tras cada reinicio** del servicio: el puerto puede haber cambiado.
- Si el fichero falta o el valor no es válido usa 10007 y avisa por stderr.
  `RAG_PORT` y `RAG_HOST` **ya no se usan** (si están definidos se avisa). `RAG_PORT` solo sirve como valor inicial
  al crear un `mcp.json` nuevo. Ruta alternativa del descriptor: `RAG_MCP_JSON`.
- Desde bash, sin `jq`: `python3 -c 'import json,sys; p=int(json.load(open(sys.argv[1]))["port"]); assert 1024<=p<=65535; print(p)' ~/IA/MCP/rag/mcp.json`.
- **Contrato para la GUI**: buscar `~/IA/MCP/*/mcp.json`; ignorar los de `enabled: false` o `schema` desconocido;
  registrar el servidor con `url` y `transport`; si `auth.type` fuese `bearer`, leer el token de `token_file`;
  si no responde, marcarlo como no disponible y reintentar.
- Si copias el `mcp.json` de otro servidor, **cambia `name` y `port`** (cada servidor necesita un puerto distinto).
- El puerto de la **web** (10010+) y los de llama-server (10008/10009) no van aquí: están en `config.env`.

## Interfaz web

`http://127.0.0.1:10010/` (el instalador elige el primer puerto libre desde 10010 y lo guarda en `config.env`;
`--no-web` la desactiva). Va en el mismo proceso que el MCP, sin dependencias nuevas ni CDN.

- **Barra de progreso**: el documento en `processing` muestra una barra verde (se llena de derecha a izquierda) con la fase
  (leyendo, OCR, analizando, indexando, guardando) y un %. Los hitos entre fases son reales; dentro de cada fase el avance
  es una estimación que se acerca al final sin llegar nunca al 100 % hasta guardar, para que se vea que no se ha colgado.
- **Subir** PDF, TXT y MD (arrastrando o eligiendo ficheros; límite `RAG_WEB_MAX_MB`, 200 por defecto).
- **Fotos → PDF** (ver más abajo): sube fotos JPG/PNG, elígelas una a una y conviértelas en un único PDF con OCR.
- **Inbox**: cada fichero con su estado (`waiting`, `processing`, `retrying` si el servidor de embeddings no
  responde) y **Delete**. El que se está procesando no se puede borrar.
- **Processed**: documentos indexados (enlace al original) con **Delete**, que borra el fichero **y** su
  entrada del índice (la búsqueda deja de devolverlo) y la copia `.OCR.pdf` si la hay. Los ficheros sin entrada, como los duplicados, también se listan.
  Cada fila tiene **Re-procesar**: quita el documento del índice y devuelve el fichero a Inbox para procesarlo
  desde cero (el fichero espera oculto mientras se borra el índice, así no se confunde con un duplicado).
- **Re-procesar todo** (cabecera de Processed): lo mismo con todos los documentos y los ficheros sin índice
  (omite los `.duplicado-`). Útil tras cambiar de modelo de embeddings o de parámetros de troceado. Hasta que
  termine, las búsquedas devuelven resultados incompletos.
- **Resetear base de datos**: vacía el índice (documentos, fragmentos y vectores) **sin tocar los ficheros**, que
  quedan en Processed como «sin índice» y se pueden re-procesar. Exige escribir `RESETEAR` y no se puede hacer
  mientras se procesa un documento. Todas estas acciones muestran un aviso con sus consecuencias.
- **Failed**: ficheros con **Ver** log, **Reintentar** (devuelve el fichero a Inbox y borra su log) y **Delete**
  (fichero y log por separado).
- **Buscador**: preview de las primeras 28 palabras, página (PDF) o líneas (TXT/MD), **confianza por resultado**
  (high/medium/low; heurística, ver abajo) y, con **doble clic** (o Enter), abre el original: los PDF en la página
  del fragmento (`#page=N`, que respetan los visores de Chrome/Firefox/Edge de escritorio; muchos móviles lo
  ignoran) y los TXT/MD en un visor con el fragmento resaltado.

Seguridad: sin autenticación, solo loopback (`RAG_WEB_HOST`). Se rechazan Host ajenos (DNS rebinding) y, en
subir/borrar, orígenes distintos y peticiones sin la cabecera `X-RAG-UI`; solo se sirven ficheros de
inbox/processed/failed y los nombres se sanean. **No la expongas a la red sin añadir autenticación.**

### Incrustada en KASAII (panel 🧩 Servicios)

KASAII abre `web_url` (de `mcp.json`, siempre `http://127.0.0.1:<puerto>/`) en un iframe. Para ello:

- No se envía nunca `X-Frame-Options`; todas las respuestas llevan `Content-Security-Policy: frame-ancestors
  http://127.0.0.1:* http://localhost:* http://[::1]:*` (en `/view` se añade a la CSP que ya tenía). Otras webs no pueden incrustarla.
- La seguridad propia no cambia (Host, Origin y `X-RAG-UI`): la página conserva su origen dentro del iframe.
- `?embed=kasaii` oculta la cabecera y reduce márgenes. `?theme=dark|light` fija el tema (sin él, el del sistema).
- Cambio de tema en vivo: KASAII envía `postMessage({type:'kasaii:theme', theme:'dark'})`; solo se acepta de la página
  que incrusta (`window.parent`) y con origen loopback.
- Cada resultado de búsqueda muestra **Añadir al chat** (solo dentro de un iframe), que envía a `window.parent`
  `{type:'kasaii:add-to-chat', cite:'[RAG] fichero · p. 4' (≤300), text:'fragmento completo' (≤20 000)}`. `/api/search`
  devuelve ahora también `text`.

TXT y MD: se indexan por párrafos conservando la posición exacta de cada fragmento; en MD los encabezados `#`
definen la sección. Un TXT no tiene páginas: se usan bloques virtuales de 50 líneas y la web muestra las líneas.

## PDF escaneados: copia `.OCR.pdf`

Los PDF se procesan igual que siempre. Si un PDF es solo imagen (más del 30 % de páginas sin texto) se pasa por
`ocrmypdf` y, además de indexar el texto, **se conserva la copia con la capa de texto superpuesta** (imágenes
originales + texto seleccionable/buscable) en `processed/` con el nombre `<nombre>.OCR.pdf` (`factura.pdf` →
`factura.OCR.pdf`). En la web, esos documentos llevan la etiqueta **OCR** y un botón **Descargar OCR**
(`GET /files/<doc_id>/ocr`, como adjunto). **Al abrir el documento en una pestaña** (enlace de Processed o doble clic en el buscador) **se abre la versión OCR** con texto seleccionable, en la misma página; `?original=1` o el enlace «original» abren el PDF sin capa de texto, que queda intacto.
La copia está enlazada en la base de datos (`docs.ocr_name`): se borra con el documento, al re-procesar (se
regenera), al resetear la base y en `rag-mcp reindex`; no aparece como documento propio en Processed.
Un PDF que ya tiene texto no genera copia.

### Motores de OCR (intercambiables)

`RAG_OCR_ENGINE` = `auto` (por defecto) | `tesseract` | `rapidocr`. Chip **OCR: …** en la cabecera de la web.

| Motor | Qué usa | Pros / contras |
|---|---|---|
| `tesseract` | `ocrmypdf` + Tesseract | El mejor con tildes, ñ, ç. Necesita Tesseract instalado. |
| `rapidocr` | RapidOCR (`pip`, onnxruntime) | Sin programas externos: funciona en Windows/macOS/Linux recién instalado. Sus modelos de serie son chino/inglés: **pierde tildes y ñ** («año» → «ano»). |

`auto` usa Tesseract si está completo y, si no (o si `ocrmypdf` falla), RapidOCR. Para corregir RapidOCR puedes dar un
modelo de reconocimiento latino (`RAG_RAPIDOCR_REC=/ruta/modelo.onnx`, `RAG_RAPIDOCR_KEYS=/ruta/diccionario.txt`).
**Linux (`install.sh`)** instala con `apt` (pide sudo): `ocrmypdf tesseract-ocr tesseract-ocr-osd ghostscript` y
`tesseract-ocr-<idioma>` para `RAG_OCR_LANGS` (por defecto `spa+cat+eng`) **más el idioma del sistema** (`LANG`, p. ej. `fr_FR` →
`fra`). Si no tenías `RAG_OCR_LANGS` en `config.env`, lo escribe con esa lista; si lo tenías, no lo toca (solo avisa).
`--no-apt` lo omite. **macOS/Windows**: `brew install ocrmypdf tesseract tesseract-lang` /
`winget install UB-Mannheim.TesseractOCR`; sin ellos, RapidOCR (instalado con `install.py`).

## Fotos → un PDF

Sección **Fotos → PDF** de la web (o `PUT /api/photos?name=`): sube fotos JPG/PNG (p. ej. diez facturas), **elígelas
una a una** (el número de cada foto es su orden de página; «Seleccionar todas» / «Ninguna» también), pon un nombre
opcional y pulsa **Agrupar en PDF**. Tras un aviso de confirmación:

- Se crea **un único PDF** con una página por foto, en el orden elegido. **El propio PDF ya lleva el texto
  seleccionable** (se le aplica OCR al crearlo; tarda unos segundos por foto y el botón muestra «Creando PDF…»), así
  que al entrar en Inbox se indexa directamente y no hace falta copia `.OCR.pdf`. Si no hay ningún motor de OCR, queda
  solo con imágenes y la ingesta lo reintentará.
- **Recortar automáticamente** (casilla; se recuerda la elección): con OpenCV se detecta el documento en cada foto
  (papel sobre un fondo distinto), se quita el fondo y se endereza la perspectiva. Si no se detecta con seguridad —o la foto
  ya es un escaneo a página completa— la foto se usa entera, así que nunca se estropea. Funciona mejor con el papel bien
  contrastado con la mesa y las cuatro esquinas visibles. Necesita `opencv-python-headless` (viene en las dependencias).
- Se respeta la orientación EXIF de la cámara y los PNG con transparencia van sobre blanco.
- **Reducción**: si el lado mayor supera `RAG_PHOTO_MAX_PX` (3508 px = A4 a 300 ppp) la foto se reduce
  (una de 4K o más no mejora la impresión y solo engorda el PDF); si no, no se toca. Calidad JPEG:
  `RAG_PHOTO_QUALITY` (85). Cada página mide lo que la foto a 300 ppp.
- **Las fotos usadas se borran** en cuanto el PDF está creado; las no seleccionadas, o todas si no pulsas el botón, se quedan como están. Si algo falla antes,
  no se borra nada. Mientras esperan, viven en `~/IA/MCP/rag/photos/` (`RAG_PHOTOS`).
- Límites: 200 fotos por PDF; cada foto, `RAG_WEB_MAX_MB`. Se rechazan ficheros que no sean JPEG/PNG reales.

## Uso

    cp *.pdf ~/IA/MCP/rag/inbox/
    journalctl --user -u rag-mcp -f                 # (también rag-embed y rag-rerank)
    ~/IA/MCP/rag/rag-mcp status                     # estadísticas
    ~/IA/MCP/rag/rag-mcp eval casos.jsonl -k 5      # recall@k y calibración de la confianza
    ~/IA/MCP/rag/rag-mcp reindex --yes              # (con el servicio parado) reindexa desde processed/

### Consultar desde la consola

    R=~/IA/MCP/rag/rag-mcp
    $R search cómo inmovilizar una pierna            # 5 resultados, texto recortado
    $R search "soporte vital" -k 3 -a 1 --full       # más resultados, vecinos (±1) y texto completo
    $R search "overfitting" -l en -f ml_ --json      # filtros: idioma, nombre de archivo, doc_id; JSON para jq
    $R docs                                          # documentos indexados (idioma, páginas, temas)

`search` usa la misma lógica que el servidor MCP (palabras clave + semántica + reranker, confianza y avisos) y
necesita que `rag-embed`/`rag-rerank` estén activos (si no, cae a palabras clave y lo dice). Es seguro lanzarlo
con el servicio en marcha. Para llamarlo desde cualquier sitio: `ln -s ~/IA/MCP/rag/rag-mcp ~/.local/bin/rag-mcp`.

Sin el CLI, por HTTP (el servidor es sin estado: no hace falta `initialize`):

    curl -s http://127.0.0.1:10007/mcp -H 'Content-Type: application/json' \
         -H 'Accept: application/json, text/event-stream' \
         -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_knowledge","arguments":{"query":"inmovilizar pierna","top_k":3}}}' \
      | sed -n 's/^data: //p' | jq -r '.result.content[0].text | fromjson | .results[] | "\(.filename) p.\(.page): \(.text[0:200])"'

Puertos por defecto: 10007 MCP (definido en `mcp.json`) · 10008 embeddings · 10009 reranker · 10010+ interfaz web.
Cliente MCP: la `url` de `mcp.json` (por defecto `http://127.0.0.1:10007/mcp`) (Streamable HTTP, sin autenticación). Page Assist y otras
extensiones de navegador están permitidas por defecto; para otros orígenes, `RAG_ALLOWED_ORIGINS`.

## Herramientas MCP

| Herramienta | Qué hace |
|---|---|
| `get_knowledge_index(language?, limit?, offset?)` | Catálogo: doc_id, título, idiomas, páginas, temas y resumen |
| `search_knowledge(query, top_k?, language?, filename?, doc_id?, around?)` | Búsqueda híbrida ordenada (`rank`), con `match`, `semantic_similarity`, `rerank_relevance`, `confidence` y `aviso`; con `around` (0-3) añade fragmentos vecinos |
| `get_document_sections(document, page?, chunk_id?, around?)` | Esquema del documento, una página, o un fragmento con sus vecinos |
| `get_status()` | Documentos, cola de ingesta, PDFs fallidos, modo de búsqueda y estado del reranker (URL, o el motivo si está desactivado, p. ej. `cpu only - rerank disabled`) |

## Configuración

`~/IA/MCP/rag/config.env` (formato `CLAVE="valor"`, válido para bash y systemd). El bloque final «gestionado»
lo reescribe `install.sh` (rutas, puertos, qué servicios hay); lo de arriba es tuyo. Tras editar:
`systemctl --user restart rag-mcp`. Parámetros extra para los llama-server (GPU, etc.): `LLAMA_EXTRA_ARGS="-ngl 99"`
y `systemctl --user restart rag-embed rag-rerank`.

Variables nuevas: `RAG_PHOTO_MAX_PX` (3508), `RAG_PHOTO_QUALITY` (85), `RAG_PHOTOS` (carpeta de fotos pendientes),
`RAG_CONFIG` (ruta de otro `config.env`, o `--config` en la línea de comandos).

Los llama-server se lanzan con (ajústalos en `~/IA/scripts/` si tu build lo requiere):
- embeddings: `--embeddings --pooling cls -c 8192 -b 2048 -ub 2048 -np 4` (bge-m3 usa pooling CLS; `-ub` debe
  cubrir la entrada más larga o el servidor rechaza el texto);
- reranker: `--reranking -ngl 99 -c 4096 -b 2048 -ub 2048 -np 2` (`RERANK_NGL` en `config.env` cambia las capas en GPU;
  `0` = CPU, útil si la VRAM va justa con tu LLM).

## Tiempos límite (timeouts)

Todos en segundos, en `config.env` (reiniciar con `systemctl --user restart rag-mcp`):

| Variable | Defecto | Qué limita |
|---|---|---|
| `RAG_QUERY_TIMEOUT` | 30 | embedding de la consulta al **buscar**; si vence, se busca solo por palabras clave y se avisa |
| `RAG_RERANK_TIMEOUT` | 45 | reranker al **buscar**; si vence, se devuelve sin reordenar y se avisa |
| `RAG_EMBED_TIMEOUT` | 300 | embeddings al **indexar** (por lote de 16 fragmentos) |
| `RAG_SUMMARY_TIMEOUT` | 300 | resumen con LLM al indexar |
| `RAG_COPY_TIMEOUT` | 900 | espera a que un PDF grande termine de copiarse (si no, va a `failed/`) |
| `RAG_OCR_TIMEOUT` | 3600 | OCR por PDF |

Si el error lo ves en tu **cliente** (Page Assist, tu agente…) y no en rag-mcp, ese tiene su propio límite
de herramientas MCP: debe ser mayor que `RAG_QUERY_TIMEOUT + RAG_RERANK_TIMEOUT`. Los `warning` de la respuesta
indican qué componente venció (`ReadTimeout, límite 30s`). Si el reranker es lento (CPU), baja
`RAG_RERANK_POOL` (p. ej. 30) o usa GPU con `LLAMA_EXTRA_ARGS="-ngl 99"`.

## Notas de diseño

- **Búsqueda híbrida:** léxico con raíces (snowball es/ca/en/fr/pt/it/de; la consulta se trunca a 7 caracteres
  y se busca por prefijo: «inmovilizar» ≈ «inmovilice» ≈ «inmovilización») en escalones: todos los términos
  (peso 1.0) → todos menos uno (0.7) → alguno (`RAG_OR_WEIGHT`, 0.4) + semántica (1.0), fusionados con RRF.
  Las palabras interrogativas no cuentan como términos obligatorios. RRF solo ordena: no se devuelve un «score».
- **Reranker (cross-encoder):** reordena los `RAG_RERANK_POOL` (60) mejores candidatos; cada resultado lleva
  `rerank_score` (logit) y `rerank_relevance` (0-1). Si el servidor cae, la búsqueda sigue con un aviso.
- **Confianza (`confidence`: high/medium/low):** señales independientes sobre el mejor resultado (todos los
  términos o todos menos uno; coseno ≥ `RAG_LOW_SIMILARITY`; relevancia del reranker ≥ `RAG_RERANK_MIN`).
  «high» exige todas las disponibles (y al menos dos); «low» = menos de la mitad, y entonces el `warning` pide
  explícitamente no responder con ese contenido. Heurístico: `rag-mcp eval` imprime acierto@1 por nivel.
- **Errores de embeddings:** transitorios (servidor caído, 503 «cargando modelo», 404) → el PDF se queda en
  `inbox/` y se reintenta; permanentes (400/500, respuesta inválida) → `failed/` con su log.
- **Ingesta limpia:** se eliminan cabeceras/pies repetidos (≥30 % de páginas), números de página y créditos
  de imagen; los encabezados (por tamaño de fuente o negrita) cortan fragmentos y definen la sección, que
  persiste entre páginas. Se embebe «título — sección» + texto (`RAG_EMBED_CONTEXT=0` lo desactiva).
- **Contexto de dominio:** `RAG_EXTRA_INSTRUCTIONS` (o `_FILE`) se añade a las instrucciones del servidor MCP.
- **Resumen/temas:** por defecto extractivo; con `RAG_SUMMARY_URL` (endpoint `/v1/chat/completions` de tu LLM)
  se genera con el modelo.
- Los vectores se comparan con numpy en memoria: pensado para bibliotecas personales (decenas de miles de
  fragmentos). Si cambias de modelo de embeddings: parar el servicio, `rag-mcp reindex --yes` y arrancar.
- Ollama sigue siendo compatible si fijas `RAG_EMBED_URL=http://127.0.0.1:11434/api/embed`.
- El servidor MCP no tiene autenticación: mantenlo en `127.0.0.1`.

## Licencia

GNU Affero General Public License v3.0 o posterior (`AGPL-3.0-or-later`; texto en `LICENSE`). Es la licencia de PyMuPDF,
que rag-mcp usa dentro del mismo proceso. Si lo distribuyes o lo ofreces como servicio en red, debes dar el código fuente
(incluidos tus cambios) a quien lo use. KASAII solo lo lanza y habla con él por HTTP, así que no queda afectado.


## Huella del modelo de embeddings

El índice solo vale para el modelo que lo creó. Si el fichero `EMBED_GGUF` es local, el servidor calcula su tamaño y su
sha256 (una vez; se cachea por tamaño y fecha en la tabla `meta`) y los guarda como `embed_fp` la primera vez que se usa.
Los vectores de cada documento se guardan bajo `bge-m3@<12 primeros hex del sha256>` (`docs.embed_model`); un índice
antiguo con el nombre a secas se adopta con la huella del modelo que haya en ese momento.

- **Coincide:** funciona como siempre.
- **No coincide** (otro fichero en la misma ruta): `embedder.state() == "mismatch"`. El servidor no mezcla vectores:
  desactiva la búsqueda semántica (`warning` en las respuestas MCP y tarjeta en la web) y las palabras clave siguen. Los
  documentos nuevos esperan en `inbox/` hasta resolverlo.
- **Aceptar el modelo nuevo:** botón «Recalcular vectores con este modelo» (`POST /api/model/accept`): fija la nueva huella y
  recalcula los vectores desde el texto guardado (sin repetir el OCR), con progreso. Para volver al modelo anterior basta
  con poner su fichero y reiniciar.
- **Sin fichero local** (Ollama, URL externa): no hay huella y se usa solo el nombre del modelo, como antes.
- `get_status` y `/api/status` muestran `state`, la huella actual y la del índice.

El reranker no necesita huella: no guarda nada en el índice.

## Fragmentación de PDF (0.16)

- **Orden de lectura**: los bloques de cada página se ordenan con un corte XY recursivo (bandas horizontales, luego columnas de izquierda a derecha); el texto rotado (márgenes) se descarta. Las líneas consecutivas de una misma columna se unen en párrafos (importante para las capas de texto del OCR, que vienen línea a línea).
- **Cabeceras corrientes** (nombre repetido en la banda superior de ≥ la mitad de las páginas) se eliminan.
- **Secciones jerárquicas** «entrada › subsección»: entrada = encabezado grande (p. ej. «Mentha x piperita (Labiadas) — MENTA, MENTA PIPERITA»), subsección = encabezado menor o etiqueta en mayúsculas («EFECTOS PRINCIPALES»). La sección se antepone al texto que se vectoriza.
- **Fragmentos pequeños**: los de menos de `RAG_CHUNK_MIN_CHARS` (250) se unen al siguiente de la misma entrada.
- **Título**: se descartan los títulos de metadatos que son nombres de fichero de maquetación (`.indd`…), «Untitled», listas de especies pegadas o basura; se usa el nombre del fichero.
- **Respuestas**: cada resultado cortado a media frase lleva `truncated: true`; los resultados de menos de 150 caracteres incluyen el fragmento siguiente (`after`); repetir la misma consulta en 60 s añade un aviso (`warning`).
- Para aplicar la nueva fragmentación a PDF ya indexados: «Re-procesar» en la interfaz web.

## Transcripciones de vídeo (0.17)

Un `.md`/`.txt` que empieza con una cabecera `---` (la que escribe `mcp-youtube`) se indexa como transcripción:

```markdown
---
title: "Título del vídeo"
channel: "Canal"
playlist: "Lista"
published: 2017-01-19
duration: 00:01:45
video_url: "http://127.0.0.1:10005/video/ID.mp4"
source_url: "https://www.youtube.com/watch?v=ID"
language: en
---

# Título del vídeo

[00:00:11] primera frase…
[00:00:20] segunda frase…
```

- La cabecera no se indexa como texto (los desplazamientos del fichero no cambian, el visor sigue resaltando bien). `title` pasa a ser el título del documento y `language` orienta la detección de idioma.
- Cada fragmento guarda el segundo de su primera marca `[HH:MM:SS]` (o `[MM:SS]`); sin marca hereda la última del fragmento anterior.
- Los resultados traen `timestamp`, `open_url` (`video_url#t=SEGUNDOS`, abre el vídeo local en ese momento), `source_url` (`…&t=SEGUNDOSs`), `channel` y `playlist`; no llevan `page` ni `truncated` (los subtítulos automáticos no tienen puntuación).
- En la interfaz web el resultado se muestra como «▶ 00:12:30» y el clic abre el vídeo.
- Para que `open_url` exista hace falta `video_url` en la cabecera; sin él solo se usa `source_url`.
- Pestaña de KASAII: `display_name` por defecto = «DOC» (la instalación existente con el nombre largo se actualiza sola; un nombre personalizado se respeta).

## Selección múltiple (0.17.1)

En la lista de documentos procesados cada fila tiene una casilla (y la cabecera selecciona/deselecciona todo). Los botones «Re-procesar seleccionados (n)» y «Borrar seleccionados (n)» actúan en cadena, uno tras otro, con una ventana de confirmación que lista los nombres. La selección se conserva al refrescar la lista. Los que no tienen fichero no se re-procesan (se omiten y se avisa).

## Visor de Markdown (0.18)

Al abrir un resultado `.md` (doble clic o Intro en la búsqueda) se muestra interpretado con `rag_mcp/mdview.py` (sin dependencias, todo se escapa, solo enlaces http/https/mailto, sin imágenes ni scripts) y el/los bloques del fragmento encontrado resaltados. `?raw=1` (enlace «ver texto plano») muestra el fichero tal cual. Los `.txt` siguen siendo texto plano. Guía para autores: [crear-md.md](crear-md.md).

## Páginas de un sitio espejo (0.18.1)

Cabecera con `page_url` (solo `http://127.0.0.1:` o `http://localhost:`): `open_url` del resultado = `page_url`, más `source_url` y `site`; en la web, el doble clic abre la copia local y el enlace «ver en DOC» abre la vista propia con el fragmento resaltado. `page_url` tiene prioridad sobre `video_url` (sin marcas de tiempo). `video_url` también debe ser local. Claves nuevas de cabecera: `page_url, site, type, wp_id, home_url, modified`.

## Carpetas en la lista de procesados (0.18.2)

Los documentos cuyo nombre empieza igual hasta « - » (p. ej. `cb27.com - Página (123).md`) se agrupan en una «carpeta» plegada con su recuento, páginas y fragmentos. La casilla de la carpeta (tri-estado) marca o desmarca todos sus documentos; con la flecha ▸/▾ se despliegan. Una carpeta necesita al menos 2 documentos. «Re-procesar seleccionados» y «Borrar seleccionados» actúan sobre todos los marcados (también los plegados). El estado abierto/cerrado y la selección se conservan al refrescar.

## Corte de confianza en search_knowledge (0.19)

`search_knowledge` acepta `min_confidence`: `low` | `medium` (alias `mid`) | `high`. Por defecto `medium` (`RAG_MIN_CONFIDENCE` en `config.env`). Cada pasaje se puntúa con las mismas señales que la confianza global (términos, similitud semántica y, si hay reranker, su relevancia) y los que no llegan al nivel pedido **se descartan antes del recorte a `top_k`**, así que `top_k` se llena solo con lo que pasa. Reglas: `low` < la mitad de las señales; `medium` = al menos la mitad; `high` = todas, con un mínimo de dos señales.

- Sin embeddings ni reranker solo hay la señal de términos: `medium` sigue funcionando (descarta lo que solo contiene alguno de los términos) y `high` nunca se alcanza.
- La respuesta incluye `min_confidence` y, si se ha descartado algo, `discarded`. Si no queda nada, el `warning` explica que se repita con `min_confidence='low'` y no da el «no consta» habitual.
- La interfaz web, la CLI y `rag-mcp eval` no filtran (`low`).
- Limitación: un pasaje correcto que no repite las palabras de la consulta (p. ej. la sección «Usos» de una ficha) puede quedar en `medium` o `low`; por eso `high` solo conviene en preguntas de precisión.

## Alemán y «usar como fuente» (0.20)

- **Alemán (`de`)**: el catálogo `locales/de.json` (315 claves, comprobado por `scripts/check_i18n.py`) cubre la interfaz web, el CLI y los mensajes del instalador; `kasaii.json` y `mcp.json` llevan también `de`, y hay `README.de.md`. `install.ps1` usa su propia tabla ASCII (es/en/fr/it/de). El resto de idiomas (sueco, portugués…) sigue cayendo a inglés. Lo que lee el modelo (herramientas MCP) sigue en inglés.
- **«usar como fuente»**: en cada resultado de la búsqueda (solo dentro de KASAII) un botón envía al chat una instrucción corta, p. ej. `Usa «Botiquín.pdf» (doc_id …), página 77: llama a get_document_sections(document="…", page=77) y responde solo con lo que diga ese texto.` Para los `.md`/`.txt` y las transcripciones usa `chunk_id=…, around=2`. La instrucción sale en el idioma de la interfaz; el botón «Añadir al chat» (texto completo del fragmento) sigue disponible.
- Los `mcp.json` ya existentes con las tablas por defecto sin alemán se amplían solos con `de`; si el usuario las modificó, se respetan.
