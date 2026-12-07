#!/usr/bin/env bash
# Instala rag-mcp dentro de ~/IA, descarga los modelos (embeddings + reranker) y crea los
# servicios systemd de usuario. Probado en Debian 12 (Python 3.11) y Debian 13 (Python 3.13).
#
#   ~/IA/
#   ├── llama.cpp/                      (ya compilado por ti; se usa llama-server)
#   ├── Modelos/
#   │   ├── bge-m3/                     ← modelo de embeddings (.gguf)
#   │   └── bge-reranker-v2-m3/         ← modelo de reranking (.gguf)
#   ├── MCP/rag/                        ← código + venv + config.env + inbox/processed/failed/db
#   └── scripts/                        ← lanzadores de llama-server (embeddings y reranker)
#
# Uso:  ./install.sh [--no-models] [--no-service] [--with-reranker | --no-reranker] [--no-web] [--uninstall] [--help]
# El reranker se activa solo si se detecta una GPU utilizable (en CPU penaliza más de lo que aporta).
# Variables opcionales: IA_HOME, LLAMA_SERVER, EMBED_PORT, RERANK_PORT, HF_ENDPOINT, HF_TOKEN
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

IA_HOME="${IA_HOME:-$HOME/IA}"
MCP_DIR="$IA_HOME/MCP/rag"
VENV_DIR="$MCP_DIR/venv"
CONF_FILE="$MCP_DIR/config.env"
WRAPPER="$MCP_DIR/rag-mcp"
SCRIPTS_DIR="$IA_HOME/scripts"
LLAMA_DIR="$IA_HOME/llama.cpp"

MODELS_DIR="$IA_HOME/Modelos"
EMBED_DIR="$MODELS_DIR/bge-m3"
EMBED_FILE="bge-m3-Q8_0.gguf"
RERANK_DIR="$MODELS_DIR/bge-reranker-v2-m3"
RERANK_FILE="bge-reranker-v2-m3-Q8_0.gguf"

# Puerto del MCP: su única fuente es mcp.json (se lee más abajo). RAG_PORT solo sirve como valor inicial
# al crear un mcp.json nuevo; si el fichero ya existe se respeta lo que tenga.
DEFAULT_MCP_PORT="${RAG_PORT:-10007}"
MCP_JSON="$MCP_DIR/mcp.json"
PORT="$DEFAULT_MCP_PORT"
EMBED_PORT="${EMBED_PORT:-10008}"
RERANK_PORT="${RERANK_PORT:-10009}"

HF_ENDPOINT="${HF_ENDPOINT:-https://huggingface.co}"
# "repo|fichero" (se prueban en orden hasta que uno descargue un GGUF válido)
EMBED_SOURCES=("gpustack/bge-m3-GGUF|bge-m3-Q8_0.gguf")
RERANK_SOURCES=(
    "gpustack/bge-reranker-v2-m3-GGUF|bge-reranker-v2-m3-Q8_0.gguf"
    "klnstpr/bge-reranker-v2-m3-Q8_0-GGUF|bge-reranker-v2-m3-q8_0.gguf"
)

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
OLD_DATA="${XDG_DATA_HOME:-$HOME/.local/share}/rag-mcp"

WITH_SERVICE=1
WITH_MODELS=1
UNINSTALL=0
RERANKER_MODE="auto"   # auto | on | off
WITH_WEB=1
MIN_FREE_VRAM_MIB="${RERANK_MIN_VRAM_MIB:-1536}"

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mxx\033[0m  %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<EOF
Uso: $0 [opciones]
  --no-models    no descarga modelos (usa los que ya existan en $MODELS_DIR)
  --no-service   no crea ni activa servicios systemd
  --with-reranker  fuerza el reranker aunque no se detecte GPU
  --no-reranker    desactiva el reranker (no descarga su modelo ni crea su servicio)
  --no-web         no activa la interfaz web (por defecto: http://127.0.0.1:<puerto libre desde 10010>)
  --uninstall    desinstala código y servicios (conserva modelos, datos y config.env)
  --help         muestra esta ayuda

Sin opción, el reranker se decide solo: se activa si llama-server ve una GPU con >= ${MIN_FREE_VRAM_MIB} MiB libres.
Variables: IA_HOME (def. ~/IA), LLAMA_SERVER (ruta de llama-server), EMBED_PORT ($EMBED_PORT), RAG_WEB_PORT,
           RERANK_PORT ($RERANK_PORT), RERANK_MIN_VRAM_MIB ($MIN_FREE_VRAM_MIB), HF_ENDPOINT, HF_TOKEN
EOF
}

for arg in "$@"; do
    case "$arg" in
        --no-models)  WITH_MODELS=0 ;;
        --no-service) WITH_SERVICE=0 ;;
        --with-reranker) RERANKER_MODE="on" ;;
        --no-reranker)   RERANKER_MODE="off" ;;
        --no-web)        WITH_WEB=0 ;;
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
        for u in rag-mcp rag-embed rag-rerank; do
            systemctl --user disable --now "$u.service" 2>/dev/null || true
        done
    fi
    rm -f "$UNIT_DIR/rag-mcp.service" "$UNIT_DIR/rag-embed.service" "$UNIT_DIR/rag-rerank.service"
    have_user_systemd && systemctl --user daemon-reload || true
    rm -rf "$VENV_DIR"
    rm -f "$WRAPPER" "$SCRIPTS_DIR/rag-embed-server.sh" "$SCRIPTS_DIR/rag-rerank-server.sh"
    info "Listo. Se conservan: modelos ($EMBED_DIR, $RERANK_DIR), datos y configuración ($MCP_DIR)"
    exit 0
