"""Opcjonalny, domyślnie WYŁĄCZONY serwer LAN Companion (Wi-Fi) do logowania noszenia i podglądu kolekcji z telefonu."""

from __future__ import annotations

import contextlib
import html
import json
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QObject, Signal

from src.models import Perfume

_MAX_BODY_BYTES = 16_384


def _local_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            ip = str(s.getsockname()[0])
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith(("127.", "169.254.")):
                return str(ip)
    except OSError:
        pass
    return "127.0.0.1"


def _companion_page_html(token: str) -> str:
    safe_tok = html.escape(token)
    return f"""<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MojePerfumy LAN</title>
<style>
body{{font-family:system-ui,sans-serif;background:#101218;color:#eceff4;margin:0;padding:12px}}
h1{{font-size:18px;color:#e5b55c;margin:0 0 10px}}
.card{{background:#181c26;border:1px solid #2b3242;border-radius:10px;padding:10px;margin-bottom:8px}}
button,input,select{{background:#232838;color:#eceff4;border:1px solid #394157;border-radius:8px;padding:7px 10px;font-size:14px}}
button.pri{{background:#e5b55c;color:#111;border:none;font-weight:700}}
.row{{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}}
.meta{{color:#9aa4b8;font-size:12px}}
</style>
</head>
<body>
<h1>📡 MojePerfumy — Tryb Telefonu (LAN)</h1>
<div class="card">
  <div class="row">
    <input id="wn" placeholder="Szybko dodaj na Listę Życzeń..." style="flex:1">
    <button class="pri" onclick="addWish()">+ Życzenie</button>
  </div>
  <div class="row">
    <input id="note_txt" placeholder="Opcjonalna treść notatki do Dziennika..." style="flex:1">
    <button onclick="load(true)">↻ Odśwież</button>
  </div>
  <div id="msg" class="meta" style="margin-top:6px"></div>
</div>
<div class="row">
  <input id="q" placeholder="Szukaj (np. dior irys -oud)..." oninput="render(true)" style="flex:1;min-width:150px">
  <select id="lf" onchange="render(true)"><option value="owned">Kolekcja</option><option value="">Wszystkie</option><option value="wishlist">Życzenia</option><option value="shop">Sklepy</option></select>
  <select id="tf" onchange="render(true)"><option value="">Tier</option><option value="S">S</option><option value="A">A</option><option value="B">B</option><option value="C">C</option><option value="D">D</option></select>
  <select id="sf" onchange="render(true)"><option value="">Sezon</option><option value="winter">Zima</option><option value="spring">Wiosna</option><option value="summer">Lato</option><option value="autumn">Jesień</option></select>
  <select id="kf" onchange="render(true)"><option value="">Forma</option><option value="Flakon">Flakon</option><option value="Odlewka">Odlewka</option><option value="Próbka">Próbka</option></select>
  <label class="meta" style="display:flex;align-items:center;gap:4px"><input type="checkbox" id="he" onchange="render(true)">Ukryj 0%</label>
  <select id="so" onchange="render(true)"><option value="">Sortuj</option><option value="rt">Ocena ↓</option><option value="ph">zł/100ml ↑</option><option value="n">A–Z</option></select>
</div>
<div class="card" style="padding:8px 10px;margin-top:6px">
  <div class="row" style="margin-top:0;align-items:center">
    <span class="meta">Kalkulator zł/100ml:</span>
    <input id="calc_pr" type="number" step="0.5" placeholder="Cena zł" style="width:92px" oninput="calcP100()">
    <input id="calc_ml" type="number" step="0.5" placeholder="ml" style="width:72px" oninput="calcP100()">
    <span id="calc_out" class="meta">—</span>
  </div>
</div>
<div id="cnt" class="meta" style="margin-bottom:6px"></div>
<div id="list"></div>
<div id="more-wrap"></div>
<script>
const TOK="{safe_tok}";
const PAGE_SIZE=120;
let ITEMS=[],currentLimit=PAGE_SIZE;
function esc(s){{return String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));}}
function norm(s){{return String(s??'').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replace(/ł/g,'l');}}
async function load(showFeedback=false){{
  const r=await fetch('/api/items?token='+encodeURIComponent(TOK));
  if(!r.ok){{document.getElementById('msg').textContent='Brak autoryzacji lub serwer zatrzymany';return;}}
  ITEMS=await r.json();render(true);
  if(showFeedback)document.getElementById('msg').textContent=`✓ Odświeżono listę (${{ITEMS.length}} pozycji)`;
}}
function calcP100(){{
  const pr=parseFloat(document.getElementById('calc_pr').value),ml=parseFloat(document.getElementById('calc_ml').value);
  document.getElementById('calc_out').textContent=(pr>0&&ml>0)?((pr/ml*100).toFixed(0)+' zł / 100 ml'):'—';
}}
function render(resetLimit=true){{
  if(resetLimit)currentLimit=PAGE_SIZE;
  const rawTokens=norm(document.getElementById('q').value.trim()).split(/\\s+/).filter(Boolean);
  const inc=rawTokens.filter(t=>!t.startsWith('-'));
  const exc=rawTokens.filter(t=>t.startsWith('-')&&t.length>1).map(t=>t.slice(1));
  const lf=document.getElementById('lf').value,tf=document.getElementById('tf').value,so=document.getElementById('so').value;
  const sf=document.getElementById('sf').value,kf=document.getElementById('kf').value,he=document.getElementById('he').checked;
  const rows=ITEMS.filter(x=>{{
    if(lf&&(x.list_type||'owned')!==lf)return false;
    if(tf&&(x.tier||'')!==tf)return false;
    if(kf&&(x.item_kind||'').toLowerCase()!==kf.toLowerCase())return false;
    if(he&&x.remaining_pct===0)return false;
    if(sf&&!((x.seasons&&x.seasons[sf]>=60)))return false;
    if(!inc.length&&!exc.length)return true;
    const hay=norm([x.name,x.brand||'',x.tier||'',x.volume||'',x.item_kind||'',x.shop_name||'',x.user_notes||'',(x.accords||[]).join(' '),(x.notes||[]).join(' '),(x.top||[]).join(' '),(x.mid||[]).join(' '),(x.bas||[]).join(' ')].join(' '));
    return inc.every(t=>hay.includes(t))&&exc.every(t=>!hay.includes(t));
  }});
  if(so==='rt')rows.sort((a,b)=>(b.user_rating??-1)-(a.user_rating??-1));
  else if(so==='ph')rows.sort((a,b)=>(a.ph_per_100ml??1e9)-(b.ph_per_100ml??1e9));
  else if(so==='n')rows.sort((a,b)=>(a.name||'').localeCompare(b.name||'','pl'));
  const shown=rows.slice(0,currentLimit);
  document.getElementById('cnt').textContent=`Pokazano: ${{shown.length}} / ${{rows.length}}`;
  document.getElementById('list').innerHTML=shown.map(x=>{{
    const isOwned=(x.list_type||'owned')==='owned';
    const scope=isOwned?'':(x.list_type==='wishlist'?' · [Życzenia]':(' · [Sklep'+(x.shop_name?': '+esc(x.shop_name):'')+']'));
    const rt=(x.user_rating>0)?` · ♥${{x.user_rating}}`:'';
    const fr=x.fragrantica_rating?` · ★${{x.fragrantica_rating}}`:'';
    const ph=x.ph_per_100ml?` · PH: ${{x.ph_per_100ml}} zł/100ml`:'';
    const pr=x.price?` · ${{esc(x.price)}}`:'';
    const acts=isOwned?`<div class="row">
      <button onclick="logWearWithNote(${{x.id}},'start','Aplikacja z telefonu')">🧴 Start</button>
      <button onclick="logWearWithNote(${{x.id}},'projection','Projekcja OK')">📡 Projekcja</button>
      <button onclick="logWearWithNote(${{x.id}},'fade','Zanik')">💨 Zanik</button>
      <button onclick="logNote(${{x.id}})">📝 Notatka</button>
    </div>`:'';
    const hasPyr=(x.top&&x.top.length)||(x.mid&&x.mid.length)||(x.bas&&x.bas.length)||(x.gen&&x.gen.length);
    const pyrHtml=hasPyr?`<details class="meta" style="margin-top:4px"><summary>Piramida nut</summary>${{x.top&&x.top.length?`<div>Głowa: ${{esc(x.top.join(', '))}}</div>`:''}}${{x.mid&&x.mid.length?`<div>Serce: ${{esc(x.mid.join(', '))}}</div>`:''}}${{x.bas&&x.bas.length?`<div>Baza: ${{esc(x.bas.join(', '))}}</div>`:''}}${{x.gen&&x.gen.length?`<div>Ogólne: ${{esc(x.gen.join(', '))}}</div>`:''}}</details>`:(x.notes&&x.notes.length?`<div class="meta">Nuty: ${{esc(x.notes.join(', '))}}</div>`:'');
    return `<div class="card">
    <b>${{esc(x.name)}}</b> <span class="meta">${{esc(x.tier||'')}} ${{esc(x.item_kind||'')}} ${{esc(x.volume||'')}}${{x.remaining_pct!==null&&x.remaining_pct!==undefined?' · '+x.remaining_pct+'%':''}}${{scope}}${{rt}}${{fr}}${{ph}}${{pr}}</span>
    ${{x.accords&&x.accords.length?`<div class="meta">${{esc(x.accords.join(', '))}}</div>`:''}}
    ${{pyrHtml}}
    ${{x.user_notes?`<div class="meta">${{esc(x.user_notes)}}</div>`:''}}
    ${{acts}}
  </div>`;
  }}).join('');
  const rem=rows.length-shown.length;
  document.getElementById('more-wrap').innerHTML=rem>0?`<button id="more-btn" style="width:100%;margin-top:6px">Pokaż więcej (pozostało ${{rem}})</button>`:'';
  const mb=document.getElementById('more-btn');
  if(mb)mb.onclick=()=>{{currentLimit+=PAGE_SIZE;render(false);}};
}}
async function logWear(id,t,txt){{
  try{{
    const r=await fetch('/api/wear?token='+encodeURIComponent(TOK),{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{perfume_id:id,entry_type:t,content:txt}})}});
    if(r.ok){{document.getElementById('msg').textContent='✓ Zapisano wpis w Dzienniku';return true;}}
    const d=await r.json().catch(()=>({{}}));
    document.getElementById('msg').textContent='⚠ Błąd zapisu: '+(d.error||('HTTP '+r.status));
    return false;
  }}catch(_e){{
    document.getElementById('msg').textContent='⚠ Brak połączenia z serwerem aplikacji';
    return false;
  }}
}}
async function logWearWithNote(id,t,fallback){{
  const el=document.getElementById('note_txt');
  const custom=(el.value||'').trim();
  if(await logWear(id,t,custom||fallback)&&custom)el.value='';
}}
async function logNote(id){{
  const el=document.getElementById('note_txt');
  const txt=(el.value||'').trim()||'Notatka z telefonu';
  if(await logWear(id,'note',txt))el.value='';
}}
async function addWish(){{
  const n=document.getElementById('wn').value.trim();if(!n)return;
  try{{
    const r=await fetch('/api/wishlist?token='+encodeURIComponent(TOK),{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{name:n}})}});
    if(r.ok){{document.getElementById('wn').value='';document.getElementById('msg').textContent='✓ Przekazano na Listę Życzeń: '+n;return;}}
    const d=await r.json().catch(()=>({{}}));
    document.getElementById('msg').textContent=r.status===409?('ℹ Już na Liście Życzeń: '+n):('⚠ Nie udało się dodać: '+(d.error||('HTTP '+r.status)));
  }}catch(_e){{
    document.getElementById('msg').textContent='⚠ Brak połączenia z serwerem aplikacji';
  }}
}}
load(false);
</script>
</body></html>"""


