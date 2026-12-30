#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
# Instala rag-mcp dentro de ~/IA/MCP/rag y descarga los modelos (embeddings + reranker).
# Sigue el «Contrato para servidores MCP» de KASAII: NO crea ningún servicio (lo arranca y para KASAII con
# start-mcp-rag.sh); --service lo deja como opción para usarlo sin KASAII. Quita los servicios de versiones
# anteriores (rag-mcp, rag-embed, rag-rerank). Probado en Debian 12 (Python 3.11) y Debian 13 (Python 3.13).
#
#   ~/IA/
#   ├── llama.cpp/                      (ya compilado por ti; se usa llama-server)
#   ├── Modelos/
#   │   ├── bge-m3/                     ← modelo de embeddings (.gguf)
#   │   └── bge-reranker-v2-m3/         ← modelo de reranking (.gguf)
#   └── MCP/rag/                        ← .venv + start-mcp-rag.sh/.bat + config.env + mcp.json + inbox/processed/failed/db
#
# Uso:  ./install.sh [--no-models] [--service] [--with-reranker | --no-reranker] [--no-web] [--no-apt] [--uninstall [--purge]] [--help]
# El reranker se activa solo si se detecta una GPU utilizable (en CPU penaliza más de lo que aporta).
# Variables opcionales: IA_DIR (o IA_HOME), LLAMA_SERVER, EMBED_PORT, RERANK_PORT, HF_ENDPOINT, HF_TOKEN
# KASAII: --home <carpeta> -y --no-service y KASAII=1, KASAII_TARGET, KASAII_LANG, KASAII_PYTHON (Python con el que crear el .venv).

# En macOS (el catálogo ejecuta `bash install.sh` en Linux y macOS) y en cualquier sistema que no sea Linux, el trabajo lo
# hace install.py. Esto va el primero: el bash 3.2 de macOS no llega a leer el resto del script.
if [ "$(uname -s)" != "Linux" ]; then
    cd "$(dirname "$0")" || exit 1
    PYX="${KASAII_PYTHON:-}"
    if [ -z "$PYX" ] || [ ! -x "$PYX" ]; then
        PYX=""
        for c in python3.13 python3.12 python3.11 python3.10 python3; do
            if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PYX="$(command -v "$c")"; break; fi
        done
    fi
    [ -n "$PYX" ] || { echo "xx  Python >= 3.10 is required (set KASAII_PYTHON or install it)" >&2; exit 1; }
    exec "$PYX" install.py "$@"
fi
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

IA_HOME_GIVEN="${IA_HOME:-${IA_DIR:-}}"
IA_HOME="${IA_HOME_GIVEN:-$HOME/IA}"
EMBED_FILE="bge-m3-Q8_0.gguf"
RERANK_FILE="bge-reranker-v2-m3-Q8_0.gguf"
set_paths() {            # MCP_DIR = carpeta del servidor (por defecto $IA_HOME/MCP/rag); el resto cuelga de ella
    MCP_DIR="${MCP_DIR:-$IA_HOME/MCP/rag}"
    VENV_DIR="$MCP_DIR/.venv"
    START_SH="$MCP_DIR/start-mcp-rag.sh"
    START_BAT="$MCP_DIR/start-mcp-rag.bat"
    CONF_FILE="$MCP_DIR/config.env"
    WRAPPER="$MCP_DIR/rag-mcp"
    MCP_JSON="$MCP_DIR/mcp.json"
    SCRIPTS_DIR="$IA_HOME/scripts"
    LLAMA_DIR="$IA_HOME/llama.cpp"
    MODELS_DIR="$IA_HOME/Modelos"
    EMBED_DIR="$MODELS_DIR/bge-m3"
    RERANK_DIR="$MODELS_DIR/bge-reranker-v2-m3"
}
MCP_DIR=""
set_paths

# Puerto del MCP: su única fuente es mcp.json (se lee más abajo). RAG_PORT solo sirve como valor inicial
# al crear un mcp.json nuevo; si el fichero ya existe se respeta lo que tenga.
DEFAULT_MCP_PORT="${RAG_PORT:-10007}"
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