fi

# ------------------------------------------------------------- comprobaciones
[[ $EUID -ne 0 ]] || die "No ejecutes este script como root: instala en tu \$HOME."

if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    info "Sistema: ${PRETTY_NAME:-desconocido}"
fi

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || die "Falta python3. Instálalo con: sudo apt install python3 python3-venv"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "Se necesita Python >= 3.10"
info "Python: $("$PYTHON" --version)"
"$PYTHON" -c 'import venv, ensurepip' >/dev/null 2>&1 \
    || die "Falta el módulo venv. Instálalo con: sudo apt install python3-venv"

if [[ $WITH_MODELS -eq 1 ]] && ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    die "Hace falta curl o wget para descargar los modelos (sudo apt install curl), o usa --no-models"
fi

# ------------------------------------------------------------------ instalar
info "Creando estructura en $IA_HOME"
mkdir -p "$MCP_DIR"/{inbox,processed,failed,db} "$SCRIPTS_DIR" "$EMBED_DIR"

if [[ -d "$VENV_DIR" && ! -x "$VENV_DIR/bin/python" ]]; then
    rm -rf "$VENV_DIR"   # venv roto (p. ej. tras actualizar Python del sistema)
fi
info "Entorno virtual: $VENV_DIR"
"$PYTHON" -m venv "$VENV_DIR"

info "Instalando dependencias y código (necesita acceso a PyPI)"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
BUILD_TMP="$(mktemp -d)"
trap 'rm -rf "$BUILD_TMP"' EXIT
cp -r "$SRC_DIR/pyproject.toml" "$SRC_DIR/rag_mcp" "$BUILD_TMP/"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade "$BUILD_TMP"
"$VENV_DIR/bin/python" -m pip install --quiet --force-reinstall --no-deps "$BUILD_TMP"

# Lanzador del CLI: carga config.env y ejecuta el comando del venv (rag-mcp status | eval | reindex …)
cat > "$WRAPPER" <<'EOF'
#!/usr/bin/env bash
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
set -a
[[ -r "$HERE/config.env" ]] && . "$HERE/config.env"
set +a
exec "$HERE/venv/bin/rag-mcp" "$@"
EOF
chmod +x "$WRAPPER"
info "Comando: $WRAPPER"

# ---------------------------------------------------------------- llama-server
find_llama_server() {
    local c
    for c in "${LLAMA_SERVER:-}" "$LLAMA_DIR/build/bin/llama-server" "$LLAMA_DIR/bin/llama-server" "$LLAMA_DIR/llama-server"; do
        if [[ -n "$c" && -x "$c" ]]; then echo "$c"; return 0; fi
    done
    command -v llama-server 2>/dev/null || true
}
LLAMA_BIN="$(find_llama_server)"
HAVE_LLAMA=0
if [[ -n "$LLAMA_BIN" ]]; then
    HAVE_LLAMA=1
    info "llama-server: $LLAMA_BIN"
    "$LLAMA_BIN" --help 2>&1 | grep -qE -- '--rerank' \
        || warn "Este llama-server no anuncia --reranking: si el reranker no arranca, recompila llama.cpp (git pull)"
else
    warn "No encuentro llama-server en $LLAMA_DIR/build/bin/. Exporta LLAMA_SERVER=/ruta/llama-server"
    warn "y vuelve a ejecutar ./install.sh (de momento rag-mcp funcionará solo con búsqueda por palabras clave)."