class _CompanionHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], companion: LanCompanionServer) -> None:
        self.companion = companion
        super().__init__(server_address, _CompanionHandler)


class _CompanionHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _send_json(self, status: int, data: object) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _check_token(self) -> bool:
        qs = parse_qs(urlparse(self.path).query)
        tok = (qs.get("token") or [""])[0]
        expected = self.server.companion.token  # type: ignore[attr-defined]
        return bool(tok and expected and secrets.compare_digest(tok.encode("utf-8"), expected.encode("utf-8")))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if not self._check_token():
            self._send_json(403, {"error": "forbidden"})
            return
        if parsed.path in ("/", "/index.html"):
            self.server.companion.record_request(f"GET {parsed.path}")  # type: ignore[attr-defined]
            body = _companion_page_html(self.server.companion.token).encode("utf-8")  # type: ignore[attr-defined]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/items":
            self.server.companion.record_request("GET /api/items")  # type: ignore[attr-defined]
            items = self.server.companion.snapshot_items()  # type: ignore[attr-defined]
            self._send_json(200, items)
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if not self._check_token():
            self._send_json(403, {"error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_json(400, {"error": "invalid_length"})
            return
        if length <= 0 or length > _MAX_BODY_BYTES:
            self._send_json(413, {"error": "payload_too_large"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid_json"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "invalid_body"})
            return
        comp: LanCompanionServer = self.server.companion  # type: ignore[attr-defined]
        if parsed.path == "/api/wear":
            raw_pid = payload.get("perfume_id")
            if isinstance(raw_pid, bool):
                self._send_json(400, {"error": "invalid_wear"})
                return
            try:
                pid = int(raw_pid or 0)
            except (ValueError, TypeError):
                self._send_json(400, {"error": "invalid_wear"})
                return
            etype = str(payload.get("entry_type") or "start")
            content = str(payload.get("content") or "Aplikacja z telefonu")[:200]
            if pid <= 0 or etype not in ("start", "projection", "fade", "note"):
                self._send_json(400, {"error": "invalid_wear"})
                return
            if not comp.has_owned_item(pid):
                self._send_json(404, {"error": "nieznany zapach w kolekcji"})
                return
            comp.record_request(f"POST /api/wear #{pid}")
            comp.wearLogged.emit(pid, etype, content)
            self._send_json(200, {"ok": True})
            return
        if parsed.path == "/api/wishlist":
            name = str(payload.get("name") or "").strip()[:120]
            if not name:
                self._send_json(400, {"error": "empty_name"})
                return
            if comp.has_wishlist_name(name):
                self._send_json(409, {"error": "już na liście życzeń"})
                return
            comp.record_request("POST /api/wishlist")
            comp.record_wishlist_name(name)
            comp.wishlistAddRequested.emit(name)
            self._send_json(200, {"ok": True})
            return
        self._send_json(404, {"error": "not_found"})


class LanCompanionServer(QObject):
    """Lekki, ręcznie uruchamiany serwer LAN z uwierzytelnianiem tokenem."""

    wearLogged = Signal(int, str, str)  # perfume_id, entry_type, content
    wishlistAddRequested = Signal(str)  # name

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._server: _CompanionHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._snapshot: list[dict[str, object]] = []
        self._owned_ids: set[int] = set()
        self._wishlist_names: set[str] = set()
        self.request_count: int = 0
        self.last_event_text: str = ""
        self.token: str = ""
        self.port: int = 0
        self.bind_host: str = "127.0.0.1"

    def record_request(self, label: str) -> None:
        from datetime import UTC, datetime  # noqa: PLC0415

        ts = datetime.now(tz=UTC).astimezone().strftime("%H:%M:%S")
        with self._lock:
            self.request_count += 1
            self.last_event_text = f"{ts} ({label})"

    @property
    def is_running(self) -> bool:
        return self._server is not None

    @property
    def access_url(self) -> str:
        if not self._server or not self.port:
            return ""
        shown_ip = _local_lan_ip() if self.bind_host == "0.0.0.0" else self.bind_host
        return f"http://{shown_ip}:{self.port}/?token={self.token}"

    def set_items_snapshot(self, perfumes: list[Perfume], *, include_private: bool = True) -> None:
        from src.models import effective_perfumehub_price_per_100ml  # noqa: PLC0415

        snap = []
        for p in perfumes:
            if p.id is None:
                continue
            ph_best = effective_perfumehub_price_per_100ml(p.metrics)
            raw_un = (p.user_notes or "").strip() if include_private else ""
            snap.append(
                {
                    "id": int(p.id),
                    "list_type": p.list_type,
                    "shop_name": p.shop_name,
                    "name": p.display_title,
                    "brand": p.brand,
                    "tier": p.tier if include_private else "",
                    "volume": p.volume,
                    "remaining_pct": p.remaining_pct if include_private else None,
                    "user_rating": (
                        round(float(p.user_rating), 1) if (include_private and (p.user_rating or 0.0) > 0) else None
                    ),
                    "fragrantica_rating": round(float(p.metrics.fragrantica_rating), 2) if p.metrics.fragrantica_rating else None,
                    "price": p.price if include_private else "",
                    "ph_per_100ml": round(float(ph_best), 0) if ph_best else None,
                    "item_kind": p.item_kind or "",
                    "seasons": dict(p.metrics.seasons) if p.metrics.seasons else {},
                    "accords": [a.name for a in p.accords[:4]],
                    "notes": p.notes.all_notes()[:8],
                    "top": list(p.notes.top),
                    "mid": list(p.notes.middle),
                    "bas": list(p.notes.base),
                    "gen": list(getattr(p.notes, "general", []) or []),
                    "user_notes": (raw_un[:600].rstrip() + "…") if len(raw_un) > 600 else raw_un,
                }
            )
        owned_ids = {int(p.id) for p in perfumes if p.id is not None and p.list_type == "owned"}
        wl_names = {p.display_title.strip().casefold() for p in perfumes if p.list_type == "wishlist" and p.display_title.strip()}
        with self._lock:
            self._snapshot = snap
            self._owned_ids = owned_ids
            self._wishlist_names = wl_names

    def has_owned_item(self, perfume_id: int) -> bool:
        with self._lock:
            return int(perfume_id) in self._owned_ids

    def has_wishlist_name(self, name: str) -> bool:
        key = (name or "").strip().casefold()
        with self._lock:
            return bool(key and key in self._wishlist_names)

    def record_wishlist_name(self, name: str) -> None:
        key = (name or "").strip().casefold()
        if key:
            with self._lock:
                self._wishlist_names.add(key)

    def snapshot_items(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self._snapshot)

    def start(self, *, port: int = 0, allow_lan: bool = False, fixed_token: str = "") -> bool:
        if self._server is not None:
            return True
        host = "0.0.0.0" if allow_lan else "127.0.0.1"
        self.token = fixed_token.strip() if fixed_token.strip() else secrets.token_urlsafe(16)
        self.bind_host = host
        try:
            srv = _CompanionHTTPServer((host, int(port)), self)
        except OSError:
            return False
        self._server = srv
        self.port = int(srv.server_address[1])
        self._thread = threading.Thread(target=srv.serve_forever, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        srv = self._server
        self._server = None
        self.port = 0
        self.token = ""
        if srv is not None:
            with contextlib.suppress(OSError, RuntimeError):
                srv.shutdown()
                srv.server_close()
        if self._thread is not None:
            with contextlib.suppress(RuntimeError):
                self._thread.join(timeout=1.5)
            self._thread = None