WITH_SERVICE=0
WITH_EMBED=1             # el modelo de embeddings (bge-m3) se baja siempre que falte, sin preguntar; con KASAII=1 lo baja KASAII (downloads de kasaii.json) y, si no, el propio servidor al arrancar
[[ "${KASAII:-}" == "1" ]] && WITH_EMBED=0
WITH_MODELS=0            # --models: baja los modelos aunque sea con KASAII=1 (el reranker, solo si el hardware lo soporta)
UNINSTALL=0
PURGE=0
RERANKER_MODE="auto"   # auto | on | off
WITH_WEB=1
NO_APT=0
ASSUME_YES=0
HOME_ARG=""
MIN_FREE_VRAM_MIB="${RERANK_MIN_VRAM_MIB:-1536}"

# Colores solo si la salida es una terminal (KASAII guarda la salida en un fichero de registro: sin códigos ANSI)
if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then C_B=$'\033[1;34m'; C_R=$'\033[0m'; else C_B=""; C_R=""; fi
if [[ -t 2 && -z "${NO_COLOR:-}" ]]; then C_Y=$'\033[1;33m'; C_X=$'\033[1;31m'; C_R2=$'\033[0m'; else C_Y=""; C_X=""; C_R2=""; fi
info() { printf '%s==>%s %s\n' "$C_B" "$C_R" "$*"; }
warn() { printf '%s!!%s  %s\n' "$C_Y" "$C_R2" "$*" >&2; }
die()  { printf '%sxx%s  %s\n' "$C_X" "$C_R2" "$*" >&2; exit 1; }

# Mensajes en el idioma de KASAII (KASAII_LANG: es, en, fr, it, de); sin él, inglés. Textos en rag_mcp/locales/.
KLANG="$(printf '%s' "${KASAII_LANG:-en}" | cut -c1-2 | tr 'A-Z' 'a-z')"
case "$KLANG" in es|en|fr|it|de) ;; *) KLANG=en ;; esac
PY_I18N="${KASAII_PYTHON:-python3}"; [[ -x "$PY_I18N" ]] || PY_I18N=python3
T() { "$PY_I18N" "$SRC_DIR/rag_mcp/i18n.py" --lang "$KLANG" "$@" 2>/dev/null || echo "$1"; }

usage() {
    cat <<EOF
Uso: $0 [opciones]
  --home DIR     carpeta del servidor (def. $MCP_DIR; KASAII la pasa como {target} = IA_DIR/MCP/<carpeta>)
  -y, --yes      no interactivo: sin preguntas ni sudo (KASAII=1 lo implica)
  --no-models    no descarga ningún modelo (usa los que ya existan en $MODELS_DIR; el servidor bajará bge-m3 al arrancar)
  --models       baja los modelos aunque se instale con KASAII=1 (el reranker solo si el hardware lo soporta)
  --service      crea y activa un servicio systemd de usuario (solo si NO usas KASAII, que arranca el servidor él mismo)
  --no-service   se acepta por compatibilidad; no hace nada (es el comportamiento por defecto)
  --with-reranker  fuerza el reranker aunque no se detecte GPU
  --no-reranker    desactiva el reranker (no descarga su modelo)
  --no-web         no activa la interfaz web (por defecto: http://127.0.0.1:<puerto libre desde 10010>)
  --uninstall    desinstala código, lanzadores y servicios (conserva modelos, datos y config.env)
  --no-apt       no instala con apt el OCR del sistema (tesseract, ocrmypdf, ghostscript e idiomas)
  --purge        con --uninstall: borra también ~/IA/MCP/rag entera (¡incluye inbox, índice y documentos!)
  --help         muestra esta ayuda

Sin opción, el reranker se decide solo: se activa si llama-server ve una GPU con >= ${MIN_FREE_VRAM_MIB} MiB libres.
Variables: IA_HOME (def. ~/IA), LLAMA_SERVER (ruta de llama-server), EMBED_PORT ($EMBED_PORT), RAG_WEB_PORT,
           RERANK_PORT ($RERANK_PORT), RERANK_MIN_VRAM_MIB ($MIN_FREE_VRAM_MIB), HF_ENDPOINT, HF_TOKEN
EOF
}

while [[ $# -gt 0 ]]; do
    arg="$1"; shift
    case "$arg" in
        --home)       HOME_ARG="${1:-}"; [[ $# -gt 0 ]] && shift ;;
        --home=*)     HOME_ARG="${arg#--home=}" ;;
        -y|--yes)     ASSUME_YES=1 ;;
        --no-models)  WITH_MODELS=0; WITH_EMBED=0 ;;
        --models)     WITH_MODELS=1; WITH_EMBED=1 ;;
        --service)    WITH_SERVICE=1 ;;
        --no-service) ;;                       # compatibilidad: ya es el comportamiento por defecto
        --with-reranker) RERANKER_MODE="on" ;;
        --no-reranker)   RERANKER_MODE="off" ;;
        --no-web)        WITH_WEB=0 ;;
        --no-apt)        NO_APT=1 ;;
        --uninstall)  UNINSTALL=1 ;;
        --purge)      PURGE=1 ;;
        -h|--help)    usage; exit 0 ;;
        *) usage; die "unknown option / opción desconocida: $arg" ;;
    esac
