# Dev Dashboard — Monitor Leve de Hardware, Telemetria de IA e Runtime

Dashboard ultraleve em **Python 3 puro (zero dependências externas)** projetado para máquinas de desenvolvimento enxutas rodando **Linux em modo console/TTY** (como servidores headless e notebooks modestos com pouca RAM).

## O que o dashboard monitora

1. **Hardware & Recursos (`/proc` e `/sys`)**
   - **CPU:** uso total com sparkline histórico, uso por núcleo (`C0`, `C1`, ...), frequência em MHz/GHz e Load Average (`1m / 5m / 15m`).
   - **Memória:** RAM usada/total, cache/buffers e Swap.
   - **Armazenamento:** uso de partições montadas (`/`, `/home`, etc.) e I/O em tempo real (`Leitura / Escrita KB/s`).
   - **Rede:** interfaces físicas (`enp*`, `wlp*`), estado (`UP`/`DOWN`), IPv4 e tráfego RX/TX ao vivo.
   - **Energia & Temperatura:** sensores térmicos (`x86_pkg_temp`, `acpitz`), nível de bateria e estado da fonte AC.

2. **Telemetria de Tokens & Limites (Antigravity CLI)**
   - Integra-se ao `statusLine` do Antigravity CLI (`~/.gemini/antigravity-cli/settings.json`) via [`agy_hook.py`](dev_dashboard/agy_hook.py), sem depender de APIs não documentadas.
   - Exibe em tempo real:
     - Estado atual (`RUNNING` / `ACTIVE` / `IDLE`), PIDs ativos e modelo/esforço em uso.
     - **Contexto da sessão (`CTX`):** percentual e tokens `entrada + saída / janela máxima`.
     - **Consumo acumulado vs. metas locais:** janela móvel de **5 horas** (com previsão de liberação da janela), **Hoje (24h)** e **Semanal (7 dias)** com barras de progresso e deduplicação automática de turnos.
     - Contagem de conversas registradas no diretório local de sessões.

3. **Em Execução Agora (Runtime)**
   - Tabela ao vivo de processos (com filtro dedicado para ferramentas de **Dev** e **Agentes**).
   - Portas TCP/UDP em escuta (servidores locais, bancos de dados, SSH, etc.).
   - Sessões ativas do `tmux` e repositórios Git no diretório configurado de projetos com a branch atual.

## Instalação no boot (`tty1`)

### Opção 1 — Abrir direto no boot com autologin (tela dedicada)

```bash
git clone <URL_DO_REPOSITORIO>
cd dev-dashboard
./install.sh --autologin
```

### Opção 2 — Abrir automaticamente no `tty1` após login padrão

```bash
./install.sh
```

### Opção 3 — Ativar também o Dashboard Web leve na rede local (`:8787`)

```bash
./install.sh --autologin --web
```

> **Acesso ao Terminal:**
> - Conexões **SSH** e terminais secundários (`Alt+F2` até `Alt+F6`) continuam abrindo o `bash` normalmente.
> - Dentro do dashboard no `tty1`, é possível abrir o CLI, um shell interativo ou o `tmux` por atalho e retornar ao painel ao encerrar.

## Scripts Auxiliares (`scripts/`)

- **`scripts/setup-local-ssl.sh`:** cria uma Autoridade Certificadora (CA) raiz local, gera certificado wildcard para desenvolvimento em rede local e configura proxy reverso HTTPS via Nginx.
- **`scripts/setup-windows-access.sh`:** facilita acesso ao ambiente de desenvolvimento Linux a partir de estações Windows via SMB/Avahi/SSH.

## Atalhos de Teclado no TUI

| Tecla | Ação |
| :---: | :--- |
| `a` | Abre o CLI do agente na pasta de projetos (retorna ao dashboard ao sair) |
| `s` | Abre um shell `bash` interativo (digite `exit` para voltar) |
| `t` | Abre ou anexa à sessão `tmux` (`dev`) |
| `p` | Alterna ordenação de processos (**CPU** → **RAM** → **PID**) |
| `f` | Alterna filtro (**Todos os processos** ↔ **Dev + Agentes**) |
| `c` | Ajusta metas locais de consumo de tokens (5h / diário / semanal) |
| `r` | Força atualização imediata |
| `q` | Sai do dashboard para o terminal |

## Comandos Úteis

```bash
dev-dashboard                # Inicia o TUI em tela cheia
dev-dashboard --once         # Imprime um snapshot em texto e sai
dev-dashboard --json         # Exporta todas as métricas em JSON
dev-dashboard --web          # Inicia o servidor web leve na porta 8787
dev-dashboard --ascii        # Modo ASCII puro (consoles sem UTF-8)
dev-dashboard --install-hook # Reinstala o hook statusLine no CLI
```

## Testes

```bash
python3 -m unittest discover -s tests -v
```

## Configuração

O arquivo `~/.config/dev-dashboard/config.json` permite ajustar metas de tokens, pasta de projetos e intervalo de atualização (também editável pela tecla `c` no TUI).
