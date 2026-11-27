# Dev Dashboard — Monitor Leve de Hardware, Antigravity e Runtime

Dashboard ultraleve em **Python 3 puro (zero dependências externas)** projetado especificamente para computadores de desenvolvimento enxutos rodando **Debian em modo console/TTY** (como notebooks antigos com Intel Celeron e pouca RAM).

## O que o dashboard monitora

1. **Hardware & Recursos (`/proc` e `/sys`)**
   - **CPU**: uso total com sparkline histórico, uso por núcleo (`C0`, `C1`, ...), frequência em MHz/GHz e Load Average (`1m / 5m / 15m`).
   - **Memória**: RAM usada/total, cache/buffers e Swap.
   - **Armazenamento**: uso de todas as partições montadas (`/`, `/home`, etc.) + I/O em tempo real (`Leitura / Escrita KB/s`).
   - **Rede**: interfaces físicas (`enp*`, `wlp*`), estado (`UP`/`DOWN`), IPv4 e tráfego RX/TX ao vivo.
   - **Energia & Temperatura**: sensores térmicos (`x86_pkg_temp`, `acpitz`), nível de bateria e estado da fonte AC.

2. **Antigravity — Tokens & Limites**
   - Integra-se oficialmente ao `statusLine` do Antigravity CLI (`~/.gemini/antigravity-cli/settings.json`) via [`agy_hook.py`](dev_dashboard/agy_hook.py), sem depender de APIs não documentadas.
   - Exibe em tempo real:
     - Estado atual (`RUNNING` / `ACTIVE` / `IDLE`), PIDs do `agy` e modelo/esforço ativo.
     - **Contexto da sessão (`CTX`)**: percentual e tokens `entrada + saída / janela máxima`.
     - **Consumo acumulado vs Limites configuráveis**: janela móvel de **5 horas**, **Hoje (24h)** e **Semanal (7 dias)** com barras coloridas (verde/amarelo/vermelho) e deduplicação automática de turnos.
     - Quantidade de conversas registradas em `~/.gemini/antigravity-cli/brain/`.
   - Pressione **`a`** para abrir o `agy` direto do dashboard (e usar `/usage` ou `/quota` para ver a cota oficial em nuvem).

3. **Em Execução Agora (Runtime)**
   - Tabela ao vivo de processos (destacando processos do **Antigravity** e ferramentas de **Dev**).
   - Portas TCP/UDP em escuta (servidores locais, banco de dados, SSH, etc.).
   - Sessões ativas do `tmux` e repositórios Git em `~/dev/projects` com a branch atual.

## Instalação na inicialização da máquina (`tty1`)

### Opção 1 — Abrir direto no boot sem pedir senha (Recomendado para tela principal dedicada)
```bash
cd /home/rauni/dev/projects/dev-dashboard
./install.sh --autologin
```

### Opção 2 — Abrir automaticamente no `tty1` logo após o login com senha
```bash
cd /home/rauni/dev/projects/dev-dashboard
./install.sh
```

### Opção 3 — Ativar também o Dashboard Web leve na rede local (`:8787`)
```bash
./install.sh --autologin --web
```

> **Segurança / Acesso ao Terminal:**
> - Conexões **SSH** e terminais secundários (`Alt+F2` até `Alt+F6`) continuam abrindo o `bash` normalmente.
> - Dentro do dashboard no `tty1`, você pode abrir `agy`, `bash` ou `tmux` com uma tecla e voltar ao dashboard assim que sair.

## Atalhos de Teclado no Dashboard

| Tecla | Ação |
| :---: | :--- |
| `a` | Abre o **Antigravity (`agy`)** na pasta de projetos (ao sair, volta ao dashboard) |
| `s` | Abre um **Shell (`bash`)** interativo (digite `exit` para voltar ao dashboard) |
| `t` | Abre/anexa sessão **`tmux` (`dev`)** |
| `p` | Alterna ordenação dos processos (**CPU** → **RAM** → **PID**) |
| `f` | Alterna filtro (**Todos os processos** ↔ **Somente Dev + Antigravity**) |
| `c` | Abre janela para ajustar seus **limites de tokens (5h / diário / semanal)** |
| `r` | Força atualização imediata |
| `q` | Sai do dashboard para o terminal |

## Comandos Úteis

```bash
dev-dashboard                # Inicia o TUI em tela cheia
dev-dashboard --once         # Mostra um resumo em texto e sai
dev-dashboard --json         # Exporta todas as métricas em JSON
dev-dashboard --web          # Inicia o servidor web leve na porta 8787
dev-dashboard --ascii        # Modo ASCII puro (útil em consoles sem UTF-8)
dev-dashboard --install-hook # Reinstala o hook statusLine no Antigravity CLI
```

## Configuração

O arquivo `~/.config/dev-dashboard/config.json` permite ajustar limites de tokens, pasta de projetos e intervalo de atualização (ou edite pressionando `c` dentro do dashboard).
