#!/usr/bin/env bash
# =============================================================================
#  run.sh — Readar local dev launcher (laptop-safe, no root, no systemd)
#
#  Usage:
#    chmod +x run.sh
#    ./run.sh
#
#  First run: creates a venv in ./venv and installs dependencies.
#  Subsequent runs: activates the existing venv and starts the bot.
#
#  To stop: Ctrl+C  (sends SIGINT → graceful shutdown)
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/venv"
PYTHON="python3"

# Colour helpers
GREEN='\033[0;32m'; CYAN='\033[0;36m'; YELLOW='\033[1;33m'; RESET='\033[0m'
info()    { echo -e "${CYAN}[readar]${RESET} $*"; }
success() { echo -e "${GREEN}[readar]${RESET} $*"; }
warn()    { echo -e "${YELLOW}[readar]${RESET} $*"; }

# ---------------------------------------------------------------------------
# Check .env exists
# ---------------------------------------------------------------------------
if [[ ! -f "${SCRIPT_DIR}/.env" ]]; then
    warn ".env not found. Creating from template…"
    cp "${SCRIPT_DIR}/.env.example" "${SCRIPT_DIR}/.env"
    echo ""
    echo "  Please fill in your credentials in: ${SCRIPT_DIR}/.env"
    echo "  Then run ./run.sh again."
    exit 1
fi

# ---------------------------------------------------------------------------
# Create venv on first run
# ---------------------------------------------------------------------------
if [[ ! -d "${VENV_DIR}" ]]; then
    info "First run — setting up virtual environment…"
    "$PYTHON" -m venv "${VENV_DIR}"
    success "Venv created at ${VENV_DIR}"

    info "Installing Python dependencies…"
    "${VENV_DIR}/bin/pip" install --quiet --upgrade pip
    "${VENV_DIR}/bin/pip" install --quiet -r "${SCRIPT_DIR}/requirements.txt"
    success "Dependencies installed."

    info "Installing Playwright Chromium (this may take a few minutes)…"
    "${VENV_DIR}/bin/playwright" install chromium
    # Note: --with-deps is for servers; on a desktop Linux the system libs
    # are already present. If Chromium fails to launch, run:
    #   ./venv/bin/playwright install --with-deps chromium
    success "Chromium installed."
    echo ""
fi

# ---------------------------------------------------------------------------
# Sync dependencies
# ---------------------------------------------------------------------------
info "Checking dependencies…"
if ! "${VENV_DIR}/bin/python" -c "import aiohttp, aiosqlite, playwright, google.generativeai, PIL, dotenv" 2>/dev/null; then
    info "Missing packages detected. Installing…"
    "${VENV_DIR}/bin/pip" install -r "${SCRIPT_DIR}/requirements.txt"
    info "Syncing Playwright browsers…"
    "${VENV_DIR}/bin/playwright" install chromium
fi

# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
info "Starting Readar… (Ctrl+C to stop)"
echo ""

exec "${VENV_DIR}/bin/python" "${SCRIPT_DIR}/main.py"
