"""Eksporter samowystarczalnego Kieszonkowego Katalogu HTML (100% offline, bez CDN, na telefon w perfumerii)."""

from __future__ import annotations

import html
import json
from collections.abc import Sequence
from pathlib import Path

from src.models import Perfume, effective_perfumehub_price_per_100ml


def build_pocket_html(
    perfumes: Sequence[Perfume],
    *,
    title: str = "MojePerfumy — Kieszonkowy Katalog",
    include_private_notes: bool = True,
) -> str:
    """Generuje pojedynczy plik HTML z wyszukiwarką, filtrami i kalkulatorem zł/100ml na półce sklepowej."""
    records: list[dict[str, object]] = []
    for p in perfumes:
        ph_best = effective_perfumehub_price_per_100ml(p.metrics)
        full_notes = (p.user_notes or "") if include_private_notes else ""
        top_nt = list(p.notes.top)
        mid_nt = list(p.notes.middle)
        base_nt = list(p.notes.base)
        gen_nt = list(p.notes.general)
        all_nt = p.notes.all_notes()
        seasons = p.metrics.seasons or {}
        top_seasons = [
            lbl
            for key, lbl in (("winter", "❄️"), ("spring", "🌸"), ("summer", "☀️"), ("autumn", "🍂"))
            if float(seasons.get(key, 0.0) or 0.0) >= 55.0
        ]
        records.append(
            {
                "n": p.display_title,
                "b": p.brand,
                "l": p.list_type,
                "t": p.tier if include_private_notes else "",
                "rt": round(float(p.user_rating), 1) if (include_private_notes and (p.user_rating or 0.0) > 0) else None,
                "fr": round(float(p.metrics.fragrantica_rating), 2) if p.metrics.fragrantica_rating else None,
                "se": "".join(top_seasons),
                "k": p.item_kind,
                "v": p.volume,
                "r": p.remaining_pct if include_private_notes else None,
                "pr": p.price if include_private_notes else "",
                "ph": round(float(ph_best), 0) if ph_best else None,
                "conc": p.concentration,
                "sn": p.shop_name,
                "un": full_notes,
                "a": [a.name for a in p.accords[:6]],
                "nt": all_nt[:8],
                "top": top_nt,
                "mid": mid_nt,
                "bas": base_nt,
                "gen": gen_nt,
                "ntm": len(all_nt) > 8,
                "tg": p.user_tags[:10] if include_private_notes else [],
            }
        )
    # Bezpieczne osadzenie JSON wewnątrz <script> (ucieka '<', '>' i '&' jako \u00xx)
    payload = (
        json.dumps(records, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    safe_title = html.escape(title)
    return f"""<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title}</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#101218;color:#eceff4;margin:0;padding:12px}}
h1{{font-size:18px;margin:0 0 10px;color:#e5b55c}}
.row{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px;align-items:center}}
input,select{{background:#1b1f2a;color:#eceff4;border:1px solid #32394a;border-radius:8px;padding:8px 10px;font-size:14px}}
input[type=search]{{flex:1;min-width:180px}}
.calc{{background:#181c26;border:1px solid #2b3242;border-radius:10px;padding:10px;margin-bottom:12px;font-size:13px}}
.card{{background:#181c26;border:1px solid #282e3d;border-radius:10px;padding:10px;margin-bottom:8px}}
.meta{{color:#9aa4b8;font-size:12px;margin-top:4px}}
.badge{{display:inline-block;background:#262c3b;color:#e5b55c;border-radius:6px;padding:2px 6px;font-size:11px;margin-right:4px}}
.tag{{display:inline-block;background:#202636;color:#cbd5e1;border:1px solid #32394a;border-radius:999px;padding:1px 7px;font-size:11px;margin:4px 4px 0 0}}
details{{margin-top:6px;font-size:12px;color:#cbd5e1}}
summary{{cursor:pointer;color:#e5b55c}}
.more-btn{{width:100%;background:#232838;color:#e5b55c;border:1px solid #394157;border-radius:10px;padding:10px;font-size:14px;font-weight:600;cursor:pointer;margin-top:6px}}
</style>
</head>
<body>
<h1>✦ {safe_title}</h1>
<div class="calc">
  <b>Kalkulator półki sklepowej:</b>
  <div class="row" style="margin-top:6px;margin-bottom:0">
    <input id="cp" type="number" step="0.01" placeholder="Cena (zł)" style="width:110px">
    <input id="cv" type="number" step="0.1" placeholder="Poj. (ml)" style="width:100px">
    <span id="cr" style="align-self:center;color:#e5b55c;font-weight:700"></span>
  </div>
</div>
<div class="row">
  <input id="q" type="search" placeholder="Szukaj (np. dior irys -oud)...">
  <select id="lf"><option value="">Wszystkie listy</option><option value="owned">Kolekcja</option><option value="wishlist">Lista życzeń</option><option value="shop">Sklepy</option></select>
  <select id="sf" style="display:none"><option value="">Wszystkie sklepy</option></select>
  <select id="tf"><option value="">Tier</option><option value="S">S</option><option value="A">A</option><option value="B">B</option><option value="C">C</option><option value="D">D</option><option value="__none__">Bez Tier</option></select>
  <select id="sef"><option value="">Sezon</option><option value="❄️">❄️ Zima</option><option value="🌸">🌸 Wiosna</option><option value="☀️">☀️ Lato</option><option value="🍂">🍂 Jesień</option></select>
  <select id="kf"><option value="">Forma</option></select>
  <label class="meta" style="display:flex;gap:4px;align-items:center"><input id="he" type="checkbox"> Ukryj puste (0%)</label>
  <select id="so"><option value="">Sortuj: domyślnie</option><option value="rt">Moja ocena ↓</option><option value="fr">Fragrantica ↓</option><option value="ph">zł/100ml ↑</option><option value="r">Pozostało % ↓</option><option value="n">Nazwa A–Z</option></select>
</div>
<div id="cnt" class="meta" style="margin-bottom:8px"></div>
<div id="out"></div>
<div id="more-wrap"></div>
<script>
const DATA={payload};
const PAGE_SIZE=250;
let currentLimit=PAGE_SIZE;
const elQ=document.getElementById('q'),elL=document.getElementById('lf'),elS=document.getElementById('sf'),elT=document.getElementById('tf'),elSe=document.getElementById('sef'),elK=document.getElementById('kf'),elHe=document.getElementById('he'),elSo=document.getElementById('so'),out=document.getElementById('out'),cnt=document.getElementById('cnt'),moreWrap=document.getElementById('more-wrap');
const shops=[...new Set(DATA.filter(r=>r.l==='shop'&&r.sn).map(r=>r.sn))].sort((a,b)=>a.localeCompare(b,'pl'));
if(shops.length){{elS.innerHTML='<option value="">Wszystkie sklepy</option>'+shops.map(s=>`<option value="${{esc(s)}}">${{esc(s)}}</option>`).join('');elS.style.display='';}}
const kinds=[...new Set(DATA.map(r=>r.k).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'pl'));
if(kinds.length){{elK.innerHTML='<option value="">Forma</option>'+kinds.map(k=>`<option value="${{esc(k)}}">${{esc(k)}}</option>`).join('');}}else{{elK.style.display='none';}}
function esc(s){{return String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));}}
function norm(s){{return String(s??'').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replace(/ł/g,'l');}}
function renderDetails(r){{
  const parts=[];
  if(r.top&&r.top.length)parts.push('<b>Głowa:</b> '+esc(r.top.join(', ')));
  if(r.mid&&r.mid.length)parts.push('<b>Serce:</b> '+esc(r.mid.join(', ')));
  if(r.bas&&r.bas.length)parts.push('<b>Baza:</b> '+esc(r.bas.join(', ')));
  if(r.gen&&r.gen.length)parts.push('<b>Ogólne:</b> '+esc(r.gen.join(', ')));
  if(r.un&&r.un.length>220)parts.push('<b>Pełna notatka:</b> '+esc(r.un));
  if(!parts.length)return '';
  const hasLongNotes=r.un&&r.un.length>220;
  return `<details><summary>${{hasLongNotes?'Pełna piramida i notatka':'Pełna piramida nut'}}</summary><div class="meta">${{parts.join('<br>')}}</div></details>`;
}}
function render(resetLimit=true){{
  if(resetLimit)currentLimit=PAGE_SIZE;
  const rawTokens=norm(elQ.value.trim()).split(/\\s+/).filter(Boolean);
  const inc=rawTokens.filter(t=>!t.startsWith('-'));
  const exc=rawTokens.filter(t=>t.startsWith('-')&&t.length>1).map(t=>t.slice(1));
  const lf=elL.value,sf=elS.value,tf=elT.value,sef=elSe.value,kf=elK.value,he=elHe.checked,so=elSo.value;
  elS.style.display=(shops.length&&(!lf||lf==='shop'))?'':'none';
  const rows=DATA.filter(r=>{{
    if(lf&&r.l!==lf)return false;
    if(sf&&(!lf||lf==='shop')&&r.sn!==sf)return false;
    if(tf==='__none__'&&r.t)return false;
    if(tf&&tf!=='__none__'&&r.t!==tf)return false;
    if(sef&&!(r.se||'').includes(sef))return false;
    if(kf&&r.k!==kf)return false;
    if(he&&r.r===0)return false;
    if(!inc.length&&!exc.length)return true;
    const hay=norm([r.n,r.b,r.conc,r.sn,r.un,(r.a||[]).join(' '),(r.top||[]).join(' '),(r.mid||[]).join(' '),(r.bas||[]).join(' '),(r.gen||[]).join(' '),(r.tg||[]).join(' ')].join(' '));
    return inc.every(t=>hay.includes(t))&&exc.every(t=>!hay.includes(t));
  }});
  if(so==='rt')rows.sort((a,b)=>(b.rt??-1)-(a.rt??-1));
  else if(so==='fr')rows.sort((a,b)=>(b.fr??-1)-(a.fr??-1));
  else if(so==='ph')rows.sort((a,b)=>(a.ph??1e9)-(b.ph??1e9));
  else if(so==='r')rows.sort((a,b)=>(b.r??-1)-(a.r??-1));
  else if(so==='n')rows.sort((a,b)=>a.n.localeCompare(b.n,'pl'));
  const shown=rows.slice(0,currentLimit);
  cnt.textContent=`Pokazano: ${{shown.length}} / ${{rows.length}} (łącznie w pliku: ${{DATA.length}})`;
  out.innerHTML=shown.map(r=>{{
    const showBrand=r.b&&!norm(r.n).includes(norm(r.b));
    const shortUn=r.un?(r.un.length>220?r.un.slice(0,220)+'…':r.un):'';
    return `<div class="card">
    <div>${{r.t?`<span class="badge">${{esc(r.t)}}</span>`:''}}<b>${{esc(r.n)}}</b>${{showBrand?` <span class="meta">(${{esc(r.b)}})</span>`:''}}${{r.se?` <span>${{r.se}}</span>`:''}}${{r.rt?` <span class="meta">♥ ${{r.rt}}/10</span>`:''}}${{r.fr?` <span class="meta">★ ${{r.fr}}</span>`:''}}</div>
    <div class="meta">${{esc(r.l==='owned'?'Kolekcja':r.l==='wishlist'?'Lista życzeń':'Sklep')}}${{r.l==='shop'&&r.sn?' ('+esc(r.sn)+')':''}}${{r.conc?' · '+esc(r.conc):''}}${{r.k?' · '+esc(r.k):''}}${{r.v?' · '+esc(r.v):''}}${{r.r!==null&&r.r!==undefined?' · '+r.r+'%':''}}${{r.ph?' · PH: '+r.ph+' zł/100ml':''}}${{r.pr?' · '+esc(r.pr):''}}</div>
    ${{r.a&&r.a.length?`<div class="meta">Akordy: ${{esc(r.a.join(', '))}}</div>`:''}}
    ${{r.nt&&r.nt.length?`<div class="meta">Nuty: ${{esc(r.nt.join(', '))}}${{r.ntm?'…':''}}</div>`:''}}
    ${{r.tg&&r.tg.length?`<div>${{r.tg.map(t=>`<span class="tag">#${{esc(t)}}</span>`).join('')}}</div>`:''}}
    ${{shortUn?`<div class="meta">Notatka: ${{esc(shortUn)}}</div>`:''}}
    ${{renderDetails(r)}}
  </div>`;
  }}).join('');
  const rem=rows.length-shown.length;
  moreWrap.innerHTML=rem>0?`<button id="more-btn" class="more-btn">Pokaż więcej (pozostało ${{rem}})</button>`:'';
  const mb=document.getElementById('more-btn');
  if(mb)mb.onclick=()=>{{currentLimit+=PAGE_SIZE;render(false);}};
}}
function calc(){{
  const p=parseFloat(document.getElementById('cp').value),v=parseFloat(document.getElementById('cv').value);
  document.getElementById('cr').textContent=(p>0&&v>0)?`= ${{(p/v*100).toFixed(0)}} zł / 100 ml`:'';
}}
elQ.oninput=()=>render(true);elL.onchange=()=>render(true);elS.onchange=()=>render(true);elT.onchange=()=>render(true);elSe.onchange=()=>render(true);elK.onchange=()=>render(true);elHe.onchange=()=>render(true);elSo.onchange=()=>render(true);
document.getElementById('cp').oninput=calc;document.getElementById('cv').oninput=calc;
render(true);
</script>
</body>
</html>
"""


def save_pocket_html(
    perfumes: Sequence[Perfume],
    filepath: str | Path,
    *,
    title: str = "MojePerfumy — Kieszonkowy Katalog",
    include_private_notes: bool = True,
) -> Path:
    out = Path(filepath)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        build_pocket_html(perfumes, title=title, include_private_notes=include_private_notes),
        encoding="utf-8",
    )
    return out