done

# KASAII (catálogo): ejecuta el instalador sin terminal -> sin sudo ni preguntas; destino en KASAII_TARGET
[[ "${KASAII:-}" == "1" ]] && ASSUME_YES=1
NO_APT_WHY="--no-apt"
if [[ $ASSUME_YES -eq 1 && $NO_APT -eq 0 ]]; then NO_APT=1; NO_APT_WHY=auto; fi
HOME_ARG="${HOME_ARG:-${KASAII_TARGET:-}}"
if [[ -n "$HOME_ARG" ]]; then
    mkdir -p "$HOME_ARG" || die "cannot create $HOME_ARG"
    MCP_DIR="$(cd "$HOME_ARG" && pwd)"
    parent="$(dirname "$MCP_DIR")"
    if [[ -z "$IA_HOME_GIVEN" && "$(basename "$parent")" == "MCP" ]]; then IA_HOME="$(dirname "$parent")"; fi
    set_paths
fi

have_user_systemd() {
    command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}

# ---------------------------------------------------------------- desinstalar
remove_old_services() {   # servicios que crearon versiones anteriores (o --service)
    if have_user_systemd; then
        for u in rag-mcp rag-embed rag-rerank; do
            systemctl --user disable --now "$u.service" >/dev/null 2>&1 || true
        done
    fi
    rm -f "$UNIT_DIR/rag-mcp.service" "$UNIT_DIR/rag-embed.service" "$UNIT_DIR/rag-rerank.service"
    rm -f "$SCRIPTS_DIR/rag-embed-server.sh" "$SCRIPTS_DIR/rag-rerank-server.sh"
    have_user_systemd && systemctl --user daemon-reload >/dev/null 2>&1 || true
}