fi

# ------------------------------------------------------- ¿activar el reranker?
# Un cross-encoder sobre ~60 fragmentos solo compensa con GPU; en CPU añade segundos por búsqueda.
GPU_WHY=""
detect_gpu() {   # 0 = hay GPU utilizable; si no, GPU_WHY explica por qué
    local out line name desc free best_free=0 found=0 weak=0 integrated=0
    # Método principal: lo que ve el propio llama-server (cubre CUDA, ROCm, Vulkan, SYCL, Metal…).
    # Salida: "Available devices:" y "  (none)" o líneas "  NOMBRE: descripción (X MiB, Y MiB free)".
    if out="$(timeout 30 "$LLAMA_BIN" --list-devices 2>/dev/null)" && grep -q "Available devices" <<<"$out"; then
        while IFS= read -r line; do
            [[ "$line" =~ ^[[:space:]]+([A-Za-z]+)[0-9]*:[[:space:]]*(.*)\(([0-9]+)\ MiB,\ ([0-9]+)\ MiB\ free\) ]] || continue
            name="${BASH_REMATCH[1]}"; desc="${BASH_REMATCH[2]}"; free="${BASH_REMATCH[4]}"
            # solo backends de GPU (se ignoran BLAS/AMX/RPC…)
            [[ "$name" =~ ^(CUDA|ROCm|HIP|Vulkan|SYCL|MTL|Metal|CANN|OpenCL|MUSA)$ ]] || continue
            # renderizadores por software e iGPUs habituales: no son aceleración real
            if [[ "$desc" =~ [Ll]lvmpipe|[Ll]avapipe|[Ss]wift[Ss]hader|[Ss]oftware ]]; then integrated=1; continue; fi
            if [[ "$desc" =~ UHD|Iris|HD\ Graphics|Intel\(R\)\ Graphics|Radeon\(TM\)\ Graphics|AMD\ Radeon\ Graphics|Mali|Adreno|VideoCore ]]; then integrated=1; continue; fi
            found=1
            (( free > best_free )) && best_free="$free"
            (( free < MIN_FREE_VRAM_MIB )) && weak=1
        done <<<"$out"
        if (( found )); then
            if (( best_free >= MIN_FREE_VRAM_MIB )); then GPU_WHY="GPU con ${best_free} MiB libres"; return 0; fi
            GPU_WHY="weak gpu (${best_free} MiB free VRAM < ${MIN_FREE_VRAM_MIB}) - rerank disabled"; return 1
        fi
        if (( integrated )); then GPU_WHY="no dedicated gpu (integrated/software renderer) - rerank disabled"
        else GPU_WHY="cpu only - rerank disabled"; fi
        return 1
    fi
    # Respaldo (llama.cpp antiguo sin --list-devices): backend de GPU compilado Y hardware presente.
    local dir backend=0 hw=0; dir="$(dirname "$LLAMA_BIN")"
    compgen -G "$dir/libggml-"{cuda,hip,rocm,sycl}"*.so*" >/dev/null 2>&1 && backend=1
    ldd "$LLAMA_BIN" 2>/dev/null | grep -qiE 'libcuda|libcublas|libhipblas|librocblas|libsycl' && backend=1
    { command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L 2>/dev/null | grep -q 'GPU'; } && hw=1
    [[ -e /dev/nvidia0 || -e /dev/kfd ]] && hw=1
    if (( backend && hw )); then GPU_WHY="GPU detectada (llama-server antiguo, sin --list-devices)"; return 0; fi
    GPU_WHY="cpu only - rerank disabled"; return 1
}

RERANK_ENABLED=0
RERANK_NOTE=""
if [[ "$RERANKER_MODE" == "off" ]]; then
    RERANK_NOTE="rerank disabled by install option (--no-reranker)"
elif [[ $HAVE_LLAMA -eq 0 ]]; then
    RERANK_NOTE="llama-server not found - rerank disabled"
elif [[ "$RERANKER_MODE" == "on" ]]; then
    RERANK_ENABLED=1; info "Reranker: activado por opción (--with-reranker)"
elif detect_gpu; then
    RERANK_ENABLED=1; info "Reranker: activado ($GPU_WHY)"
else
    RERANK_NOTE="$GPU_WHY"
    info "Reranker: desactivado → $RERANK_NOTE (fuérzalo con --with-reranker)"
fi

