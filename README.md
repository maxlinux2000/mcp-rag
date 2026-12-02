# rag-mcp — servidor MCP RAG local y multiidioma para PDFs

Un único servicio Python que:

1. **Vigila `inbox/`**, espera a que el PDF termine de copiarse, extrae el texto (OCR con `ocrmypdf` si está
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

Cliente MCP: `http://127.0.0.1:10007/mcp` (Streamable HTTP, sin autenticación). Page Assist y otras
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
