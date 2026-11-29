#!/usr/bin/env bash
# Instala rag-mcp en ~/.local y crea un servicio systemd de usuario.
# Probado en Debian 12 (Python 3.11) y Debian 13 (Python 3.13).
#
# Uso:  ./install.sh [--no-service] [--uninstall] [--help]
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONF_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
APP_DIR="$DATA_HOME/rag-mcp"
VENV_DIR="$APP_DIR/venv"
BIN_DIR="$HOME/.local/bin"
CONF_DIR="$CONF_HOME/rag-mcp"
CONF_FILE="$CONF_DIR/config.env"
UNIT_DIR="$CONF_HOME/systemd/user"
UNIT_FILE="$UNIT_DIR/rag-mcp.service"
PORT=10007
#"
WITH_SERVICE=1
UNINSTALL=0

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mxx\033[0m  %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<EOF
Uso: $0 [opciones]
  --no-service   instala el código pero no crea/activa el servicio systemd
  --uninstall    desinstala (conserva tus datos y tu configuración)
  --help         muestra esta ayuda
EOF
}

for arg in "$@"; do
    case "$arg" in
        --no-service) WITH_SERVICE=0 ;;
        --uninstall)  UNINSTALL=1 ;;
        -h|--help)    usage; exit 0 ;;
        *) usage; die "opción desconocida: $arg" ;;
    esac
done

have_user_systemd() {
    command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}

# ---------------------------------------------------------------- desinstalar
if [[ $UNINSTALL -eq 1 ]]; then
    info "Desinstalando rag-mcp…"
    if have_user_systemd; then
        systemctl --user disable --now rag-mcp.service 2>/dev/null || true
    fi
    rm -f "$UNIT_FILE" "$BIN_DIR/rag-mcp"
    have_user_systemd && systemctl --user daemon-reload || true
    rm -rf "$VENV_DIR"
    info "Listo. Se conservan tus datos en $APP_DIR y la configuración en $CONF_DIR"
    exit 0
fi

# ------------------------------------------------------------- comprobaciones
[[ $EUID -ne 0 ]] || die "No ejecutes este script como root: instala en tu \$HOME."

if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    info "Sistema: ${PRETTY_NAME:-desconocido}"
    if [[ "${ID:-}" == "debian" && "${VERSION_ID:-0}" -lt 12 ]]; then
        warn "Pensado para Debian 12/13; en ${PRETTY_NAME} puede que Python sea demasiado antiguo."
    fi
fi

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || die "Falta python3. Instálalo con: sudo apt install python3 python3-venv"
"$PYTHON" - <<'EOF' || die "Se necesita Python >= 3.10"
import sys
sys.exit(0 if sys.version_info >= (3, 10) else 1)
EOF
info "Python: $("$PYTHON" --version)"

if ! "$PYTHON" -c 'import venv, ensurepip' >/dev/null 2>&1; then
    die "Falta el módulo venv. Instálalo con: sudo apt install python3-venv"
fi

# ------------------------------------------------------------------ instalar
info "Creando entorno virtual en $VENV_DIR"
mkdir -p "$APP_DIR" "$BIN_DIR" "$CONF_DIR"
if [[ -d "$VENV_DIR" && ! -x "$VENV_DIR/bin/python" ]]; then
    rm -rf "$VENV_DIR"   # venv roto (p. ej. tras actualizar Python del sistema)
fi
"$PYTHON" -m venv "$VENV_DIR"

info "Instalando dependencias y código (necesita acceso a PyPI)"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip

# Copia limpia del código para no ensuciar el directorio de origen con build/
BUILD_TMP="$(mktemp -d)"
trap 'rm -rf "$BUILD_TMP"' EXIT
cp -r "$SRC_DIR/pyproject.toml" "$SRC_DIR/rag_mcp" "$BUILD_TMP/"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade "$BUILD_TMP"
"$VENV_DIR/bin/python" -m pip install --quiet --force-reinstall --no-deps "$BUILD_TMP"

ln -sf "$VENV_DIR/bin/rag-mcp" "$BIN_DIR/rag-mcp"
info "Comando instalado: $BIN_DIR/rag-mcp"

# Directorios de datos
mkdir -p "$APP_DIR/inbox" "$APP_DIR/processed" "$APP_DIR/failed" "$APP_DIR/db"

ln -s "$APP_DIR/inbox" "$SRC_DIR/inbox"
ln -s "$APP_DIR/processed" "$SRC_DIR/processed"
ln -s "$APP_DIR/failed" "$SRC_DIR/failed"
ln -s "$APP_DIR/db" "$SRC_DIR/db"

# ------------------------------------------------------------- configuración
if [[ ! -f "$CONF_FILE" ]]; then
    cat > "$CONF_FILE" <<EOF
# Configuración de rag-mcp (cargada por el servicio systemd).
# Tras editar:  systemctl --user restart rag-mcp