# ------------------------------------------------------------------- modelos
# Ubicación anterior (~/IA/<modelo>/): se mueve a ~/IA/Modelos/<modelo>/ en lugar de volver a descargar.
migrate_model() {   # migrate_model DIR_ANTIGUO DIR_NUEVO FICHERO
    local old="$1" new="$2" file="$3"
    [[ -f "$old/$file" && ! -e "$new/$file" ]] || return 0
    mkdir -p "$new"
    mv "$old/$file" "$new/$file" && info "Modelo movido: $old/$file → $new/$file"
    rmdir "$old" 2>/dev/null || true   # solo si quedó vacía
}
migrate_model "$IA_HOME/bge-m3" "$EMBED_DIR" "$EMBED_FILE"
migrate_model "$IA_HOME/bge-reranker-v2-m3" "$RERANK_DIR" "$RERANK_FILE"

is_gguf() { [[ -f "$1" && "$(head -c4 "$1" 2>/dev/null)" == "GGUF" ]]; }

download() {   # download URL DEST  (descarga a .part, valida que sea GGUF y mueve)
    local url="$1" dest="$2" part="$2.part" auth=()
    [[ -n "${HF_TOKEN:-}" ]] && auth=(-H "Authorization: Bearer $HF_TOKEN")
    if command -v curl >/dev/null 2>&1; then
        curl -fL --retry 3 --connect-timeout 20 --progress-bar -C - "${auth[@]}" -o "$part" "$url" \
            || { rm -f "$part"; curl -fL --retry 3 --connect-timeout 20 --progress-bar "${auth[@]}" -o "$part" "$url"; } \
            || { rm -f "$part"; return 1; }
    else
        wget -c --show-progress -O "$part" "$url" \
            || { rm -f "$part"; wget --show-progress -O "$part" "$url"; } \
            || { rm -f "$part"; return 1; }
    fi
    if ! is_gguf "$part"; then
        warn "Lo descargado no es un GGUF válido (¿enlace roto o acceso restringido?)"
        rm -f "$part"; return 1
    fi
    mv -f "$part" "$dest"
}

ensure_model() {   # ensure_model NOMBRE DIR FICHERO FUENTES…
    local name="$1" dir="$2" file="$3" src repo rfile
    shift 3
    if is_gguf "$dir/$file"; then
        info "Modelo $name ya presente: $dir/$file"; return 0
    fi
    [[ $WITH_MODELS -eq 1 ]] || { warn "Modelo $name ausente y --no-models activo"; return 1; }
    for src in "$@"; do
        repo="${src%%|*}"; rfile="${src##*|}"
        info "Descargando $name desde $repo ($rfile)…"
        if download "$HF_ENDPOINT/$repo/resolve/main/$rfile" "$dir/$file"; then
            info "Modelo $name listo: $dir/$file"; return 0
        fi
        warn "Falló $repo; pruebo la siguiente fuente"
    done
    warn "No se pudo descargar $name. Descárgalo a mano en $dir/$file"
    return 1
}

if [[ $WITH_MODELS -eq 1 ]]; then
    free_kb="$(df -Pk "$IA_HOME" 2>/dev/null | awk 'NR==2{print $4}')"
    if [[ -n "${free_kb:-}" && "$free_kb" -lt 1600000 ]]; then
        warn "Poco espacio libre en $IA_HOME (los modelos ocupan ~1,3 GB)"
    fi
fi
HAVE_EMBED=0; HAVE_RERANK=0
if ensure_model "bge-m3 (embeddings)" "$EMBED_DIR" "$EMBED_FILE" "${EMBED_SOURCES[@]}"; then HAVE_EMBED=1; fi
if [[ $RERANK_ENABLED -eq 1 ]]; then
    mkdir -p "$RERANK_DIR"
    if ensure_model "bge-reranker-v2-m3 (reranking)" "$RERANK_DIR" "$RERANK_FILE" "${RERANK_SOURCES[@]}"; then
        HAVE_RERANK=1
    else
        RERANK_NOTE="reranker model not available - rerank disabled"
    fi
else
    info "Reranker desactivado: no se descarga su modelo (~640 MB)"
fi

# ----------------------------------------------------------------- mcp.json
# Descriptor del servidor para la GUI y para los scripts: $IA_HOME/MCP/rag/mcp.json
# Campos editables: port (1024-65535) y enabled. url y auth los recalcula este instalador.
# El host es siempre 127.0.0.1 y NO va en el JSON (para no exponer el servidor por error).
MCP_SCHEMA="${MCP_JSON_SCHEMA:-1}"                       # valor por defecto SOLO para ficheros nuevos (entero)
MCP_TRANSPORT="${MCP_JSON_TRANSPORT:-streamable-http}"

