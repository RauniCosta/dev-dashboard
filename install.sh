#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
DASH_BIN="$PROJECT_DIR/dev-dashboard"
HOOK_PY="$PROJECT_DIR/dev_dashboard/agy_hook.py"

ENABLE_AUTOLOGIN=0
ENABLE_WEB=0

for arg in "$@"; do
  case "$arg" in
    --autologin) ENABLE_AUTOLOGIN=1 ;;
    --web)       ENABLE_WEB=1 ;;
    -h|--help)
      cat <<'EOF'
Uso: ./install.sh [--autologin] [--web]

Opcoes:
  --autologin  Configura login automatico no tty1 (requer sudo) para abrir o
               dashboard imediatamente ao ligar a maquina.
  --web        Ativa tambem o servico web leve na porta 8787 (systemd --user).
EOF
      exit 0
      ;;
    *)
      echo "Opcao desconhecida: $arg (use --help)" >&2
      exit 1
      ;;
  esac
done

echo "[1/4] Configurando executaveis em $BIN_DIR..."
chmod +x "$DASH_BIN" "$HOOK_PY" "$PROJECT_DIR/install.sh" "$PROJECT_DIR/uninstall.sh"
mkdir -p "$BIN_DIR"
ln -sf "$DASH_BIN" "$BIN_DIR/dev-dashboard"

echo "[2/4] Configurando hook de telemetria de tokens do Antigravity (statusLine)..."
python3 "$DASH_BIN" --install-hook || echo "  Aviso: configure o hook manualmente depois com: dev-dashboard --install-hook"

echo "[3/4] Configurando inicializacao automatica como tela principal no tty1..."
BASH_PROFILE="$HOME/.bash_profile"
touch "$BASH_PROFILE"

# Remove bloco antigo se ja existir (instalacao idempotente)
python3 - "$BASH_PROFILE" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8") if p.exists() else ""
cleaned = re.sub(
    r"\n?# >>> dev-dashboard tty1 >>>.*?# <<< dev-dashboard tty1 <<<\n?",
    "\n",
    txt,
    flags=re.S,
)
p.write_text(cleaned.rstrip() + "\n" if cleaned.strip() else "", encoding="utf-8")
PY

cat >> "$BASH_PROFILE" <<EOF

# >>> dev-dashboard tty1 >>>
# Garante carregamento do ambiente padrao do usuario
[ -f "\$HOME/.profile" ] && . "\$HOME/.profile"
[ -f "\$HOME/.bashrc" ] && . "\$HOME/.bashrc"
export PATH="\$HOME/.local/bin:\$PATH"

# Abre o Dev Dashboard automaticamente como tela principal apenas no tty1 local
if [ -z "\${SSH_CONNECTION:-}" ] && [ -z "\${TMUX:-}" ] && [ "\$(tty 2>/dev/null)" = "/dev/tty1" ]; then
  if [ -x "\$HOME/.local/bin/dev-dashboard" ]; then
    "\$HOME/.local/bin/dev-dashboard"
  fi
fi
# <<< dev-dashboard tty1 <<<
EOF

if [ "$ENABLE_AUTOLOGIN" -eq 1 ]; then
  echo "[4/4] Configurando autologin no tty1 via systemd (requer sudo)..."
  TARGET_USER="${USER:-$(id -un)}"
  sudo mkdir -p /etc/systemd/system/getty@tty1.service.d
  sudo tee /etc/systemd/system/getty@tty1.service.d/autologin.conf >/dev/null <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin ${TARGET_USER} --noclear %I \$TERM
EOF
  sudo systemctl daemon-reload
  echo "  Autologin configurado para usuario '${TARGET_USER}' em /dev/tty1."
else
  echo "[4/4] Autologin nao solicitado (o dashboard abrira logo apos o login no tty1)."
  echo "      Para abrir direto no boot sem digitar senha, rode: ./install.sh --autologin"
fi

if [ "$ENABLE_WEB" -eq 1 ]; then
  echo "[Extra] Configurando servico systemd --user para o dashboard web (:8787)..."
  UNIT_DIR="$HOME/.config/systemd/user"
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/dev-dashboard-web.service" <<EOF
[Unit]
Description=Dev Dashboard Lightweight Web Server
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 ${DASH_BIN} --web --port 8787
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now dev-dashboard-web.service
  echo "  Dashboard web ativo em http://$(hostname -I 2>/dev/null | awk '{print $1}'):8787"
fi

echo
echo "Instalacao concluida!"
echo "  - Testar agora: dev-dashboard"
echo "  - Snapshot rapido: dev-dashboard --once"
echo "  - Dica: Alt+F2 abre um segundo terminal normal a qualquer momento."
