#!/usr/bin/env bash
set -euo pipefail

TARGET_USER="${USER:-$(id -un)}"
HOST_NAME="$(hostname)"
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
EXTRA_DOMAINS=""

for arg in "$@"; do
  case "$arg" in
    --ip=*)      LAN_IP="${arg#--ip=}" ;;
    --domains=*) EXTRA_DOMAINS="${arg#--domains=}" ;;
    -h|--help)
      cat <<'EOF'
Uso: ./scripts/setup-local-ssl.sh [--ip=192.168.x.x] [--domains=a.local,b.local]

Configura SSL/HTTPS local para TODOS os sites do servidor (nt-dev):
  1. Cria uma Autoridade Certificadora (CA) raiz local (10 anos) em /etc/ssl/nt-dev-ca/
  2. Gera certificado SSL Wildcard + IP (825 dias) cobrindo:
     - nt-dev.local, *.nt-dev.local, nt-dev, *.nt-dev, localhost, *.localhost
     - 127.0.0.1 e o IP atual da rede local
  3. Instala a CA raiz no Debian (update-ca-certificates) e copia a CA publica
     para ~/dev/projects/nt-dev-root-ca.crt (facil instalacao no Windows via Samba)
  4. Instala e configura Nginx como proxy reverso HTTPS leve (:443 -> :8787)
  5. Instala o comando auxiliar 'nt-dev-site' para publicar qualquer site local com HTTPS
EOF
      exit 0
      ;;
    *)
      echo "Opcao desconhecida: $arg (use --help)" >&2
      exit 1
      ;;
  esac
done

CA_DIR="/etc/ssl/nt-dev-ca"
CA_KEY="${CA_DIR}/nt-dev-root-ca.key"
CA_CRT="${CA_DIR}/nt-dev-root-ca.crt"
SRV_KEY="${CA_DIR}/nt-dev-wildcard.key"
SRV_CSR="${CA_DIR}/nt-dev-wildcard.csr"
SRV_CRT="${CA_DIR}/nt-dev-wildcard.crt"
SAN_EXT="${CA_DIR}/san.ext"
PUB_EXPORT="/home/${TARGET_USER}/dev/projects/nt-dev-root-ca.crt"

echo "[1/6] Instalando Nginx e utilitarios de certificado..."
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends nginx openssl ca-certificates

echo "[2/6] Criando CA Raiz Local em ${CA_DIR}..."
sudo mkdir -p "${CA_DIR}"
sudo chmod 755 "${CA_DIR}"

if [ ! -f "${CA_KEY}" ] || [ ! -f "${CA_CRT}" ]; then
  sudo openssl genrsa -out "${CA_KEY}" 4096
  sudo chmod 600 "${CA_KEY}"
  sudo openssl req -x509 -new -nodes -key "${CA_KEY}" -sha256 -days 3650 \
    -subj "/C=BR/O=${HOST_NAME} Local Dev/CN=${HOST_NAME} Local Root CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,digitalSignature,cRLSign,keyCertSign" \
    -out "${CA_CRT}"
  sudo chmod 644 "${CA_CRT}"
  echo "  Nova CA Raiz criada."
else
  echo "  CA Raiz existente preservada (nao sera preciso reinstalar no Windows)."
fi

echo "[3/6] Gerando certificado SSL Wildcard + IP (valido por 825 dias)..."
SAN_LINES=$(cat <<EOF
DNS.1 = ${HOST_NAME}.local
DNS.2 = *.${HOST_NAME}.local
DNS.3 = ${HOST_NAME}
DNS.4 = *.${HOST_NAME}
DNS.5 = localhost
DNS.6 = *.localhost
IP.1 = 127.0.0.1
IP.2 = ::1
EOF
)

if [ -n "${LAN_IP}" ]; then
  SAN_LINES="${SAN_LINES}
IP.3 = ${LAN_IP}"
fi

if [ -n "${EXTRA_DOMAINS}" ]; then
  IDX=7
  IFS=',' read -ra DOM_ARR <<< "${EXTRA_DOMAINS}"
  for d in "${DOM_ARR[@]}"; do
    d_trim="$(echo "$d" | xargs)"
    if [ -n "${d_trim}" ]; then
      SAN_LINES="${SAN_LINES}
DNS.${IDX} = ${d_trim}"
      IDX=$((IDX + 1))
    fi
  done
fi

sudo tee "${SAN_EXT}" >/dev/null <<EOF
authorityKeyIdentifier=keyid,issuer
basicConstraints=CA:FALSE
keyUsage=digitalSignature,nonRepudiation,keyEncipherment,dataEncipherment
extendedKeyUsage=serverAuth
subjectAltName=@alt_names