sync_mcp_json() {
    MCP_JSON_PATH="$MCP_JSON" MCP_DEF_PORT="$DEFAULT_MCP_PORT" MCP_DEF_SCHEMA="$MCP_SCHEMA" \
    MCP_DEF_TRANSPORT="$MCP_TRANSPORT" "$PYTHON" - <<'PY'
import json, os, shutil, sys
from pathlib import Path

path = Path(os.environ["MCP_JSON_PATH"])
def_port = int(os.environ["MCP_DEF_PORT"])
if not 1024 <= def_port <= 65535:
    print(f"!!  RAG_PORT={def_port} fuera de 1024-65535; se usa 10007", file=sys.stderr)
    def_port = 10007

schema = os.environ["MCP_DEF_SCHEMA"]
defaults = {                                   # mismo orden que el resto de servidores (url y auth van al final)
    "schema": int(schema) if schema.isdigit() else schema,
    "name": "rag",
    "display_name": "RAG",
    "description": "Biblioteca local de documentos (PDF, TXT, MD): búsqueda híbrida multiidioma con citas",
    "enabled": True,
    "transport": os.environ["MCP_DEF_TRANSPORT"],
    "port": def_port,
    "path": "/mcp",
}
try:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("no es un objeto JSON")
except FileNotFoundError:
    cfg = {}
except Exception as exc:                       # ilegible: se conserva copia y se regenera
    shutil.copy2(path, path.with_suffix(".json.bak"))
    print(f"!!  {path} ilegible ({exc}); copia en {path.name}.bak y se regenera con valores por defecto",
          file=sys.stderr)
    cfg = {}
for key, val in defaults.items():              # solo se rellena lo que falta: lo del usuario se respeta
    cfg.setdefault(key, val)
if not (isinstance(cfg["path"], str) and cfg["path"].startswith("/")):
    cfg["path"] = "/mcp"
try:
    port = int(cfg["port"])
    if not 1024 <= port <= 65535:
        raise ValueError
except Exception:
    print(f"!!  port inválido en {path.name} ({cfg.get('port')!r}); se usa {def_port}", file=sys.stderr)
    port = def_port
cfg["port"] = port
cfg["url"] = f"http://127.0.0.1:{port}{cfg['path']}"       # derivado: se recalcula siempre
cfg["auth"] = {"type": "none"}                              # el RAG no tiene token (solo loopback)
tmp = path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
tmp.replace(path)
PY
}

read_mcp_port() {   # sin depender de jq; si falla o no es válido, el puerto por defecto
    "$PYTHON" -c 'import json,sys; p=int(json.load(open(sys.argv[1]))["port"]); assert 1024<=p<=65535; print(p)' \
        "$MCP_JSON" 2>/dev/null || echo "$DEFAULT_MCP_PORT"
}

sync_mcp_json
PORT="$(read_mcp_port)"      # leído del mcp.json INSTALADO (nunca de uno de origen), ya sincronizado
info "mcp.json: $MCP_JSON (puerto $PORT)"

# ------------------------------------------------------------- configuración
if [[ ! -f "$CONF_FILE" ]]; then
    cat > "$CONF_FILE" <<EOF
# Configuración de rag-mcp. La leen el servicio systemd y el comando $WRAPPER.
# Formato: CLAVE="valor" (compatible con bash y systemd). Tras editar:
#   systemctl --user restart rag-mcp
#
# El bloque «gestionado» del final lo reescribe install.sh en cada ejecución (rutas, puertos y qué
# servicios hay). Todo lo demás es tuyo: puedes descomentar y cambiar lo que sigue.

# --- Servidor MCP: http://127.0.0.1:<port>/mcp (sin autenticación; el host es siempre 127.0.0.1) ---
# El puerto NO se configura aquí: su única fuente es $MCP_JSON (campo "port").
# Para cambiarlo: edita ese fichero y vuelve a ejecutar ./install.sh (recalcula "url" y reinicia).
# Orígenes web extra permitidos (extensiones de navegador y localhost ya lo están; "*" = todos)
#RAG_ALLOWED_ORIGINS="https://mi-app.local:3000"

# --- Interfaz web (subir/borrar documentos, ver inbox/processed/failed, buscar) ---
# El puerto lo fija install.sh (bloque gestionado). Sin autenticación: solo escucha en loopback.
#RAG_WEB_HOST="127.0.0.1"
#RAG_WEB_MAX_MB="200"        # tamaño máximo de un fichero subido

