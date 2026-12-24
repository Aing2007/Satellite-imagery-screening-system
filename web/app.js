'use strict';
/* คลังภาพดาวเทียม METEOR — หน้าเว็บ (ไม่ใช้ไลบรารีภายนอก ทำงานได้แม้ไม่มีอินเทอร์เน็ต) */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const store = {
  get(k, d) { try { const v = localStorage.getItem('mv.' + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('mv.' + k, JSON.stringify(v)); } catch { /* โหมดส่วนตัว */ } },
};
const LABEL = { pass: 'ผ่าน', review: 'ต้องตรวจ', fail: 'ไม่ผ่าน' };
const VARIANTS = { '': 'ทุกรูปแบบ', original: 'ภาพต้นฉบับ', corrected: 'แก้ความบิดเบี้ยว', map: 'มีเส้นแผนที่', corrected_map: 'แก้ความบิดเบี้ยว + เส้นแผนที่' };
const AI_FILTER = { '': 'AI: ทุกภาพ', good: 'AI: ใช้ได้', bad: 'AI: ใช้ไม่ได้', none: 'AI: ยังไม่จำแนก' };
const aiTag = (im, digits = 2) => (im.kind === 'image' && im.ai_label
  ? `<span class="aitag ${im.ai_label}" title="ผลจากโมเดล AI (แสดงคู่กับผลคัดเดิม)">AI ${esc(im.ai_label_th)}${im.ai_p_good != null ? ' ' + im.ai_p_good.toFixed(digits) : ''}</span>` : '');
const JOB_STATUS = { queued: 'รอคิว', running: 'กำลังทำ', done: 'เสร็จ', partial: 'เสร็จบางส่วน', failed: 'ไม่สำเร็จ', cancelled: 'ยกเลิกแล้ว' };

async function api(path, opts = {}) {
  const o = { ...opts, headers: { 'X-Requested-With': 'meteor-viewer', ...(opts.headers || {}) } };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers['Content-Type'] = 'application/json'; delete o.json; }
  let r;
  try { r = await fetch(path, o); } catch (e) { throw new Error('ติดต่อโปรแกรมในเครื่องไม่ได้ — หน้าต่างโปรแกรมยังเปิดอยู่ไหม'); }
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.detail) || `ผิดพลาด (HTTP ${r.status})`);
  return data;
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $('#toast');
  t.textContent = msg; t.className = 'toast' + (bad ? ' bad' : '');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add('hidden'), bad ? 7000 : 3500);
}