if [[ $UNINSTALL -eq 1 ]]; then
    info "$(T inst.uninstalling)"
    remove_old_services
    if [[ $PURGE -eq 1 ]]; then
        [[ -n "$MCP_DIR" && "$MCP_DIR" == */MCP/* ]] || die "$(T inst.bad_path path="$MCP_DIR")"
        rm -rf -- "$MCP_DIR"
        info "$(T inst.purged dir="$MCP_DIR" models="$MODELS_DIR")"
    else
        rm -rf -- "$VENV_DIR" "$MCP_DIR/venv"
        rm -f "$WRAPPER" "$START_SH" "$START_BAT"
        info "$(T inst.kept embed="$EMBED_DIR" rerank="$RERANK_DIR" dir="$MCP_DIR")"
    fi
    exit 0
fi

# ------------------------------------------------------------- comprobaciones
[[ $EUID -ne 0 ]] || die "$(T inst.root)"

if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    info "$(T inst.system name="${PRETTY_NAME:-?}")"
fi

PYTHON="${KASAII_PYTHON:-}"            # KASAII indica qué Python usar para el .venv (puede no haber ninguno en el sistema)
[[ -n "$PYTHON" && -x "$PYTHON" ]] || PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || die "python3 is missing. Install it with: sudo apt install python3 python3-venv"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "$(T inst.py_old)"
info "$(T inst.python v="$("$PYTHON" --version)")"
"$PYTHON" -c 'import venv, ensurepip' >/dev/null 2>&1 \
    || die "$(T inst.no_venv)"

if [[ $WITH_MODELS -eq 1 || $WITH_EMBED -eq 1 ]] && ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    die "$(T inst.no_curl)"
fi

# ------------------------------------------------------------------ instalar
info "$(T inst.structure dir="$IA_HOME")"
mkdir -p "$MCP_DIR"/{inbox,processed,failed,db} "$EMBED_DIR"
rm -rf -- "$MCP_DIR/venv"   # nombre anterior del entorno virtual (ahora .venv, como pide KASAII)

if [[ -d "$VENV_DIR" && ! -x "$VENV_DIR/bin/python" ]]; then
    rm -rf "$VENV_DIR"   # venv roto (p. ej. tras actualizar Python del sistema)
fi
info "$(T inst.venv dir="$VENV_DIR")"
"$PYTHON" -m venv "$VENV_DIR"

info "$(T inst.deps)"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
for f in mcpjson.py platform_util.py photos.py stack.py; do
    [[ -f "$SRC_DIR/rag_mcp/$f" ]] || die "$(T inst.stale_src path="$SRC_DIR/rag_mcp/$f")"
done
BUILD_TMP="$(mktemp -d)"
trap 'rm -rf "$BUILD_TMP"' EXIT
cp -r "$SRC_DIR/pyproject.toml" "$SRC_DIR/rag_mcp" "$BUILD_TMP/"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade "$BUILD_TMP"
"$VENV_DIR/bin/python" -m pip install --quiet --force-reinstall --no-deps "$BUILD_TMP"
# OCR de respaldo en Python puro (sin Tesseract): se usa solo si el del sistema no está completo
"$VENV_DIR/bin/python" -m pip install --quiet "rapidocr-onnxruntime>=1.2" \
    || warn "$(T inst.rapid_fail)"

# Lanzador del CLI: carga config.env y ejecuta el comando del venv (rag-mcp status | eval | reindex …)
cat > "$WRAPPER" <<'EOF'
#!/usr/bin/env bash
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set -a
[[ -r "$HERE/config.env" ]] && . "$HERE/config.env"
set +a
exec "$HERE/.venv/bin/rag-mcp" "$@"
EOF
chmod +x "$WRAPPER"
info "$(T inst.command path="$WRAPPER")"

# Lanzadores para KASAII (contrato): primer plano, sin &/nohup/setsid; el .sh usa exec.
# `stack` = servidor MCP + web + llama-server de embeddings/reranker como hijos suyos (mueren con él).
cat > "$START_SH" <<'EOF'
#!/bin/sh
# start-mcp-rag.sh: arranca rag-mcp en primer plano (lo ejecuta KASAII; también puedes lanzarlo a mano)
cd "$(dirname "$0")" || exit 1
exec ./.venv/bin/python -X utf8 -m rag_mcp --config ./config.env stack "$@"
EOF
chmod +x "$START_SH"
printf '%s\r\n' '@echo off' 'rem start-mcp-rag.bat: arranca rag-mcp en primer plano' 'cd /d "%~dp0"' \
    '".venv\Scripts\python.exe" -X utf8 -m rag_mcp --config config.env stack %*' > "$START_BAT"
info "$(T inst.launchers sh="$START_SH")"

# Migración: fuera los servicios de versiones anteriores (KASAII arranca y para el servidor él mismo).
if [[ $WITH_SERVICE -eq 0 ]]; then
    remove_old_services
fi

# ---------------------------------------------------------------- llama-server
find_llama_server() {
    local c
    # Orden del contrato de KASAII; se busca en cada ejecución y la ruta NO se guarda (KASAII borra el motor viejo al actualizar)
    local eng=""
    if [[ -f "$IA_HOME/engine/current.json" ]]; then
        eng="$("$PY_I18N" -c 'import json,sys;print(json.load(open(sys.argv[1]))["bin_dir"])' "$IA_HOME/engine/current.json" 2>/dev/null || true)"
    fi
    for c in "${LLAMA_SERVER:-}" "${KASAII_LLAMA_SERVER:-}" "${MAPLE_ENGINE_DIR:+$MAPLE_ENGINE_DIR/llama-server}" \
             "${eng:+$eng/llama-server}" "$LLAMA_DIR/build/bin/llama-server" "$LLAMA_DIR/bin/llama-server" "$LLAMA_DIR/llama-server"; do
        if [[ -n "$c" && -x "$c" ]]; then echo "$c"; return 0; fi
    done
    command -v llama-server 2>/dev/null || true
}
LLAMA_BIN="$(find_llama_server)"
HAVE_LLAMA=0
if [[ -n "$LLAMA_BIN" ]]; then
    HAVE_LLAMA=1
    info "$(T inst.llama path="$LLAMA_BIN")"
    "$LLAMA_BIN" --help 2>&1 | grep -qE -- '--rerank' \
        || warn "$(T inst.llama_norerank)"
else
    warn "$(T inst.llama_missing1 dir="$LLAMA_DIR/build/bin/")"
    warn "$(T inst.llama_missing2)"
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
    RERANK_ENABLED=1; info "$(T inst.rerank_forced)"
elif detect_gpu; then
    RERANK_ENABLED=1; info "$(T inst.rerank_on why="$GPU_WHY")"
else
    RERANK_NOTE="$GPU_WHY"
    info "$(T inst.rerank_off note="$RERANK_NOTE")"
fi

# ------------------------------------------------------------------- modelos
# Ubicación anterior (~/IA/<modelo>/): se mueve a ~/IA/Modelos/<modelo>/ en lugar de volver a descargar.
migrate_model() {   # migrate_model DIR_ANTIGUO DIR_NUEVO FICHERO
    local old="$1" new="$2" file="$3"
    [[ -f "$old/$file" && ! -e "$new/$file" ]] || return 0
    mkdir -p "$new"
    mv "$old/$file" "$new/$file" && info "$(T inst.model_moved old="$old/$file" new="$new/$file")"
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
        warn "$(T inst.bad_gguf)"
        rm -f "$part"; return 1
    fi
    mv -f "$part" "$dest"
}

ensure_model() {   # ensure_model NOMBRE DIR FICHERO FUENTES…
    local name="$1" dir="$2" file="$3" src repo rfile
    shift 3
    if is_gguf "$dir/$file"; then
        info "$(T inst.model_present name="$name" path="$dir/$file")"; return 0
    fi
    [[ $DL_ALLOWED -eq 1 ]] || { info "$(T inst.model_later name="$name")"; return 1; }
    for src in "$@"; do
        repo="${src%%|*}"; rfile="${src##*|}"
        info "$(T inst.model_downloading name="$name" repo="$repo" file="$rfile")"
        if download "$HF_ENDPOINT/$repo/resolve/main/$rfile" "$dir/$file"; then
            info "$(T inst.model_ready name="$name" path="$dir/$file")"; return 0
        fi
        warn "$(T inst.model_source_failed repo="$repo")"
    done
    warn "$(T inst.model_failed name="$name" path="$dir/$file")"
    return 1
}

if [[ $WITH_MODELS -eq 1 || $WITH_EMBED -eq 1 ]]; then
    free_kb="$(df -Pk "$IA_HOME" 2>/dev/null | awk 'NR==2{print $4}')"
    if [[ -n "${free_kb:-}" && "$free_kb" -lt 1600000 ]]; then
        warn "$(T inst.low_space dir="$IA_HOME")"
    fi
fi
HAVE_EMBED=0; HAVE_RERANK=0
DL_ALLOWED=$WITH_EMBED
if ensure_model "bge-m3 (embeddings)" "$EMBED_DIR" "$EMBED_FILE" "${EMBED_SOURCES[@]}"; then HAVE_EMBED=1; fi
if [[ $RERANK_ENABLED -eq 1 ]]; then
    mkdir -p "$RERANK_DIR"
    DL_ALLOWED=$WITH_EMBED     # el reranker solo llega aquí si el hardware lo soporta (RERANK_ENABLED)
    if ensure_model "bge-reranker-v2-m3 (reranking)" "$RERANK_DIR" "$RERANK_FILE" "${RERANK_SOURCES[@]}"; then
        HAVE_RERANK=1
    else
        RERANK_NOTE="reranker model not available - rerank disabled"
    fi
else
    info "$(T inst.rerank_skip)"
fi

# ----------------------------------------------------------------- mcp.json
# Descriptor del servidor para la GUI y para los scripts: $IA_HOME/MCP/rag/mcp.json
# Campos editables: port (1024-65535) y enabled. url y auth los recalcula este instalador.
# El host es siempre 127.0.0.1 y NO va en el JSON (para no exponer el servidor por error).
MCP_SCHEMA="${MCP_JSON_SCHEMA:-1}"                       # valor por defecto SOLO para ficheros nuevos (entero)
MCP_TRANSPORT="${MCP_JSON_TRANSPORT:-streamable-http}"

sync_mcp_json() {   # la lógica vive en rag_mcp/mcpjson.py (la comparte el servidor y los instaladores)
    MCP_JSON_SCHEMA="$MCP_SCHEMA" MCP_JSON_TRANSPORT="$MCP_TRANSPORT" \
        "$VENV_DIR/bin/python" -m rag_mcp.mcpjson sync "$MCP_JSON" "$DEFAULT_MCP_PORT"
}

read_mcp_port() {   # si falla o no es válido, el puerto por defecto
    "$VENV_DIR/bin/python" -m rag_mcp.mcpjson port "$MCP_JSON" 2>/dev/null || echo "$DEFAULT_MCP_PORT"
}

sync_mcp_json
PORT="$(read_mcp_port)"      # leído del mcp.json INSTALADO (nunca de uno de origen), ya sincronizado
info "$(T inst.mcpjson path="$MCP_JSON" port="$PORT")"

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
#RAG_MIN_CONFIDENCE="medium"     # corte por defecto de search_knowledge: low | medium | high (el modelo puede cambiarlo)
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

# --- Chunking y OCR (PDFs escaneados y fotos) ---
#RAG_CHUNK_CHARS="1100"
#RAG_CHUNK_MAX_CHARS="1800"
#RAG_OCR="1"
#RAG_OCR_LANGS="spa+cat+eng"   # idiomas de Tesseract; el instalador añade el idioma del sistema
#RAG_OCR_ENGINE="auto"         # auto (Tesseract si está completo, si no RapidOCR) | tesseract | rapidocr
#RAG_RAPIDOCR_REC=""           # (opcional) modelo .onnx de reconocimiento latino para RapidOCR
#RAG_RAPIDOCR_KEYS=""          # (opcional) su diccionario de caracteres

# --- Parámetros extra para los llama-server de embeddings y reranker (p. ej. GPU) ---
#LLAMA_EXTRA_ARGS="-ngl 99"
# Capas del reranker en GPU (def. 99 = todas; 0 = CPU, p. ej. si la VRAM va justa con tu LLM)
#RERANK_NGL="99"
EOF
    info "$(T inst.conf_created path="$CONF_FILE")"
else
    info "$(T inst.conf_kept path="$CONF_FILE")"
fi

# Puerto de la interfaz web: el primero libre desde 10010 (o el que ya usaba esta instalación).
port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
pick_web_port() {
    local p prev="" mine=0
    prev="$(sed -n 's/^RAG_WEB_PORT="\([0-9]*\)".*/\1/p' "$CONF_FILE" 2>/dev/null | tail -1)"
    p="${RAG_WEB_PORT:-${prev:-10010}}"
    have_user_systemd && systemctl --user is-active --quiet rag-mcp.service 2>/dev/null && mine=1
    local sib; sib=" $(grep -ho '"port"[[:space:]]*:[[:space:]]*[0-9]*' "$MCP_DIR"/../*/mcp.json 2>/dev/null | grep -o '[0-9]*$' | tr '\n' ' ')"
    while (( p < 10200 )); do
        if [[ "$sib" == *" $p "* && "$p" != "$PORT" ]]; then p=$((p + 1)); continue; fi   # puerto de otro servidor MCP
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
    info "$(T inst.web url="http://127.0.0.1:${WEB_PORT}/")"
fi


# ----------------------------------------------------- OCR del sistema (apt)
# Código de idioma de Tesseract según el idioma del sistema (LANGUAGE / LC_ALL / LC_MESSAGES / LANG)
os_ocr_lang() {
    local loc="${LC_ALL:-}"
    local lng="${LANGUAGE:-}"
    [[ -z "$loc" || "$loc" == C || "$loc" == POSIX ]] && loc="${lng%%:*}"
    [[ -z "$loc" || "$loc" == C || "$loc" == POSIX ]] && loc="${LC_MESSAGES:-${LANG:-}}"
    loc="${loc%%.*}"; loc="${loc%%@*}"
    local l="${loc%%_*}" r=""
    [[ "$loc" == *_* ]] && r="${loc#*_}"
    case "$l" in
        es) echo spa;; ca) echo cat;; en) echo eng;; fr) echo fra;; de) echo deu;; it) echo ita;; pt) echo por;;
        nl) echo nld;; pl) echo pol;; ru) echo rus;; uk) echo ukr;; tr) echo tur;; sv) echo swe;; da) echo dan;;
        nb|nn|no) echo nor;; fi) echo fin;; cs) echo ces;; ro) echo ron;; hu) echo hun;; el) echo ell;;
        ja) echo jpn;; ko) echo kor;; ar) echo ara;; he) echo heb;; hi) echo hin;; gl) echo glg;; eu) echo eus;;
        zh) case "$r" in TW|HK|MO) echo chi_tra;; *) echo chi_sim;; esac ;;
        *) echo "";;
    esac
}

