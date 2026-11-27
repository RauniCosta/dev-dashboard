"""Optional ultra-lightweight local web dashboard using Python stdlib http.server."""

from __future__ import annotations

import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from dev_dashboard.antigravity import AntigravityCollector
from dev_dashboard.config import load_config
from dev_dashboard.hardware import HardwareCollector
from dev_dashboard.runtime import RuntimeCollector

HTML_PAGE = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dev Dashboard</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --bd:#30363d; --tx:#e6edf3; --dim:#8b949e;
          --cyan:#58a6ff; --green:#3fb950; --yellow:#d29922; --red:#f85149; --purple:#bc8cff; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--bg); color:var(--tx); font:14px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace; padding:14px; }
  header { display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px; padding:10px 14px;
           background:var(--card); border:1px solid var(--bd); border-radius:8px; margin-bottom:12px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:12px; margin-bottom:12px; }
  .card { background:var(--card); border:1px solid var(--bd); border-radius:8px; padding:12px; }
  h2 { font-size:13px; letter-spacing:.06em; color:var(--cyan); margin-bottom:10px; border-bottom:1px solid var(--bd); padding-bottom:6px; }
  .agy h2 { color:var(--purple); }
  .row { display:flex; justify-content:space-between; gap:8px; margin:5px 0; font-size:13px; }
  .bar { height:8px; background:#21262d; border-radius:4px; overflow:hidden; margin:4px 0 8px; }
  .fill { height:100%; background:var(--green); transition:width .3s; }
  .fill.warn { background:var(--yellow); }
  .fill.crit { background:var(--red); }
  .dim { color:var(--dim); font-size:12px; }
  .badge { padding:2px 8px; border-radius:99px; font-size:11px; font-weight:700; background:#21262d; }
  .badge.run { background:#1f3d2b; color:var(--green); }
  table { width:100%; border-collapse:collapse; font-size:12px; margin-top:6px; }
  th, td { text-align:left; padding:4px 6px; border-bottom:1px solid #21262d; }
  th { color:var(--dim); }
  tr.agy-row td { color:var(--purple); font-weight:700; }
  tr.dev-row td { color:var(--green); }
</style>
</head>
<body>
<header>
  <div><strong id="host">DEV DASHBOARD</strong> <span class="dim" id="os"></span></div>
  <div id="meta" class="dim">Carregando...</div>
</header>
<div class="grid">
  <section class="card">
    <h2>HARDWARE &amp; RECURSOS</h2>
    <div id="hw"></div>
  </section>
  <section class="card agy">
    <h2>ANTIGRAVITY :: TOKENS &amp; LIMITES</h2>
    <div id="agy"></div>
  </section>
</div>
<section class="card">
  <h2>EM EXECUCAO AGORA</h2>
  <div id="rt-summary" class="dim" style="margin-bottom:8px;"></div>
  <table>
    <thead><tr><th>PID</th><th>USER</th><th>CPU%</th><th>RAM MB</th><th>S</th><th>COMANDO</th></tr></thead>
    <tbody id="procs"></tbody>
  </table>
</section>
<script>
const fmtTok = n => n >= 1e6 ? (n/1e6).toFixed(2)+'M' : n >= 1e3 ? (n/1e3).toFixed(1)+'k' : String(Math.round(n));
const fmtUp = s => { const d=Math.floor(s/86400), h=Math.floor((s%86400)/3600), m=Math.floor((s%3600)/60); return (d?d+'d ':'')+String(h).padStart(2,'0')+'h'+String(m).padStart(2,'0')+'m'; };
const cls = (p,w=70,c=88) => p>=c ? 'crit' : p>=w ? 'warn' : '';
const bar = (p,w,c) => `<div class="bar"><div class="fill ${cls(p,w,c)}" style="width:${Math.min(100,Math.max(0,p))}%"></div></div>`;
const esc = s => String(s).replace(/[&<>"]/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));

async function refresh() {
  try {
    const res = await fetch('/api/metrics');
    const d = await res.json();
    const hw = d.hardware, agy = d.antigravity, rt = d.runtime;
    document.getElementById('host').textContent = `DEV DASHBOARD :: ${hw.hostname} (${hw.primary_ip})`;
    document.getElementById('os').textContent = hw.os;
    const bat = hw.battery.present ? ` | ${hw.battery.ac_online?'AC':'BAT'} ${hw.battery.capacity_pct}%` : '';
    const temp = hw.peak_temp_c != null ? ` | ${hw.peak_temp_c.toFixed(0)}°C` : '';
    document.getElementById('meta').textContent = `UP ${fmtUp(hw.uptime_seconds)}${temp}${bat} | ${new Date().toLocaleTimeString()}`;

    const cpu = hw.cpu, mem = hw.memory;
    const cores = cpu.per_core_pct.map((v,i)=>`C${i}:${v.toFixed(0)}%`).join(' ');
    let hwHtml = `
      <div class="row"><span>CPU (${esc(cpu.model)})</span><strong>${cpu.total_pct.toFixed(1)}%</strong></div>
      ${bar(cpu.total_pct)}
      <div class="dim">${cores} | Load ${cpu.load_1m.toFixed(2)} ${cpu.load_5m.toFixed(2)} ${cpu.load_15m.toFixed(2)}</div>
      <div class="row" style="margin-top:8px"><span>RAM</span><strong>${(mem.used_mb/1024).toFixed(2)} / ${(mem.total_mb/1024).toFixed(2)} GiB (${mem.used_pct}%)</strong></div>
      ${bar(mem.used_pct,75,90)}
      <div class="row"><span>Swap</span><span>${(mem.swap_used_mb/1024).toFixed(2)} / ${(mem.swap_total_mb/1024).toFixed(2)} GiB (${mem.swap_pct}%)</span></div>
      ${bar(mem.swap_pct,50,80)}`;
    hw.disks.forEach(dk => {
      hwHtml += `<div class="row"><span>Disco ${esc(dk.mount)}</span><span>${dk.used_gb}/${dk.total_gb} GB (${dk.used_pct}%)</span></div>${bar(dk.used_pct,80,92)}`;
    });
    hw.network.forEach(n => {
      hwHtml += `<div class="row dim"><span>NET ${esc(n.name)} (${esc(n.state)}) ${esc(n.ipv4)}</span><span>D:${n.rx_kbps}KB/s U:${n.tx_kbps}KB/s</span></div>`;
    });
    document.getElementById('hw').innerHTML = hwHtml;

    const s = agy.active_session, u = agy.usage;
    const runCls = (agy.state==='RUNNING'||agy.state==='ACTIVE') ? 'run' : '';
    let agyHtml = `
      <div class="row"><span class="badge ${runCls}">${esc(agy.state)}</span><span class="dim">PIDs:${agy.running_processes} | Fonte:${esc(agy.source_label||'Logs')} | Conversas:${agy.brain_conversations_count}</span></div>`;
    if (s) {
      const ctxTok = s.context_tokens || (s.total_input_tokens + s.total_output_tokens);
      agyHtml += `<div class="row"><span>Modelo</span><strong>${esc(s.model)}</strong></div>
        <div class="row"><span>Contexto</span><span>${s.used_percentage}% (${fmtTok(ctxTok)}/${fmtTok(s.context_window_size)})</span></div>
        ${bar(s.used_percentage,75,90)}`;
    } else {
      agyHtml += `<div class="dim" style="margin:6px 0">Aguardando conversas ativas do Antigravity.</div>`;
    }
    [['Meta 5h (In+Out)', u.window_5h], ['Meta Hoje (24h)', u.today], ['Meta Semanal (7d)', u.window_7d]].forEach(([lbl,b]) => {
      agyHtml += `<div class="row"><span>${lbl}</span><span>${b.used_pct}% (${fmtTok(b.total_tokens)} / ${fmtTok(b.limit_tokens)})</span></div>${bar(b.used_pct,80,95)}`;
    });
    const w5 = u.window_5h;
    agyHtml += `<div class="dim">5h Novos: In ${fmtTok(w5.input_tokens)} + Out ${fmtTok(w5.output_tokens)} | Cache (reuso): ${fmtTok(w5.cache_read_tokens||0)}</div>`;
    document.getElementById('agy').innerHTML = agyHtml;

    const ports = rt.listening_ports.map(p=>`:${p.port}(${p.proc})`).join(' ') || 'nenhuma';
    const tmux = rt.tmux_sessions.map(t=>`${t.name}(${t.windows}w)`).join(' ') || 'nenhuma';
    document.getElementById('rt-summary').textContent = `Processos: ${rt.total_processes} (Dev: ${rt.dev_processes_count}) | Tmux: ${tmux} | Portas: ${ports}`;
    document.getElementById('procs').innerHTML = rt.top_processes.slice(0,15).map(p =>
      `<tr class="${p.is_agy?'agy-row':(p.is_dev?'dev-row':'')}"><td>${p.pid}</td><td>${esc(p.user)}</td><td>${p.cpu_pct.toFixed(1)}</td><td>${p.mem_mb.toFixed(1)}</td><td>${esc(p.state)}</td><td>${esc(p.cmd)}</td></tr>`
    ).join('');
  } catch (e) { console.error(e); }
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""


class MetricsCache:
    """Thread-safe throttled metrics cache so web clients never overload a Celeron CPU."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self._lock = threading.Lock()
        self._hw = HardwareCollector()
        self._rt = RuntimeCollector(cfg["projects_dir"])
        self._agy = AntigravityCollector(cfg["antigravity_dir"], cfg["token_limits"])
        self._cached: dict[str, Any] = {}
        self._cached_ts: float = 0.0
        self._min_interval = max(1.0, float(cfg.get("refresh_seconds", 1.5)))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if not self._cached or (now - self._cached_ts) >= self._min_interval:
                hw = self._hw.collect()
                rt = self._rt.collect(sort_by="cpu", dev_only=False)
                agy = self._agy.collect(rt.get("agy_processes"))
                self._cached = {
                    "timestamp": time.time(),
                    "hardware": hw,
                    "antigravity": agy,
                    "runtime": rt,
                }
                self._cached_ts = now
            return self._cached


def run_web_server(cfg: dict[str, Any] | None = None, host: str | None = None, port: int | None = None) -> int:
    active_cfg = cfg if cfg is not None else load_config()
    web_cfg = active_cfg.get("web", {})
    bind_host = host or str(web_cfg.get("host", "0.0.0.0"))
    bind_port = int(port or web_cfg.get("port", 8787))
    cache = MetricsCache(active_cfg)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Silent for low disk I/O

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/api/metrics"):
                body = json.dumps(cache.snapshot(), ensure_ascii=False).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

    server = ThreadingHTTPServer((bind_host, bind_port), Handler)
    print(f"Dev Dashboard Web rodando em http://{bind_host}:{bind_port} (Ctrl+C para sair)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