# --- Búsqueda (heurísticos: ajústalos con \`rag-mcp eval\`) ---
#RAG_MIN_SIMILARITY="0.35"   # descarta parciales/semánticos por debajo de este coseno
#RAG_LOW_SIMILARITY="0.55"   # señal «semántica» de la confianza
#RAG_OR_WEIGHT="0.4"         # peso de «alguno de los términos» en la fusión RRF
#RAG_RERANK_POOL="60"        # candidatos que se envían al reranker
#RAG_RERANK_MIN="0.5"        # relevancia (sigmoide) mínima del mejor resultado para dar confianza
# Prefijos para modelos tipo multilingual-e5 (bge-m3 no los necesita):
#RAG_EMBED_DOC_PREFIX="passage: "
#RAG_EMBED_QUERY_PREFIX="query: "
# Antepone «título — sección» al texto que se embebe (1/0)
#RAG_EMBED_CONTEXT="1"

# --- Contexto de dominio que se añade a las instrucciones del servidor MCP ---
#RAG_EXTRA_INSTRUCTIONS="Biblioteca de primeros auxilios. No des pautas médicas que no consten en los fragmentos. Ante una emergencia grave recuerda llamar al 112."
#RAG_EXTRA_INSTRUCTIONS_FILE="$MCP_DIR/instrucciones.txt"

# --- Resumen/temas con tu LLM (opcional; endpoint OpenAI-compatible de llama-server) ---
#RAG_SUMMARY_URL="http://127.0.0.1:8080/v1/chat/completions"
#RAG_SUMMARY_MODEL="maple"

# --- Tiempos límite en segundos (búsqueda: si vencen, se responde sin esa parte y con un aviso) ---
#RAG_QUERY_TIMEOUT="30"     # embedding de la consulta
#RAG_RERANK_TIMEOUT="45"    # reranker
#RAG_EMBED_TIMEOUT="300"    # embeddings al indexar (por lote de 16 fragmentos)
#RAG_SUMMARY_TIMEOUT="300"  # resumen con LLM al indexar
#RAG_COPY_TIMEOUT="900"     # espera a que un PDF grande termine de copiarse
#RAG_OCR_TIMEOUT="3600"     # OCR por PDF

# --- Chunking y OCR (PDFs escaneados: requiere ocrmypdf + tesseract) ---
#RAG_CHUNK_CHARS="1100"
#RAG_CHUNK_MAX_CHARS="1800"
#RAG_OCR="1"
#RAG_OCR_LANGS="spa+cat+eng"

# --- Parámetros extra para los llama-server de embeddings y reranker (p. ej. GPU) ---
#LLAMA_EXTRA_ARGS="-ngl 99"
# Capas del reranker en GPU (def. 99 = todas; 0 = CPU, p. ej. si la VRAM va justa con tu LLM)
#RERANK_NGL="99"
EOF
    info "Configuración creada: $CONF_FILE"
else
    info "Configuración existente conservada: $CONF_FILE"
fi

# Puerto de la interfaz web: el primero libre desde 10010 (o el que ya usaba esta instalación).
port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
pick_web_port() {
    local p prev="" mine=0
    prev="$(sed -n 's/^RAG_WEB_PORT="\([0-9]*\)".*/\1/p' "$CONF_FILE" 2>/dev/null | tail -1)"
    p="${RAG_WEB_PORT:-${prev:-10010}}"
    have_user_systemd && systemctl --user is-active --quiet rag-mcp.service 2>/dev/null && mine=1
    while (( p < 10200 )); do
        if [[ "$p" != "$PORT" && "$p" != "$EMBED_PORT" && "$p" != "$RERANK_PORT" ]]; then
            if ! port_busy "$p"; then echo "$p"; return; fi
            if (( mine )) && [[ "$p" == "$prev" ]]; then echo "$p"; return; fi   # lo ocupa nuestro propio servicio
        fi
        p=$((p + 1))
    done
    echo "$p"
}
WEB_PORT=""
if [[ $WITH_WEB -eq 1 ]]; then
    WEB_PORT="$(pick_web_port)"
    info "Interfaz web: http://127.0.0.1:${WEB_PORT}/"
fi

