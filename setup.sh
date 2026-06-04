#!/usr/bin/env bash
# =============================================================================
#  setup.sh — Readar Visual Arbitrage System — Full Automated Installer
#  Target OS: Debian 12 "Bookworm" (also works on Ubuntu 22.04+)
#
#  Usage (as root, or a sudo-capable user):
#    chmod +x setup.sh
#    sudo ./setup.sh
#
#  What this script does:
#    1. Validates the OS and user context
#    2. Installs all system-level apt packages Chromium needs
#    3. Creates a dedicated 'readar' system user
#    4. Copies project files to /opt/readar
#    5. Creates a Python virtual environment and installs pip dependencies
#    6. Runs `playwright install --with-deps chromium`
#    7. Generates .env interactively (prompts for your API keys)
#    8. Smoke-tests the Telegram connection
#    9. Installs and enables the systemd service
#   10. Prints a colour-coded success summary
# =============================================================================

set -euo pipefail

# ─── Colour helpers ───────────────────────────────────────────────────────────
RED='\033[0;31m';  GREEN='\033[0;32m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; BOLD='\033[1m';     RESET='\033[0m'

info()    { echo -e "${CYAN}[INFO]${RESET}  $*"; }
success() { echo -e "${GREEN}[OK]${RESET}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${RESET}  $*"; }
error()   { echo -e "${RED}[ERROR]${RESET} $*" >&2; }
die()     { error "$*"; exit 1; }
header()  { echo -e "\n${BOLD}${CYAN}══════════════════════════════════════════${RESET}"; \
            echo -e "${BOLD}${CYAN}  $*${RESET}"; \
            echo -e "${BOLD}${CYAN}══════════════════════════════════════════${RESET}\n"; }

# ─── Configuration ────────────────────────────────────────────────────────────
READAR_USER="readar"
INSTALL_DIR="/opt/readar"
SERVICE_NAME="readar"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
PYTHON_BIN="python3"
VENV_DIR="${INSTALL_DIR}/venv"
LOG_FILE="/var/log/readar-setup.log"

# Source directory — where setup.sh lives (the project root)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ─── Logging: tee all output to log file ─────────────────────────────────────
exec > >(tee -a "$LOG_FILE") 2>&1
info "Full setup log → $LOG_FILE"

# =============================================================================
# STEP 0 — Pre-flight checks
# =============================================================================
header "Step 0 · Pre-flight Checks"

# Must be root
[[ $EUID -eq 0 ]] || die "This script must be run as root (use: sudo ./setup.sh)"

# Check Debian/Ubuntu
if [[ -f /etc/os-release ]]; then
    # shellcheck source=/dev/null
    source /etc/os-release
    if [[ "$ID" != "debian" && "$ID" != "ubuntu" ]]; then
        warn "Detected OS: $PRETTY_NAME — this script is tested on Debian 12 / Ubuntu 22.04."
        warn "Continuing anyway, but some apt package names may differ."
    else
        success "OS: $PRETTY_NAME"
    fi
fi

# Check Python 3.11+
PY_VERSION=$($PYTHON_BIN --version 2>&1 | awk '{print $2}')
PY_MAJOR=$(echo "$PY_VERSION" | cut -d. -f1)
PY_MINOR=$(echo "$PY_VERSION" | cut -d. -f2)

if [[ "$PY_MAJOR" -lt 3 ]] || [[ "$PY_MAJOR" -eq 3 && "$PY_MINOR" -lt 10 ]]; then
    die "Python 3.10+ required. Found: $PY_VERSION\nInstall with: apt install python3.11"
fi
success "Python $PY_VERSION found at $(which $PYTHON_BIN)"

# Confirm project files are present in the script's directory
REQUIRED_FILES=("main.py" "config.py" "database.py" "scraper.py" "analyzer.py" "notifier.py" "requirements.txt" ".env.example")
for f in "${REQUIRED_FILES[@]}"; do
    [[ -f "${SCRIPT_DIR}/${f}" ]] || die "Required project file not found: ${SCRIPT_DIR}/${f}"
done
success "All required project files present."

# =============================================================================
# STEP 1 — System packages
# =============================================================================
header "Step 1 · Installing System Packages"

info "Running apt update…"
apt-get update -qq

APT_PACKAGES=(
    # Python toolchain
    python3-venv
    python3-pip
    # Network utilities
    curl
    wget
    ca-certificates
    # Chromium headless runtime libraries (Playwright needs these)
    libnss3
    libnspr4
    libatk1.0-0
    libatk-bridge2.0-0
    libcups2
    libdrm2
    libxkbcommon0
    libxcomposite1
    libxdamage1
    libxfixes3
    libxrandr2
    libgbm1
    libasound2
    libpango-1.0-0
    libcairo2
    libx11-xcb1
    libxcb-dri3-0
    fonts-liberation
    fonts-noto-color-emoji
    # Process management
    procps
)

info "Installing ${#APT_PACKAGES[@]} packages…"
apt-get install -y --no-install-recommends "${APT_PACKAGES[@]}" \
    2>&1 | grep -E "(Setting up|already installed|newly installed)" || true

success "System packages installed."

# =============================================================================
# STEP 2 — Create dedicated user
# =============================================================================
header "Step 2 · Creating System User '${READAR_USER}'"

if id "$READAR_USER" &>/dev/null; then
    warn "User '${READAR_USER}' already exists — skipping creation."
else
    useradd \
        --system \
        --create-home \
        --home-dir "/home/${READAR_USER}" \
        --shell /bin/bash \
        --comment "Readar Visual Arbitrage Bot" \
        "$READAR_USER"
    success "User '${READAR_USER}' created."
fi

# =============================================================================
# STEP 3 — Copy project files to install directory
# =============================================================================
header "Step 3 · Installing Project to ${INSTALL_DIR}"

info "Creating install directory…"
mkdir -p "$INSTALL_DIR"
mkdir -p "${INSTALL_DIR}/data"       # SQLite DB lives here
mkdir -p "${INSTALL_DIR}/logs"

info "Copying project files…"
# Copy all .py files, requirements, and support files (exclude venv / .env / __pycache__)
rsync -av --exclude='venv' --exclude='.env' --exclude='__pycache__' \
      --exclude='*.pyc' --exclude='.git' --exclude='data' \
      "${SCRIPT_DIR}/" "${INSTALL_DIR}/" \
    2>&1 | grep -v "/$" || true

# Fix ownership
chown -R "${READAR_USER}:${READAR_USER}" "$INSTALL_DIR"
chmod 750 "$INSTALL_DIR"

success "Project files installed to ${INSTALL_DIR}"

# =============================================================================
# STEP 4 — Python virtual environment
# =============================================================================
header "Step 4 · Creating Python Virtual Environment"

if [[ -d "${VENV_DIR}" ]]; then
    warn "Venv already exists at ${VENV_DIR} — skipping creation."
else
    info "Creating venv…"
    sudo -u "$READAR_USER" $PYTHON_BIN -m venv "$VENV_DIR"
    success "Venv created."
fi

VENV_PIP="${VENV_DIR}/bin/pip"
VENV_PYTHON="${VENV_DIR}/bin/python"

info "Upgrading pip…"
sudo -u "$READAR_USER" "$VENV_PIP" install --quiet --upgrade pip

info "Installing Python dependencies from requirements.txt…"
sudo -u "$READAR_USER" "$VENV_PIP" install --quiet -r "${INSTALL_DIR}/requirements.txt"
success "Python dependencies installed."

# =============================================================================
# STEP 5 — Install Playwright + Chromium
# =============================================================================
header "Step 5 · Installing Playwright Chromium (with system deps)"

info "This may take 2–5 minutes on a slow connection…"

# playwright install --with-deps must run as the service user so the browser
# binary lands in /home/readar/.cache/ms-playwright (the default location).
sudo -u "$READAR_USER" HOME="/home/${READAR_USER}" \
    "${VENV_DIR}/bin/playwright" install --with-deps chromium

success "Playwright Chromium installed."

# Quick smoke-test: launch chromium and visit example.com
info "Running Chromium smoke test…"
CHROMIUM_TEST=$(sudo -u "$READAR_USER" HOME="/home/${READAR_USER}" \
    "$VENV_PYTHON" -c "
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=['--no-sandbox'])
    pg = b.new_page()
    pg.goto('https://example.com', timeout=15000)
    title = pg.title()
    b.close()
    print(title)
" 2>/dev/null)

if [[ "$CHROMIUM_TEST" == "Example Domain" ]]; then
    success "Chromium headless OK (title: '$CHROMIUM_TEST')"
else
    warn "Chromium test returned unexpected title: '$CHROMIUM_TEST'"
    warn "Playwright may still work — continue and check readar.log if issues arise."
fi

# =============================================================================
# STEP 6 — Interactive .env configuration
# =============================================================================
header "Step 6 · Configuring API Credentials"

ENV_FILE="${INSTALL_DIR}/.env"

if [[ -f "$ENV_FILE" ]]; then
    warn ".env already exists at ${ENV_FILE}"
    read -rp "  Overwrite it with new credentials? [y/N] " OVERWRITE_ENV
    if [[ ! "$OVERWRITE_ENV" =~ ^[Yy]$ ]]; then
        info "Keeping existing .env — skipping credential entry."
        SKIP_ENV=true
    else
        SKIP_ENV=false
    fi
else
    SKIP_ENV=false
fi

if [[ "$SKIP_ENV" == "false" ]]; then
    echo ""
    echo -e "${BOLD}── API Credentials ─────────────────────────────────────────${RESET}"
    echo -e "  ${CYAN}GEMINI_API_KEY${RESET}      → https://aistudio.google.com/app/apikey"
    echo -e "  ${CYAN}TELEGRAM_BOT_TOKEN${RESET}  → Message @BotFather on Telegram → /newbot"
    echo -e "  ${CYAN}TELEGRAM_CHAT_ID${RESET}    → Message @userinfobot on Telegram → copy 'Id'"
    echo ""

    read -rp "  Enter your GEMINI_API_KEY:       " GEMINI_KEY
    read -rp "  Enter your TELEGRAM_BOT_TOKEN:   " TG_TOKEN
    read -rp "  Enter your TELEGRAM_CHAT_ID:     " TG_CHAT

    # Validate non-empty
    [[ -n "$GEMINI_KEY" ]]  || die "GEMINI_API_KEY cannot be empty."
    [[ -n "$TG_TOKEN" ]]    || die "TELEGRAM_BOT_TOKEN cannot be empty."
    [[ -n "$TG_CHAT" ]]     || die "TELEGRAM_CHAT_ID cannot be empty."

    echo ""
    echo -e "${BOLD}── Search Area ─────────────────────────────────────────────${RESET}"
    echo -e "  City slug examples : roma, milano, napoli, torino, firenze, bologna"
    echo -e "  Region examples    : lazio, lombardia, campania, piemonte, toscana"
    echo ""

    read -rp "  City (slug, e.g. 'roma'):                " SEARCH_CITY_INPUT
    read -rp "  Region (slug, e.g. 'lazio'):             " SEARCH_REGION_INPUT
    read -rp "  Max price in euros  [default: 500000]:  " SEARCH_MAX_PRICE_INPUT
    read -rp "  Min size in sqm     [default: 50]:      " SEARCH_MIN_SQM_INPUT

    # Apply defaults for optional fields
    SEARCH_CITY_INPUT=${SEARCH_CITY_INPUT:-roma}
    SEARCH_REGION_INPUT=${SEARCH_REGION_INPUT:-lazio}
    SEARCH_MAX_PRICE_INPUT=${SEARCH_MAX_PRICE_INPUT:-500000}
    SEARCH_MIN_SQM_INPUT=${SEARCH_MIN_SQM_INPUT:-50}

    # Normalise to lowercase, strip spaces
    SEARCH_CITY_INPUT=$(echo "$SEARCH_CITY_INPUT" | tr '[:upper:]' '[:lower:]' | xargs)
    SEARCH_REGION_INPUT=$(echo "$SEARCH_REGION_INPUT" | tr '[:upper:]' '[:lower:]' | xargs)

    echo ""
    info "Search will target: ${SEARCH_CITY_INPUT} (${SEARCH_REGION_INPUT}), max €${SEARCH_MAX_PRICE_INPUT}, min ${SEARCH_MIN_SQM_INPUT}m²"

    # Write .env
    cat > "$ENV_FILE" <<EOF
# Readar — generated by setup.sh on $(date '+%Y-%m-%d %H:%M:%S')
GEMINI_API_KEY=${GEMINI_KEY}
TELEGRAM_BOT_TOKEN=${TG_TOKEN}
TELEGRAM_CHAT_ID=${TG_CHAT}
LOG_LEVEL=INFO

# Search area — edit these and run: systemctl restart readar
SEARCH_CITY=${SEARCH_CITY_INPUT}
SEARCH_REGION=${SEARCH_REGION_INPUT}
SEARCH_MAX_PRICE=${SEARCH_MAX_PRICE_INPUT}
SEARCH_MIN_SQM=${SEARCH_MIN_SQM_INPUT}
EOF

    chmod 600 "$ENV_FILE"
    chown "${READAR_USER}:${READAR_USER}" "$ENV_FILE"
    success ".env written and locked to owner-read-only (chmod 600)."
fi

# =============================================================================
# STEP 7 — Telegram smoke test
# =============================================================================
header "Step 7 · Telegram Connectivity Smoke Test"

info "Sending a test alert to your Telegram chat…"
TG_TEST_RESULT=$(sudo -u "$READAR_USER" HOME="/home/${READAR_USER}" \
    "$VENV_PYTHON" "${INSTALL_DIR}/test_notifier.py" 2>&1)

if echo "$TG_TEST_RESULT" | grep -q "delivered successfully"; then
    success "Telegram alert delivered! Check your phone. ✅"
else
    warn "Telegram test output:"
    echo "$TG_TEST_RESULT"
    warn "If no message arrived, double-check TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
    warn "You can re-run the test anytime: sudo -u readar ${VENV_PYTHON} ${INSTALL_DIR}/test_notifier.py"
fi

# =============================================================================
# STEP 8 — Generate & install systemd service
# =============================================================================
header "Step 8 · Installing systemd Service"

info "Writing ${SERVICE_FILE}…"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Readar – Real Estate Visual Arbitrage Bot
Documentation=file://${INSTALL_DIR}/walkthrough.md
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${READAR_USER}
Group=${READAR_USER}

WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=${INSTALL_DIR}/.env

# HOME must be set so Playwright finds its Chromium binary in ~/.cache/ms-playwright
Environment=HOME=/home/${READAR_USER}

ExecStart=${VENV_DIR}/bin/python ${INSTALL_DIR}/main.py

Restart=on-failure
RestartSec=30s
StartLimitInterval=300s
StartLimitBurst=5

StandardOutput=journal
StandardError=journal
SyslogIdentifier=${SERVICE_NAME}

# Security hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=${INSTALL_DIR}
ReadWritePaths=/home/${READAR_USER}/.cache

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME"
success "Service '${SERVICE_NAME}' installed and enabled (auto-start on boot)."

# =============================================================================
# STEP 9 — Start the service
# =============================================================================
header "Step 9 · Starting Readar"

systemctl start "$SERVICE_NAME"
sleep 3   # give it a moment to initialise

SERVICE_STATUS=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)
if [[ "$SERVICE_STATUS" == "active" ]]; then
    success "Readar is running! (systemctl status ${SERVICE_NAME})"
else
    warn "Service status: $SERVICE_STATUS"
    warn "Check logs: journalctl -u ${SERVICE_NAME} -n 50"
fi

# =============================================================================
# STEP 10 — Summary
# =============================================================================
header "🎉  Setup Complete"

echo -e "${BOLD}Installation summary:${RESET}"
echo ""
echo -e "  Install directory   : ${CYAN}${INSTALL_DIR}${RESET}"
echo -e "  Database            : ${CYAN}${INSTALL_DIR}/data/readar.db${RESET}"
echo -e "  Application log     : ${CYAN}${INSTALL_DIR}/readar.log${RESET}"
echo -e "  Setup log           : ${CYAN}${LOG_FILE}${RESET}"
echo -e "  systemd service     : ${CYAN}${SERVICE_FILE}${RESET}"
echo -e "  Credentials file    : ${CYAN}${INSTALL_DIR}/.env${RESET}"
echo ""
echo -e "${BOLD}Useful commands:${RESET}"
echo ""
echo -e "  ${GREEN}View live logs        :${RESET}  journalctl -u ${SERVICE_NAME} -f"
echo -e "  ${GREEN}Stop the bot          :${RESET}  systemctl stop ${SERVICE_NAME}"
echo -e "  ${GREEN}Restart the bot       :${RESET}  systemctl restart ${SERVICE_NAME}"
echo -e "  ${GREEN}Check bot status      :${RESET}  systemctl status ${SERVICE_NAME}"
echo -e "  ${GREEN}Re-run Telegram test  :${RESET}  sudo -u ${READAR_USER} ${VENV_PYTHON} ${INSTALL_DIR}/test_notifier.py"
echo -e "  ${GREEN}Edit search area      :${RESET}  nano ${INSTALL_DIR}/.env && systemctl restart ${SERVICE_NAME}"
echo -e "  ${GREEN}Edit credentials      :${RESET}  nano ${INSTALL_DIR}/.env && systemctl restart ${SERVICE_NAME}"
echo ""
echo -e "${BOLD}${GREEN}Readar is live. You will receive Telegram alerts when bad-photo listings are found.${RESET}"
echo ""