# --- Servidor MCP: http://127.0.0.1:${PORT}/mcp ---
# No tiene autenticación: déjalo en loopback.
#RAG_HOST=127.0.0.1
#RAG_PORT=${PORT}
# Orígenes web extra permitidos (separados por comas; "*" = todos). Las extensiones de
# navegador (Page Assist, etc.) y localhost ya están permitidos por defecto.
#RAG_ALLOWED_ORIGINS=https://mi-app.local:3000

# --- Carpetas (por defecto bajo ${APP_DIR}) ---
#RAG_HOME=${APP_DIR}
#RAG_INBOX=${APP_DIR}/inbox
#RAG_PROCESSED=${APP_DIR}/processed
#RAG_FAILED=${APP_DIR}/failed

# --- Embeddings (Ollama). Vacío o "none" = solo búsqueda por palabras clave ---
#RAG_OLLAMA_URL=http://127.0.0.1:11434
#RAG_EMBED_MODEL=bge-m3
# Para multilingual-e5 hacen falta prefijos:
#RAG_EMBED_DOC_PREFIX=passage:
#RAG_EMBED_QUERY_PREFIX=query:

# --- Resumen/temas con un LLM local (opcional; si no, resumen extractivo) ---
#RAG_SUMMARY_MODEL=qwen2.5:7b

# --- Embeddings: antepone «título — sección» al texto que se embebe (1/0) ---
#RAG_EMBED_CONTEXT=1

# --- Calidad de búsqueda (heurísticos: ajústalos con `rag-mcp eval`) ---
#RAG_MIN_SIMILARITY=0.35   # descarta resultados parciales/semánticos por debajo de este coseno
#RAG_LOW_SIMILARITY=0.55   # si la mejor similitud es menor, la respuesta lleva un aviso
#RAG_OR_WEIGHT=0.4         # peso de «alguno de los términos» frente a «todos» en la fusión

# --- Reranker opcional (cross-encoder; endpoint estilo Jina/Cohere/llama.cpp) ---
# p. ej. llama-server --reranking -m bge-reranker-v2-m3-Q8_0.gguf --port 8081
#RAG_RERANK_URL=http://127.0.0.1:8081/v1/rerank
#RAG_RERANK_MODEL=bge-reranker-v2-m3

# --- Chunking ---
#RAG_CHUNK_CHARS=1100
#RAG_CHUNK_MAX_CHARS=1800

# --- OCR para PDFs escaneados (requiere ocrmypdf + tesseract) ---
#RAG_OCR=1
#RAG_OCR_LANGS=spa+cat+eng
EOF
    info "Configuración creada: $CONF_FILE"
else
    info "Configuración existente conservada: $CONF_FILE"
fi

# ----------------------------------------------------------- servicio systemd
if [[ $WITH_SERVICE -eq 1 ]]; then
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_FILE" <<'EOF'
[Unit]
Description=RAG MCP Server (HTTP streaming, multiidioma)
After=network.target

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-%h/.config/rag-mcp/config.env
ExecStart=%h/.local/bin/rag-mcp serve
Restart=on-failure
RestartSec=5
Nice=5
TimeoutStopSec=20

[Install]
WantedBy=default.target
EOF
    info "Unidad creada: $UNIT_FILE"

    if have_user_systemd; then
        systemctl --user daemon-reload
        systemctl --user enable rag-mcp.service >/dev/null 2>&1
        systemctl --user restart rag-mcp.service
        sleep 2
        if systemctl --user is-active --quiet rag-mcp.service; then
            info "Servicio activo."
        else
            warn "El servicio no arrancó. Mira: journalctl --user -u rag-mcp -e"
        fi
        if command -v loginctl >/dev/null 2>&1 \
           && [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" != "yes" ]]; then
            warn "Para que arranque en el boot sin iniciar sesión:  sudo loginctl enable-linger $USER"
        fi
    else
        warn "No hay systemd de usuario accesible en esta sesión."
        warn "Activa el servicio luego con:"
        warn "  systemctl --user daemon-reload && systemctl --user enable --now rag-mcp"
    fi
fi

# ------------------------------------------------------- avisos de opcionales
echo
if ! command -v ollama >/dev/null 2>&1; then
    warn "No encuentro 'ollama'. Sin él solo funcionará la búsqueda por palabras clave."
    warn "Instálalo desde https://ollama.com y luego:  ollama pull bge-m3"
else
    info "Ollama detectado. Si aún no lo tienes:  ollama pull bge-m3"
fi
if ! command -v ocrmypdf >/dev/null 2>&1; then
    warn "OCR no disponible (PDFs escaneados). Opcional:"
    warn "  sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-cat tesseract-ocr-eng"
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) warn "$BIN_DIR no está en tu PATH (el servicio no lo necesita; solo el comando 'rag-mcp' manual)." ;;
esac

cat <<EOF

Instalación completada
  MCP:      http://127.0.0.1:${PORT}/mcp
  Inbox:    $APP_DIR/inbox      (copia aquí tus PDFs)
  Config:   $CONF_FILE
  Logs:     journalctl --user -u rag-mcp -f
  Estado:   rag-mcp status
EOF
