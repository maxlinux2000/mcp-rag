# rag-mcp — servidor MCP RAG local y multiidioma para PDFs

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
├── MCP/rag/                   ← código + venv + config.env + inbox/ processed/ failed/ db/
└── scripts/                   ← rag-embed-server.sh y rag-rerank-server.sh (lanzadores de llama-server)
```

## Instalación (Debian 12 / 13)

    sudo apt install python3 python3-venv curl      # si no los tienes
    ./install.sh

`install.sh`:
- crea el venv e instala el código en `~/IA/MCP/rag/` (necesita acceso a PyPI);
- **descarga los modelos** desde Hugging Face a `~/IA/Modelos/bge-m3/` y, si procede, `~/IA/Modelos/bge-reranker-v2-m3/`
  (si ya los tenías en `~/IA/<modelo>/`, los mueve en lugar de descargarlos de nuevo)
  (~640 MB cada uno; con fuente alternativa para el reranker; valida que el fichero sea un GGUF);
- **decide solo si activar el reranker**: en CPU un cross-encoder sobre ~60 fragmentos añade segundos por búsqueda,
  así que solo se activa si `llama-server --list-devices` ve una GPU dedicada con ≥ 1536 MiB libres
  (`RERANK_MIN_VRAM_MIB`). Se descartan renderizadores por software (llvmpipe), iGPUs habituales y aceleradores
  BLAS/AMX; con llama.cpp antiguo (sin `--list-devices`) se exige backend de GPU compilado y hardware presente.
  Si se desactiva, no descarga su modelo ni crea su servicio (y elimina el de una instalación previa);
- localiza `llama-server` (`~/IA/llama.cpp/build/bin/`, o `LLAMA_SERVER=/ruta`), genera los lanzadores en
  `~/IA/scripts/` y crea **tres servicios systemd de usuario**: `rag-embed` (puerto 10008), `rag-rerank`
  (10009) y `rag-mcp` (10007);
- es idempotente: puedes reejecutarlo (p. ej. después de compilar llama.cpp) y reconfigura lo que falte.

Opciones: `--no-models`, `--no-service`, `--with-reranker` / `--no-reranker` (fuerzan la decisión), `--uninstall`
(conserva modelos, datos y `config.env`).
Variables: `IA_HOME`, `LLAMA_SERVER`, `EMBED_PORT`, `RERANK_PORT`, `HF_ENDPOINT`, `HF_TOKEN`.
Si falta `llama-server` o un modelo, rag-mcp se configura en modo solo-palabras-clave (BM25) y te lo avisa.

    sudo loginctl enable-linger "$USER"             # opcional: arrancar en el boot sin sesión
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
- El servidor lee el puerto **al arrancar**; si el fichero falta o el valor no es válido usa 10007 y avisa por stderr.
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

- **Subir** PDF, TXT y MD (arrastrando o eligiendo ficheros; límite `RAG_WEB_MAX_MB`, 200 por defecto).
- **Inbox**: cada fichero con su estado (`waiting`, `processing`, `retrying` si el servidor de embeddings no
  responde) y **Delete**. El que se está procesando no se puede borrar.
- **Processed**: documentos indexados (enlace al original) con **Delete**, que borra el fichero **y** su
  entrada del índice (la búsqueda deja de devolverlo). Los ficheros sin entrada, como los duplicados, también se listan.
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
  (alta/media/baja; heurística, ver abajo) y, con **doble clic** (o Enter), abre el original: los PDF en la página
  del fragmento (`#page=N`, que respetan los visores de Chrome/Firefox/Edge de escritorio; muchos móviles lo
  ignoran) y los TXT/MD en un visor con el fragmento resaltado.

Seguridad: sin autenticación, solo loopback (`RAG_WEB_HOST`). Se rechazan Host ajenos (DNS rebinding) y, en
subir/borrar, orígenes distintos y peticiones sin la cabecera `X-RAG-UI`; solo se sirven ficheros de
inbox/processed/failed y los nombres se sanean. **No la expongas a la red sin añadir autenticación.**

TXT y MD: se indexan por párrafos conservando la posición exacta de cada fragmento; en MD los encabezados `#`
definen la sección. Un TXT no tiene páginas: se usan bloques virtuales de 50 líneas y la web muestra las líneas.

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
de herramientas MCP: debe ser mayor que `RAG_QUERY_TIMEOUT + RAG_RERANK_TIMEOUT`. Los avisos de la respuesta
indican qué componente venció (`ReadTimeout, límite 30s`). Si el reranker es lento (CPU), baja
`RAG_RERANK_POOL` (p. ej. 30) o usa GPU con `LLAMA_EXTRA_ARGS="-ngl 99"`.

## Notas de diseño

- **Búsqueda híbrida:** léxico con raíces (snowball es/ca/en/fr/pt/it/de; la consulta se trunca a 7 caracteres
  y se busca por prefijo: «inmovilizar» ≈ «inmovilice» ≈ «inmovilización») en escalones: todos los términos
  (peso 1.0) → todos menos uno (0.7) → alguno (`RAG_OR_WEIGHT`, 0.4) + semántica (1.0), fusionados con RRF.
  Las palabras interrogativas no cuentan como términos obligatorios. RRF solo ordena: no se devuelve un «score».
- **Reranker (cross-encoder):** reordena los `RAG_RERANK_POOL` (60) mejores candidatos; cada resultado lleva
  `rerank_score` (logit) y `rerank_relevance` (0-1). Si el servidor cae, la búsqueda sigue con un aviso.
- **Confianza (`confidence`: alta/media/baja):** señales independientes sobre el mejor resultado (todos los
  términos o todos menos uno; coseno ≥ `RAG_LOW_SIMILARITY`; relevancia del reranker ≥ `RAG_RERANK_MIN`).
  «Alta» exige todas las disponibles (y al menos dos); «baja» = menos de la mitad, y entonces el `aviso` pide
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