[alt_names]
${SAN_LINES}
EOF

sudo openssl genrsa -out "${SRV_KEY}" 2048
sudo chmod 600 "${SRV_KEY}"
sudo openssl req -new -key "${SRV_KEY}" \
  -subj "/C=BR/O=${HOST_NAME} Local Dev/CN=${HOST_NAME}.local" \
  -out "${SRV_CSR}"

sudo openssl x509 -req -in "${SRV_CSR}" \
  -CA "${CA_CRT}" -CAkey "${CA_KEY}" -CAcreateserial \
  -out "${SRV_CRT}" -days 825 -sha256 -extfile "${SAN_EXT}"
sudo chmod 644 "${SRV_CRT}"
sudo rm -f "${SRV_CSR}"

echo "[4/6] Instalando CA Raiz no Debian e exportando copia publica para o Windows..."
sudo cp "${CA_CRT}" "/usr/local/share/ca-certificates/nt-dev-root-ca.crt"
sudo update-ca-certificates --fresh >/dev/null

if [ -d "/home/${TARGET_USER}/dev/projects" ]; then
  sudo cp "${CA_CRT}" "${PUB_EXPORT}"
  sudo chown "${TARGET_USER}:${TARGET_USER}" "${PUB_EXPORT}"
  sudo chmod 644 "${PUB_EXPORT}"
fi

echo "[5/6] Configurando Nginx com SSL padrao para todos os sites locais..."
sudo mkdir -p /etc/nginx/snippets /etc/nginx/nt-dev-sites.d

sudo tee /etc/nginx/snippets/nt-dev-ssl.conf >/dev/null <<EOF
ssl_certificate     ${SRV_CRT};
ssl_certificate_key ${SRV_KEY};
ssl_protocols       TLSv1.2 TLSv1.3;
ssl_ciphers         HIGH:!aNULL:!MD5;
ssl_session_cache   shared:SSL:4m;
ssl_session_timeout 10m;
EOF

sudo tee /etc/nginx/snippets/nt-dev-proxy.conf >/dev/null <<'EOF'
proxy_http_version 1.1;
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection "upgrade";
proxy_read_timeout 300s;
EOF

sudo tee /etc/nginx/sites-available/nt-dev-ssl >/dev/null <<EOF
# Redireciona HTTP (:80) -> HTTPS (:443)
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    return 301 https://\$host\$request_uri;
}

# Site principal HTTPS (:443) -> Dev Dashboard Web (127.0.0.1:8787)
server {
    listen 443 ssl http2 default_server;
    listen [::]:443 ssl http2 default_server;
    server_name ${HOST_NAME}.local dashboard.${HOST_NAME}.local ${HOST_NAME} localhost _;

    include snippets/nt-dev-ssl.conf;

    location / {
        include snippets/nt-dev-proxy.conf;
        proxy_pass http://127.0.0.1:8787;
    }
}

