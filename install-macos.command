#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
# Instalador de mcp-rag para macOS (doble clic en Finder o ./install-macos.command).
# Prepara Python, Tesseract (OCR), ocrmypdf y llama.cpp con Homebrew y ejecuta install.py.
#
#   ./install-macos.command [--no-brew] [opciones de install.py: --models --with-reranker --no-reranker --no-web
#                            --service --uninstall [--purge]]
#
# Sin Homebrew solo hace falta Python >= 3.10; el resto se puede instalar a mano (ver README).
set -euo pipefail
cd "$(dirname "$0")"

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mxx\033[0m  %s\n' "$*" >&2; [[ -t 0 && -z "${CI:-}" ]] && read -r -p "Pulsa Intro para cerrar… " _ || true; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || die "Este instalador es para macOS. En Linux usa ./install.sh"

USE_BREW=1; ARGS=()
for a in "$@"; do
    case "$a" in
        --no-brew) USE_BREW=0 ;;
        -h|--help) sed -n '4,11p' "$0"; exit 0 ;;
        *) ARGS+=("$a") ;;
    esac
done
UNINSTALL=0; for a in "${ARGS[@]+"${ARGS[@]}"}"; do [[ "$a" == "--uninstall" ]] && UNINSTALL=1; done

# Homebrew (en Apple Silicon vive en /opt/homebrew y no siempre está en el PATH de Finder)
if ! command -v brew >/dev/null 2>&1; then
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && eval "$("$b" shellenv)" && break; done
fi
HAVE_BREW=0; command -v brew >/dev/null 2>&1 && HAVE_BREW=1

find_python() {
    local c
    for c in python3.13 python3.12 python3.11 python3.10 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            command -v "$c"; return 0
        fi
    done
    return 1
}

brew_install() {          # brew_install formula…  (solo las que faltan)
    local missing=() f
    for f in "$@"; do brew list --formula "$f" >/dev/null 2>&1 || missing+=("$f"); done
    [[ ${#missing[@]} -eq 0 ]] && return 0
    info "Homebrew: instalando ${missing[*]}"
    brew install "${missing[@]}" || warn "brew no pudo instalar: ${missing[*]} (puedes hacerlo a mano: brew install ${missing[*]})"
}

if [[ $UNINSTALL -eq 0 ]]; then
    if [[ $USE_BREW -eq 1 && $HAVE_BREW -eq 1 ]]; then
        find_python >/dev/null 2>&1 || brew_install python@3.12
        brew_install tesseract ocrmypdf llama.cpp
        # (los idiomas de Tesseract los descarga install.py: solo los necesarios, no los ~600 MB de tesseract-lang)
    elif [[ $USE_BREW -eq 1 ]]; then
        warn "Homebrew no está instalado (https://brew.sh). Sin él no se instalan Tesseract ni llama.cpp:"
        warn "  el OCR usará el motor de respaldo (RapidOCR, sin tildes fiables) y no habrá búsqueda semántica."
        warn "  Instala Homebrew y vuelve a ejecutar este script para tenerlo todo."
    fi
fi

PY="$(find_python)" || die "Falta Python >= 3.10. Instálalo (brew install python@3.12 o https://www.python.org/downloads/macos/) y repite."
info "Python: $("$PY" --version) ($PY)"
"$PY" -c 'import venv, ensurepip' 2>/dev/null || die "Tu Python no trae el módulo venv."

rc=0
"$PY" install.py "${ARGS[@]+"${ARGS[@]}"}" || rc=$?
if [[ -t 0 && -z "${CI:-}" ]]; then read -r -p "Hecho. Pulsa Intro para cerrar… " _ || true; fi
exit $rc
