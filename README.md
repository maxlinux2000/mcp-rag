# rag-mcp — servidor MCP RAG local y multiidioma para PDFs

Un único servicio (Python) que:

1. **Vigila `inbox/`** (watchdog + reescaneo periódico), espera a que el PDF termine de copiarse,
   extrae texto con PyMuPDF (OCR con `ocrmypdf` si está escaneado), trocea por párrafos
   (un fragmento nunca cruza de página), detecta el idioma por fragmento, genera embeddings con
   Ollama (`bge-m3` por defecto) y los indexa en SQLite (FTS5/BM25 + vectores).
2. Mueve el PDF a `processed/` (o a `failed/` con un `.log`). El `doc_id` es un hash del contenido,
   así que un duplicado se detecta y no se reindexa.
3. Expone un **servidor MCP por HTTP streaming** en `http://127.0.0.1:10007/mcp`.

## Instalación (Debian 12 / 13)

    sudo apt install python3 python3-venv            # si no los tienes
    ./install.sh                                     # instala en ~/.local y activa el servicio de usuario
    sudo loginctl enable-linger "$USER"              # opcional: arrancar en el boot sin sesión
    ollama pull bge-m3                               # embeddings multilingües
    # OCR (opcional):
    sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-cat tesseract-ocr-eng

Opciones: `./install.sh --no-service`, `./install.sh --uninstall` (conserva datos y configuración).

Rutas: código en `~/.local/share/rag-mcp/venv`, comando `~/.local/bin/rag-mcp`,
datos en `~/.local/share/rag-mcp/{inbox,processed,failed,db}`,
configuración en `~/.config/rag-mcp/config.env`, unidad en `~/.config/systemd/user/rag-mcp.service`.

## Uso

    cp *.pdf ~/.local/share/rag-mcp/inbox/
    journalctl --user -u rag-mcp -f
    rag-mcp status

Cliente MCP: URL `http://127.0.0.1:10007/mcp` (transporte *streamable HTTP*, sin autenticación).

## Herramientas MCP

| Herramienta | Qué hace |
|---|---|
| `get_knowledge_index(language?, limit?, offset?)` | Catálogo: doc_id, título, idiomas, páginas, temas y resumen |
| `search_knowledge(query, top_k?, language?, filename?, doc_id?, around?)` | Búsqueda híbrida; resultados ya ordenados (`rank`), con archivo, página, sección, idioma, `semantic_similarity` (coseno real) y, con `around` (0-3), los fragmentos vecinos `before`/`after` |
| `get_document_sections(document, page?, chunk_id?, around?)` | Esquema del documento, una página, o un fragmento con sus vecinos |
| `get_status()` | Documentos, cola de ingesta, PDFs fallidos, modo de búsqueda |

## Configuración (`config.env`, variables `RAG_*`)

Ver el propio fichero generado. Destacan `RAG_EMBED_MODEL` (vacío/`none` = solo BM25),
`RAG_SUMMARY_MODEL` (LLM de Ollama para resumen/temas; si no, resumen extractivo y temas del
índice del PDF), `RAG_OCR_LANGS`, `RAG_PORT`.
Con `multilingual-e5` pon `RAG_EMBED_DOC_PREFIX=passage:` y `RAG_EMBED_QUERY_PREFIX=query:`
(incluye el espacio final si tu modelo lo necesita).

## Notas de diseño

- **Búsqueda:** el ranking por palabras clave pone primero los fragmentos que contienen *todos* los términos
  con contenido (AND) y después los que contienen alguno (OR). Se fusiona con el ranking semántico mediante
  RRF. No se devuelve un «score» normalizado porque RRF solo ordena y daría falsa sensación de certeza:
  se devuelven `rank`, `keyword_rank`, `semantic_rank` y el coseno real.
- **Embeddings con contexto:** al indexar se embebe «título — sección» + texto (el texto guardado y
  devuelto es el limpio). Se desactiva con `RAG_EMBED_CONTEXT=0`. Los PDFs ya indexados no lo tienen:
  para aplicarlo, `systemctl --user stop rag-mcp && rag-mcp reindex --yes` y arrancar de nuevo.
- **Léxico con raíces:** FTS5 indexa raíces (snowball es/ca/en/fr/pt/it/de según el idioma del fragmento) y la
  consulta se expande a las raíces es/ca/en, truncadas a 7 caracteres y por prefijo: «inmovilizar»,
  «inmovilice» e «inmovilización» coinciden. Las bases creadas con versiones anteriores se migran solas.
- **Fusión ponderada:** «todos los términos» (peso 1) + «alguno» (peso 0.4, `RAG_OR_WEIGHT`) + semántica (1).
  Las palabras interrogativas (cómo, qué, what, com…) no cuentan como términos obligatorios.
- **Umbral y avisos:** se descartan resultados parciales con coseno < `RAG_MIN_SIMILARITY` (si queda alguno);
  la respuesta incluye `match`, `max_similarity` y un `aviso` cuando la similitud es baja o ningún
  fragmento contiene todos los términos. Los umbrales son heurísticos (dependen del modelo): ajústalos con `eval`.
- **Reranker opcional:** `RAG_RERANK_URL` apunta a cualquier servidor con endpoint `/rerank` (p. ej.
  `llama-server --reranking` con `bge-reranker-v2-m3`). Reordena los ~30 mejores candidatos; si cae, la
  búsqueda sigue con un aviso. No añade dependencias Python.
- **Ingesta limpia:** se eliminan cabeceras/pies repetidos (≥30 % de páginas), números de página y créditos de
  imagen (texto corto junto a una imagen). Los encabezados se detectan por tamaño de fuente (o negrita) y
  los fragmentos se cortan en ellos; la sección es el último encabezado visto (persiste entre páginas), con
  el índice del PDF solo como respaldo. Para aplicarlo a PDFs ya indexados: `rag-mcp reindex --yes`.
- **Evaluación:** `rag-mcp eval casos.jsonl -k 5` mide recall@1, recall@k y MRR. Cada línea:
  `{"query": "...", "filename": "sub", "pages": [3, 4], "contains": "texto"}` (basta con una expectativa).
  Mide antes y después de cambiar umbrales, modelos o chunking.
- Si Ollama no responde, el PDF **no** se marca como fallido: se queda en `inbox/` y se reintenta.
- Si cambias de modelo de embeddings: `systemctl --user stop rag-mcp && rag-mcp reindex --yes`
  y vuelve a arrancar. Los documentos con otro modelo siguen siendo buscables por BM25.
- Los vectores se comparan con numpy en memoria: pensado para bibliotecas personales
  (decenas de miles de fragmentos). Para cientos de miles, migrar a LanceDB/Qdrant.
- El servidor no tiene autenticación: mantenlo en `127.0.0.1`.
- Clientes de navegador (Page Assist, etc.): se aceptan por defecto los orígenes de extensiones
  (`chrome-extension://`, `moz-extension://`) y `localhost`, con CORS/preflight. Una web cualquiera
  (`https://…`) recibe 403. Para permitir otra, `RAG_ALLOWED_ORIGINS=https://mi-app:3000` en `config.env`.
  No hace falta HTTPS: `http://127.0.0.1:10007/mcp` es un endpoint Streamable HTTP válido.