const fmt = {
  n4: (v) => (typeof v === 'number' ? v.toFixed(4) : '–'),
  el: (v) => (typeof v === 'number' ? v.toFixed(4) + '°' : '–'),
  bytes(n) {
    if (n == null) return '–';
    const u = ['ไบต์', 'KB', 'MB', 'GB', 'TB']; let i = 0; let v = n;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return i === 0 ? `${v} ไบต์` : `${v.toFixed(4)} ${u[i]}`;
  },
  dateTH(iso, opt) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return iso || '';
    return new Date(iso + 'T00:00:00').toLocaleDateString('th-TH', opt || { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
  },
  time: (t) => (t || '').slice(0, 5),
  when(isoUtc) {
    if (!isoUtc) return 'ยังไม่เคย';
    const d = new Date(isoUtc); return d.toLocaleString('th-TH', { dateStyle: 'medium', timeStyle: 'short' });
  },
  sat: (s) => (s || '').replace('METEOR-', ''),
};
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

/* เส้นโค้งมุมเงย: ความสูงของโค้ด = มุมเงยสูงสุดของรอบ (0–90°) */
function arc(el, color = 'var(--act)', w = 40, h = 18) {
  const peak = typeof el === 'number' ? Math.max(1, Math.min(90, el)) / 90 : 0.2;
  const top = h - 2 - peak * (h - 4) * 2;
  const tip = typeof el === 'number' ? `มุมเงยสูงสุด ${el.toFixed(4)}°` : 'ไม่ทราบมุมเงย';
  return `<svg class="arc" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${tip}"><title>${tip}</title>` +
    `<line x1="1" y1="${h - 1.5}" x2="${w - 1}" y2="${h - 1.5}"/><path d="M2 ${h - 2} Q${w / 2} ${top} ${w - 2} ${h - 2}" stroke="${color}"/></svg>`;
}
const qColor = (best) => (best == null ? 'var(--muted)' : best >= 80 ? 'var(--pass)' : best >= 50 ? 'var(--review)' : 'var(--fail)');

/* ------------------------------------------------------------------ สถานะร่วม */
const S = {
  status: null,
  filters: Object.assign({ ai: '' }, store.get('filters', { labels: ['pass', 'review'], variant: '', sat: '', min_el: '', q: '' })),
  lib: store.get('lib', { date: null, pass: null, type: null }),
  expanded: new Set(store.get('expanded', [])),
  selection: new Map(),
  compare: store.get('compare', { a: null, b: null, mode: 'side' }),
  range: store.get('range', { from: null, to: null }),
  calMonth: null,
  tree: null,
  listForViewer: [],
  aiv: Object.assign({ ai: 'done', type: '', variant: '', sat: '', start: null }, store.get('aiv', {})),
  purgeSel: new Set(),
  stOpen: new Set(),
  purging: false,
};
function saveLib() { store.set('lib', S.lib); store.set('expanded', [...S.expanded]); }

/* ------------------------------------------------------------------ สถานะสถานี (แถบบน) */
async function refreshStatus(force = false) {
  try {
    S.status = await api('/api/status' + (force ? '?force=1' : ''));
  } catch (e) { S.status = null; }
  const p = $('#netpill'); const st = S.status && S.status.station;
  p.classList.remove('on', 'off');
  if (!S.status) { p.querySelector('span').textContent = 'โปรแกรมไม่ตอบ'; p.classList.add('off'); return; }
  if (st && st.online) { p.classList.add('on'); p.querySelector('span').textContent = 'ต่อสถานีได้'; p.title = st.url; }
  else { p.classList.add('off'); p.querySelector('span').textContent = 'ออฟไลน์ — ดูภาพในเครื่องได้'; p.title = (st && st.errors && st.errors.map((e) => e.error).join('\n')) || ''; }
  const job = S.status.active_job;
  if (job) { p.querySelector('span').textContent += ` · ${job.title}`; }
  if (['sync', 'export', 'processing', 'storage'].includes(route())) updateJobBox();
}
let pollTimer;
function schedulePoll() {
  clearTimeout(pollTimer);
  const fast = S.status && S.status.active_job;
  pollTimer = setTimeout(async () => { await refreshStatus(); schedulePoll(); if (!S.status?.active_job && fast) onJobFinished(); }, fast ? 1000 : 10000);
}
function onJobFinished() {
  if (S.purging) { S.purging = false; S.selection.clear(); renderSelbar(); }
  if (route() === 'storage') pages.storage();
  if (route() === 'library') renderLibrary();
  if (route() === 'sync') { renderCalendar(); renderJobs(); renderExpiring(); const pb = $('#planbox'); if (pb) pb.innerHTML = ''; }
  if (route() === 'export') renderExports();
  if (route() === 'processing') pages.processing();
}
$('#netpill').addEventListener('click', async () => { await refreshStatus(true); toast(S.status?.station?.online ? `เชื่อมต่อสถานีได้: ${S.status.station.url}` : 'ยังเชื่อมต่อสถานีไม่ได้ — ดูรายละเอียดในหน้าสถานะ', !S.status?.station?.online); });

/* ------------------------------------------------------------------ เส้นทางหน้า */
const route = () => (location.hash.replace(/^#\/?/, '').split('?')[0] || 'library');
const pages = {};
function render() {
  const r = pages[route()] ? route() : 'library';
  $$('.nav a').forEach((a) => a.setAttribute('aria-current', a.getAttribute('href') === '#/' + r ? 'page' : 'false'));
  closeViewer();
  clearInterval(L.timer); L.timer = null;          // หยุดภาพต่อเนื่องเมื่อออกจากหน้า
  pages[r]();
  renderSelbar();
}
window.addEventListener('hashchange', render);

/* ------------------------------------------------------------------ คลังภาพ */
function filterQuery() {
  const f = S.filters; const q = new URLSearchParams();
  q.set('labels', f.labels.join(','));
  if (f.variant) q.set('variant', f.variant);
  if (f.sat) q.set('sat', f.sat);
  if (f.min_el !== '' && f.min_el != null) q.set('min_el', f.min_el);
  if (f.q) q.set('q', f.q);
  if (f.ai) q.set('ai', f.ai);
  return q;
}
function filtersHTML(sats) {
  const f = S.filters;
  const chips = ['pass', 'review', 'fail'].map((k) => `<button class="chip ${k}" data-label="${k}" aria-pressed="${f.labels.includes(k)}">${LABEL[k]}</button>`).join('');
  return `<div class="filters" role="group" aria-label="ตัวกรอง">
    <span class="small muted">ผลคัด</span>${chips}<span class="sep"></span>
    <select id="f-variant" aria-label="รูปแบบภาพ">${Object.entries(VARIANTS).map(([k, v]) => `<option value="${k}" ${f.variant === k ? 'selected' : ''}>${v}</option>`).join('')}</select>
    <select id="f-sat" aria-label="ดาวเทียม"><option value="">ทุกดวง</option>${sats.map((s) => `<option ${f.sat === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
    <label class="row small muted">มุมเงยอย่างน้อย <input id="f-el" type="number" min="0" max="90" step="1" style="width:70px" value="${esc(f.min_el)}"> °</label>
    ${S.status?.ai?.active || f.ai ? `<select id="f-ai" aria-label="ผล AI">${Object.entries(AI_FILTER).map(([k, v]) => `<option value="${k}" ${f.ai === k ? 'selected' : ''}>${v}</option>`).join('')}</select>` : ''}
    <input id="f-q" type="text" placeholder="ค้นหาแท็ก โน้ต หรือชื่อไฟล์" value="${esc(f.q)}" style="flex:1;min-width:180px">
  </div>`;
}
function bindFilters(onChange) {
  const f = S.filters; const save = () => { store.set('filters', f); onChange(); };
  $$('.filters .chip').forEach((b) => b.addEventListener('click', () => {
    const k = b.dataset.label; f.labels = f.labels.includes(k) ? f.labels.filter((x) => x !== k) : [...f.labels, k];
    if (!f.labels.length) f.labels = ['pass', 'review', 'fail'];
    save();
  }));
  $('#f-variant').addEventListener('change', (e) => { f.variant = e.target.value; save(); });
  $('#f-sat').addEventListener('change', (e) => { f.sat = e.target.value; save(); });
  $('#f-el').addEventListener('change', (e) => { f.min_el = e.target.value; save(); });
  $('#f-ai')?.addEventListener('change', (e) => { f.ai = e.target.value; save(); });
  let t; $('#f-q').addEventListener('input', (e) => { clearTimeout(t); t = setTimeout(() => { f.q = e.target.value.trim(); save(); }, 350); });
}

pages.library = async function renderLibrary() {
  const v = $('#view');
  v.innerHTML = '<p class="muted">กำลังโหลดคลังภาพ…</p>';
  let tree;
  try { tree = await api('/api/tree?' + filterQuery()); } catch (e) { v.innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  S.tree = tree;
  if (!tree.dates.length && !S.filters.q && S.filters.labels.length === 3) {
    v.innerHTML = `<div class="empty-state"><h1>ยังไม่มีภาพในเครื่อง</h1>
      <p>ดึงภาพจากสถานีรับภาพก่อน แล้วภาพจะถูกคัดและจัดเป็นโฟลเดอร์ วันที่ / ชุดภาพ / ประเภทภาพ ให้อัตโนมัติ</p>
      <a class="btn primary" href="#/sync">ไปหน้าดึงภาพ</a></div>`;
    return;
  }
  const dates = tree.dates;
  if (!S.lib.date || !dates.some((d) => d.date === S.lib.date)) {
    S.lib = { date: dates[0]?.date || null, pass: null, type: null };
    if (S.lib.date) S.expanded.add('d:' + S.lib.date);
  }
  v.innerHTML = `${filtersHTML(tree.satellites)}<div class="lib"><nav class="tree" aria-label="โฟลเดอร์ภาพ">${treeHTML(dates)}</nav><section id="libmain"></section></div>`;
  bindFilters(renderLibrary);
  $('.tree').addEventListener('click', onTreeClick);
  renderLibMain();
};
const renderLibrary = () => pages.library();

function treeHTML(dates) {
  if (!dates.length) return '<div class="empty">ไม่มีภาพตามตัวกรองนี้</div>';
  return dates.map((d) => {
    const dk = 'd:' + d.date; const open = S.expanded.has(dk);
    let h = `<button class="date" data-date="${d.date}" aria-expanded="${open}" aria-current="${S.lib.date === d.date && !S.lib.pass}" title="${d.date}">
      <span class="caret">▸</span>${esc(fmt.dateTH(d.date))}<span class="n">${d.passes.length} ชุด · ${d.images} ภาพ</span></button>`;
    if (open) {
      h += d.passes.map((p) => {
        const pk = 'p:' + p.id; const popen = S.expanded.has(pk);
        let ph = `<button class="pass" data-pass="${esc(p.id)}" data-date="${d.date}" aria-expanded="${popen}" aria-current="${S.lib.pass === p.id && !S.lib.type}" title="${esc(p.id)}">
          <span class="caret">▸</span>${arc(p.max_el, qColor(p.best), 30, 14)}${esc(fmt.time(p.time))} ${esc(fmt.sat(p.satellite))}<span class="n">${p.images} ภาพ${p.complete ? '' : ' · ไม่ครบ'}</span></button>`;
        if (popen) {
          ph += p.types.map((t) => `<button class="type" data-pass="${esc(p.id)}" data-date="${d.date}" data-type="${esc(t.folder)}" aria-current="${S.lib.pass === p.id && S.lib.type === t.folder}">
            ${esc(t.folder)}<span class="n">${t.data ? t.count + ' ไฟล์' : t.count}</span></button>`).join('');
        }
        return ph;
      }).join('');
    }
    return h;
  }).join('');
}
function onTreeClick(e) {
  const b = e.target.closest('button'); if (!b) return;
  const { date, pass, type } = b.dataset;
  if (type) { S.lib = { date, pass, type }; }
  else if (pass) {
    const k = 'p:' + pass;
    if (S.lib.pass === pass && !S.lib.type) { S.expanded.has(k) ? S.expanded.delete(k) : S.expanded.add(k); } else S.expanded.add(k);
    S.lib = { date, pass, type: null };
  } else if (date) {
    const k = 'd:' + date;
    if (S.lib.date === date && !S.lib.pass) { S.expanded.has(k) ? S.expanded.delete(k) : S.expanded.add(k); } else S.expanded.add(k);
    S.lib = { date, pass: null, type: null };
  }
  saveLib();
  $('.tree').innerHTML = treeHTML(S.tree.dates);
  renderLibMain();
}

async function renderLibMain() {
  const m = $('#libmain'); if (!m) return;
  if (S.lib.pass) return renderPass(m);
  const d = S.tree.dates.find((x) => x.date === S.lib.date);
  if (!d) { m.innerHTML = '<div class="empty-state"><p>ไม่มีภาพตามตัวกรองนี้ ลองเลือกผลคัด "ไม่ผ่าน" ด้วย หรือล้างคำค้นหา</p></div>'; return; }
  m.innerHTML = `<div class="dayhead"><div><h1>${esc(fmt.dateTH(d.date, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }))}</h1>
    <p class="lede">${d.passes.length} ชุดภาพ · ${d.images} ภาพที่ตรงตัวกรอง</p></div>
    <button class="btn danger" id="purge-day" title="ลบทุกรอบของวันนี้ออกจากเครื่อง (ภาพบน Pi ไม่ถูกลบ)">ลบวันนี้ออกจากเครื่อง</button></div><div class="cards" id="pcards"></div>`;
  $('#purge-day').addEventListener('click', async () => {
    try { const o = await api('/api/storage'); const day = o.days.find((x) => x.date === d.date); if (day) confirmPurge(day.passes.map((x) => x.id)); } catch (e) { toast(e.message, true); }
  });
  let imgs = [];
  try { imgs = (await api(`/api/images?${filterQuery()}&date_from=${d.date}&date_to=${d.date}&limit=2000`)).images; } catch { /* แสดงการ์ดไม่มีภาพปก */ }
  const cover = {};
  const pref = ['MCIR', 'สีเทียม 221 (False Color)', 'สีเทียม 124 (False Color)', 'MSA'];
  for (const im of imgs) {
    const c = cover[im.pass_id]; const rank = (x) => (pref.indexOf(x.type_folder) + 1 || 99) * 1000 - (x.quality_score || 0);
    if (!c || rank(im) < rank(c)) cover[im.pass_id] = im;
  }
  $('#pcards').innerHTML = d.passes.map((p) => `<button class="pcard" data-goto="${esc(p.id)}">
      ${cover[p.id] ? `<img loading="lazy" src="${cover[p.id].thumb}" alt="">` : '<div class="noimg"></div>'}
      <span class="b"><strong>${esc(fmt.time(p.time))} น. ${esc(p.satellite)}</strong>
      <span>${arc(p.max_el, qColor(p.best))} มุมเงยสูงสุด ${fmt.el(p.max_el)}</span>
      <span>${p.images} ภาพ · ${p.types.filter((t) => !t.data).length} ประเภท</span>
      <span>${p.signal_db != null ? `สัญญาณ ${fmt.n4(p.signal_db)} dB` : ''}${p.complete ? '' : ' · ยังดึงไม่ครบ'}</span></span></button>`).join('');
  $('#pcards').addEventListener('click', (e) => {
    const b = e.target.closest('[data-goto]'); if (!b) return;
    S.lib = { date: d.date, pass: b.dataset.goto, type: null }; S.expanded.add('p:' + b.dataset.goto); saveLib();
    $('.tree').innerHTML = treeHTML(S.tree.dates); renderLibMain();
  });
}

async function renderPass(m) {
  m.innerHTML = '<p class="muted">กำลังโหลด…</p>';
  let info, imgs;
  try {
    [info, imgs] = await Promise.all([api('/api/pass/' + encodeURIComponent(S.lib.pass)),
      api(`/api/images?${filterQuery()}&pass_id=${encodeURIComponent(S.lib.pass)}&kind=image,waterfall&order=asc&limit=2000`)]);
  } catch (e) {
    if (!S.tree.dates.some((d) => d.passes.some((x) => x.id === S.lib.pass))) {   // รอบนี้ถูกลบออกจากเครื่องแล้ว
      S.lib.pass = null; S.lib.type = null; saveLib(); $('.tree').innerHTML = treeHTML(S.tree.dates); renderLibMain(); return;
    }
    m.innerHTML = `<div class="err">${esc(e.message)}</div>`; return;
  }
  const p = info.pass; imgs = imgs.images;
  const groups = new Map();
  for (const im of imgs) {
    if (S.lib.type && im.type_folder !== S.lib.type) continue;
    if (!groups.has(im.type_folder)) groups.set(im.type_folder, []);
    groups.get(im.type_folder).push(im);
  }
  S.listForViewer = [...groups.values()].flat();
  const best = Math.max(...imgs.filter((i) => i.kind === 'image').map((i) => i.quality_score ?? 0), 0);
  m.innerHTML = `<div class="passhead">${arc(p.max_el, qColor(imgs.length ? best : null), 72, 34)}
      <div><h1>${esc(fmt.time(p.local_time))} น. ${esc(p.satellite)}</h1>
      <div class="muted small">${esc(fmt.dateTH(p.local_date, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }))} · ${esc(p.id)}</div></div>
      <div class="row"><button class="btn" data-act="open-folder">เปิดโฟลเดอร์</button>${S.lib.type ? `<button class="btn" data-act="all-types">ดูทุกประเภท</button>` : ''}
        <button class="btn danger" data-act="purge" title="ลบไฟล์ของรอบนี้ออกจากเครื่อง (ภาพบน Pi ไม่ถูกลบ)">ลบออกจากเครื่อง</button></div></div>
    <ul class="facts">
      <li>มุมเงยสูงสุด<b>${fmt.el(p.max_el)}</b></li>
      <li>สัญญาณเหนือ noise<b>${p.signal_db != null ? fmt.n4(p.signal_db) + ' dB' : '–'}</b></li>
      <li>เวลา (UTC)<b>${esc((p.aos_utc || '').slice(11, 19) || '–')}</b></li>
      <li>ไฟล์ในเครื่อง<b>${p.complete ? 'ครบ' : 'ยังไม่ครบ'}</b></li>
      <li>ได้มาทาง<b>${p.source === 'push' ? 'Pi ส่งมาเอง' : 'ดึงจากสถานี'}</b></li></ul>
    <label class="f" style="margin-top:14px">โน้ตของชุดภาพนี้<textarea id="pnote" rows="2" placeholder="เช่น เห็นพายุทางทิศตะวันออก">${esc(p.note)}</textarea></label>
    ${groups.size ? [...groups.entries()].map(([t, list]) => typeSection(t, list)).join('') :
      '<div class="empty-state" style="margin-top:18px"><p>ไม่มีภาพตามตัวกรองนี้ ลองกดผลคัด "ไม่ผ่าน" ด้วย หรือเปลี่ยนรูปแบบภาพเป็น "ทุกรูปแบบ"</p></div>'}
    ${info.diagnosis ? `<h2>ผลวิเคราะห์สัญญาณจากสถานี</h2><pre class="panel small" style="white-space:pre-wrap;overflow:auto">${esc(info.diagnosis)}</pre>` : ''}`;
  let nt; $('#pnote').addEventListener('input', (e) => { clearTimeout(nt); nt = setTimeout(() => api('/api/pass/' + encodeURIComponent(p.id), { method: 'PATCH', json: { note: e.target.value } }).then(() => toast('บันทึกโน้ตแล้ว')).catch((er) => toast(er.message, true)), 700); });
  m.querySelector('[data-act="open-folder"]').addEventListener('click', () => openFolder(p.id, S.lib.type));
  m.querySelector('[data-act="purge"]').addEventListener('click', () => confirmPurge([p.id]));
  m.querySelector('[data-act="all-types"]')?.addEventListener('click', () => { S.lib.type = null; saveLib(); $('.tree').innerHTML = treeHTML(S.tree.dates); renderLibMain(); });
}
function typeSection(t, list) {
  const desc = list.find((x) => x.description)?.description;
  return `<section class="typesec"><header><h3>${esc(t)}</h3><span class="muted small">${list.length} ภาพ${desc ? ' · ' + esc(desc) : ''}</span>
    <button class="btn small" style="margin-left:auto" data-selall="${esc(t)}">เลือกทั้งหมด</button></header>
    <div class="grid">${list.map(tileHTML).join('')}</div></section>`;
}
function tileHTML(im) {
  const sel = S.selection.has(im.id);
  const q = im.kind === 'image' && im.quality_label ? `<span class="q ${im.quality_label}" title="${esc(im.quality_label_th)}${im.manual ? ' (ตั้งเอง)' : ''}">${im.quality_score != null ? Math.round(im.quality_score) : ''} ${esc(im.quality_label_th)}</span>` : '';
  return `<div class="tile${sel ? ' selected' : ''}" data-open="${im.id}">
    <img loading="lazy" src="${im.thumb}" alt="${esc(im.type_folder)} ${esc(im.variant_label)}">
    ${im.kind === 'image' ? `<input type="checkbox" class="sel" data-sel="${im.id}" aria-label="เลือกภาพนี้" ${sel ? 'checked' : ''}>` : ''}${q}
    <div class="cap"><b>${esc(im.variant_label)}</b><br>${esc(im.name)}${im.ai_label ? '<br>' + aiTag(im) : ''}</div></div>`;
}
async function openFolder(passId, type) {
  try {
    const r = await api('/api/open-folder', { method: 'POST', json: { pass_id: passId, type_folder: type || '' } });
    toast(r.ok ? 'เปิดโฟลเดอร์แล้ว' : `${r.message || 'เปิดไม่ได้'} — ${r.path}`, !r.ok);
  } catch (e) { toast(e.message, true); }
}

/* คลิกภาพ / เลือกภาพ (ใช้ร่วมทุกหน้า) */
document.addEventListener('click', (e) => {
  const cb = e.target.closest('[data-sel]');
  if (cb) { e.stopPropagation(); toggleSelect(+cb.dataset.sel, cb.checked); return; }
  const all = e.target.closest('[data-selall]');
  if (all) {
    const list = S.listForViewer.filter((x) => x.type_folder === all.dataset.selall && x.kind === 'image');
    const allOn = list.every((x) => S.selection.has(x.id));
    list.forEach((x) => (allOn ? S.selection.delete(x.id) : S.selection.set(x.id, x)));
    $$('.tile').forEach((t) => { const id = +t.dataset.open; t.classList.toggle('selected', S.selection.has(id)); const c = t.querySelector('.sel'); if (c) c.checked = S.selection.has(id); });
    renderSelbar(); return;
  }
  const tile = e.target.closest('[data-open]');
  if (tile && !$('#viewer').contains(tile)) {
    const idx = S.listForViewer.findIndex((x) => x.id === +tile.dataset.open);
    if (idx >= 0) openViewer(S.listForViewer, idx);
  }
});
function toggleSelect(id, on) {
  const im = S.listForViewer.find((x) => x.id === id) || S.selection.get(id);
  if (on && im) S.selection.set(id, im); else S.selection.delete(id);
  $$(`.tile[data-open="${id}"]`).forEach((t) => t.classList.toggle('selected', on));
  renderSelbar();
}
function renderSelbar() {
  const b = $('#selbar'); const n = S.selection.size;
  const show = n && route() !== 'export';
  document.body.classList.toggle('has-sel', !!show);
  if (!show) { b.classList.add('hidden'); return; }
  b.classList.remove('hidden');
  b.innerHTML = `<span>เลือกไว้ ${n} ภาพ</span>
    <button class="btn primary" data-sb="export">ส่งออก ZIP</button>
    <button class="btn" data-sb="compare" ${n === 2 ? '' : 'disabled title="เลือก 2 ภาพเพื่อเทียบ"'}>เทียบ 2 ภาพนี้</button>
    <button class="btn" data-sb="clear">ล้างที่เลือก</button>`;
  b.onclick = async (e) => {
    const a = e.target.closest('[data-sb]')?.dataset.sb; if (!a) return;
    if (a === 'clear') { S.selection.clear(); $$('.tile.selected').forEach((t) => { t.classList.remove('selected'); const c = t.querySelector('.sel'); if (c) c.checked = false; }); renderSelbar(); }
    if (a === 'compare') { const [x, y] = [...S.selection.values()]; S.compare.a = x; S.compare.b = y; store.set('compare', S.compare); location.hash = '#/compare'; }
    if (a === 'export') location.hash = '#/export';
  };
}

/* ------------------------------------------------------------------ ผล AI: ภาพที่ AI คัดแล้ว ทุกวันต่อกันในหน้าเดียว */
const AIV_SEG = [['done', 'ทั้งหมด'], ['good', 'ใช้ได้<span class="en">(good)</span>'], ['bad', 'ใช้ไม่ได้<span class="en">(bad)</span>']];
const AIV_PAGE = 240;
const AIV = { ix: null, list: [], offset: 0, done: false, loading: false, token: 0, obs: null };
pages.aiview = async function () {
  const v = $('#view'); const f = S.aiv;
  v.innerHTML = '<p class="muted">กำลังโหลด…</p>';
  const qs = new URLSearchParams({ variant: f.variant, sat: f.sat, type_folder: f.type });
  try { AIV.ix = await api('/api/ai/index?' + qs); } catch (e) { v.innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  const ix = AIV.ix; const t = ix.totals; const nDone = t.good + t.bad;
  const count = { done: nDone, good: t.good, bad: t.bad };
  const head = `<h1>ภาพที่ AI คัดแล้ว</h1>
    <p class="lede">เฉพาะภาพที่ AI จำแนกเสร็จแล้ว ทุกวันเรียงต่อกัน ล่าสุดอยู่บนสุด แบ่งตามวันและรอบเหมือนคลังภาพ เลื่อนลงเพื่อดูวันก่อนหน้า หรือกดวันที่ในสารบัญเพื่อข้ามไป
      ${ix.threshold != null ? `· threshold ${fmt.n4(ix.threshold)}${ix.custom_threshold ? ' (กำหนดเอง)' : ' (จากการเทรน)'}` : ''}</p>`;
  if (!ix.active && !nDone) {
    v.innerHTML = head + `<div class="empty-state"><p>ยังไม่มีภาพที่ AI คัดแล้ว ต้องติดตั้งส่วน AI และใส่ไฟล์โมเดลก่อน</p><a class="btn primary" href="#/processing">ไปหน้า AI จำแนกภาพ</a></div>`;
    return;
  }
  v.innerHTML = head + `
    <div class="filters aiv-filters" role="group" aria-label="ตัวกรองผล AI">
      <div class="seg" role="radiogroup" aria-label="ผล AI">${AIV_SEG.map(([k, l]) => `<button role="radio" class="seg-b ${k}" data-aiseg="${k}" aria-checked="${f.ai === k}">${l}<span class="n">${count[k]}</span></button>`).join('')}</div>
      <span class="sep"></span>
      <select id="aiv-type" aria-label="ประเภทภาพ"><option value="">ทุกประเภท</option>${ix.types.map((x) => `<option ${f.type === x ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>
      <select id="aiv-variant" aria-label="รูปแบบภาพ">${Object.entries(VARIANTS).map(([k, l]) => `<option value="${k}" ${f.variant === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
      <select id="aiv-sat" aria-label="ดาวเทียม"><option value="">ทุกดวง</option>${ix.sats.map((x) => `<option ${f.sat === x ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>
    </div>
    ${t.none || t.error ? `<p class="small muted">${t.none ? `ยังไม่ได้จำแนก ${t.none} ภาพ ` : ''}${t.error ? `· เปิดภาพไม่ได้ ${t.error} ภาพ ` : ''}— สั่งจำแนกได้ที่หน้า <a href="#/processing">AI จำแนกภาพ</a></p>` : ''}
    <div class="aiv">
      <nav class="aiv-index" aria-label="สารบัญวันที่">${aivIndexHTML()}</nav>
      <div class="aiv-stream" id="aiv-stream"></div>
    </div>`;
  $$('[data-aiseg]').forEach((b) => b.addEventListener('click', () => { f.ai = b.dataset.aiseg; aivSave(); }));
  $('#aiv-type').addEventListener('change', (e) => { f.type = e.target.value; aivSave(); });
  $('#aiv-variant').addEventListener('change', (e) => { f.variant = e.target.value; aivSave(); });
  $('#aiv-sat').addEventListener('change', (e) => { f.sat = e.target.value; aivSave(); });
  $('.aiv-index').addEventListener('click', (e) => {
    const a = e.target.closest('[data-jump]'); if (!a) return;
    e.preventDefault(); aivJump(a.dataset.jump);
  });
  aivReset(f.start || null);
};
function aivSave() { S.aiv.start = null; store.set('aiv', S.aiv); pages.aiview(); }
const aivN = (x, k) => (k === 'done' ? x.good + x.bad : x[k]);
function aivIndexHTML() {
  const k = S.aiv.ai;
  const days = AIV.ix.days.filter((d) => aivN(d, k) > 0);
  if (!days.length) return '<p class="small muted">ไม่มีวันที่ตรงตัวกรอง</p>';
  let month = '';
  return days.map((d) => {
    const m = d.date.slice(0, 7); const mh = m !== month ? `<div class="mh">${esc(fmt.dateTH(d.date + '', { month: 'long', year: 'numeric' }))}</div>` : ''; month = m;
    return `${mh}<a href="#" data-jump="${d.date}" class="ix"><span>${esc(fmt.dateTH(d.date, { weekday: 'short', day: 'numeric' }))}</span>
      <span class="ixn">${k !== 'bad' ? `<i class="g" title="ใช้ได้">${d.good}</i>` : ''}${k !== 'good' ? `<i class="b" title="ใช้ไม่ได้">${d.bad}</i>` : ''}</span></a>`;
  }).join('');
}
function aivReset(start) {
  AIV.token++; AIV.list = []; AIV.offset = 0; AIV.done = false; AIV.loading = false; AIV.start = start;
  S.listForViewer = AIV.list;
  const st = $('#aiv-stream'); if (!st) return;
  const newest = AIV.ix.days.find((d) => aivN(d, S.aiv.ai) > 0)?.date;
  st.innerHTML = (start && start !== newest ? `<div class="warn small aiv-from">แสดงตั้งแต่วันที่ ${esc(fmt.dateTH(start))} ย้อนหลัง <button class="btn small" id="aiv-top">กลับไปวันล่าสุด</button></div>` : '')
    + '<div id="aiv-body"></div><div id="aiv-more" class="aiv-more"></div>';
  $('#aiv-top')?.addEventListener('click', () => { S.aiv.start = null; store.set('aiv', S.aiv); aivReset(null); window.scrollTo({ top: 0 }); });
  if (AIV.obs) AIV.obs.disconnect();
  AIV.obs = new IntersectionObserver((es) => { if (es.some((x) => x.isIntersecting)) aivLoad(); }, { rootMargin: '1200px 0px' });
  AIV.obs.observe($('#aiv-more'));
  aivLoad();
}
async function aivLoad() {
  if (AIV.loading || AIV.done || route() !== 'aiview') return;
  AIV.loading = true; const tok = AIV.token; const f = S.aiv;
  const more = $('#aiv-more'); more.innerHTML = '<span class="small muted">กำลังโหลดภาพ…</span>';
  const qs = new URLSearchParams({ labels: '', ai: f.ai, variant: f.variant, sat: f.sat, type_folder: f.type, kind: 'image', order: 'desc', limit: AIV_PAGE, offset: AIV.offset });
  if (AIV.start) qs.set('date_to', AIV.start);
  let r;
  try { r = await api('/api/images?' + qs); } catch (e) { if (tok === AIV.token) { more.innerHTML = `<div class="err small">${esc(e.message)} <button class="btn small" id="aiv-retry">ลองใหม่</button></div>`; $('#aiv-retry').onclick = () => { AIV.loading = false; aivLoad(); }; } return; }
  if (tok !== AIV.token) return;                                 // เปลี่ยนตัวกรองระหว่างโหลด
  const imgs = r.images; AIV.offset += imgs.length; AIV.done = imgs.length < AIV_PAGE;
  aivAppend(imgs);
  AIV.loading = false;
  const total = AIV.list.length;
  more.innerHTML = AIV.done ? `<p class="small muted">${total ? `แสดงครบแล้ว ${total} ภาพ` : 'ไม่มีภาพตามตัวกรองนี้'}</p>`
    : `<button class="btn" id="aiv-next">โหลดเพิ่ม (แสดงแล้ว ${total} ภาพ)</button>`;
  $('#aiv-next')?.addEventListener('click', aivLoad);
}
function aivPassInfo(id) {
  for (const d of AIV.ix.days) { const p = d.passes.find((x) => x.id === id); if (p) return [d, p]; }
  return [null, null];
}
const aivCounts = (x) => { const k = S.aiv.ai; return `${k !== 'bad' ? `<span class="aitag good">ใช้ได้ ${x.good}</span>` : ''} ${k !== 'good' ? `<span class="aitag bad">ใช้ไม่ได้ ${x.bad}</span>` : ''}`; };
function aivAppend(imgs) {
  const body = $('#aiv-body'); if (!body) return;
  for (const im of imgs) {
    AIV.list.push(im);
    let day = body.querySelector(`[data-day-sec="${im.date}"]`);
    if (!day) {
      const [d] = aivPassInfo(im.pass_id);
      day = document.createElement('section'); day.className = 'aiv-day'; day.dataset.daySec = im.date;
      day.innerHTML = `<header class="aiv-dh"><h2>${esc(fmt.dateTH(im.date, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }))}</h2>
        <span class="small">${d ? aivCounts(d) : ''}</span></header>`;
      body.appendChild(day);
    }
    let grid = day.querySelector(`[data-pass-grid="${CSS.escape(im.pass_id)}"]`);
    if (!grid) {
      const [, p] = aivPassInfo(im.pass_id);
      const sec = document.createElement('div'); sec.className = 'aiv-pass';
      sec.innerHTML = `<div class="aiv-ph">${arc(im.max_el, 'var(--muted)', 36, 16)}<b>${esc(fmt.time(im.time))} น. ${esc(fmt.sat(im.satellite))}</b>
          <span class="small muted">มุมเงย ${fmt.el(im.max_el)}</span><span class="small">${p ? aivCounts(p) : ''}</span>
          <a class="btn small" href="#/library" data-golib="${esc(im.pass_id)}">เปิดในคลังภาพ</a></div>
        <div class="grid" data-pass-grid="${esc(im.pass_id)}"></div>`;
      day.appendChild(sec); grid = sec.querySelector('.grid');
      sec.querySelector('[data-golib]').addEventListener('click', () => { S.lib.date = im.date; S.lib.pass = im.pass_id; S.lib.type = null; saveLib(); });
    }
    grid.insertAdjacentHTML('beforeend', tileHTML(im));
  }
}
function aivScrollTo(date) {
  const el = $(`[data-day-sec="${date}"]`); if (!el) return false;
  window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 70, behavior: 'smooth' });
  $$('.aiv-index .ix').forEach((a) => a.classList.toggle('on', a.dataset.jump === date));
  return true;
}
function aivJump(date) {
  if (aivScrollTo(date)) return;
  // วันนั้นยังไม่ได้โหลด → เริ่มแสดงจากวันนั้นย้อนหลัง
  S.aiv.start = date; store.set('aiv', S.aiv);
  aivReset(date); window.scrollTo({ top: $('.aiv').getBoundingClientRect().top + window.scrollY - 70 });
  $$('.aiv-index .ix').forEach((a) => a.classList.toggle('on', a.dataset.jump === date));
}

/* ------------------------------------------------------------------ ตัวดูภาพ */
const V = { list: [], i: 0, scale: 1, x: 0, y: 0, nat: [1, 1] };
function openViewer(list, i) {
  V.list = list; V.i = i;
  const el = $('#viewer'); el.classList.remove('hidden'); document.body.style.overflow = 'hidden';
  drawViewer();
}
function closeViewer() { $('#viewer').classList.add('hidden'); document.body.style.overflow = ''; }
function drawViewer() {
  const im = V.list[V.i]; const el = $('#viewer');
  const m = im.metrics || {};
  el.innerHTML = `<div class="stage" id="stage"><img id="vimg" alt="${esc(im.type_folder)}" src="${im.url}">
      <div class="hud"><button data-v="prev" aria-label="ภาพก่อนหน้า">‹ ก่อนหน้า</button><button data-v="fit">พอดีจอ</button>
      <button data-v="one">100%</button><button data-v="next" aria-label="ภาพถัดไป">ถัดไป ›</button></div></div>
    <aside class="side"><button class="x" data-v="close" aria-label="ปิด">ปิด ✕</button>
      <h2>${esc(im.type_folder)}</h2><div class="small" style="color:#8FA0B6">${esc(im.variant_label)}${im.description ? ' · ' + esc(im.description) : ''}</div>
      ${im.kind === 'image' ? `<p style="margin:12px 0 4px"><span class="badge ${im.quality_label}">${esc(im.quality_label_th)}${im.manual ? ' (ตั้งเอง)' : ''}</span>
        คะแนน ${fmt.n4(im.quality_score)}</p><ul class="reasons">${(m.reasons || []).map((r) => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}
      <dl>
        <dt>วันที่</dt><dd>${esc(fmt.dateTH(im.date))} ${esc(im.time || '')}</dd>
        <dt>ดาวเทียม</dt><dd>${esc(im.satellite || '')}</dd>
        <dt>มุมเงยสูงสุด</dt><dd>${fmt.el(im.max_el)}</dd>
        ${m.width ? `<dt>ขนาดภาพ</dt><dd>${m.width} × ${m.height} พิกเซล</dd>` : ''}
        ${m.missing_rows_pct != null ? `<dt>ข้อมูลหาย</dt><dd>${fmt.n4(m.missing_rows_pct)}% ของเส้นภาพ</dd><dt>พื้นที่มืด</dt><dd>${fmt.n4(m.black_pct)}%</dd><dt>Contrast</dt><dd>${fmt.n4(m.contrast)}</dd>` : ''}
        <dt>ไฟล์</dt><dd>${esc(im.name)} (${fmt.bytes(im.size)})</dd>
        <dt>sha256</dt><dd class="small" title="${esc(im.sha256)}">${esc((im.sha256 || '').slice(0, 16))}…</dd>
        <dt>ภาพที่</dt><dd>${V.i + 1} จาก ${V.list.length}</dd>
      </dl>
      ${im.kind === 'image' ? `<p style="margin:0 0 12px">${im.ai_label ? `${aiTag(im, 4)} <span class="small" style="color:#8FA0B6">ความน่าจะเป็นที่ภาพใช้ได้ ตามโมเดลที่คุณเทรน</span>` : '<span class="small" style="color:#8FA0B6">AI ยังไม่ได้จำแนกภาพนี้</span>'}</p>` : ''}
      ${im.kind === 'image' ? `<label class="f" style="color:#8FA0B6">ผลคัด<select id="vlabel"><option value="">อัตโนมัติ (${esc(LABEL[im.auto_label] || '–')})</option>
        ${['pass', 'review', 'fail'].map((k) => `<option value="${k}" ${im.manual && im.quality_label === k ? 'selected' : ''}>${LABEL[k]}</option>`).join('')}</select></label>
      <label class="f" style="color:#8FA0B6;margin-top:8px">แท็ก (คั่นด้วยจุลภาค)<input id="vtags" type="text" value="${esc(im.tags.join(', '))}" placeholder="เช่น พายุ, หมอกควัน"></label>
      <label class="f" style="color:#8FA0B6;margin-top:8px">โน้ต<textarea id="vnote" rows="3">${esc(im.note)}</textarea></label>
      <div class="row" style="margin-top:8px"><button class="btn primary" data-v="save">บันทึก</button></div>` : ''}
      <h3>ทำต่อ</h3>
      <div class="row">
        <a class="btn" href="${im.url}?download=1">ดาวน์โหลดต้นฉบับ</a>
        ${im.kind === 'image' ? `<a class="btn" href="/api/caption/${im.id}">ภาพพร้อมคำบรรยาย</a>
        <button class="btn" data-v="sel">${S.selection.has(im.id) ? 'ยกเลิกเลือก' : 'เลือกภาพนี้'}</button>
        <button class="btn" data-v="a">ตั้งเป็นภาพ A</button><button class="btn" data-v="b">ตั้งเป็นภาพ B</button>` : ''}
      </div></aside>`;
  const img = $('#vimg'); const stage = $('#stage');
  img.onload = () => { V.nat = [img.naturalWidth, img.naturalHeight]; fit(); };
  const apply = () => { img.style.transform = `translate(${V.x}px,${V.y}px) scale(${V.scale})`; };
  function fit() { const r = stage.getBoundingClientRect(); V.scale = Math.min(r.width / V.nat[0], r.height / V.nat[1]); V.x = (r.width - V.nat[0] * V.scale) / 2; V.y = Math.max(0, (r.height - V.nat[1] * V.scale) / 2); apply(); }
  function zoomAt(f, cx, cy) { const ns = Math.max(0.02, Math.min(16, V.scale * f)); V.x = cx - (cx - V.x) * (ns / V.scale); V.y = cy - (cy - V.y) * (ns / V.scale); V.scale = ns; apply(); }
  V.fit = fit; V.zoomAt = zoomAt;
  stage.addEventListener('wheel', (e) => { e.preventDefault(); const r = stage.getBoundingClientRect(); zoomAt(e.deltaY < 0 ? 1.2 : 1 / 1.2, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  let drag = null;
  stage.addEventListener('pointerdown', (e) => { if (e.target.closest('button')) return; drag = [e.clientX - V.x, e.clientY - V.y]; stage.setPointerCapture(e.pointerId); stage.classList.add('drag'); });
  stage.addEventListener('pointermove', (e) => { if (!drag) return; V.x = e.clientX - drag[0]; V.y = e.clientY - drag[1]; apply(); });
  stage.addEventListener('pointerup', () => { drag = null; stage.classList.remove('drag'); });
  stage.addEventListener('dblclick', (e) => { const r = stage.getBoundingClientRect(); zoomAt(2, e.clientX - r.left, e.clientY - r.top); });
  el.onclick = async (e) => {
    const a = e.target.closest('[data-v]')?.dataset.v; if (!a) return;
    if (a === 'close') closeViewer();
    if (a === 'prev' && V.i > 0) { V.i--; drawViewer(); }
    if (a === 'next' && V.i < V.list.length - 1) { V.i++; drawViewer(); }
    if (a === 'fit') fit();
    if (a === 'one') { const r = stage.getBoundingClientRect(); zoomAt(1 / V.scale, r.width / 2, r.height / 2); }
    if (a === 'sel') { toggleSelect(im.id, !S.selection.has(im.id)); drawViewer(); }
    if (a === 'a' || a === 'b') { S.compare[a] = im; store.set('compare', S.compare); toast(`ตั้งเป็นภาพ ${a.toUpperCase()} แล้ว — ไปที่หน้าเทียบภาพเพื่อดู`); }
    if (a === 'save') {
      try {
        const upd = await api('/api/file/' + im.id, { method: 'PATCH', json: { manual_label: $('#vlabel').value || null, tags: $('#vtags').value.split(','), note: $('#vnote').value } });
        Object.assign(im, upd, { date: im.date, time: im.time, satellite: im.satellite, max_el: im.max_el });
        toast('บันทึกแล้ว'); drawViewer();
      } catch (er) { toast(er.message, true); }
    }
  };
}
document.addEventListener('keydown', (e) => {
  if ($('#viewer').classList.contains('hidden') || e.target.matches('input,textarea,select')) return;
  if (e.key === 'Escape') closeViewer();
  if (e.key === 'ArrowLeft' && V.i > 0) { V.i--; drawViewer(); }
  if (e.key === 'ArrowRight' && V.i < V.list.length - 1) { V.i++; drawViewer(); }
  if (e.key === '0') V.fit?.();
  if (e.key === '+' || e.key === '=') { const r = $('#stage').getBoundingClientRect(); V.zoomAt(1.25, r.width / 2, r.height / 2); }
  if (e.key === '-') { const r = $('#stage').getBoundingClientRect(); V.zoomAt(0.8, r.width / 2, r.height / 2); }
});

/* ------------------------------------------------------------------ ดึงภาพ (ปฏิทิน) */
let calData = { days: {} };
pages.sync = function () {
  const v = $('#view');
  if (!S.calMonth) { const t = new Date(); S.calMonth = new Date(t.getFullYear(), t.getMonth() - 1, 1); }
  v.innerHTML = `<h1>ดึงภาพจากสถานี</h1>
    <p class="lede">เลือกวันเริ่มและวันสิ้นสุดบนปฏิทิน เหมือนจองที่พัก แล้วกดดูขนาดหรือดึงภาพได้เลย ระบบดึงเฉพาะไฟล์ที่ยังไม่มีในเครื่อง และตรวจ sha256 ทุกไฟล์</p>
    <div id="expiring"></div>
    <div class="sync"><div class="panel">
      <div class="cal-head"><button class="btn" data-cal="-1" aria-label="เดือนก่อนหน้า">‹</button><span class="t" id="calinfo"></span><button class="btn" data-cal="1" aria-label="เดือนถัดไป">›</button></div>
      <div class="months" id="months"></div>
      <div class="legend"><span><i class="st"></i>มีบนสถานี</span><span><i class="ok"></i>อยู่ในเครื่องครบแล้ว</span><span><i class="rm"></i>ลบออกจากเครื่องแล้ว (ไม่ดึงกลับเอง)</span><span>ตัวเลข = วันที่ (ขีดเส้นใต้ = วันนี้)</span></div>
    </div>
    <div class="stack">
      <div class="panel stack">
        <div><div class="small muted">ช่วงที่เลือก</div><div class="range-show" id="rangeshow"></div></div>
        <div class="row">
          <button class="btn" data-preset="7">7 วันล่าสุด</button><button class="btn" data-preset="30">30 วันล่าสุด</button>
          <button class="btn" data-preset="month">เดือนนี้</button><button class="btn" data-preset="clear">ล้าง</button></div>
        <div class="row"><button class="btn" id="btn-plan">ดูขนาดก่อนดึง</button><button class="btn primary" id="btn-sync">ดึงภาพช่วงนี้</button></div>
        <div class="row"><button class="btn" id="btn-all">ดึงทั้งหมดที่ยังไม่มี</button><button class="btn" id="btn-refresh">อัปเดตปฏิทินจากสถานี</button></div>
        <div id="planbox"></div>
      </div>
      <div class="panel" id="jobbox"></div>
    </div></div>
    <h2>งานล่าสุด</h2><div id="jobs"></div>`;
  v.querySelectorAll('[data-cal]').forEach((b) => b.addEventListener('click', () => { S.calMonth = new Date(S.calMonth.getFullYear(), S.calMonth.getMonth() + (+b.dataset.cal), 1); drawCalendar(); }));
  v.querySelectorAll('[data-preset]').forEach((b) => b.addEventListener('click', () => preset(b.dataset.preset)));
  $('#btn-plan').addEventListener('click', () => doPlan('range'));
  $('#btn-sync').addEventListener('click', () => doSync('range'));
  $('#btn-all').addEventListener('click', async () => { if (await doPlan('all')) doSync('all'); });
  $('#btn-refresh').addEventListener('click', async () => {
    try { const r = await api('/api/station/refresh', { method: 'POST' }); toast(`อัปเดตแล้ว: บนสถานีมี ${r.passes} รอบ`); renderCalendar(); refreshStatus(true); } catch (e) { toast(e.message, true); }
  });
  renderCalendar(); renderJobs(); updateJobBox(); renderExpiring();
};
async function renderCalendar() {
  try { calData = await api('/api/calendar'); } catch { calData = { days: {} }; }
  drawCalendar();
}
function drawCalendar() {
  const box = $('#months'); if (!box) return;
  const months = [S.calMonth, new Date(S.calMonth.getFullYear(), S.calMonth.getMonth() + 1, 1)];
  const today = isoDay(new Date());
  const { from, to } = S.range;
  box.innerHTML = months.map((m0) => {
    const first = new Date(m0.getFullYear(), m0.getMonth(), 1); const n = new Date(m0.getFullYear(), m0.getMonth() + 1, 0).getDate();
    let cells = ''; for (let i = 0; i < first.getDay(); i++) cells += '<span class="day out"></span>';
    for (let d = 1; d <= n; d++) {
      const iso = isoDay(new Date(m0.getFullYear(), m0.getMonth(), d)); const info = calData.days[iso];
      const inR = from && to && iso >= from && iso <= to; const edge = iso === from || iso === to;
      let marks = '';
      if (info) {
        const rmN = info.removed || 0;
        const ok = Math.min(info.local_complete, 4); const st = Math.min(Math.max(info.station_ok - info.local_complete - rmN, 0), 4 - ok);
        const rm = Math.min(rmN, 4 - ok - st);
        marks = '<i class="ok"></i>'.repeat(ok) + '<i class="st"></i>'.repeat(st) + '<i class="rm"></i>'.repeat(rm);
      }
      const tip = info ? `บนสถานี ${info.station} รอบ (สำเร็จ ${info.station_ok}) · ในเครื่อง ${info.local} รอบ (ครบ ${info.local_complete})${info.removed ? ` · ลบออกจากเครื่องแล้ว ${info.removed} รอบ` : ''}` : 'ไม่มีข้อมูล';
      cells += `<button class="day${inR ? ' in' : ''}${edge ? ' edge' : ''}${iso === today ? ' today' : ''}" data-day="${iso}" title="${tip}" aria-label="${fmt.dateTH(iso)} ${tip}" aria-pressed="${edge}">
        <span class="d">${d}</span><span class="marks">${marks}</span></button>`;
    }
    return `<div class="month"><h3>${first.toLocaleDateString('th-TH', { month: 'long', year: 'numeric' })}</h3>
      <div class="dow">${['อา', 'จ', 'อ', 'พ', 'พฤ', 'ศ', 'ส'].map((x) => `<span>${x}</span>`).join('')}</div><div class="days">${cells}</div></div>`;
  }).join('');
  box.querySelectorAll('[data-day]').forEach((b) => b.addEventListener('click', () => pickDay(b.dataset.day)));
  $('#calinfo').textContent = calData.manifest_at ? `ข้อมูลสถานีล่าสุด ${fmt.when(calData.manifest_at)}${calData.keep_days ? ` · Pi เก็บภาพ ${calData.keep_days} วัน` : ''}` : 'ยังไม่เคยอ่านข้อมูลจากสถานี — กด "อัปเดตปฏิทินจากสถานี"';
  showRange();
}
function pickDay(iso) {
  const r = S.range;
  if (!r.from || (r.from && r.to)) { r.from = iso; r.to = null; }
  else if (iso < r.from) { r.to = r.from; r.from = iso; }
  else r.to = iso;
  store.set('range', r); $('#planbox').innerHTML = ''; drawCalendar();
}
function preset(k) {
  const t = new Date(); const r = S.range;
  if (k === 'clear') { r.from = r.to = null; }
  else if (k === 'month') { r.from = isoDay(new Date(t.getFullYear(), t.getMonth(), 1)); r.to = isoDay(t); }
  else { r.to = isoDay(t); r.from = isoDay(new Date(t.getFullYear(), t.getMonth(), t.getDate() - (+k - 1))); }
  store.set('range', r); S.calMonth = new Date(t.getFullYear(), t.getMonth() - 1, 1); $('#planbox').innerHTML = ''; drawCalendar();
}
function showRange() {
  const { from, to } = S.range; const el = $('#rangeshow'); if (!el) return;
  el.textContent = from && to ? `${fmt.dateTH(from)} – ${fmt.dateTH(to)}` : from ? `${fmt.dateTH(from)} – เลือกวันสิ้นสุด` : 'ยังไม่ได้เลือก';
  $('#btn-sync').disabled = $('#btn-plan').disabled = !(from && to);
}
async function doPlan(mode) {
  const box = $('#planbox'); box.innerHTML = '<p class="muted">กำลังอ่านข้อมูลจากสถานี…</p>';
  try {
    const p = await api('/api/plan', { method: 'POST', json: { mode, from: S.range.from, to: S.range.to } });
    const what = mode === 'all' ? 'ทุกวันที่มีบนสถานี' : 'ช่วงที่เลือก';
    box.innerHTML = p.files ? `<div class="warn"><b>${what}: ต้องดึง ${p.files} ไฟล์ จาก ${p.passes_needing} รอบ รวม ${fmt.bytes(p.bytes)}</b>
        <div class="small muted">มีในเครื่องครบแล้ว ${p.passes - p.passes_needing} รอบ${p.skipped_failed ? ` · ข้ามรอบที่รับไม่สำเร็จ ${p.skipped_failed} รอบ` : ''}${removedNote(p)}</div>
        <ul class="small" style="margin:6px 0 0;padding-left:18px;max-height:160px;overflow:auto">${p.list.map((x) => `<li>${esc(fmt.dateTH(x.date))} ${esc(fmt.time(x.time))} ${esc(fmt.sat(x.satellite))} — ${x.files} ไฟล์ ${fmt.bytes(x.bytes)}</li>`).join('')}</ul></div>`
      : `<div class="warn">ไม่มีอะไรต้องดึง — ${p.passes ? `ทั้ง ${p.passes} รอบอยู่ในเครื่องครบแล้ว` : p.skipped_removed ? 'มีแต่รอบที่คุณลบออกจากเครื่องไว้' : 'สถานีไม่มีรอบที่รับสำเร็จในช่วงนี้'}<div class="small muted">${removedNote(p).replace(/^ · /, '')}</div></div>`;
    renderCalendar();
    return p.files > 0;
  } catch (e) { box.innerHTML = `<div class="err">${esc(e.message)}</div>`; return false; }
}
const removedNote = (p) => (p.skipped_removed ? ` · ข้ามรอบที่คุณลบออกจากเครื่อง ${p.skipped_removed} รอบ (ดึงกลับได้ที่หน้า <a href="#/storage">พื้นที่เก็บ</a>)` : '');
async function doSync(mode) {
  try {
    await api('/api/sync', { method: 'POST', json: { mode, from: S.range.from, to: S.range.to } });
    toast('เริ่มดึงภาพแล้ว ปิดหน้านี้ได้ งานจะทำต่อเบื้องหลัง');
    await refreshStatus(); schedulePoll(); updateJobBox();
  } catch (e) { toast(e.message, true); }
}
function updateJobBox() {
  const box = $('#jobbox'); if (!box) return;
  const j = S.status?.active_job;
  if (!j) { box.innerHTML = box.dataset.quiet ? '' : '<div class="small muted">ไม่มีงานที่กำลังทำ</div>'; return; }
  const pct = j.total_bytes ? Math.min(100, (j.done_bytes / j.total_bytes) * 100) : j.total_files ? (j.done_files / j.total_files) * 100 : 0;
  box.innerHTML = `<div class="stack${box.dataset.quiet ? ' panel' : ''}"><b>${esc(j.title)}</b><div class="bar" role="progressbar" aria-valuenow="${pct.toFixed(0)}" aria-valuemin="0" aria-valuemax="100"><i style="width:${pct}%"></i></div>
    <div class="small">${j.status === 'queued' ? 'รอคิว (ทำต่อจากงานที่กำลังทำอยู่)' : `${j.done_files}/${j.total_files} ไฟล์${j.total_bytes ? ` · ${fmt.bytes(j.done_bytes)} จาก ${fmt.bytes(j.total_bytes)}` : ''} (${pct.toFixed(4)}%)`}</div>
    <div class="small muted" style="word-break:break-all">${esc(j.message || '')}</div>
    <div><button class="btn danger" id="btn-cancel">ยกเลิก</button></div></div>`;
  $('#btn-cancel').addEventListener('click', async () => { await api(`/api/jobs/${j.id}/cancel`, { method: 'POST' }); toast('สั่งยกเลิกแล้ว — ไฟล์ที่ได้ครบแล้วยังเก็บไว้'); });
}
async function renderJobs() {
  const box = $('#jobs'); if (!box) return;
  const { jobs } = await api('/api/jobs?limit=15');
  box.innerHTML = jobs.length ? `<table class="t"><thead><tr><th>งาน</th><th>สถานะ</th><th>ผล</th><th>เมื่อ</th></tr></thead><tbody>${jobs.map((j) => `<tr>
    <td>${esc(j.title)}</td><td><span class="badge ${j.status === 'done' ? 'pass' : j.status === 'partial' ? 'review' : ['failed', 'cancelled'].includes(j.status) ? 'fail' : ''}">${JOB_STATUS[j.status] || j.status}</span></td>
    <td>${esc(j.message)}${j.errors?.length && j.errors[0].error ? `<details class="small"><summary>ไฟล์ที่ไม่สำเร็จ ${j.errors.length}</summary><ul>${j.errors.slice(0, 50).map((x) => `<li>${esc(x.pass)} / ${esc(x.file)}: ${esc(x.error)}</li>`).join('')}</ul></details>` : ''}</td>
    <td class="small muted">${fmt.when(j.created_at)}</td></tr>`).join('')}</tbody></table>` : '<p class="muted">ยังไม่มีงาน</p>';
}
function renderExpiring() {
  const box = $('#expiring'); if (!box) return;
  const ex = S.status?.expiring || [];
  box.innerHTML = ex.length ? `<div class="warn" style="margin-bottom:16px"><b>มี ${ex.length} รอบที่ยังไม่ได้ดึง และจะถูกลบจาก Pi เร็วๆ นี้</b>
    <div class="small">${ex.slice(0, 8).map((x) => `${esc(fmt.dateTH(x.date))} ${esc(fmt.time(x.time))} ${esc(fmt.sat(x.satellite))} (อีก ${fmt.n4(x.days_left)} วัน)`).join(' · ')}</div>
    <button class="btn primary" style="margin-top:8px" id="btn-rescue">ดึงทั้งหมดที่ยังไม่มีตอนนี้</button></div>` : '';
  $('#btn-rescue')?.addEventListener('click', () => doSync('all'));
}

/* ------------------------------------------------------------------ เทียบภาพ */
pages.compare = function () {
  const v = $('#view'); const { a, b } = S.compare; const mode = S.compare.mode || 'side';
  const cap = (x) => (x ? `${esc(fmt.dateTH(x.date))} ${esc(fmt.time(x.time))} · ${esc(fmt.sat(x.satellite))} · ${esc(x.type_folder)} · ${esc(x.variant_label)}` : '');
  v.innerHTML = `<h1>เทียบภาพ</h1><p class="lede">เลือก 2 ภาพจากคลังภาพ (ติ๊กเลือกแล้วกด "เทียบ 2 ภาพนี้") หรือกด "ตั้งเป็นภาพ A / B" ในหน้าดูภาพ</p>
    <div class="row" style="margin-bottom:12px"><button class="chip" data-mode="side" aria-pressed="${mode === 'side'}">วางข้างกัน</button>
    <button class="chip" data-mode="slider" aria-pressed="${mode === 'slider'}">สไลเดอร์ทับกัน</button>
    ${a && b ? '<button class="btn" id="swap">สลับ A/B</button>' : ''}</div><div id="cmpbody"></div>`;
  const body = $('#cmpbody');
  if (!a || !b) {
    body.innerHTML = `<div class="cmp"><div class="slot">${a ? `ภาพ A: ${cap(a)}` : 'ยังไม่มีภาพ A'}</div><div class="slot">${b ? `ภาพ B: ${cap(b)}` : 'ยังไม่มีภาพ B'}</div></div>`;
  } else if (mode === 'side') {
    body.innerHTML = `<div class="cmp"><figure><img src="/api/preview/${a.id}" alt="ภาพ A"><figcaption>A · ${cap(a)}</figcaption></figure>
      <figure><img src="/api/preview/${b.id}" alt="ภาพ B"><figcaption>B · ${cap(b)}</figcaption></figure></div>`;
  } else {
    body.innerHTML = `<div class="slider" id="sl"><img src="/api/preview/${a.id}" alt="ภาพ A" id="sla"><div class="over" id="slo"><img src="/api/preview/${b.id}" alt="ภาพ B" id="slb"></div><div class="line" id="sll"></div></div>
      <input type="range" min="0" max="100" value="50" id="slr" style="width:100%;margin-top:10px" aria-label="เลื่อนเพื่อเทียบ">
      <p class="small muted">ซ้าย = ภาพ B · ขวา = ภาพ A<br>A: ${cap(a)}<br>B: ${cap(b)}</p>`;
    const setPos = () => { if (!$('#slr')) return; const p = $('#slr').value; $('#slo').style.width = p + '%'; $('#sll').style.left = p + '%'; $('#slb').style.height = $('#sla').getBoundingClientRect().height + 'px'; };
    $('#slr').addEventListener('input', setPos); $('#sla').addEventListener('load', setPos); window.addEventListener('resize', setPos);
  }
  v.querySelectorAll('[data-mode]').forEach((x) => x.addEventListener('click', () => { S.compare.mode = x.dataset.mode; store.set('compare', S.compare); pages.compare(); }));
  $('#swap')?.addEventListener('click', () => { [S.compare.a, S.compare.b] = [S.compare.b, S.compare.a]; store.set('compare', S.compare); pages.compare(); });
};

/* ------------------------------------------------------------------ ภาพต่อเนื่อง (timelapse) */
const L = { frames: [], i: 0, timer: null, fps: 2 };
pages.timelapse = async function () {
  const v = $('#view'); clearInterval(L.timer);
  let types = []; try { types = (await api('/api/types')).types; } catch { /* ว่าง */ }
  const saved = store.get('lapse', { type: types[0]?.type_folder || '', variant: 'corrected', from: '', to: '', labels: ['pass', 'review'] });
  v.innerHTML = `<h1>ภาพต่อเนื่อง</h1><p class="lede">เล่นภาพประเภทเดียวกันหลายรอบต่อกัน เพื่อดูการเปลี่ยนแปลงของเมฆหรือพื้นที่ตามเวลา</p>
    <div class="filters">
      <label class="f">ประเภทภาพ<select id="lt">${types.map((t) => `<option ${t.type_folder === saved.type ? 'selected' : ''}>${esc(t.type_folder)}</option>`).join('')}</select></label>
      <label class="f">รูปแบบ<select id="lv">${Object.entries(VARIANTS).filter(([k]) => k).map(([k, x]) => `<option value="${k}" ${saved.variant === k ? 'selected' : ''}>${x}</option>`).join('')}</select></label>
      <label class="f">ตั้งแต่<input type="date" id="lf" value="${esc(saved.from)}"></label>
      <label class="f">ถึง<input type="date" id="lto" value="${esc(saved.to)}"></label>
      <label class="row small"><input type="checkbox" id="lpass" ${saved.labels.includes('review') ? '' : 'checked'}> เฉพาะภาพที่ผ่าน</label>
      <button class="btn primary" id="lload">โหลดภาพ</button></div><div id="lbody"></div>`;
  if (!types.length) { $('#lbody').innerHTML = '<div class="empty-state"><p>ยังไม่มีภาพในเครื่อง ดึงภาพก่อนที่หน้า "ดึงภาพ"</p></div>'; return; }
  $('#lload').addEventListener('click', async () => {
    const s = { type: $('#lt').value, variant: $('#lv').value, from: $('#lf').value, to: $('#lto').value, labels: $('#lpass').checked ? ['pass'] : ['pass', 'review'] };
    store.set('lapse', s);
    const q = new URLSearchParams({ type_folder: s.type, variant: s.variant, labels: s.labels.join(','), order: 'asc', limit: '1000' });
    if (s.from) q.set('date_from', s.from); if (s.to) q.set('date_to', s.to);
    L.frames = (await api('/api/images?' + q)).images; L.i = 0; drawLapse();
  });
};
function drawLapse() {
  const b = $('#lbody'); clearInterval(L.timer); L.timer = null;
  if (!L.frames.length) { b.innerHTML = '<div class="empty-state"><p>ไม่มีภาพตามเงื่อนไขนี้ ลองเปลี่ยนรูปแบบภาพหรือช่วงวันที่</p></div>'; return; }
  b.innerHTML = `<div class="lapse"><figure><img id="limg" alt="ภาพต่อเนื่อง"><figcaption id="lcap"></figcaption></figure>
    <div class="row" style="margin-top:10px"><button class="btn primary" id="lplay">เล่น</button>
    <label class="row small">ความเร็ว <select id="lfps">${[1, 2, 4, 8].map((x) => `<option value="${x}" ${x === L.fps ? 'selected' : ''}>${x} ภาพ/วินาที</option>`).join('')}</select></label>
    <span class="small muted">${L.frames.length} ภาพ</span></div>
    <input type="range" id="lscrub" min="0" max="${L.frames.length - 1}" value="0" style="width:100%" aria-label="เลือกภาพ"></div>`;
  const show = () => {
    if (!$('#limg')) { clearInterval(L.timer); L.timer = null; return; }
    const f = L.frames[L.i]; $('#limg').src = `/api/preview/${f.id}`; $('#lscrub').value = L.i;
    $('#lcap').textContent = `${L.i + 1}/${L.frames.length} · ${fmt.dateTH(f.date)} ${fmt.time(f.time)} น. · ${f.satellite} · มุมเงย ${fmt.el(f.max_el)}`;
    const nx = L.frames[L.i + 1]; if (nx) { const p = new Image(); p.src = `/api/preview/${nx.id}`; }
  };
  show();
  $('#lscrub').addEventListener('input', (e) => { L.i = +e.target.value; show(); });
  $('#lfps').addEventListener('change', (e) => { L.fps = +e.target.value; if (L.timer) { clearInterval(L.timer); play(); } });
  const play = () => { L.timer = setInterval(() => { L.i = (L.i + 1) % L.frames.length; show(); }, 1000 / L.fps); };
  $('#lplay').addEventListener('click', (e) => { if (L.timer) { clearInterval(L.timer); L.timer = null; e.target.textContent = 'เล่น'; } else { play(); e.target.textContent = 'หยุด'; } });
}

/* ------------------------------------------------------------------ ส่งออก */
pages.export = function () {
  const v = $('#view'); const n = S.selection.size;
  v.innerHTML = `<h1>ส่งออก</h1><p class="lede">ไฟล์ ZIP เก็บโครงสร้างโฟลเดอร์ วันที่ / ชุดภาพ / ประเภทภาพ และมีไฟล์รายการ (CSV) ที่ Excel เปิดภาษาไทยได้</p>
    <div class="grid2">
      <div class="panel stack"><h2 style="margin-top:0">ภาพที่เลือกไว้</h2>
        <p>${n ? `เลือกไว้ ${n} ภาพ` : 'ยังไม่ได้เลือกภาพ — ติ๊กเลือกที่ภาพในหน้าคลังภาพ'}</p>
        <div class="row"><button class="btn primary" id="ex-sel" ${n ? '' : 'disabled'}>ส่งออก ZIP</button>${n ? '<button class="btn" id="ex-clear">ล้างที่เลือก</button>' : ''}</div></div>
      <div class="panel stack"><h2 style="margin-top:0">ตามช่วงวันที่</h2>
        <div class="row"><label class="f">ตั้งแต่<input type="date" id="ex-from"></label><label class="f">ถึง<input type="date" id="ex-to"></label></div>
        <div class="row">${['pass', 'review', 'fail'].map((k) => `<label class="row small"><input type="checkbox" class="ex-l" value="${k}" ${k !== 'fail' ? 'checked' : ''}> ${LABEL[k]}</label>`).join('')}</div>
        <label class="row small"><input type="checkbox" id="ex-meta" checked> รวมข้อมูลรอบ (waterfall, ผลวิเคราะห์, .cadu)</label>
        <div><button class="btn primary" id="ex-range">ส่งออก ZIP</button></div></div>
      <div class="panel stack"><h2 style="margin-top:0">ข้อมูลทุกรอบ</h2><p class="small muted">วัน เวลา ดาวเทียม มุมเงย สัญญาณ จำนวนภาพ และคะแนนภาพดีสุดของทุกรอบในเครื่อง</p>
        <div><a class="btn" href="/api/passes.csv">ดาวน์โหลด CSV</a></div></div></div>
    <div class="panel" id="jobbox" style="margin-top:16px"></div>
    <h2>ไฟล์ที่ส่งออกแล้ว</h2><div id="exlist"></div>`;
  const go = async (body) => {
    try { const r = await api('/api/export', { method: 'POST', json: body }); toast(`กำลังสร้าง ZIP (${r.files} ไฟล์)`); await refreshStatus(); schedulePoll(); updateJobBox(); } catch (e) { toast(e.message, true); }
  };
  $('#ex-sel').addEventListener('click', () => go({ file_ids: [...S.selection.keys()], include_meta: false }));
  $('#ex-clear')?.addEventListener('click', () => { S.selection.clear(); pages.export(); });
  $('#ex-range').addEventListener('click', () => {
    const from = $('#ex-from').value; const to = $('#ex-to').value;
    if (!from || !to) { toast('เลือกวันที่เริ่มและสิ้นสุดก่อน', true); return; }
    go({ from, to, labels: $$('.ex-l').filter((x) => x.checked).map((x) => x.value), include_meta: $('#ex-meta').checked });
  });
  updateJobBox(); renderExports();
};
async function renderExports() {
  const box = $('#exlist'); if (!box) return;
  const { exports } = await api('/api/exports');
  box.innerHTML = exports.length ? `<table class="t"><thead><tr><th>ไฟล์</th><th>ขนาด</th><th>สร้างเมื่อ</th><th></th></tr></thead><tbody>${exports.map((x) => `<tr>
    <td>${esc(x.name)}</td><td>${fmt.bytes(x.size)}</td><td>${new Date(x.mtime * 1000).toLocaleString('th-TH')}</td>
    <td class="row"><a class="btn" href="/api/exports/${encodeURIComponent(x.name)}">ดาวน์โหลด</a><button class="btn danger" data-del="${esc(x.name)}">ลบ</button></td></tr>`).join('')}</tbody></table>` : '<p class="muted">ยังไม่มีไฟล์ที่ส่งออก</p>';
  box.querySelectorAll('[data-del]').forEach((b) => b.addEventListener('click', async () => { await api('/api/exports/' + encodeURIComponent(b.dataset.del), { method: 'DELETE' }); renderExports(); }));
}

/* ------------------------------------------------------------------ AI จำแนกภาพ */
pages.processing = async function () {
  const v = $('#view');
  let s;
  try { s = await api('/api/ai/status'); } catch (e) { v.innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  const info = s.model?.info || {}; const mt = info.metrics_test || {}; const c = s.counts || {};
  const thrModel = info.threshold; const custom = s.settings.threshold != null;
  const L3 = { pass: 'ผ่าน', review: 'ต้องตรวจ', fail: 'ไม่ผ่าน' };
  const vr = s.agreement?.vs_rule || {}; const vm = s.agreement?.vs_manual || {};
  const cell = (a, l) => (vr[a] && vr[a][l]) || 0;
  v.innerHTML = `<h1>AI จำแนกภาพ</h1>
    <p class="lede">ใช้โมเดลที่คุณเทรน (.pt) บอกว่าภาพใช้ได้หรือไม่ ผล AI แสดงเป็นป้ายคู่กับผลคัดเดิมและใช้กรองภาพได้ <b>ผลคัดเดิมและผลที่คุณตั้งเองไม่ถูกเปลี่ยน</b></p>
    <div class="grid2">
      <div class="panel stack"><h2 style="margin-top:0">1. ส่วน AI (PyTorch)</h2>
        ${s.deps.installed ? `<p><span class="badge pass">ติดตั้งแล้ว</span> torch ${esc(s.deps.torch)} · timm ${esc(s.deps.timm)}</p>`
          : `<p><span class="badge fail">ยังไม่ได้ติดตั้ง</span> ต้องดาวน์โหลด PyTorch และ timm หลายร้อย MB (ครั้งเดียว ต้องต่ออินเทอร์เน็ต)</p>
             ${s.in_docker ? '<p class="small">รันใน Docker: สร้าง image ใหม่โดยตั้ง WITH_AI=1 ตามคู่มือ</p>' : '<div><button class="btn primary" id="ai-install">ติดตั้งส่วน AI</button></div>'}`}
      </div>
      <div class="panel stack"><h2 style="margin-top:0">2. ไฟล์โมเดล (.pt)</h2>
        ${s.model ? (info.error ? `<div class="err">${esc(info.error)}</div>` : `<dl class="kv small">
            <dt>วิธี</dt><dd>${esc(info.model)} (${esc(info.architecture)})</dd>
            <dt>เทรนเมื่อ</dt><dd>${esc((info.trained_at || '').replace('T', ' ').slice(0, 16))}${info.trained_on ? '<br>' + esc(info.trained_on) : ''}</dd>
            <dt>จำนวนภาพ</dt><dd>train ${info.n_images?.train ?? '–'} · test ${info.n_images?.test ?? '–'}</dd>
            <dt>ผลบนชุด test</dt><dd>accuracy ${fmt.n4(mt.accuracy)} · ROC-AUC ${fmt.n4(mt.roc_auc)}${mt.precision_good != null ? ` · precision (ใช้ได้) ${fmt.n4(mt.precision_good)}` : ''}</dd>
            <dt>threshold จากการเทรน</dt><dd>${fmt.n4(thrModel)}</dd></dl>`) : '<p class="muted">ยังไม่มีโมเดล</p>'}
        <div class="row"><label class="btn ${s.model ? '' : 'primary'}" ${s.deps.installed ? '' : 'aria-disabled="true" style="opacity:.45;pointer-events:none"'}>
          ${s.model ? 'เปลี่ยนไฟล์โมเดล' : 'เลือกไฟล์ model_satellite_quality.pt'}<input type="file" id="ai-file" accept=".pt" hidden></label>
          ${s.model ? '<button class="btn danger" id="ai-del">ลบโมเดล</button>' : ''}<span id="ai-up" class="small"></span></div>
      </div>
      <div class="panel stack"><h2 style="margin-top:0">3. การใช้งาน</h2>
        <label class="chk"><input type="checkbox" id="ai-en" ${s.settings.enabled !== false ? 'checked' : ''}><span>เปิดใช้ AI (แสดงป้ายและตัวกรอง)</span></label>
        <label class="chk"><input type="checkbox" id="ai-auto" ${s.settings.auto_run !== false ? 'checked' : ''}><span>จำแนกภาพใหม่อัตโนมัติหลังดึงภาพหรือ Pi ส่งมา</span></label>
        <div class="stack" style="gap:6px"><span class="small muted">threshold: ความน่าจะเป็นตั้งแต่ค่านี้ขึ้นไป = "ใช้ได้" (สูงขึ้น = เข้มงวดขึ้น ภาพผ่านน้อยลงแต่แน่ใจขึ้น)</span>
          <label class="chk"><input type="radio" name="ai-thr" value="model" ${custom ? '' : 'checked'}><span>ใช้ค่าจากการเทรน (${fmt.n4(thrModel)})</span></label>
          <label class="chk" style="align-items:center"><input type="radio" name="ai-thr" value="custom" ${custom ? 'checked' : ''}><span>กำหนดเอง</span><input type="number" id="ai-thrv" min="0.01" max="0.99" step="0.01" style="width:90px" value="${custom ? s.settings.threshold : (thrModel ?? 0.5)}"></label></div>
        <label class="f">อุปกรณ์<select id="ai-dev">${[['auto', 'อัตโนมัติ (GPU ถ้ามี)'], ['cpu', 'CPU'], ['mps', 'GPU ของ Mac (MPS)'], ['cuda', 'NVIDIA (CUDA)']].map(([k, t]) => `<option value="${k}" ${s.settings.device === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
        <div><button class="btn primary" id="ai-save">บันทึก</button></div>
      </div>
      <div class="panel stack"><h2 style="margin-top:0">4. จำแนกภาพ</h2>
        <p><span class="aitag good solid">ใช้ได้ ${c.good ?? 0}</span> <span class="aitag bad solid">ใช้ไม่ได้ ${c.bad ?? 0}</span>
          <span class="badge">ยังไม่จำแนก ${c.pending ?? 0}</span>${c.err ? ` <span class="badge fail">เปิดภาพไม่ได้ ${c.err}</span>` : ''}</p>
        <div class="row"><button class="btn primary" id="ai-run" ${s.active ? '' : 'disabled'}>จำแนกภาพที่ยังไม่ได้จำแนก</button>
          <button class="btn" id="ai-runall" ${s.active ? '' : 'disabled'}>จำแนกใหม่ทั้งหมด</button></div>
        <div id="jobbox"></div>
        ${s.job && s.job.status === 'failed' ? `<div class="err small">${esc(s.job.message)}${(s.job.errors || []).map((e) => `<div>${esc(e.error || '')}</div>`).join('')}</div>` : ''}
      </div>
    </div>
    <h2>เทียบผล AI กับผลคัดเดิม</h2>
    <p class="lede">ใช้ดูว่า AI เชื่อถือได้แค่ไหน ผลคัดเดิมมาจากการวัดพิกเซล (หรือค่าที่คุณตั้งเอง) ถ้าสองแบบไม่ตรงกัน ให้เปิดดูภาพแล้วตั้งผลคัดเองในหน้าดูภาพ ตัวเลข "ตรงกับที่คุณตั้งเอง" จะน่าเชื่อถือขึ้นเรื่อยๆ</p>
    <table class="t" style="max-width:640px"><thead><tr><th></th>${['pass', 'review', 'fail'].map((l) => `<th>ผลคัดเดิม: ${L3[l]}</th>`).join('')}</tr></thead><tbody>
      ${['good', 'bad'].map((a) => `<tr><th>AI: ${a === 'good' ? 'ใช้ได้' : 'ใช้ไม่ได้'}</th>${['pass', 'review', 'fail'].map((l) => `<td>${cell(a, l)}</td>`).join('')}</tr>`).join('')}</tbody></table>
    <p>${vm.n ? `ตรงกับผลที่คุณตั้งเอง <b>${vm.agree} จาก ${vm.n} ภาพ (${(vm.rate * 100).toFixed(4)}%)</b>` : 'ยังไม่มีภาพที่คุณตั้งผลคัดเอง จึงยังวัดความแม่นจากการใช้งานจริงไม่ได้'}</p>
    <div class="row"><button class="btn" data-dis="bad|pass">ดูภาพที่ AI ว่าใช้ไม่ได้ แต่ผลคัดเดิมผ่าน (${cell('bad', 'pass')})</button>
      <button class="btn" data-dis="good|fail">ดูภาพที่ AI ว่าใช้ได้ แต่ผลคัดเดิมไม่ผ่าน (${cell('good', 'fail')})</button></div>`;

  const after = async (msg) => { toast(msg); await refreshStatus(); schedulePoll(); pages.processing(); };
  $('#ai-install')?.addEventListener('click', async () => { try { await api('/api/ai/install', { method: 'POST' }); after('เริ่มติดตั้งแล้ว — ใช้เวลาหลายนาที'); } catch (e) { toast(e.message, true); } });
  $('#ai-file')?.addEventListener('change', async (e) => {
    const f = e.target.files[0]; if (!f) return;
    $('#ai-up').textContent = `กำลังอัปโหลดและตรวจไฟล์ ${fmt.bytes(f.size)}…`;
    try { const r = await api('/api/ai/model', { method: 'PUT', body: f, headers: { 'Content-Type': 'application/octet-stream' } }); after(r.job_id ? 'ติดตั้งโมเดลแล้ว — เริ่มจำแนกภาพในคลัง' : 'ติดตั้งโมเดลแล้ว'); }
    catch (er) { $('#ai-up').textContent = ''; toast(er.message, true); }
  });
  $('#ai-del')?.addEventListener('click', async () => { if (!confirmDel()) return; await api('/api/ai/model', { method: 'DELETE' }); after('ลบโมเดลและผล AI แล้ว (ผลคัดเดิมยังอยู่ครบ)'); });
  $('#ai-save').addEventListener('click', async () => {
    const custom = $('input[name=ai-thr]:checked').value === 'custom';
    try {
      await api('/api/settings', { method: 'PUT', json: { ai: { enabled: $('#ai-en').checked, auto_run: $('#ai-auto').checked, device: $('#ai-dev').value, threshold: custom ? +$('#ai-thrv').value : null } } });
      after('บันทึกแล้ว');
    } catch (e) { toast(e.message, true); }
  });
  const run = async (scope) => { try { await api('/api/ai/run', { method: 'POST', json: { scope } }); after('เริ่มจำแนกภาพแล้ว'); } catch (e) { toast(e.message, true); } };
  $('#ai-run').addEventListener('click', () => run('missing'));
  $('#ai-runall').addEventListener('click', () => run('all'));
  v.querySelectorAll('[data-dis]').forEach((b) => b.addEventListener('click', () => {
    const [a, l] = b.dataset.dis.split('|');
    S.filters.ai = a; S.filters.labels = [l]; store.set('filters', S.filters); location.hash = '#/library';
  }));
  updateJobBox();
};
function confirmDel() { return window.confirm('ลบไฟล์โมเดลและผล AI ทั้งหมด? (ภาพและผลคัดเดิมไม่ถูกลบ)'); }

/* ------------------------------------------------------------------ พื้นที่เก็บ: ลบภาพในเครื่องเป็นรายวัน-รายรอบ */
const stationBadge = (x) => (x.on_station === null ? '<span class="badge" title="ยังไม่เคยอ่านข้อมูลจากสถานี">ไม่ทราบว่าอยู่บน Pi ไหม</span>'
  : x.on_station ? `<span class="badge pass" title="ลบจากเครื่องแล้วดึงกลับได้">บน Pi อีก ${x.days_left != null ? fmt.n4(x.days_left) + ' วัน' : '–'}</span>`
    : '<span class="badge fail" title="ลบแล้วดึงกลับไม่ได้">ไม่มีบน Pi แล้ว</span>');
let ST = null;
pages.storage = async function () {
  const v = $('#view');
  try { ST = await api('/api/storage'); } catch (e) { v.innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  const all = new Set(ST.days.flatMap((d) => d.passes.map((p) => p.id)));
  S.purgeSel = new Set([...S.purgeSel].filter((id) => all.has(id)));   // รอบที่ลบไปแล้วหลุดจากรายการเลือก
  const c = ST.cache;
  v.innerHTML = `<h1>พื้นที่เก็บ</h1>
    <p class="lede">ลบภาพที่ดึงมาไว้ในเครื่องเพื่อคืนพื้นที่ เลือกได้ทั้งวันหรือทีละรอบ ภาพบนสถานี (Pi) ไม่ถูกลบ จึงดึงกลับมาได้ตราบที่ Pi ยังเก็บรอบนั้นไว้</p>
    <div class="usage">
      <div><span class="small muted">คลังภาพในเครื่อง</span><b>${fmt.bytes(ST.library_bytes)}</b></div>
      <div><span class="small muted">พื้นที่ว่างในดิสก์</span><b>${fmt.bytes(ST.disk.free)}</b><span class="small muted">จาก ${fmt.bytes(ST.disk.total)}</span></div>
      <div><span class="small muted">ภาพย่อ (สร้างใหม่ได้เอง)</span><b>${fmt.bytes(c.thumbs_bytes)}</b>
        <button class="btn small" id="cc-thumbs" ${c.thumbs_files ? '' : 'disabled'}>ล้างภาพย่อ</button></div>
      <div><span class="small muted">ไฟล์ดาวน์โหลดค้าง (.part)</span><b>${fmt.bytes(c.parts_bytes)}</b>
        <button class="btn small" id="cc-parts" ${c.parts_files ? '' : 'disabled'} title="ไฟล์ที่ดาวน์โหลดไม่จบ ใช้ดึงต่อจากจุดเดิม">ล้าง</button></div>
    </div>
    <div id="jobbox" data-quiet="1" style="margin-top:14px"></div>
    <h2>เลือกวันและรอบที่จะลบ</h2>
    ${ST.manifest_at ? `<p class="small muted">สถานะบน Pi จากข้อมูลสถานีที่อ่านล่าสุด ${fmt.when(ST.manifest_at)} <button class="btn small" id="st-refresh">อ่านใหม่</button></p>`
      : '<div class="warn small">ยังไม่เคยอ่านข้อมูลจากสถานี จึงบอกไม่ได้ว่ารอบไหนยังดึงกลับได้ <button class="btn small" id="st-refresh">อ่านข้อมูลสถานี</button></div>'}
    ${ST.days.length ? `<div class="filters" role="group" aria-label="เลือกตามช่วงวันที่">
        <label class="row small">ตั้งแต่ <input type="date" id="pr-from" value="${esc(S.range.pfrom || '')}"></label>
        <label class="row small">ถึง <input type="date" id="pr-to" value="${esc(S.range.pto || '')}"></label>
        <button class="btn" id="pr-range">เลือกทุกรอบในช่วงนี้</button><span class="sep"></span>
        <button class="btn" id="pr-all">เลือกทั้งหมด</button><button class="btn" id="pr-none">ไม่เลือก</button></div>
      <div class="plist" id="plist">${ST.days.map(dayRowHTML).join('')}</div>
      <div class="pbar" id="pbar"></div>`
      : '<div class="empty-state"><p>ไม่มีภาพในเครื่อง</p></div>'}
    <h2>รอบที่ลบออกจากเครื่องแล้ว</h2>
    ${ST.removed.length ? `<p class="small muted">ดึงกลับ = ดาวน์โหลดรอบนั้นจาก Pi อีกครั้ง พร้อมแท็ก โน้ต และผลคัดที่ตั้งเองเดิม · เอาออกจากรายการ = ลืมแท็กและโน้ตที่เก็บไว้ ถ้ารอบยังอยู่บน Pi จะถูกดึงกลับเมื่อกด "ดึงทั้งหมด" ครั้งถัดไป</p>
      <div class="plist" id="rmtable"><label class="prow day-row"><input type="checkbox" id="rm-all"><b>เลือกทั้งหมด (${ST.removed.length} รอบ)</b></label>
      ${ST.removed.map((r) => `<label class="prow rm-row"><input type="checkbox" data-rm="${esc(r.id)}">
        <span><b>${esc(fmt.dateTH(r.date))} ${esc(fmt.time(r.time))} ${esc(fmt.sat(r.satellite))}</b>
          <span class="small muted" style="display:block">ลบเมื่อ ${fmt.when(r.removed_at)} · ${r.files} ไฟล์${r.kept ? ` · เก็บแท็ก/โน้ต/ผลคัดไว้ ${r.kept} รายการ` : ''} · ${r.block ? 'ไม่ดึงกลับเอง' : 'จะดึงกลับเมื่อดึงภาพครั้งถัดไป'}</span></span>
        ${stationBadge(r)}<span class="sz">${fmt.bytes(r.bytes)}</span></label>`).join('')}</div>
      <div class="row" style="margin-top:10px"><button class="btn primary" id="rm-restore" disabled>ดึงกลับมา</button><button class="btn" id="rm-forget" disabled>เอาออกจากรายการ</button></div>`
      : '<p class="muted">ยังไม่มี</p>'}`;
  bindStorage();
  updateJobBox(); drawPbar(); syncChecks();
};
function dayRowHTML(d) {
  const open = S.stOpen.has(d.date);
  const gone = d.passes.filter((p) => p.on_station === false).length;
  return `<div class="pday" data-day="${d.date}">
    <div class="prow day-row"><input type="checkbox" data-pday="${d.date}" aria-label="เลือกทุกรอบของ ${esc(fmt.dateTH(d.date))}">
      <button class="pt" data-toggle="${d.date}" aria-expanded="${open}"><span class="caret">▸</span><b>${esc(fmt.dateTH(d.date))}</b></button>
      <span class="small muted">${d.passes.length} รอบ · ${d.files} ไฟล์</span>${gone ? `<span class="badge fail">${gone} รอบไม่มีบน Pi แล้ว</span>` : ''}
      <span class="sz">${fmt.bytes(d.bytes)}</span></div>
    ${open ? d.passes.map((p) => `<label class="prow pass-row"><input type="checkbox" data-pid="${esc(p.id)}">
      <span>${arc(p.max_el, 'var(--muted)', 30, 14)} ${esc(fmt.time(p.time))} ${esc(fmt.sat(p.satellite))}</span>
      <span class="small muted">${p.images} ภาพ · ${p.files} ไฟล์${p.complete ? '' : ' · ดึงมาไม่ครบ'}${p.source === 'push' ? ' · Pi ส่งมา' : ''}</span>
      ${stationBadge(p)}<span class="sz">${fmt.bytes(p.bytes)}</span></label>`).join('') : ''}</div>`;
}
function syncChecks() {
  for (const d of ST?.days || []) {
    const box = $(`[data-pday="${d.date}"]`); if (!box) continue;
    const n = d.passes.filter((p) => S.purgeSel.has(p.id)).length;
    box.checked = n === d.passes.length; box.indeterminate = n > 0 && n < d.passes.length;
  }
  $$('[data-pid]').forEach((b) => { b.checked = S.purgeSel.has(b.dataset.pid); });
}
function drawPbar() {
  const bar = $('#pbar'); if (!bar) return;
  const sel = ST.days.flatMap((d) => d.passes).filter((p) => S.purgeSel.has(p.id));
  if (!sel.length) { bar.classList.add('hidden'); bar.innerHTML = ''; return; }
  const size = sel.reduce((a, p) => a + p.bytes, 0); const files = sel.reduce((a, p) => a + p.files, 0);
  const gone = sel.filter((p) => p.on_station === false).length;
  bar.classList.remove('hidden');
  bar.innerHTML = `<span>เลือก <b>${sel.length} รอบ</b> · ${files} ไฟล์ · <b>${fmt.bytes(size)}</b>${gone ? ` · <span class="gone">${gone} รอบไม่มีบน Pi แล้ว</span>` : ''}</span>
    <button class="btn" id="pb-none">ไม่เลือก</button><button class="btn dangerfill" id="pb-del">ลบที่เลือกออกจากเครื่อง</button>`;
  $('#pb-none').addEventListener('click', () => { S.purgeSel.clear(); syncChecks(); drawPbar(); });
  $('#pb-del').addEventListener('click', () => confirmPurge([...S.purgeSel]));
}
function bindStorage() {
  const changed = () => { syncChecks(); drawPbar(); };
  $('#plist')?.addEventListener('change', (e) => {
    const t = e.target;
    if (t.dataset.pday) {
      const d = ST.days.find((x) => x.date === t.dataset.pday);
      d.passes.forEach((p) => (t.checked ? S.purgeSel.add(p.id) : S.purgeSel.delete(p.id)));
    } else if (t.dataset.pid) { t.checked ? S.purgeSel.add(t.dataset.pid) : S.purgeSel.delete(t.dataset.pid); }
    changed();
  });
  $('#plist')?.addEventListener('click', (e) => {
    const b = e.target.closest('[data-toggle]'); if (!b) return;
    const k = b.dataset.toggle; S.stOpen.has(k) ? S.stOpen.delete(k) : S.stOpen.add(k);
    const d = ST.days.find((x) => x.date === k);
    b.closest('.pday').outerHTML = dayRowHTML(d); changed();
  });
  $('#pr-range')?.addEventListener('click', () => {
    const f = $('#pr-from').value; const t = $('#pr-to').value || f;
    if (!f) { toast('เลือกวันที่เริ่มก่อน', true); return; }
    const [a, b] = f <= t ? [f, t] : [t, f];
    S.range.pfrom = a; S.range.pto = b; store.set('range', S.range);
    let n = 0; ST.days.filter((d) => d.date >= a && d.date <= b).forEach((d) => d.passes.forEach((p) => { S.purgeSel.add(p.id); n++; }));
    toast(n ? `เลือกเพิ่ม ${n} รอบ` : 'ไม่มีรอบในช่วงนี้', !n); changed();
  });
  $('#pr-all')?.addEventListener('click', () => { ST.days.forEach((d) => d.passes.forEach((p) => S.purgeSel.add(p.id))); changed(); });
  $('#pr-none')?.addEventListener('click', () => { S.purgeSel.clear(); changed(); });
  $('#st-refresh')?.addEventListener('click', async () => {
    try { await api('/api/station/refresh', { method: 'POST' }); toast('อ่านข้อมูลสถานีแล้ว'); pages.storage(); } catch (e) { toast(e.message, true); }
  });
  const clear = async (what, label) => {
    try { const r = await api('/api/cache/clear', { method: 'POST', json: { what } }); toast(`${label}แล้ว ${r.files} ไฟล์ (${fmt.bytes(r.bytes)})`); pages.storage(); } catch (e) { toast(e.message, true); }
  };
  $('#cc-thumbs')?.addEventListener('click', () => clear('thumbs', 'ล้างภาพย่อ'));
  $('#cc-parts')?.addEventListener('click', () => clear('parts', 'ล้างไฟล์ดาวน์โหลดค้าง'));
  const rmSel = () => $$('[data-rm]:checked').map((b) => b.dataset.rm);
  const rmUpd = () => { const n = rmSel().length; $('#rm-restore').disabled = $('#rm-forget').disabled = !n; };
  $('#rmtable')?.addEventListener('change', (e) => { if (e.target.id === 'rm-all') $$('[data-rm]').forEach((b) => { b.checked = e.target.checked; }); rmUpd(); });
  $('#rm-restore')?.addEventListener('click', async () => {
    const ids = rmSel(); const gone = ST.removed.filter((r) => ids.includes(r.id) && r.on_station === false).length;
    try {
      await api('/api/restore', { method: 'POST', json: { pass_ids: ids } });
      toast(`เริ่มดึงกลับ ${ids.length - gone} รอบ${gone ? ` (${gone} รอบไม่มีบน Pi แล้ว ดึงไม่ได้)` : ''}`);
      await refreshStatus(); schedulePoll(); pages.storage();
    } catch (e) { toast(e.message, true); }
  });
  $('#rm-forget')?.addEventListener('click', async () => {
    const ids = rmSel();
    if (!window.confirm(`เอา ${ids.length} รอบออกจากรายการ? แท็กและโน้ตที่เก็บไว้ของรอบเหล่านี้จะหายไป`)) return;
    try { await api('/api/removed/forget', { method: 'POST', json: { pass_ids: ids } }); toast('เอาออกจากรายการแล้ว'); pages.storage(); } catch (e) { toast(e.message, true); }
  });
}
/* หน้าต่างยืนยันการลบ (ใช้ทั้งหน้าพื้นที่เก็บและปุ่มในคลังภาพ) */
async function confirmPurge(ids) {
  if (!ids.length) return;
  let pl;
  try { pl = await api('/api/purge/plan', { method: 'POST', json: { pass_ids: ids } }); } catch (e) { toast(e.message, true); return; }
  if (!pl.passes) { toast('ไม่พบรอบที่เลือกในเครื่อง', true); return; }
  const dlg = $('#purgedlg'); const gone = pl.not_on_station; const one = (x) => `${esc(fmt.dateTH(x.date))} ${esc(fmt.time(x.time))} ${esc(fmt.sat(x.satellite))}`;
  dlg.innerHTML = `<form method="dialog" class="stack">
    <h2 id="pdl-t" style="margin:0">ลบ ${pl.passes} รอบออกจากเครื่อง?</h2>
    <p style="margin:0">${pl.files} ไฟล์ · <b>${fmt.bytes(pl.bytes)}</b> จะถูกลบจากเครื่องนี้ ภาพบนสถานี (Pi) ไม่ถูกลบ</p>
    ${gone.length ? `<div class="err"><b>${gone.length} รอบ${pl.station_known ? 'ไม่มีบน Pi แล้ว' : ' ยังไม่รู้ว่า Pi ยังเก็บไว้ไหม (ยังไม่เคยอ่านข้อมูลสถานี)'} — ลบแล้วอาจดึงกลับไม่ได้อีก</b>
      <div class="small">${gone.slice(0, 6).map(one).join(' · ')}${gone.length > 6 ? ` และอีก ${gone.length - 6} รอบ` : ''}</div>
      <label class="chk" style="margin-top:6px"><input type="checkbox" id="pdl-perm"><span>เข้าใจแล้ว ลบถาวร</span></label></div>` : ''}
    ${pl.expiring_soon.length ? `<div class="warn small">${pl.expiring_soon.length} รอบจะถูกลบจาก Pi ภายใน 3 วัน ถ้าจะดึงกลับต้องทำก่อนนั้น: ${pl.expiring_soon.slice(0, 4).map(one).join(' · ')}</div>` : ''}
    <label class="chk"><input type="checkbox" id="pdl-block" checked><span>ไม่ต้องดึงรอบเหล่านี้กลับมาเอง
      <span class="small muted" style="display:block">ตอนดึงภาพ (ทั้งหมดหรือตามช่วงวันที่) ซิงก์อัตโนมัติ หรือ Pi ส่งมา จะข้ามรอบเหล่านี้ ดึงกลับเองได้ที่หน้าพื้นที่เก็บ</span></span></label>
    <p class="small muted" style="margin:0">แท็ก โน้ต และผลคัดที่ตั้งเองจะเก็บไว้ ถ้าดึงกลับมาจะกลับมาเหมือนเดิม ไฟล์อื่นที่คุณวางไว้เองในโฟลเดอร์ไม่ถูกลบ</p>
    <div class="row" style="justify-content:flex-end"><button class="btn" value="cancel">ยกเลิก</button>
      <button class="btn dangerfill" value="ok" id="pdl-ok" ${gone.length ? 'disabled' : ''}>ลบ ${pl.passes} รอบ</button></div></form>`;
  $('#pdl-perm')?.addEventListener('change', (e) => { $('#pdl-ok').disabled = !e.target.checked; });
  dlg.onclose = async () => {
    if (dlg.returnValue !== 'ok') return;
    try {
      await api('/api/purge', { method: 'POST', json: { pass_ids: pl.ids, block: $('#pdl-block').checked, confirm_permanent: !!$('#pdl-perm')?.checked } });
      S.purging = true; pl.ids.forEach((id) => S.purgeSel.delete(id));
      toast(`เริ่มลบ ${pl.passes} รอบ`);
      await refreshStatus(); schedulePoll();
      if (route() === 'storage') pages.storage();
    } catch (e) { toast(e.message, true); }
  };
  dlg.returnValue = ''; dlg.showModal(); $('#pdl-ok').disabled || $('#pdl-ok').focus();
}

/* ------------------------------------------------------------------ สถานะ */
pages.status = async function () {
  const v = $('#view'); await refreshStatus(true); const s = S.status;
  if (!s) { v.innerHTML = '<div class="err">ติดต่อโปรแกรมไม่ได้</div>'; return; }
  const st = s.station; const L2 = s.counts.labels || {};
  v.innerHTML = `<h1>สถานะ</h1>
    <div class="grid2">
      <div class="panel"><h2 style="margin-top:0">การเชื่อมต่อสถานี</h2>
        <p><span class="badge ${st.online ? 'pass' : 'fail'}">${st.online ? 'ต่อได้' : 'ต่อไม่ได้'}</span> ${st.url ? esc(st.url) : ''}</p>
        ${(st.errors || []).map((e) => `<div class="err small" style="margin-bottom:6px">${esc(e.url)}: ${esc(e.error)}</div>`).join('')}
        <dl class="kv small"><dt>ดึงล่าสุด</dt><dd>${fmt.when(s.last_sync)}</dd><dt>อ่านข้อมูลสถานีล่าสุด</dt><dd>${fmt.when(s.manifest_at)}</dd>
        <dt>AI จำแนกภาพ</dt><dd>${s.ai?.active ? `เปิดอยู่ · ใช้ได้ ${s.ai.counts.good} · ใช้ไม่ได้ ${s.ai.counts.bad} · รอจำแนก ${s.ai.counts.pending}` : (s.ai?.model_present ? 'มีโมเดลแต่ยังไม่พร้อม (ดูหน้า AI)' : 'ยังไม่ได้ติดตั้งโมเดล')}</dd>
        <dt>รับจาก Pi โดยตรง</dt><dd>${s.push.enabled ? (s.push.running ? `เปิดอยู่ที่พอร์ต ${s.push.port}` : 'ตั้งให้เปิดแต่เปิดไม่สำเร็จ (ดู viewer.log)') : 'ปิด'}</dd></dl>
        <div class="row" style="margin-top:10px"><button class="btn" id="st-test">ทดสอบอีกครั้ง</button><a class="btn" href="#/settings">ตั้งค่าการเชื่อมต่อ</a></div></div>
      <div class="panel"><h2 style="margin-top:0">คลังภาพในเครื่อง</h2>
        <dl class="kv"><dt>ชุดภาพ</dt><dd>${s.counts.passes} รอบ</dd><dt>ภาพ</dt><dd>${s.counts.images} ภาพ</dd>
        <dt>ผลคัด</dt><dd><span class="badge pass">ผ่าน ${L2.pass || 0}</span> <span class="badge review">ต้องตรวจ ${L2.review || 0}</span> <span class="badge fail">ไม่ผ่าน ${L2.fail || 0}</span></dd>
        <dt>ขนาดไฟล์</dt><dd>${fmt.bytes(s.counts.bytes)}</dd><dt>พื้นที่ว่าง</dt><dd>${fmt.bytes(s.disk.free)} จาก ${fmt.bytes(s.disk.total)}</dd>
        <dt>ที่เก็บ</dt><dd class="small">${esc(s.disk.data_path)}</dd><dt>เวอร์ชัน</dt><dd>${esc(s.version)}${s.in_docker ? ' (Docker)' : ''}</dd></dl>
        <div class="row" style="margin-top:10px"><button class="btn" id="st-open">เปิดโฟลเดอร์คลังภาพ</button><a class="btn" href="#/storage">ลบภาพในเครื่อง / ล้างภาพย่อ</a><button class="btn" id="st-rescore">คำนวณคะแนนคุณภาพใหม่</button></div></div></div>
    <h2>รอบที่ใกล้ถูกลบจาก Pi</h2>${(s.expiring || []).length ? `<table class="t"><tbody>${s.expiring.map((x) => `<tr><td>${esc(fmt.dateTH(x.date))} ${esc(fmt.time(x.time))}</td><td>${esc(x.satellite)}</td><td>อีก ${fmt.n4(x.days_left)} วัน</td></tr>`).join('')}</tbody></table><p><a class="btn primary" href="#/sync">ไปดึงภาพ</a></p>` : '<p class="muted">ไม่มี — ทุกรอบบนสถานีอยู่ในเครื่องแล้ว หรือยังไม่ใกล้หมดอายุ</p>'}`;
  $('#st-test').addEventListener('click', () => pages.status());
  $('#st-open').addEventListener('click', () => openFolder(null));
  $('#st-rescore').addEventListener('click', async () => { await api('/api/rescore', { method: 'POST' }); toast('เริ่มคำนวณคะแนนใหม่'); schedulePoll(); });
};

/* ------------------------------------------------------------------ ตั้งค่า */
pages.settings = async function () {
  const v = $('#view'); const c = await api('/api/settings');
  const tok = () => { const a = new Uint8Array(24); crypto.getRandomValues(a); return btoa(String.fromCharCode(...a)).replace(/[+/=]/g, (x) => ({ '+': '-', '/': '_', '=': '' }[x])); };
  v.innerHTML = `<h1>ตั้งค่า</h1><p class="lede">ค่าทั้งหมดเก็บในไฟล์ ${esc(c.config_file)} บนเครื่องนี้เท่านั้น รหัสผ่านไม่ถูกส่งกลับมาที่หน้าเว็บ</p>
  <form id="sf" class="stack" style="max-width:760px">
    <div class="panel stack"><h2 style="margin-top:0">การเชื่อมต่อสถานี</h2>
      <label class="f">ที่อยู่เว็บของสถานี (บรรทัดละ 1 ที่อยู่ ลองตามลำดับ)<textarea name="urls" rows="3">${esc(c.station.urls.join('\n'))}</textarea></label>
      <div class="row"><label class="f">ชื่อผู้ใช้<input type="text" name="username" value="${esc(c.station.username)}" autocomplete="username"></label>
      <label class="f" style="flex:1">รหัสผ่าน<input type="password" name="password" autocomplete="current-password" placeholder="${c.station.password_set ? 'ตั้งไว้แล้ว — เว้นว่างเพื่อใช้รหัสเดิม' : 'ยังไม่ได้ตั้ง'}"></label></div>
      <div class="row"><button type="button" class="btn" id="s-test">ทดสอบการเชื่อมต่อ</button><span id="s-testres" class="small"></span></div></div>
    <div class="panel stack"><h2 style="margin-top:0">การดึงภาพ</h2>
      <label class="row"><input type="checkbox" name="include_cadu" ${c.sync.include_cadu ? 'checked' : ''}> ดึงไฟล์ .cadu (ข้อมูลดิบที่ถอดแล้ว ใช้ประมวลผลใหม่ด้วย SatDump)</label>
      <label class="row"><input type="checkbox" name="include_failed_passes" ${c.sync.include_failed_passes ? 'checked' : ''}> ดึงรอบที่รับไม่สำเร็จด้วย (ได้ waterfall และผลวิเคราะห์)</label>
      <div class="row"><label class="f">ดึงรอบใหม่อัตโนมัติทุก (นาที, 0 = ปิด)<input type="number" name="auto_sync_minutes" min="0" value="${c.sync.auto_sync_minutes}"></label>
      <label class="f">เตือนก่อนถูกลบจาก Pi (วัน)<input type="number" name="expiry_warn_days" min="1" value="${c.sync.expiry_warn_days}"></label>
      <label class="f">ลองดาวน์โหลดซ้ำ (ครั้ง)<input type="number" name="retries" min="1" max="10" value="${c.sync.retries}"></label></div></div>
    <div class="panel stack"><h2 style="margin-top:0">เกณฑ์คัดภาพ</h2>
      <div class="row"><label class="f">คะแนนผ่าน (≥)<input type="number" name="pass_score" step="1" value="${c.quality.pass_score}"></label>
      <label class="f">คะแนนต้องตรวจ (≥)<input type="number" name="review_score" step="1" value="${c.quality.review_score}"></label>
      <label class="f">ระดับที่ถือว่าดำ (0–255)<input type="number" name="black_level" value="${c.quality.black_level}"></label>
      <label class="f">จำนวนเส้นภาพขั้นต่ำ<input type="number" name="min_lines" value="${c.quality.min_lines}"></label></div>
      <p class="small muted">เปลี่ยนเกณฑ์แล้วระบบคำนวณคะแนนใหม่ให้ทุกภาพ ภาพต้นฉบับไม่ถูกลบหรือแก้</p></div>
    <div class="panel stack"><h2 style="margin-top:0">รับภาพจาก Pi โดยตรง</h2>
      <p class="small muted">เปิดแล้ว Pi จะส่งภาพมาที่เครื่องนี้ทันทีหลังรับสำเร็จ (ต้องตั้ง export ใน config.yaml ของ Pi ให้ตรงกัน ดูคู่มือ) เปลี่ยนค่านี้แล้วต้องปิดและเปิดโปรแกรมใหม่</p>
      <label class="row"><input type="checkbox" name="push_enabled" ${c.push.enabled ? 'checked' : ''}> เปิดรับข้อมูลจาก Pi</label>
      <div class="row"><label class="f">พอร์ต<input type="number" name="push_port" value="${c.push.port}"></label>
      <label class="f" style="flex:1">token<input type="text" name="push_token" placeholder="${c.push.token_set ? 'ตั้งไว้แล้ว — เว้นว่างเพื่อใช้ค่าเดิม' : 'อย่างน้อย 16 ตัว'}"></label>
      <button type="button" class="btn" id="s-gen" style="align-self:flex-end">สร้าง token</button></div></div>
    <div class="panel stack"><h2 style="margin-top:0">การแสดงผล</h2>
      <label class="f">เขตเวลา (ใช้จัดโฟลเดอร์วันที่)<input type="text" name="timezone" value="${esc(c.display.timezone)}"></label></div>
    <div><button class="btn primary" type="submit">บันทึกการตั้งค่า</button></div>
  </form>`;
  $('#s-gen').addEventListener('click', () => { $('[name=push_token]').value = tok(); toast('สร้าง token แล้ว — คัดลอกไปใส่ใน config.yaml ของ Pi ก่อนกดบันทึก'); });
  $('#s-test').addEventListener('click', async () => {
    const out = $('#s-testres'); out.textContent = 'กำลังทดสอบ… (บันทึกค่าก่อนทดสอบ)';
    try {
      await saveSettings(true);
      const r = await api('/api/settings/test', { method: 'POST' });
      out.innerHTML = r.ok ? `<span class="badge pass">ต่อได้</span> ${esc(r.url)} · บนสถานีมี ${r.passes} รอบ` : `<span class="badge fail">ต่อไม่ได้</span> ${esc((r.errors || []).map((e) => `${e.url}: ${e.error}`).join(' | '))}`;
      refreshStatus();
    } catch (e) { out.textContent = e.message; }
  });
  $('#sf').addEventListener('submit', async (e) => { e.preventDefault(); try { await saveSettings(false); } catch (er) { toast(er.message, true); } });
};
async function saveSettings(quiet) {
  const f = $('#sf'); const g = (n) => f.elements[n];
  const body = {
    station: { urls: g('urls').value.split('\n'), username: g('username').value, password: g('password').value },
    sync: { include_cadu: g('include_cadu').checked, include_failed_passes: g('include_failed_passes').checked, auto_sync_minutes: +g('auto_sync_minutes').value, expiry_warn_days: +g('expiry_warn_days').value, retries: +g('retries').value },
    quality: { pass_score: +g('pass_score').value, review_score: +g('review_score').value, black_level: +g('black_level').value, min_lines: +g('min_lines').value },
    push: { enabled: g('push_enabled').checked, port: +g('push_port').value, token: g('push_token').value },
    display: { timezone: g('timezone').value.trim() },
  };
  const r = await api('/api/settings', { method: 'PUT', json: body });
  g('password').value = ''; g('push_token').value = '';
  if (!quiet) toast(r.restart_needed ? 'บันทึกแล้ว — ปิดและเปิดโปรแกรมใหม่เพื่อใช้ค่ารับข้อมูลจาก Pi' : 'บันทึกการตั้งค่าแล้ว');
  return r;
}

/* ------------------------------------------------------------------ เริ่ม */
(async function start() {
  await refreshStatus();
  schedulePoll();
  render();
})();