# Bloque gestionado: se reescribe en cada ejecución (lo último gana, también en systemd).
sed -i '/^# >>> install.sh (gestionado)/,/^# <<< install.sh (gestionado)/d' "$CONF_FILE"
{
    echo '# >>> install.sh (gestionado): no lo edites, se reescribe al reinstalar'
    echo "RAG_HOME=\"$MCP_DIR\""
    if [[ $WITH_WEB -eq 1 ]]; then echo "RAG_WEB=\"1\""; echo "RAG_WEB_PORT=\"$WEB_PORT\""; else echo "RAG_WEB=\"0\""; fi
    if [[ $HAVE_LLAMA -eq 1 && $HAVE_EMBED -eq 1 ]]; then
        echo "RAG_EMBED_MODEL=\"bge-m3\""
        echo "RAG_EMBED_URL=\"http://127.0.0.1:${EMBED_PORT}/v1/embeddings\""
    else
        echo "# sin embeddings (falta llama-server o el modelo): solo búsqueda por palabras clave"
        echo "RAG_EMBED_MODEL=\"none\""
    fi
    if [[ $HAVE_LLAMA -eq 1 && $HAVE_RERANK -eq 1 ]]; then
        echo "RAG_RERANK_URL=\"http://127.0.0.1:${RERANK_PORT}/v1/rerank\""
        echo "RAG_RERANK_MODEL=\"bge-reranker-v2-m3\""
    fi
    echo "LLAMA_SERVER=\"$LLAMA_BIN\""
    echo "EMBED_GGUF=\"$EMBED_DIR/$EMBED_FILE\""
    echo "RERANK_GGUF=\"$RERANK_DIR/$RERANK_FILE\""
    [[ $HAVE_RERANK -eq 1 ]] || echo "RAG_RERANK_NOTE=\"$RERANK_NOTE\""
    echo "EMBED_PORT=\"$EMBED_PORT\""
    echo "RERANK_PORT=\"$RERANK_PORT\""
    echo '# <<< install.sh (gestionado)'
} >> "$CONF_FILE"

# --------------------------------------------- lanzadores de llama-server + systemd
write_launcher() {   # write_launcher FICHERO DESCRIPCIÓN GGUF_VAR PORT_VAR ARGS…
    local file="$1" desc="$2" gguf="$3" port="$4"; shift 4
    cat > "$file" <<EOF
#!/usr/bin/env bash
# $desc
# Generado por install.sh; la configuración (rutas, puerto, LLAMA_EXTRA_ARGS) está en:
#   $CONF_FILE
set -euo pipefail
set -a
[[ -r "$CONF_FILE" ]] && . "$CONF_FILE"
set +a
# shellcheck disable=SC2086
exec "\${LLAMA_SERVER:?falta LLAMA_SERVER en config.env}" -m "\${$gguf:?}" \\
    --host 127.0.0.1 --port "\${$port:?}" $* \${LLAMA_EXTRA_ARGS:-}
EOF
    chmod +x "$file"
}

write_unit() {   # write_unit NOMBRE DESCRIPCIÓN EXEC [LÍNEAS_EXTRA_DE_[Unit]]
    cat > "$UNIT_DIR/$1.service" <<EOF
[Unit]
Description=$2
After=network.target
${4:-}

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
ExecStart=$3
Restart=on-failure
RestartSec=5
Nice=5
TimeoutStopSec=20

[Install]
WantedBy=default.target
EOF
}

