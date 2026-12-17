# Componentes de terceros

El repositorio **no incluye** código, binarios ni datos de otros: todo lo siguiente se descarga al instalar o al hacer la
configuración inicial, desde su origen oficial. Todo es compatible con la AGPL-3.0-or-later de este proyecto.

## Dependencias de Python (se instalan con `pip` en el `.venv`)

| Paquete | Licencia | Origen |
| --- | --- | --- |
| mcp (con uvicorn, starlette, pydantic…) | MIT / BSD-3-Clause | https://pypi.org/project/mcp/ |
| watchdog | Apache-2.0 | https://pypi.org/project/watchdog/ |
| **PyMuPDF** | **AGPL-3.0** (o licencia comercial de Artifex) | https://pypi.org/project/PyMuPDF/ |
| numpy | BSD-3-Clause | https://pypi.org/project/numpy/ |
| snowballstemmer | BSD-3-Clause | https://pypi.org/project/snowballstemmer/ |
| Pillow | MIT-CMU (HPND) | https://pypi.org/project/pillow/ |
| opencv-python-headless | Apache-2.0 (las ruedas traen FFmpeg bajo LGPL-2.1) | https://pypi.org/project/opencv-python-headless/ |
| httpx | BSD-3-Clause | https://pypi.org/project/httpx/ |
| ocrmypdf (opcional, extra `ocr`) | MPL-2.0 | https://pypi.org/project/ocrmypdf/ |
| rapidocr-onnxruntime (opcional, extra `pyocr`) | Apache-2.0 (onnxruntime: MIT) | https://pypi.org/project/rapidocr-onnxruntime/ |

PyMuPDF es la razón de que este proyecto se publique bajo AGPL-3.0-or-later.

## Programas externos (los instala el usuario o KASAII; no se redistribuyen)

| Programa | Licencia | Origen |
| --- | --- | --- |
| llama.cpp (`llama-server`) | MIT | https://github.com/ggml-org/llama.cpp (lo trae el motor de KASAII) |
| Tesseract OCR (opcional) | Apache-2.0 | https://github.com/tesseract-ocr/tesseract |
| Ghostscript (opcional, lo usa ocrmypdf) | AGPL-3.0 | https://ghostscript.com/ |

## Datos que se descargan en la configuración inicial

| Modelo | Licencia | Origen |
| --- | --- | --- |
| bge-m3 (GGUF Q8_0) | MIT (BAAI) | https://huggingface.co/BAAI/bge-m3 · conversión: https://huggingface.co/gpustack/bge-m3-GGUF |
| bge-reranker-v2-m3 (GGUF Q8_0, opcional) | Apache-2.0 (BAAI) | https://huggingface.co/BAAI/bge-reranker-v2-m3 · conversión: https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF |
| Datos de idioma de Tesseract (*tessdata_fast*, solo Windows) | Apache-2.0 | https://github.com/tesseract-ocr/tessdata_fast |

La página de configuración inicial muestra la licencia de los modelos.

## Material propio

El icono (`assets/icon.svg`, `assets/icon.png`), las capturas (`assets/screens/`, con documentos de ejemplo escritos para
este proyecto) y los textos de `rag_mcp/locales/` son originales y van bajo la misma licencia que el código.
