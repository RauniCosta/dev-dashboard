#!/usr/bin/env bash
set -euo pipefail

echo "Removendo Dev Dashboard da inicializacao..."

rm -f "$HOME/.local/bin/dev-dashboard"

BASH_PROFILE="$HOME/.bash_profile"
if [ -f "$BASH_PROFILE" ]; then
  python3 - "$BASH_PROFILE" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
cleaned = re.sub(
    r"\n?# >>> dev-dashboard tty1 >>>.*?# <<< dev-dashboard tty1 <<<\n?",
    "\n",
    txt,
    flags=re.S,
)
p.write_text(cleaned.rstrip() + "\n" if cleaned.strip() else "", encoding="utf-8")
PY
  echo "  Bloco tty1 removido de $BASH_PROFILE"
fi

if [ -f "$HOME/.config/systemd/user/dev-dashboard-web.service" ]; then
  systemctl --user disable --now dev-dashboard-web.service 2>/dev/null || true
  rm -f "$HOME/.config/systemd/user/dev-dashboard-web.service"
  systemctl --user daemon-reload 2>/dev/null || true
  echo "  Servico web removido."
fi

if [ -f "/etc/systemd/system/getty@tty1.service.d/autologin.conf" ]; then
  echo "  Para remover tambem o autologin do tty1, execute:"
  echo "    sudo rm -f /etc/systemd/system/getty@tty1.service.d/autologin.conf && sudo systemctl daemon-reload"
fi

echo "Desinstalacao concluida. Os arquivos do projeto em $(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd) foram mantidos."