UNITS=()
if [[ $WITH_SERVICE -eq 1 ]]; then
    mkdir -p "$UNIT_DIR"
    WANTS=""
    if [[ $HAVE_LLAMA -eq 1 && $HAVE_EMBED -eq 1 ]]; then
        # bge-m3: pooling CLS; -ub debe cubrir la entrada más larga (los fragmentos rondan 300-600 tokens)
        write_launcher "$SCRIPTS_DIR/rag-embed-server.sh" "Servidor de embeddings (bge-m3) para rag-mcp" EMBED_GGUF EMBED_PORT \
            --embeddings --pooling cls -c 8192 -b 2048 -ub 2048 -np 4
        write_unit rag-embed "llama.cpp: embeddings bge-m3 para rag-mcp" "$SCRIPTS_DIR/rag-embed-server.sh"
        UNITS+=(rag-embed); WANTS+=" rag-embed.service"
    fi
    if [[ $HAVE_LLAMA -eq 1 && $HAVE_RERANK -eq 1 ]]; then
        write_launcher "$SCRIPTS_DIR/rag-rerank-server.sh" "Servidor de reranking (bge-reranker-v2-m3) para rag-mcp" RERANK_GGUF RERANK_PORT \
            --reranking -ngl '"${RERANK_NGL:-99}"' -c 4096 -b 2048 -ub 2048 -np 2
        write_unit rag-rerank "llama.cpp: reranker bge-reranker-v2-m3 para rag-mcp" "$SCRIPTS_DIR/rag-rerank-server.sh"
        UNITS+=(rag-rerank); WANTS+=" rag-rerank.service"
    fi
    if [[ $HAVE_RERANK -eq 0 && -e "$UNIT_DIR/rag-rerank.service" ]]; then   # instalación previa con reranker
        have_user_systemd && systemctl --user disable --now rag-rerank.service >/dev/null 2>&1 || true
        rm -f "$UNIT_DIR/rag-rerank.service" "$SCRIPTS_DIR/rag-rerank-server.sh"
        info "Servicio rag-rerank anterior eliminado (reranker desactivado)"
    fi
    EXTRA=""
    if [[ -n "$WANTS" ]]; then EXTRA="Wants=${WANTS# }"$'\n'"After=${WANTS# }"; fi
    write_unit rag-mcp "RAG MCP Server (HTTP streaming, multiidioma)" "$WRAPPER serve" "$EXTRA"
    UNITS+=(rag-mcp)
    info "Unidades creadas en $UNIT_DIR: ${UNITS[*]}"

    if have_user_systemd; then
        SVCS=("${UNITS[@]/%/.service}")
        systemctl --user daemon-reload
        systemctl --user enable "${SVCS[@]}" >/dev/null 2>&1
        systemctl --user restart "${SVCS[@]}"
        wait_http() { local i; for ((i = 0; i < 90; i++)); do curl -fs -o /dev/null "$1" 2>/dev/null && return 0; sleep 1; done; return 1; }
        if command -v curl >/dev/null 2>&1; then
            if [[ " ${UNITS[*]} " == *" rag-embed "* ]]; then
                if wait_http "http://127.0.0.1:${EMBED_PORT}/health"; then info "Embeddings listos (puerto $EMBED_PORT)"
                else warn "Embeddings aún no responden: journalctl --user -u rag-embed -e"; fi
            fi
            if [[ " ${UNITS[*]} " == *" rag-rerank "* ]]; then
                if wait_http "http://127.0.0.1:${RERANK_PORT}/health"; then info "Reranker listo (puerto $RERANK_PORT)"
                else warn "Reranker aún no responde: journalctl --user -u rag-rerank -e"; fi
            fi
        fi
        sleep 1
        if systemctl --user is-active --quiet rag-mcp.service; then info "rag-mcp activo."
        else warn "rag-mcp no arrancó. Mira: journalctl --user -u rag-mcp -e"; fi
        if command -v loginctl >/dev/null 2>&1 \
           && [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" != "yes" ]]; then
            warn "Para que arranque en el boot sin iniciar sesión:  sudo loginctl enable-linger $USER"
        fi
    else
        warn "No hay systemd de usuario accesible en esta sesión. Actívalos luego con:"
        warn "  systemctl --user daemon-reload && systemctl --user enable --now ${UNITS[*]/%/.service}"
    fi
fi

# ----------------------------------------------------------------- avisos finales
if ! command -v ocrmypdf >/dev/null 2>&1; then
    warn "OCR no disponible (PDFs escaneados). Opcional:"
    warn "  sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-spa tesseract-ocr-cat tesseract-ocr-eng"
fi
if [[ -d "$OLD_DATA" ]]; then
    warn "Instalación anterior detectada en $OLD_DATA (no se toca). Para reindexar sus PDFs:"
    warn "  cp $OLD_DATA/processed/*.pdf $MCP_DIR/inbox/"
    warn "y cuando todo funcione puedes borrar: $OLD_DATA/venv  ~/.local/bin/rag-mcp"
fi

cat <<EOF

Instalación completada
  MCP:        http://127.0.0.1:${PORT}/mcp
  mcp.json:   $MCP_JSON   (puerto y enabled editables; luego, ./install.sh)
  Web:        ${WEB_PORT:+http://127.0.0.1:$WEB_PORT/}${WEB_PORT:-desactivada (--no-web)}
  Código/venv $MCP_DIR
  Inbox:      $MCP_DIR/inbox      (copia aquí tus PDF/TXT/MD, o súbelos desde la web)
  Config:     $CONF_FILE
  Modelos:    $EMBED_DIR   $RERANK_DIR
  Scripts:    $SCRIPTS_DIR
  CLI:        $WRAPPER status | eval casos.jsonl | reindex --yes
  Logs:       journalctl --user -u rag-mcp -f   (también rag-embed y rag-rerank)
EOF