# Sites adicionais gerenciados por 'nt-dev-site'
include /etc/nginx/nt-dev-sites.d/*.conf;
EOF

sudo rm -f /etc/nginx/sites-enabled/default
sudo ln -sf /etc/nginx/sites-available/nt-dev-ssl /etc/nginx/sites-enabled/nt-dev-ssl

echo "[6/6] Instalando comando auxiliar /usr/local/bin/nt-dev-site..."
sudo tee /usr/local/bin/nt-dev-site >/dev/null <<'HELPER'
#!/usr/bin/env bash
set -euo pipefail

SITES_DIR="/etc/nginx/nt-dev-sites.d"
HOST_NAME="$(hostname)"

usage() {
  cat <<EOF
Uso:
  sudo nt-dev-site add <nome> <porta_local> [porta_https]
       Publica um app local com SSL em https://<nome>.${HOST_NAME}.local
       (e tambem em https://${HOST_NAME}.local:<porta_https> se informada)

  sudo nt-dev-site static <nome> <diretorio> [porta_https]
       Publica arquivos estaticos (HTML/Flutter Web/Vite) com SSL

  nt-dev-site list
       Lista todos os sites locais configurados

  sudo nt-dev-site remove <nome>
       Remove um site local e recarrega o Nginx
EOF
}

cmd="${1:-help}"
case "$cmd" in
  add)
    name="${2:-}"; port="${3:-}"; https_port="${4:-}"; extra_flag="${5:-}"
    if [ -z "$name" ] || [ -z "$port" ]; then usage; exit 1; fi
    backend_proto="http"
    ssl_backend_cfg=""
    if [ "${https_port}" = "--https-backend" ]; then
      https_port=""
      backend_proto="https"
      ssl_backend_cfg="        proxy_ssl_verify off;"
    elif [ "${extra_flag}" = "--https-backend" ]; then
      backend_proto="https"
      ssl_backend_cfg="        proxy_ssl_verify off;"
    fi
    extra_listen=""
    if [ -n "$https_port" ]; then
      extra_listen="    listen ${https_port} ssl http2;
    listen [::]:${https_port} ssl http2;"
    fi
    cat > "${SITES_DIR}/${name}.conf" <<EOF
server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
${extra_listen}
    server_name ${name}.${HOST_NAME}.local ${name}.localhost;

    include snippets/nt-dev-ssl.conf;

    location / {
        include snippets/nt-dev-proxy.conf;
${ssl_backend_cfg}
        proxy_pass ${backend_proto}://127.0.0.1:${port};
    }
}
EOF
    nginx -t && systemctl reload nginx
    echo "Site '${name}' publicado com HTTPS:"
    echo "  - https://${name}.${HOST_NAME}.local  (apontando para ${backend_proto}://127.0.0.1:${port})"
    if [ -n "$https_port" ]; then
      echo "  - https://${HOST_NAME}.local:${https_port}  (funciona sem editar hosts no Windows)"
    fi
    ;;
  static)
    name="${2:-}"; root_dir="${3:-}"; https_port="${4:-}"
    if [ -z "$name" ] || [ -z "$root_dir" ]; then usage; exit 1; fi
    extra_listen=""
    if [ -n "$https_port" ]; then
      extra_listen="    listen ${https_port} ssl http2;
    listen [::]:${https_port} ssl http2;"
    fi
    cat > "${SITES_DIR}/${name}.conf" <<EOF
server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
${extra_listen}
    server_name ${name}.${HOST_NAME}.local ${name}.localhost;

    include snippets/nt-dev-ssl.conf;
    root ${root_dir};
    index index.html;

    location / {
        try_files \$uri \$uri/ /index.html;
    }
}
EOF
    nginx -t && systemctl reload nginx
    echo "Site estatico '${name}' publicado com HTTPS:"
    echo "  - https://${name}.${HOST_NAME}.local  (${root_dir})"
    if [ -n "$https_port" ]; then
      echo "  - https://${HOST_NAME}.local:${https_port}"
    fi
    ;;
  list)
    echo "Sites configurados em ${SITES_DIR}:"
    ls -1 "${SITES_DIR}"/*.conf 2>/dev/null | xargs -r -n1 basename | sed 's/\.conf$//' || echo "  (nenhum site extra alem do dashboard principal)"
    ;;
  remove)
    name="${2:-}"
    if [ -z "$name" ]; then usage; exit 1; fi
    rm -f "${SITES_DIR}/${name}.conf"
    nginx -t && systemctl reload nginx
    echo "Site '${name}' removido."
    ;;
  *)
    usage
    ;;
esac
HELPER
sudo chmod +x /usr/local/bin/nt-dev-site

sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx

cat <<EOF

====================================================================
SSL LOCAL CONFIGURADO COM SUCESSO PARA TODOS OS SITES!
====================================================================

Certificado do servidor (wildcard + IP):
  Cert: ${SRV_CRT}
  Key : ${SRV_KEY}
  Cobre: ${HOST_NAME}.local, *.${HOST_NAME}.local, localhost, *.localhost, 127.0.0.1, ${LAN_IP:-<IP>}

Para o Windows confiar SEM aviso de seguranca (fazer 1 unica vez):
  1. Abra no Windows: \\\\${HOST_NAME}.local\\projetos\\nt-dev-root-ca.crt
     (ou copie ${PUB_EXPORT})
  2. Duplo clique -> "Instalar Certificado..." -> "Maquina Local"
  3. Escolha "Colocar todos os certificados no repositorio a seguir"
     -> Procurar -> "Autoridades de Certificacao Raiz Confiaveis" -> Concluir
  4. Reinicie o navegador no Windows.

Como publicar qualquer site local com HTTPS:
  sudo nt-dev-site add meuapp 3000 3443
    -> https://${HOST_NAME}.local:3443  (funciona direto no Windows/celular)
    -> https://meuapp.${HOST_NAME}.local (se adicionar no hosts do Windows)

Site principal ja ativo:
  https://${HOST_NAME}.local/  (e https://${LAN_IP:-<IP>}/)
EOF