_ocr_hint() {            # modo KASAII/-y: no se puede usar sudo; si falta Tesseract, se avisa de qué instalar
    command -v tesseract >/dev/null 2>&1 && command -v ocrmypdf >/dev/null 2>&1 && return 0
    local first="${INSTALL_LANGS%%+*}" l
    for l in ${INSTALL_LANGS//+/ }; do [[ "$l" != eng ]] && { first="$l"; break; }; done
    warn "$(T inst.sys_deps code="${first//_/-}" cmd="sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-${first//_/-}")"
}

# Instala (con sudo si hace falta) tesseract, ocrmypdf, ghostscript y los idiomas de $1 ("spa+cat+eng")
install_ocr_system() {
    local langs="$1" code pkg
    if [[ $NO_APT -eq 1 ]]; then
        if [[ "$NO_APT_WHY" == auto ]]; then info "$(T inst.ocr_skipped_auto)"; else info "$(T inst.ocr_skipped why="--no-apt")"; fi
        _ocr_hint; return 0
    fi
    command -v apt-get >/dev/null 2>&1 || { warn "$(T inst.ocr_noapt)"; return 0; }
    local want=(ocrmypdf tesseract-ocr tesseract-ocr-osd ghostscript) missing=()
    for code in ${langs//+/ }; do want+=("tesseract-ocr-${code//_/-}"); done
    for pkg in "${want[@]}"; do dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg"); done
    if [[ ${#missing[@]} -eq 0 ]]; then info "$(T inst.ocr_present langs="$langs")"; return 0; fi
    local SUDO=""
    if [[ $EUID -ne 0 ]]; then
        command -v sudo >/dev/null 2>&1 || { warn "$(T inst.ocr_needroot pkgs="${missing[*]}")"; return 0; }
        SUDO="sudo"
    fi
    info "$(T inst.ocr_installing pkgs="${missing[*]}")"
    if ! $SUDO apt-get install -y --no-install-recommends "${missing[@]}"; then
        warn "$(T inst.ocr_failed1 pkgs="${missing[*]}")"
        warn "$(T inst.ocr_failed2)"
    fi
}

# Idiomas de OCR: lo que el usuario fijó en config.env (línea activa, fuera del bloque gestionado) o, si no, el
# valor por defecto; en ambos casos se instala también el idioma del sistema y eng.
sed '/^# >>> install.sh (gestionado)/,/^# <<< install.sh (gestionado)/d' "$CONF_FILE" > "$CONF_FILE.tmp" && mv "$CONF_FILE.tmp" "$CONF_FILE"
USER_OCR_LANGS="$(sed -n 's/^RAG_OCR_LANGS="\([^"]*\)".*/\1/p' "$CONF_FILE" | tail -1)"
OCR_LANGS="${USER_OCR_LANGS:-spa+cat+eng}"
SYS_LANG="$(os_ocr_lang)"
[[ -n "$SYS_LANG" && "+$OCR_LANGS+" != *"+$SYS_LANG+"* ]] && INSTALL_LANGS="$OCR_LANGS+$SYS_LANG" || INSTALL_LANGS="$OCR_LANGS"
[[ "+$INSTALL_LANGS+" == *"+eng+"* ]] || INSTALL_LANGS="$INSTALL_LANGS+eng"
if [[ -z "$USER_OCR_LANGS" ]]; then OCR_LANGS="$INSTALL_LANGS"
elif [[ "$INSTALL_LANGS" != "$OCR_LANGS" ]]; then
    warn "$(T inst.ocr_langs_warn langs="$OCR_LANGS" code="$SYS_LANG")"
fi
install_ocr_system "$INSTALL_LANGS"

# Bloque gestionado: se reescribe en cada ejecución (lo último gana, también en systemd).
{
    echo '# >>> install.sh (gestionado): no lo edites, se reescribe al reinstalar'
    echo "RAG_HOME=\"$MCP_DIR\""
    [[ -z "$USER_OCR_LANGS" ]] && echo "RAG_OCR_LANGS=\"$OCR_LANGS\""
    if [[ $WITH_WEB -eq 1 ]]; then echo "RAG_WEB=\"1\""; echo "RAG_WEB_PORT=\"$WEB_PORT\""; else echo "RAG_WEB=\"0\""; fi
    # Lo que se QUIERE (modelo y reranker); lo que hay se comprueba en cada arranque (motor, modelos, puertos libres).
    # No se guarda la ruta de llama-server: se busca al arrancar. Si falta algo, la web ofrece la configuración inicial.
    echo "RAG_EMBED_MODEL=\"bge-m3\""
    echo "RAG_EMBED_URL=\"http://127.0.0.1:${EMBED_PORT}/v1/embeddings\""
    echo "EMBED_GGUF=\"$EMBED_DIR/$EMBED_FILE\""
    if [[ $RERANK_ENABLED -eq 1 ]]; then
        echo "RAG_RERANK_URL=\"http://127.0.0.1:${RERANK_PORT}/v1/rerank\""
        echo "RAG_RERANK_MODEL=\"bge-reranker-v2-m3\""
        echo "RERANK_GGUF=\"$RERANK_DIR/$RERANK_FILE\""
    else
        echo "RAG_RERANK_NOTE=\"$RERANK_NOTE\""
    fi
    echo "EMBED_PORT=\"$EMBED_PORT\""      # puerto preferido; si está ocupado se elige otro libre al arrancar
    echo "RERANK_PORT=\"$RERANK_PORT\""
    echo '# <<< install.sh (gestionado)'
} >> "$CONF_FILE"

# ------------------------------------------------- servicio (solo con --service)
if [[ $WITH_SERVICE -eq 1 ]]; then
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_DIR/rag-mcp.service" <<EOF
[Unit]
Description=RAG MCP Server (HTTP streaming, multiidioma) + llama-server auxiliares
After=network.target

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
ExecStart=$START_SH
Restart=on-failure
RestartSec=5
Nice=5
TimeoutStopSec=20

[Install]
WantedBy=default.target
EOF
    remove_old_services_extra() { rm -f "$UNIT_DIR/rag-embed.service" "$UNIT_DIR/rag-rerank.service" "$SCRIPTS_DIR/rag-embed-server.sh" "$SCRIPTS_DIR/rag-rerank-server.sh"; }
    if have_user_systemd; then
        systemctl --user disable --now rag-embed.service rag-rerank.service >/dev/null 2>&1 || true
        remove_old_services_extra
        systemctl --user daemon-reload
        systemctl --user enable rag-mcp.service >/dev/null 2>&1
        systemctl --user restart rag-mcp.service
        for _ in $(seq 1 30); do
            sleep 1
            port_busy "$(read_mcp_port)" && break
        done
        NEWP="$(read_mcp_port)"      # si el 10007 estaba ocupado, el servidor se movió y reescribió mcp.json
        if [[ "$NEWP" != "$PORT" ]]; then warn "$(T inst.port_moved old="$PORT" new="$NEWP")"; PORT="$NEWP"; fi
        if systemctl --user is-active --quiet rag-mcp.service; then info "$(T inst.svc_active)"
        else warn "$(T inst.svc_failed)"; fi
    else
        remove_old_services_extra
        warn "$(T inst.no_systemd1)"
        warn "  systemctl --user daemon-reload && systemctl --user enable --now rag-mcp.service"
    fi
fi

# ----------------------------------------------------------------- avisos finales
if ! command -v ocrmypdf >/dev/null 2>&1 || ! command -v tesseract >/dev/null 2>&1; then
    warn "$(T inst.tess_incomplete1)"
    warn "  $(T inst.tess_incomplete2)"
fi
if [[ -d "$OLD_DATA" ]]; then
    warn "$(T inst.old1 dir="$OLD_DATA")"
    warn "  cp $OLD_DATA/processed/*.pdf $MCP_DIR/inbox/"
    warn "$(T inst.old2 a="$OLD_DATA/venv" b="~/.local/bin/rag-mcp")"
fi

WEB_TXT="$(T inst.web_off)"; [[ -n "$WEB_PORT" ]] && WEB_TXT="http://127.0.0.1:$WEB_PORT/"
echo
echo "$(T inst.done)"
echo "  $(T inst.sum.mcp)http://127.0.0.1:${PORT}/mcp"
echo "  $(T inst.sum.mcpjson path="$MCP_JSON")"
echo "  $(T inst.sum.web url="$WEB_TXT")"
echo "  $(T inst.sum.launcher path="$START_SH")"
echo "  $(T inst.sum.inbox dir="$MCP_DIR/inbox")"
echo "  $(T inst.sum.config path="$CONF_FILE")"
echo "  $(T inst.sum.models a="$EMBED_DIR" b="$RERANK_DIR")"
echo "  $(T inst.sum.cli cmd="$WRAPPER")"
echo "  $(T inst.sum.logs dir="$MCP_DIR/logs/")"
echo
echo "$(T inst.nothing_started)"
echo "$(T inst.by_hand path="$START_SH")"
