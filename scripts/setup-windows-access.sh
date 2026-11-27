#!/usr/bin/env bash
set -euo pipefail

TARGET_USER="${USER:-$(id -un)}"
PROJECTS_DIR="/home/${TARGET_USER}/dev/projects"
INCLUDE_HOME=0

for arg in "$@"; do
  case "$arg" in
    --include-home) INCLUDE_HOME=1 ;;
    -h|--help)
      cat <<'EOF'
Uso: ./scripts/setup-windows-access.sh [--include-home]

Configura acesso remoto do Windows para este computador (nt-dev):
  1. Garante OpenSSH ativo + keepalive para VS Code Remote-SSH
  2. Instala e configura Samba (SMB2/3) compartilhando ~/dev/projects
  3. Instala Avahi (mDNS) para acessar por nome: nt-dev.local

Opcoes:
  --include-home  Tambem compartilha /home/<usuario> alem de ~/dev/projects
EOF
      exit 0
      ;;
    *)
      echo "Opcao desconhecida: $arg (use --help)" >&2
      exit 1
      ;;
  esac
done

echo "[1/5] Verificando e otimizando OpenSSH para VS Code Remote-SSH..."
sudo systemctl enable --now ssh
sudo mkdir -p /etc/ssh/sshd_config.d
sudo tee /etc/ssh/sshd_config.d/99-vscode-keepalive.conf >/dev/null <<'EOF'
# Mantem conexoes do VS Code Remote-SSH estaveis no Wi-Fi
ClientAliveInterval 60
ClientAliveCountMax 3
TCPKeepAlive yes
AllowTcpForwarding yes
EOF
sudo sshd -t
sudo systemctl reload ssh

echo "[2/5] Instalando Samba (compartilhamento Windows) e Avahi (nt-dev.local)..."
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends samba avahi-daemon

echo "[3/5] Configurando /etc/samba/smb.conf (leve, SMB2/3, sem impressoras)..."
if [ -f /etc/samba/smb.conf ] && [ ! -f /etc/samba/smb.conf.orig ]; then
  sudo cp /etc/samba/smb.conf /etc/samba/smb.conf.orig
fi

SMB_EXTRA=""
if [ "$INCLUDE_HOME" -eq 1 ]; then
  SMB_EXTRA=$(cat <<EOF

[home-${TARGET_USER}]
   comment = Home de ${TARGET_USER} (nt-dev)
   path = /home/${TARGET_USER}
   browseable = yes
   read only = no
   valid users = ${TARGET_USER}
   force user = ${TARGET_USER}
   create mask = 0644
   directory mask = 0755
EOF
)
fi

sudo tee /etc/samba/smb.conf >/dev/null <<EOF
[global]
   workgroup = WORKGROUP
   server string = nt-dev (%h)
   server role = standalone server
   server min protocol = SMB2
   map to guest = never
   disable spoolss = yes
   load printers = no
   printing = bsd
   printcap name = /dev/null
   log file = /var/log/samba/log.%m
   max log size = 500

[projetos]
   comment = Projetos de Desenvolvimento (nt-dev)
   path = ${PROJECTS_DIR}
   browseable = yes
   read only = no
   valid users = ${TARGET_USER}
   force user = ${TARGET_USER}
   create mask = 0644
   directory mask = 0755
   veto files = /.DS_Store/Thumbs.db/
${SMB_EXTRA}
EOF

sudo testparm -s >/dev/null

echo "[4/5] Defina a senha do Samba para o usuario '${TARGET_USER}' (usada pelo Windows):"
sudo smbpasswd -a "${TARGET_USER}"
sudo smbpasswd -e "${TARGET_USER}"

echo "[5/5] Ativando servicos Samba e Avahi..."
sudo systemctl enable --now smbd avahi-daemon
sudo systemctl restart smbd

HOST_NAME="$(hostname)"
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"

cat <<EOF

====================================================================
ACESSO WINDOWS CONFIGURADO COM SUCESSO!
====================================================================

1) Pastas no Explorador de Arquivos do Windows (Win+R ou barra de endereco):
   \\\\${LAN_IP:-<IP>}\\projetos
   ou
   \\\\${HOST_NAME}.local\\projetos

   Login: ${TARGET_USER}  |  Senha: (a senha definida no smbpasswd acima)
   Dica: clique com botao direito -> "Mapear unidade de rede..." (ex: Z:)
         para abrir os arquivos direto no VS Code do Windows sem pesar na CPU do ${HOST_NAME}.

2) VS Code Remote-SSH (no Windows):
   - Instale a extensao oficial: "Remote - SSH" (ms-vscode-remote.remote-ssh)
   - Conecte em: ${TARGET_USER}@${LAN_IP:-<IP>}  (ou ${TARGET_USER}@${HOST_NAME}.local)
   - Pasta dos projetos: ${PROJECTS_DIR}

EOF
