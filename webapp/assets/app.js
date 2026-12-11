/* Oson Budget — Telegram Mini App.
   Ma'lumot: /api/app/* (budget_bot_webhook.py, "MINI APP" bo'limi).
   Kirish: Telegram initData (Authorization: tma ...).
   Demo: Telegram'siz /app/?demo=1 — namuna ma'lumotlar, serverga so'rov yo'q. */
{
const tg = window.Telegram && window.Telegram.WebApp;
const INIT = tg && tg.initData || "";
const DEMO = !INIT && /[?&]demo=1/.test(location.search);
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, ch => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));
const fmt = n => String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, " ").replace(/^-/, "−");
const som = n => fmt(n) + " so'm";
const mln = n => Math.abs(n) >= 1e6 ? (Math.round(n / 1e4) / 100).toString().replace(".", ",") + " mln" : fmt(Math.round(n / 1000)) + " ming";
const name = c => (String(c || "").replace(/^[^\p{L}\p{N}]+/u, "").trim() || String(c || ""));
const MON = ["yanvar","fevral","mart","aprel","may","iyun","iyul","avgust","sentabr","oktabr","noyabr","dekabr"];
const MONC = ["Yanvar","Fevral","Mart","Aprel","May","Iyun","Iyul","Avgust","Sentabr","Oktabr","Noyabr","Dekabr"];
const WD = ["yakshanba","dushanba","seshanba","chorshanba","payshanba","juma","shanba"];
const pd = s => { const [y, m, d] = String(s).split("-").map(Number); return {y, m, d: d || 1}; };
const mkey = (y, m) => `${y}-${String(m).padStart(2, "0")}`;
const shiftMonth = (key, k) => { const p = pd(key); const dt = new Date(p.y, p.m - 1 + k, 1); return mkey(dt.getFullYear(), dt.getMonth() + 1); };
const dayDiff = (a, b) => { const x = pd(a), y = pd(b); return Math.round((new Date(x.y, x.m - 1, x.d) - new Date(y.y, y.m - 1, y.d)) / 864e5); };

// ---------- ikonkalar va kategoriya ranglari ----------
const P = {
  cart:'<circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2.5 3h2.6l2.3 11.2a1.5 1.5 0 0 0 1.5 1.2h8.6a1.5 1.5 0 0 0 1.5-1.1L21 7H6"/>',
  car:'<path d="M5 17H4a1 1 0 0 1-1-1v-3.5l2-5A2 2 0 0 1 6.9 6h10.2a2 2 0 0 1 1.9 1.5l2 5V16a1 1 0 0 1-1 1h-1M9.5 17h5M3.5 12.5h17"/><circle cx="7.5" cy="17" r="2"/><circle cx="16.5" cy="17" r="2"/>',
  home:'<path d="M3 10.5 12 3l9 7.5M5 9v11h14V9M10 20v-6h4v6"/>',
  pill:'<rect x="2.5" y="8.5" width="19" height="7" rx="3.5" transform="rotate(-45 12 12)"/><path d="m8.5 8.5 7 7"/>',
  ticket:'<path d="M3 7h18v3.5a1.5 1.5 0 0 0 0 3V17H3v-3.5a1.5 1.5 0 0 0 0-3z"/><path d="M14.5 7.5v2M14.5 11v2M14.5 14.5v2"/>',
  shirt:'<path d="M8 3 3.5 5.5 5 10l2-1v12h10V9l2 1 1.5-4.5L16 3a4 4 0 0 1-8 0z"/>',
  cap:'<path d="M2 9.5 12 5l10 4.5-10 4.5z"/><path d="M6 11.3V16c0 1.4 2.7 3 6 3s6-1.6 6-3v-4.7M22 9.5V15"/>',
  bulb:'<path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2V16h5v-.1c0-.8.4-1.5 1-2A6 6 0 0 0 12 3z"/>',
  phone:'<rect x="6.5" y="2.5" width="11" height="19" rx="2.5"/><path d="M11 18.5h2"/>',
  gift:'<rect x="3.5" y="8" width="17" height="4" rx="1"/><path d="M5 12v8.5h14V12M12 8v12.5M12 8S10.5 3.5 8 4.2C6 4.8 7 8 12 8zM12 8s1.5-4.5 4-3.8C18 4.8 17 8 12 8z"/>',
  dumbbell:'<path d="M6.5 6.5v11M17.5 6.5v11M3.5 9v6M20.5 9v6M6.5 12h11"/>',
  plane:'<path d="M21 15.5v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0v5l-8 5v2l8-2.5V18l-2 1.5V21l3.5-1 3.5 1v-1.5L13 18v-5z"/>',
  box:'<path d="M3.5 7.5 12 3l8.5 4.5v9L12 21l-8.5-4.5zM3.5 7.5 12 12l8.5-4.5M12 12v9"/>',
  case:'<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8.5 7V5.5A1.5 1.5 0 0 1 10 4h4a1.5 1.5 0 0 1 1.5 1.5V7M3 12.5h18"/>',
  laptop:'<rect x="4.5" y="5" width="15" height="10" rx="1.5"/><path d="M2.5 19h19"/>',
  trend:'<path d="m3 17 6-6 4 4 8-8M15 7h6v6"/>',
  pct:'<path d="M19 5 5 19"/><circle cx="7" cy="7" r="2.5"/><circle cx="17" cy="17" r="2.5"/>',
  tag:'<path d="M3 12.6V4a1 1 0 0 1 1-1h8.6L21 11.4a1.5 1.5 0 0 1 0 2.1L13.5 21a1.5 1.5 0 0 1-2.1 0z"/><circle cx="7.5" cy="7.5" r="1.5"/>',
  coins:'<ellipse cx="9" cy="7" rx="6" ry="3"/><path d="M3 7v4c0 1.7 2.7 3 6 3s6-1.3 6-3V7M9 14v3c0 1.7 2.7 3 6 3s6-1.3 6-3v-4c0-1.6-2.4-2.9-5.5-3"/>',
  dots:'<circle cx="6" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="18" cy="12" r="1.3"/>'
};
const CAT = {
  "Oziq-ovqat":["cart","#ef8a2b"],"Transport":["car","#2f7de1"],"Uy-joy":["home","#7a5af5"],
  "Salomatlik":["pill","#e0456b"],"Ko'ngil ochar":["ticket","#c04fd8"],"Kiyim-kechak":["shirt","#14a3a0"],
  "Ta'lim":["cap","#4f5bd5"],"Kommunal":["bulb","#d9a400"],"Aloqa":["phone","#0ea5c6"],
  "Sovg'alar":["gift","#e65aa5"],"Sport":["dumbbell","#22a06b"],"Sayohat":["plane","#3b9be8"],
  "Boshqa":["box","#7b8a84"],"Boshqalar":["dots","#7b8a84"],
  "Maosh":["case","#178a55"],"Freelance":["laptop","#2f7de1"],"Investitsiya":["trend","#0f9d8a"],
  "Sovg'a":["gift","#e65aa5"],"Bank foizi":["pct","#7a5af5"],"Sotish":["tag","#ef8a2b"],"Boshqa daromad":["coins","#7b8a84"]
};
const SPARE = ["#ef8a2b","#2f7de1","#7a5af5","#e0456b","#14a3a0","#d9a400","#0ea5c6","#e65aa5","#22a06b"];
const cinfo = c => {
  const n = name(c);
  if (CAT[n]) return CAT[n];
  let h = 0; for (const ch of n) h = (h * 31 + ch.codePointAt(0)) % 9973;
  return ["box", SPARE[h % SPARE.length]];
};
const ci = c => { const [k, col] = cinfo(c); return `<span class="ci" style="--c:${col}"><svg viewBox="0 0 24 24">${P[k]}</svg></span>`; };
const STAR = '<svg viewBox="0 0 24 24"><path fill="#f5b400" d="m12 2 3 6.6 7.2.7-5.4 4.8 1.6 7.1L12 17.6 5.6 21.2l1.6-7.1L1.8 9.3 9 8.6z"/></svg>';
const CARD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="5" width="20" height="14" rx="3"/><path d="M2 10h20"/></svg>';
const FLAME = '<svg viewBox="0 0 24 24"><path d="M12 2s5 5 5 10a5 5 0 0 1-10 0c0-2 1-3.5 1-3.5S9 11 11 11c0-4 1-9 1-9z"/></svg>';

// ---------- holat ----------
const S = {
  tab: "home", boot: null, list: null, rep: null, adm: null, err: null,
  filter: "all", q: "", from: "", to: "", rsec: "sum", dsel: null, bsel: null, dview: "open",
  plan: "yearly", method: "stars", sheet: null, receiptFile: null, busy: false
};
const today = () => S.boot ? S.boot.today : "";
const balName = id => { const b = (S.boot.balances || []).find(x => x.id === id); return b ? b.name : "Hisobsiz"; };
const haptic = kind => { try { if (tg && tg.isVersionAtLeast("6.1")) kind === "ok" ? tg.HapticFeedback.notificationOccurred("success") : tg.HapticFeedback.impactOccurred("light"); } catch (e) {} };

// ---------- API ----------
async function api(path, opt = {}) {
  if (DEMO) return demoApi(path, opt);
  const headers = {Authorization: "tma " + INIT};
  let body;
  if (opt.form) body = opt.form;
  else if (opt.body !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opt.body); }
  const r = await fetch(path, {method: opt.method || "GET", headers, body});
  let data = null;
  try { data = await r.json(); } catch (e) {}
  if (!r.ok) { const e = new Error((data && data.message) || "Server xatosi (" + r.status + ")"); e.status = r.status; throw e; }
  return data;
}
async function loadBoot() {
  S.boot = await api("/api/app/bootstrap");
  if (!S.rep || S.rep.month === S.boot.month) S.rep = {month: S.boot.month, tx: S.boot.tx, days: S.boot.days_in_month};
  if (!S.from) { S.from = (S.boot.month || today().slice(0, 7)) + "-01"; S.to = today(); }
}
async function loadList() {
  S.list = null; render();
  const d = await api(`/api/app/transactions?from=${S.from}&to=${S.to}`);
  S.list = d.tx; render();
}
async function loadRepMonth(month) {
  if (month === S.boot.month) { S.rep = {month, tx: S.boot.tx, days: S.boot.days_in_month}; return render(); }
  S.rep = {month, tx: null, days: 30}; render();
  const d = await api("/api/app/bootstrap?month=" + month);
  S.rep = {month, tx: d.tx, days: d.days_in_month}; render();
}
async function reloadAll() {
  // Bosh ma'lumot va ochiq ro'yxat parallel yangilanadi (ketma-ket emas)
  const jobs = [loadBoot()];
  if (S.list) jobs.push(api(`/api/app/transactions?from=${S.from}&to=${S.to}`).then(d => { S.list = d.tx; }));
  await Promise.all(jobs);
  if (S.rep && S.rep.month !== S.boot.month) await loadRepMonth(S.rep.month);
  render();
}
function fail(e) {
  if (e && e.status === 401) { S.err = "auth"; render(); return; }
  if (e && e.status === 402) { S.boot.premium.active = false; S.tab = "pro"; render(); return; }
  toast((e && e.message) || "Xatolik yuz berdi");
}

// ---------- umumiy bo'laklar ----------
const txRow = x => `<button class="tx" data-act="edit" data-id="${x.id}">
  ${ci(x.c)}
  <span><div class="n">${esc(x.n || name(x.c))}</div><div class="m">${esc(name(x.c))} · ${esc(balName(x.b))}</div></span>
  <span class="a ${x.t === "e" ? "e-" : "i-"}">${x.t === "e" ? "−" : "+"}${fmt(x.a)}</span></button>`;
const dayLabel = s => {
  const diff = dayDiff(today(), s), p = pd(s);
  if (diff === 0) return "Bugun";
  if (diff === 1) return "Kecha";
  return p.d + "-" + MON[p.m - 1] + ", " + WD[new Date(p.y, p.m - 1, p.d).getDay()];
};
const dueText = due => {
  if (!due) return "muddatsiz";
  const days = dayDiff(due, today()), p = pd(due);
  return days < 0 ? `${-days} kun kechikdi` : days === 0 ? "bugun" : `${p.d}-${MON[p.m - 1]}gacha`;
};
const duePill = d => {
  if (d.paid) return `<span class="pill ok">Qaytarilgan</span>`;
  if (!d.due) return `<span class="pill ok">muddatsiz</span>`;
  const days = dayDiff(d.due, today()), p = pd(d.due);
  if (days < 0) return `<span class="pill red">${-days} kun kechikdi</span>`;
  if (days <= 7) return `<span class="pill amb">${days} kun qoldi</span>`;
  return `<span class="pill ok">${p.d}.${String(p.m).padStart(2, "0")}.${p.y}</span>`;
};
const sumOf = (arr, t) => arr.filter(x => x.t === t).reduce((s, x) => s + x.a, 0);
const dailyOf = (txs, days) => { const a = Array(days).fill(0); txs.filter(x => x.t === "e").forEach(x => { const d = pd(x.d).d; if (d <= days) a[d - 1] += x.a; }); return a; };

// ---------- Asosiy ----------
function home() {
  const B = S.boot, T = pd(B.today), tx = B.tx;
  const spent = sumOf(tx, "e"), income = sumOf(tx, "i"), days = B.days_in_month, budget = B.budget;
  const left = Math.max(1, days - T.d), proj = spent / T.d * days;
  S.daily = dailyOf(tx, days);
  const by = {};
  tx.filter(x => x.t === "e").forEach(x => by[x.c] = (by[x.c] || 0) + x.a);
  let cats = Object.entries(by).sort((a, b) => b[1] - a[1]);
  if (cats.length > 6) cats = cats.slice(0, 5).concat([["· Boshqalar", cats.slice(5).reduce((s, c) => s + c[1], 0)]]);
  const max = cats.length ? cats[0][1] : 1;
  const plain = B.balances.filter(b => !b.goal);
  const ug = B.debts.filter(d => !d.paid && d.dir === "gave"), ut = B.debts.filter(d => !d.paid && d.dir === "took");
  const first = a => a.slice().sort((x, y) => (x.due || "9").localeCompare(y.due || "9"))[0];
  const fg = first(ug), ft = first(ut);
  const norm = budget / days, overDays = budget ? S.daily.filter(v => v > norm).length : 0;
  let wallet;
  if (budget > 0) {
    const pct = Math.min(100, spent / budget * 100), pace = T.d / days * 100, perDay = Math.max(0, (budget - spent) / left), over = proj - budget;
    wallet = `<div class="meter" aria-label="Byudjetning ${Math.round(pct)} foizi"><i style="width:${pct}%"></i><b style="left:${pace}%"></b></div>
    <div class="sub"><span>Byudjet: ${som(budget)}</span><span>${Math.round(spent / budget * 100)}%</span></div>
    <div class="warn">${over > 0
      ? `Shu tempda oy oxirida <b>~${mln(proj)}</b> bo'ladi, byudjetdan ${mln(over)} oshadi. Kuniga <b>${mln(perDay)}</b> dan oshirmang.`
      : `Shu tempda oy oxirida <b>~${mln(proj)}</b>, byudjet ichidasiz. Kuniga ${mln(perDay)} gacha ishlatsa bo'ladi.`}</div>`;
  } else {
    wallet = `<div class="warn">Oylik byudjet belgilanmagan. Botda <b>Sozlamalar → Byudjet</b> orqali belgilang: prognoz va kunlik me'yor shu yerda chiqadi.</div>`;
  }
  return `
  <div class="row hello"><div><b>Salom, ${esc(B.user.name || "do'stim")}</b><span>${T.d}-${MON[T.m - 1]}, ${WD[new Date(T.y, T.m - 1, T.d).getDay()]}</span></div>
  ${B.streak ? `<span class="streak">${FLAME}${B.streak} kunlik seriya</span>` : ""}</div>
  ${B.user.is_admin ? `<button class="admcard" data-go-rep="adm"><div>👑 Admin panel<span>Foydalanuvchilar, faollik, to'lovlar</span></div><i>›</i></button>` : ""}
  <section class="wallet"><div class="lbl">${MONC[T.m - 1]}da sarflandi</div>
    <div class="big">${fmt(spent)}<small>so'm</small></div>${wallet}</section>
  <div class="trio">
    <div><span>Daromad</span><b class="i-">${mln(income)}</b></div>
    <div><span>Xarajat</span><b class="e-">${mln(spent)}</b></div>
    <div><span>Qoldiq</span><b>${mln(income - spent)}</b></div>
  </div>
  ${tx.length ? `
  <div class="sec"><h2>Kunlar bo'yicha</h2></div>
  <div class="panel" style="padding:10px 12px 6px">
    <div class="chartcap">${budget ? `<span><b>${overDays}</b> kun me'yordan oshgan</span>
    <span><span class="key"><i style="background:var(--exp)"></i>oshgan</span> <span class="key"><i style="background:var(--inc)"></i>me'yorda</span></span>` : `<span>Har kungi xarajat</span>`}</div>
    <div class="fig" id="daily" aria-label="Oy kunlik xarajatlari"></div>
  </div>
  <div class="sec"><h2>Qayerga ketdi</h2><button data-tab="rep">Batafsil</button></div>
  <div class="panel">${cats.map(([c, v]) => `<div class="cat" style="--cc:${cinfo(c)[1]}">${ci(c)}<span class="n">${esc(name(c))}</span><span class="v">${fmt(v)}</span><span class="bar"><i style="width:${v / max * 100}%"></i></span></div>`).join("") || `<div class="empty" style="padding:16px">Bu oy hali xarajat yo'q</div>`}</div>` : ""}
  ${B.balances.length ? `<div class="sec"><h2>Hisoblar</h2><span class="streak">${mln(plain.reduce((s, b) => s + b.amount, 0))}</span></div>
  <div class="bals">${B.balances.map(b => `<div class="bal"><span>${esc(b.name)}</span><b>${fmt(b.amount)}</b>${b.goal ? `<div class="gb"><i style="width:${Math.min(100, b.amount / b.goal * 100)}%"></i></div><span>${mln(b.goal)} maqsad</span>` : ""}</div>`).join("")}</div>` : ""}
  ${ug.length || ut.length ? `<div class="sec"><h2>Qarzlar</h2><button data-go-rep="debt">Batafsil</button></div>
  <div class="debts"><div><span>Sizga qaytariladi</span><b class="i-">${fmt(ug.reduce((s, d) => s + d.a, 0))}</b><small>${fg ? esc(fg.p) + ": " + dueText(fg.due) : "yo'q"}</small></div>
  <div><span>Siz qaytarasiz</span><b class="e-">${fmt(ut.reduce((s, d) => s + d.a, 0))}</b><small>${ft ? esc(ft.p) + ": " + dueText(ft.due) : "yo'q"}</small></div></div>` : ""}
  <div class="sec"><h2>Oxirgi amaliyotlar</h2>${tx.length ? `<button data-tab="tx">Hammasi</button>` : ""}</div>
  ${tx.length ? `<div class="panel">${tx.slice(0, 4).map(txRow).join("")}</div>`
    : `<div class="hintcard">Bu oy hali amaliyot yo'q. Chatga <b>«25 ming taksi»</b> deb yozing yoki ovozli xabar yuboring, shu yerda darhol paydo bo'ladi.</div>`}`;
}

// ---------- Amaliyotlar ----------
function list() {
  const head = `<input class="search" id="q" type="search" placeholder="Qidirish: taksi, Korzinka..." value="${esc(S.q)}">
  <div class="seg">${[["all","Hammasi"],["e","Xarajat"],["i","Daromad"]].map(([k, l]) => `<button data-filter="${k}" aria-pressed="${S.filter === k}">${l}</button>`).join("")}</div>
  <div class="range"><div><label for="from">Dan</label><input type="date" id="from" value="${S.from}" max="${today()}"></div>
  <div><label for="to">Gacha</label><input type="date" id="to" value="${S.to}" max="${today()}"></div>
  <button data-act="csv" aria-label="CSV faylni chatga yuborish">CSV</button></div>`;
  if (!S.list) return head + `<div class="skel" style="height:220px;margin-top:16px"></div>`;
  const q = S.q.trim().toLowerCase();
  const rows = S.list.filter(x => (S.filter === "all" || x.t === S.filter) && (!q || (x.n + " " + x.c).toLowerCase().includes(q)));
  const groups = {};
  rows.forEach(x => (groups[x.d] = groups[x.d] || []).push(x));
  const days = Object.keys(groups).sort().reverse();
  return head + `<div class="sumline"><span>${rows.length} ta amaliyot</span><span>Daromad <b class="i-">+${fmt(sumOf(rows, "i"))}</b></span><span>Xarajat <b class="e-">−${fmt(sumOf(rows, "e"))}</b></span></div>
  ${days.length ? days.map(d => {
    const sum = sumOf(groups[d], "e");
    return `<div class="day"><span>${dayLabel(d)}</span><span>${sum ? "−" + fmt(sum) : ""}</span></div><div class="panel">${groups[d].map(txRow).join("")}</div>`;
  }).join("") : `<div class="empty">Hech narsa topilmadi.<br>Sanani yoki qidiruv so'zini o'zgartirib ko'ring.</div>`}`;
}

// ---------- Hisobot ----------
function donutSVG(items, sel, label, act) {
  const total = items.reduce((s, x) => s + x[1], 0) || 1, R = 70, r = 46, C = 80, gap = items.length > 1 ? 0.012 : 0;
  let a0 = -Math.PI / 2, out = "";
  items.forEach(([n, v, col], i) => {
    const a1 = a0 + v / total * Math.PI * 2 - gap;
    const big = a1 - a0 > Math.PI ? 1 : 0, p = (a, rad) => `${(C + rad * Math.cos(a)).toFixed(2)} ${(C + rad * Math.sin(a)).toFixed(2)}`;
    const dim = sel !== null && sel !== i ? ' opacity=".25"' : "";
    out += items.length === 1
      ? `<circle cx="${C}" cy="${C}" r="${(R + r) / 2}" fill="none" stroke="${col}" stroke-width="${R - r}" data-${act}="0"/>`
      : `<path d="M ${p(a0, R)} A ${R} ${R} 0 ${big} 1 ${p(a1, R)} L ${p(a1, r)} A ${r} ${r} 0 ${big} 0 ${p(a0, r)} Z" fill="${col}"${dim} data-${act}="${i}"/>`;
    a0 = a1 + gap;
  });
  const cur = sel !== null ? items[sel] : null;
  out += `<text class="ctr" x="${C}" y="${C + 2}" text-anchor="middle">${cur ? Math.round(cur[1] / total * 100) + "%" : mln(total)}</text>`;
  out += `<text class="ctl" x="${C}" y="${C + 18}" text-anchor="middle">${esc(cur ? cur[0].slice(0, 14) : label)}</text>`;
  return `<svg viewBox="0 0 160 160" role="img" aria-label="${esc(label)}">${out}</svg>`;
}
const legend = (items, sel, act) => {
  const total = items.reduce((s, x) => s + x[1], 0) || 1;
  return `<div class="leg">${items.map(([n, v, col], i) => `<button data-${act}="${i}" aria-pressed="${sel === i}"><i style="background:${col}"></i><span>${esc(n)}</span><b>${Math.round(v / total * 100)}%</b></button>`).join("")}</div>`;
};

function rep() {
  const secs = [["sum", "Umumiy"], ["bal", "Hisoblar"], ["debt", "Qarzlar"]].concat(S.boot.user.is_admin ? [["adm", "Admin"]] : []);
  const head = `<div class="subseg">${secs.map(([k, l]) => `<button data-rsec="${k}" aria-pressed="${S.rsec === k}">${l}</button>`).join("")}</div>`;
  if (S.rsec === "bal") return head + repBal();
  if (S.rsec === "debt") return head + repDebt();
  if (S.rsec === "adm" && S.boot.user.is_admin) return head + repAdm();
  const R = S.rep, mp = pd(R.month + "-01"), isCur = R.month === S.boot.month;
  const month = `<div class="month"><button data-month="-1" aria-label="Oldingi oy">‹</button><b>${MONC[mp.m - 1]} ${mp.y}</b><button data-month="1" aria-label="Keyingi oy" ${isCur ? "disabled" : ""}>›</button></div>`;
  if (!R.tx) return head + month + `<div class="skel" style="height:300px"></div>`;
  const inc = R.tx.filter(x => x.t === "i"), exp = R.tx.filter(x => x.t === "e");
  const si = sumOf(R.tx, "i"), se = sumOf(R.tx, "e");
  if (!R.tx.length) return head + month + `<div class="empty">Bu oyda amaliyot yo'q.</div>`;
  const group = arr => { const m = {}; arr.forEach(x => m[x.c] = (m[x.c] || 0) + x.a); return Object.entries(m).sort((a, b) => b[1] - a[1]); };
  const ec = group(exp), ic = group(inc);
  const items = ec.map(([c, v]) => [name(c), v, cinfo(c)[1]]);
  const seg = (arr, tot) => arr.map(([c, v]) => `<i style="width:${v / tot * 100}%;background:${cinfo(c)[1]}"></i>`).join("");
  const budget = S.boot.budget, dayN = isCur ? pd(today()).d : R.days;
  S.cum = {daily: dailyOf(R.tx, R.days), days: R.days, dayN, budget, isCur};
  return head + month + `
  <div class="kpis">
    <div><span>Daromad</span><b class="i-">${fmt(si)}</b></div><div><span>Xarajat</span><b class="e-">${fmt(se)}</b></div>
    <div><span>Qoldiq</span><b>${fmt(si - se)}</b></div><div><span>Amaliyotlar</span><b>${R.tx.length} ta</b></div>
  </div>
  ${items.length ? `<div class="sec"><h2>Kategoriyalar bo'yicha</h2></div>
  <div class="panel"><div class="donut">${donutSVG(items, S.dsel, "xarajat", "dsel")}${legend(items, S.dsel, "dsel")}</div></div>
  <div class="sec"><h2>Oy davomida xarajat</h2></div>
  <div class="panel" style="padding:10px 12px 6px">
    <div class="chartcap"><span>${budget ? `${isCur ? dayN + "-kunda" : "Oy oxirida"} byudjetning <b>${Math.round(se / budget * 100)}%</b> ishlatildi${isCur ? `, me'yor ${Math.round(dayN / R.days * 100)}%` : ""}` : `Jami <b>${fmt(se)}</b> so'm`}</span></div>
    <div class="fig" id="cum" aria-label="Oy davomida jamlangan xarajat"></div>
    <div class="minileg"><span><i style="background:var(--exp)"></i>xarajat</span>${budget ? `<span><i style="background:var(--mut)"></i>byudjet sur'ati</span>` : ""}${isCur ? `<span><i style="background:color-mix(in srgb,var(--exp) 40%,transparent)"></i>prognoz</span>` : ""}</div>
  </div>` : ""}
  <div class="sec"><h2>Daromad va xarajat</h2></div>
  <div class="panel" style="padding:12px 14px">
    <div class="stk"><div class="row"><span>Daromad</span><b class="i-">${fmt(si)}</b></div><div class="bar" style="width:${si / Math.max(si, se, 1) * 100}%">${seg(ic, si || 1)}</div>
      <div class="minileg">${ic.map(([c, v]) => `<span><i style="background:${cinfo(c)[1]}"></i>${esc(name(c))} ${mln(v)}</span>`).join("")}</div></div>
    <div class="stk"><div class="row"><span>Xarajat</span><b class="e-">${fmt(se)}</b></div><div class="bar" style="width:${se / Math.max(si, se, 1) * 100}%">${seg(ec, se || 1)}</div>
      <div class="minileg">${ec.slice(0, 5).map(([c, v]) => `<span><i style="background:${cinfo(c)[1]}"></i>${esc(name(c))} ${mln(v)}</span>`).join("")}</div></div>
    ${si ? `<p class="note" style="margin-top:6px">Daromadning ${Math.round(se / si * 100)}% i sarflandi${si > se ? `, ${Math.round((si - se) / si * 100)}% i qoldi` : ""}.</p>` : ""}
  </div>`;
}

function repBal() {
  const B = S.boot, plain = B.balances.filter(b => !b.goal), total = plain.reduce((s, b) => s + b.amount, 0);
  if (!B.balances.length) return `<div class="empty">Hisoblar yo'q. Botda <b>💳 Balanslar</b> bo'limidan qo'shing.</div>`;
  const cols = ["#0e3b30", "#2f7de1", "#ef8a2b", "#7a5af5", "#14a3a0", "#e0456b"];
  const items = plain.filter(b => b.amount > 0).map((b, i) => [b.name, b.amount, cols[i % cols.length]]);
  const sp = B.balances.filter(b => B.spend30[b.id]).map(b => [b.name, B.spend30[b.id]]).sort((a, b) => b[1] - a[1]);
  const mx = sp.length ? sp[0][1] : 1;
  return `<div class="kpis"><div style="grid-column:1/3"><span>Umumiy balans (jamg'armasiz)</span><b style="font-size:26px">${som(total)}</b></div></div>
  ${items.length ? `<div class="sec"><h2>Taqsimlash</h2></div>
  <div class="panel"><div class="donut">${donutSVG(items, S.bsel, "jami", "bsel")}${legend(items, S.bsel, "bsel")}</div></div>` : ""}
  <div class="sec"><h2>Hisoblar</h2></div>
  <div class="panel" style="padding:4px 14px">${B.balances.map(b => `<div class="hbar"><span>${esc(b.name)}</span><b>${b.goal ? fmt(b.amount) + " / " + mln(b.goal) : fmt(b.amount)}</b>${b.goal ? `<span class="t"><i style="width:${Math.min(100, b.amount / b.goal * 100)}%;background:var(--inc)"></i></span>` : ""}</div>`).join("")}</div>
  ${sp.length ? `<div class="sec"><h2>30 kunlik xarajat, hisob bo'yicha</h2></div>
  <div class="panel" style="padding:4px 14px">${sp.map(([n, v]) => `<div class="hbar"><span>${esc(n)}</span><b>${fmt(v)}</b><span class="t"><i style="width:${v / mx * 100}%;background:var(--exp)"></i></span></div>`).join("")}</div>` : ""}`;
}

function repDebt() {
  const all = S.boot.debts;
  const rows = all.filter(d => S.dview === "all" || (S.dview === "open" ? !d.paid : d.paid))
    .sort((a, b) => a.paid - b.paid || (a.due || "9").localeCompare(b.due || "9"));
  const ug = all.filter(d => !d.paid && d.dir === "gave").reduce((s, d) => s + d.a, 0);
  const ut = all.filter(d => !d.paid && d.dir === "took").reduce((s, d) => s + d.a, 0);
  const grp = (dir, title) => { const r = rows.filter(d => d.dir === dir); return r.length ? `<div class="sec"><h2>${title}</h2></div><div class="panel">${r.map(d => `<div class="debt">
    <span class="n">${esc(d.p)}</span><span class="a ${dir === "gave" ? "i-" : "e-"}">${fmt(d.a)}</span>
    <span class="m">${duePill(d)}${d.n ? " · " + esc(d.n) : ""}</span>${d.paid ? "" : `<button class="act" data-act="paid" data-id="${d.id}">Qaytarildi</button>`}</div>`).join("")}</div>` : ""; };
  return `<div class="kpis"><div><span>Sizga qaytariladi</span><b class="i-">${fmt(ug)}</b></div><div><span>Siz qaytarasiz</span><b class="e-">${fmt(ut)}</b></div></div>
  <div class="seg">${[["open","To'lanmagan"],["paid","To'langan"],["all","Hammasi"]].map(([k, l]) => `<button data-dview="${k}" aria-pressed="${S.dview === k}">${l}</button>`).join("")}</div>
  ${rows.length ? grp("gave", "Men berganlar") + grp("took", "Men olganlar") : `<div class="empty">Bu ro'yxatda qarz yo'q.<br>Botga «Alisherga 100 ming qarz berdim» deb yozing.</div>`}`;
}

function repAdm() {
  const A = S.adm;
  if (!A) { api("/api/app/admin").then(d => { S.adm = d; render(); }).catch(fail); return `<div class="skel" style="height:300px"></div>`; }
  const k = [["Foydalanuvchilar", A.total], ["Premium", A.paid], ["Sinov davri", A.trial], ["Bugun faol", A.today], ["Hafta faol", A.week], ["Ochiq qarzlar", A.debts]];
  const pm = Math.max(1, ...A.plans.map(x => x[1])), cm = A.topCats.length ? A.topCats[0][1] : 1;
  return `<p class="note" style="margin:0 0 10px">Faqat sizga ko'rinadi<span class="adm">admin</span></p>
  <div class="kpis">${k.map(([l, v]) => `<div><span>${l}</span><b>${fmt(v)}</b></div>`).join("")}
  <div><span>Jami amaliyotlar</span><b>${fmt(A.tx)}</b></div><div><span>Stars to'lovlari</span><b>${A.stars.count} · ${fmt(A.stars.sum)}</b></div></div>
  <div class="sec"><h2>Yangi foydalanuvchilar, 30 kun</h2></div>
  <div class="panel" style="padding:10px 12px 6px"><div class="chartcap"><span>Jami <b>${A.newUsers.reduce((s, v) => s + v, 0)}</b> ta</span></div><div class="fig" id="admUsers" style="height:130px"></div></div>
  <div class="sec"><h2>Amaliyotlar dinamikasi, 30 kun</h2></div>
  <div class="panel" style="padding:10px 12px 6px"><div class="chartcap"><span>Kuniga o'rtacha <b>${Math.round(A.txDaily.reduce((s, v) => s + v, 0) / 30)}</b> ta</span></div><div class="fig" id="admTx" style="height:130px"></div></div>
  <div class="sec"><h2>Foydalanuvchilar holati</h2></div>
  <div class="panel" style="padding:4px 14px">${A.plans.map(([n, v]) => `<div class="hbar"><span>${esc(n)}</span><b>${v}</b><span class="t"><i style="width:${v / pm * 100}%;background:var(--wal2)"></i></span></div>`).join("")}</div>
  ${A.topCats.length ? `<div class="sec"><h2>Eng ko'p kategoriyalar</h2></div>
  <div class="panel" style="padding:4px 14px">${A.topCats.map(([c, v]) => `<div class="hbar"><span>${esc(name(c))}</span><b>${fmt(v)}</b><span class="t"><i style="width:${v / cm * 100}%;background:${cinfo(c)[1]}"></i></span></div>`).join("")}</div>` : ""}
  <div class="sec"><h2>Bugungi faollik</h2></div>
  <div class="kpis"><div><span>Xarajat: ${A.todayAgg.e[0]} ta</span><b class="e-">${mln(A.todayAgg.e[1])}</b></div><div><span>Daromad: ${A.todayAgg.i[0]} ta</span><b class="i-">${mln(A.todayAgg.i[1])}</b></div></div>`;
}

// ---------- Premium ----------
function pro() {
  const B = S.boot, pr = B.premium;
  const status = pr.paid
    ? `<div class="trial"><div class="row"><b>Premium faol</b><span class="i-"><b>${pd(pr.paid_until).d}.${String(pd(pr.paid_until).m).padStart(2, "0")}.${pd(pr.paid_until).y} gacha</b></span></div><p class="note" style="margin:6px 0 0">Muddatidan oldin uzaytirsangiz, yangi kunlar qolganiga qo'shiladi.</p></div>`
    : pr.active
      ? `<div class="trial"><div class="row"><b>Sinov davri</b><span class="e-"><b>${pr.trial_days_left} kun qoldi</b></span></div><div class="gb"><i style="width:${(7 - pr.trial_days_left) / 7 * 100}%"></i></div></div>`
      : `<div class="trial"><b>Sinov muddati tugadi</b><p class="note" style="margin:6px 0 0">Davom ettirish uchun tarif tanlang. Ma'lumotlaringiz saqlangan.</p></div>`;
  if (!B.card) S.method = "stars";
  return status + `
  <div class="sec" style="margin-top:4px"><h2>Tarifni tanlang</h2></div>
  ${B.plans.slice().sort((a, b) => b.days - a.days).map(p => {
    const months = Math.round(p.days / 30), base = B.plans.find(x => x.k === "monthly").price;
    const save = Math.round((1 - p.price / (base * months)) * 100);
    const sub = months >= 12 ? `kuniga ${fmt(p.price / p.days)} so'm` : months > 1 ? `oyiga ${fmt(p.price / months)} so'm` : "har oy";
    return `<button class="plan" data-plan="${p.k}" aria-pressed="${S.plan === p.k}">${p.k === "yearly" ? `<span class="tag">Eng foydali</span>` : ""}
    <span class="r"></span><span class="n">${esc(p.name)}</span><span class="p">${som(p.price)}</span>
    <span class="s">${sub}${save > 0 ? ` · <em>${save}% tejaysiz</em>` : ""}</span><span class="st">yoki ${p.stars} Stars</span></button>`;
  }).join("")}
  <div class="sec"><h2>To'lov usuli</h2></div>
  <div class="meth">
    <button data-method="stars" aria-pressed="${S.method === "stars"}"><b>${STAR}Telegram Stars</b><span>Darhol faollashadi</span></button>
    ${B.card ? `<button data-method="card" aria-pressed="${S.method === "card"}"><b>${CARD}Karta orqali</b><span>Click, Payme yoki bank ilovasidan, 5–15 daqiqa</span></button>` : ""}
  </div>
  <div class="sec"><h2>Premium'da nima bor</h2></div>
  <div class="panel"><ul class="feat">
    <li>Ovoz va matn bilan kiritish: «20 ming taksi»</li><li>Chek rasmini skanerlash</li>
    <li>Haftalik va oylik AI xulosa</li><li>Oy oxiri prognozi va ogohlantirishlar</li>
    <li>Qarz eslatmalari</li><li>Hisobotlar, CSV va Claude'ga ulash</li></ul></div>
  <p class="legal">Muddati tugagach avtomatik yechilmaydi. Savollar: botda /paysupport</p>`;
}

// ---------- oyna (sheet) ----------
function sheetHTML() {
  const s = S.sheet, B = S.boot;
  if (s.kind === "pay") {
    const p = B.plans.find(x => x.k === S.plan);
    return `<div class="grab"></div><h3>Karta orqali to'lash</h3>
    <p style="margin:0;color:var(--mut);font-size:15px">${esc(p.name)} tarif: <b style="color:var(--ink)">${som(p.price)}</b>. Shu kartaga o'tkazing va chek rasmini yuboring.</p>
    <div class="cardno"><b>${esc(B.card.number)}</b><button data-act="copy">Nusxalash</button></div>
    ${B.card.owner ? `<p class="note" style="margin:6px 2px 0">Egasi: ${esc(B.card.owner)}</p>` : ""}
    <div class="fld"><label>Chek rasmi</label><label class="file">${S.receiptFile ? "Tanlandi: " + esc(S.receiptFile.name) : "Rasm yoki skrinshotni tanlang"}<input type="file" id="rcpt" accept="image/*"></label></div>
    <div class="acts"><button class="btn" data-act="sendrcpt" ${S.receiptFile && !S.busy ? "" : "disabled"}>${S.busy ? "Yuborilmoqda..." : "Chekni yuborish"}</button></div>`;
  }
  if (s.kind === "debtpay") {
    const d = B.debts.find(x => x.id === s.id);
    return `<div class="grab"></div><h3>${esc(d.p)}: ${som(d.a)}</h3>
    <p style="margin:0;color:var(--mut);font-size:15px">${d.dir === "gave" ? "Pul qaysi hisobga tushdi?" : "Qaysi hisobdan qaytardingiz?"}</p>
    <div class="balpick">${B.balances.map(b => `<button data-act="debtpay" data-b="${b.id}"><span>${esc(b.name)}</span><span>${fmt(b.amount)}</span></button>`).join("")}
    <button data-act="debtpay" data-b=""><span>Hisobga yozilmasin</span><span></span></button></div>`;
  }
  const cats = (B.categories || []).filter(c => c.type === (s.t === "e" ? "expense" : "income"));
  const label = c => `${c.emoji || ""} ${c.name}`.trim();
  return `<div class="grab"></div><h3>${s.id ? "Amaliyotni tahrirlash" : "Yangi amaliyot"}</h3>
  <div class="seg s2">${[["e","Xarajat"],["i","Daromad"]].map(([k, l]) => `<button data-type="${k}" aria-pressed="${s.t === k}">${l}</button>`).join("")}</div>
  <div class="fld"><label for="amt">Summa, so'm</label><input class="amt" id="amt" inputmode="numeric" placeholder="0" value="${s.a ? fmt(s.a).replace(/ /g, " ") : ""}"></div>
  <div class="fld"><label>Kategoriya</label><div class="chips">${cats.map(c => `<button data-cat="${c.id}" aria-pressed="${s.cid === c.id}">${ci(label(c))}${esc(c.name)}</button>`).join("")}</div></div>
  <div class="two"><div class="fld"><label for="bl">Hisob</label><select id="bl">${B.balances.map(b => `<option value="${b.id}" ${s.b === b.id ? "selected" : ""}>${esc(b.name)}</option>`).join("") || `<option value="">Hisob yo'q</option>`}</select></div>
  <div class="fld"><label for="dt">Sana</label><input id="dt" type="date" value="${s.d}" max="${today()}"></div></div>
  <div class="fld"><label for="nt">Izoh</label><input id="nt" maxlength="80" placeholder="Masalan: Korzinka" value="${esc(s.n)}"></div>
  ${s.id ? "" : `<div class="hint">Tezroq yo'l: chatga «25 ming taksi» deb yozing yoki ovoz yuboring.</div>`}
  <div class="acts"><button class="btn" data-act="save" ${S.busy ? "disabled" : ""}>${S.busy ? "Saqlanmoqda..." : "Saqlash"}</button>${s.id ? `<button class="ghost" data-act="del">${s.confirmDel ? "Ha, o'chirilsin" : "O'chirish"}</button>` : ""}</div>`;
}
function bindSheet() {
  const a = $("amt");
  if (a) a.addEventListener("input", () => { const n = Number(a.value.replace(/\D/g, "")); S.sheet.a = n; a.value = n ? fmt(n).replace(/ /g, " ") : ""; });
  const r = $("rcpt");
  if (r) r.addEventListener("change", () => { S.receiptFile = r.files[0] || null; drawSheet(); });
}
function drawSheet() { $("sheet").innerHTML = sheetHTML(); bindSheet(); }
function openSheet(s) {
  S.sheet = s; drawSheet();
  $("app").classList.add("open");
  try { if (tg && tg.isVersionAtLeast("6.1")) tg.BackButton.show(); } catch (e) {}
}
function closeSheet() {
  $("app").classList.remove("open"); S.sheet = null; S.busy = false;
  try { if (tg && tg.isVersionAtLeast("6.1")) tg.BackButton.hide(); } catch (e) {}
}
function readSheet() {
  const s = S.sheet, bl = $("bl"), dt = $("dt"), nt = $("nt");
  if (bl) s.b = bl.value ? Number(bl.value) : null;
  if (dt && dt.value) s.d = dt.value;
  if (nt) s.n = nt.value.trim();
}
let tt;
function toast(m) { const t = $("toast"); t.textContent = m; t.classList.add("on"); clearTimeout(tt); tt = setTimeout(() => t.classList.remove("on"), 2600); }

// ---------- grafiklar ----------
function drawDaily() {
  const el = $("daily"); if (!el || !S.daily) return;
  const W = el.clientWidth, H = el.clientHeight, L = 4, R = 4, T = 22, B = 22, data = S.daily, n = data.length;
  const budget = S.boot.budget, norm = budget / n, tD = pd(today()).d;
  const top = Math.max(norm * 1.25, ...data, 1) * 1.05, y = v => T + (H - T - B) * (1 - v / top);
  const step = (W - L - R) / n, bw = Math.max(3, step * 0.62);
  let g = "";
  data.forEach((v, i) => {
    const x = L + i * step + (step - bw) / 2;
    if (i + 1 > tD) { g += `<rect x="${x}" y="${H - B - 3}" width="${bw}" height="3" rx="1.5" fill="var(--line)"/>`; return; }
    const h = Math.max(3, H - B - y(v)), col = budget && v > norm ? "var(--exp)" : v > 0 ? "var(--inc)" : "var(--line)";
    g += `<rect x="${x}" y="${H - B - h}" width="${bw}" height="${h}" rx="${Math.min(3, bw / 2)}" fill="${col}"${i + 1 === tD ? ' stroke="var(--ink)" stroke-width="1.5"' : ""}/>`;
  });
  if (budget) {
    const ny = y(norm);
    g += `<line x1="${L}" x2="${W - R}" y1="${ny}" y2="${ny}" stroke="var(--mut)" stroke-dasharray="4 4"/>`;
    g += `<text x="${W - R}" y="${ny - 6}" text-anchor="end" style="paint-order:stroke;stroke:var(--card);stroke-width:4px">kunlik me'yor ${mln(norm)}</text>`;
  }
  [1, 8, 15, 22, 29].filter(d => d <= n).forEach(d => { g += `<text x="${L + (d - 0.5) * step}" y="${H - 5}" text-anchor="middle">${d}</text>`; });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img">${g}</svg>`;
}
function drawCum() {
  const el = $("cum"); if (!el || !S.cum) return;
  const {daily, days, dayN, budget, isCur} = S.cum;
  const W = el.clientWidth, H = el.clientHeight, L = 6, R = 6, T = 26, B = 22;
  const cum = []; let acc = 0;
  for (let i = 0; i < dayN; i++) { acc += daily[i] || 0; cum.push(acc); }
  const proj = isCur ? acc / dayN * days : acc, top = Math.max(budget, proj, 1) * 1.08;
  const x = d => L + (W - L - R) * d / days, y = v => T + (H - T - B) * (1 - v / top);
  const pts = cum.map((v, i) => `${x(i + 1).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  let g = `<polygon points="${x(0)},${y(0)} ${pts} ${x(dayN)},${y(0)}" fill="color-mix(in srgb,var(--exp) 16%,transparent)"/>`;
  g += `<polyline points="${x(0)},${y(0)} ${pts}" fill="none" stroke="var(--exp)" stroke-width="2.5" stroke-linejoin="round"/>`;
  if (budget) {
    g += `<line x1="${x(0)}" y1="${y(0)}" x2="${x(days)}" y2="${y(budget)}" stroke="var(--mut)" stroke-dasharray="4 4"/>`;
    g += `<text x="${x(days)}" y="${y(budget) + 16}" text-anchor="end" style="paint-order:stroke;stroke:var(--card);stroke-width:4px">byudjet ${mln(budget)}</text>`;
  }
  if (isCur && dayN < days) g += `<line x1="${x(dayN)}" y1="${y(acc)}" x2="${x(days)}" y2="${y(proj)}" stroke="color-mix(in srgb,var(--exp) 55%,transparent)" stroke-width="2" stroke-dasharray="2 4"/>`;
  g += `<circle cx="${x(dayN)}" cy="${y(acc)}" r="4.5" fill="var(--exp)" stroke="var(--card)" stroke-width="2"/>`;
  g += `<text x="${isCur ? x(days) : x(dayN)}" y="${y(proj) - 8}" text-anchor="end" style="paint-order:stroke;stroke:var(--card);stroke-width:4px">${isCur ? "~" : ""}${mln(proj)}</text>`;
  [1, 8, 15, 22, 29].filter(d => d <= days).forEach(d => { g += `<text x="${x(d)}" y="${H - 5}" text-anchor="middle">${d}</text>`; });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img">${g}</svg>`;
}
function drawSeries(id, data, kind) {
  const el = $(id); if (!el) return;
  const W = el.clientWidth, H = el.clientHeight, L = 4, R = 4, T = 10, B = 20, n = data.length, mx = Math.max(...data, 1) * 1.1;
  const step = (W - L - R) / n, y = v => T + (H - T - B) * (1 - v / mx);
  let g = "";
  if (kind === "bar") data.forEach((v, i) => { const h = Math.max(2, H - B - y(v)); g += `<rect x="${L + i * step + step * 0.2}" y="${H - B - h}" width="${step * 0.6}" height="${h}" rx="2" fill="var(--inc)"/>`; });
  else {
    const pts = data.map((v, i) => `${(L + (i + 0.5) * step).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
    g += `<polygon points="${L + 0.5 * step},${H - B} ${pts} ${L + (n - 0.5) * step},${H - B}" fill="color-mix(in srgb,var(--inc) 18%,transparent)"/><polyline points="${pts}" fill="none" stroke="var(--inc)" stroke-width="2"/>`;
  }
  g += `<text x="${L}" y="${H - 4}">30 kun oldin</text><text x="${W - R}" y="${H - 4}" text-anchor="end">bugun</text>`;
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img">${g}</svg>`;
}
const CHARTS = {daily: drawDaily, cum: drawCum, admUsers: () => drawSeries("admUsers", S.adm.newUsers, "bar"), admTx: () => drawSeries("admTx", S.adm.txDaily, "area")};
let chartROs = [];

// ---------- chizish ----------
function stateView(title, text, btn) {
  return `<div class="state"><div><b>${title}</b>${text}${btn || ""}</div></div>`;
}
function render() {
  const v = $("view"), tabs = $("tabs"), fab = $("fab"), pay = $("paybtn");
  if (S.err) {
    tabs.hidden = fab.hidden = pay.hidden = true;
    v.innerHTML = S.err === "notg"
      ? stateView("Telegram ichida oching", "Bu ilova @monthbudget_bot ichida ishlaydi.", `<a class="btn" style="display:inline-grid;place-items:center;text-decoration:none" href="https://t.me/monthbudget_bot">Botni ochish</a>`)
      : S.err === "auth"
        ? stateView("Sessiya eskirdi", "Ilovani yopib, botdan qayta oching.", `<button class="btn" data-act="tgclose">Yopish</button>`)
        : stateView("Ulanib bo'lmadi", "Internetni tekshirib, qayta urinib ko'ring.", `<button class="btn" data-act="retry">Qayta urinish</button>`);
    return;
  }
  if (!S.boot) return;
  const locked = !S.boot.premium.active;
  if (locked) S.tab = "pro";
  tabs.hidden = false;
  v.innerHTML = S.tab === "home" ? home() : S.tab === "tx" ? list() : S.tab === "rep" ? rep() : pro();
  v.classList.toggle("pro", S.tab === "pro");
  for (const b of tabs.children) {
    b.setAttribute("aria-current", b.dataset.tab === S.tab ? "page" : "false");
    b.classList.toggle("locked", locked && b.dataset.tab !== "pro");
  }
  fab.hidden = locked || S.tab === "pro" || S.tab === "rep";
  const p = S.boot.plans.find(x => x.k === S.plan) || S.boot.plans[0];
  pay.hidden = S.tab !== "pro";
  pay.disabled = S.busy;
  pay.textContent = S.busy ? "Kuting..." : S.method === "stars" ? `${p.stars} Stars bilan to'lash` : `Davom etish: ${som(p.price)}`;
  chartROs.forEach(o => o.disconnect());
  chartROs = Object.entries(CHARTS).filter(([id]) => $(id)).map(([id, fn]) => { const o = new ResizeObserver(() => fn()); o.observe($(id)); return o; });
  const q = $("q");
  if (q) q.addEventListener("input", () => { S.q = q.value; const pos = q.selectionStart; render(); const n = $("q"); n.focus(); n.setSelectionRange(pos, pos); });
  for (const id of ["from", "to"]) {
    const el = $(id);
    if (el) el.addEventListener("change", () => { if (el.value) { S[id] = el.value; loadList().catch(fail); } });
  }
}
function go(t) {
  closeSheet();
  if (S.boot && !S.boot.premium.active && t !== "pro") { toast("Avval premiumni faollashtiring"); t = "pro"; }
  S.tab = t; render(); $("view").scrollTop = 0;
  if (t === "tx" && !S.list) loadList().catch(fail);
}

// ---------- amallar ----------
async function saveTx() {
  readSheet();
  const s = S.sheet;
  if (!s.a) { toast("Summani kiriting"); $("amt").focus(); return; }
  if (!s.cid) { toast("Kategoriyani tanlang"); return; }
  S.busy = true; drawSheet();
  try {
    const body = {t: s.t, a: s.a, cid: s.cid, b: s.b, n: s.n, d: s.d};
    await api(s.id ? `/api/app/transactions/${s.id}` : "/api/app/transactions", {method: s.id ? "PUT" : "POST", body});
    const wasEdit = !!s.id;
    closeSheet(); haptic("ok"); toast(wasEdit ? "O'zgarishlar saqlandi" : "Amaliyot qo'shildi");
    await reloadAll();
  } catch (e) { S.busy = false; if (S.sheet) drawSheet(); fail(e); }
}
async function delTx() {
  const s = S.sheet;
  if (!s.confirmDel) { s.confirmDel = true; readSheet(); drawSheet(); return; }
  S.busy = true;
  try { await api(`/api/app/transactions/${s.id}`, {method: "DELETE"}); closeSheet(); haptic("ok"); toast("Amaliyot o'chirildi"); await reloadAll(); }
  catch (e) { S.busy = false; fail(e); }
}
async function payStars() {
  S.busy = true; render();
  try {
    const {link} = await api("/api/app/pay/stars", {method: "POST", body: {plan: S.plan}});
    S.busy = false; render();
    if (tg && tg.openInvoice && !DEMO) {
      tg.openInvoice(link, status => {
        if (status === "paid") { haptic("ok"); toast("To'lov qabul qilindi! Premium yoqildi"); setTimeout(() => reloadAll().catch(fail), 1500); }
        else if (status === "failed") toast("To'lov o'tmadi, qayta urinib ko'ring");
      });
    } else toast("Telegram'ning Stars to'lov oynasi ochiladi");
  } catch (e) { S.busy = false; render(); fail(e); }
}
async function sendReceipt() {
  if (!S.receiptFile) return;
  S.busy = true; drawSheet();
  const form = new FormData();
  form.append("plan", S.plan);
  form.append("file", S.receiptFile, S.receiptFile.name);
  try { await api("/api/app/pay/card", {method: "POST", form}); closeSheet(); S.receiptFile = null; haptic("ok"); toast("Chek adminga yuborildi. Odatda 5–15 daqiqada faollashadi"); }
  catch (e) { S.busy = false; drawSheet(); fail(e); }
}

document.addEventListener("click", e => {
  const el = e.target.closest("button,a,[data-act],[data-dsel],[data-bsel]");
  if (!el || el.tagName === "A") return;
  const d = el.dataset;
  if (d.tab) return go(d.tab);
  if (d.goRep) { S.rsec = d.goRep; return go("rep"); }
  if (d.filter) { S.filter = d.filter; return render(); }
  if (d.plan) { S.plan = d.plan; haptic(); return render(); }
  if (d.method) { S.method = d.method; haptic(); return render(); }
  if (d.rsec) { S.rsec = d.rsec; render(); $("view").scrollTop = 0; return; }
  if (d.month) { const m = shiftMonth(S.rep.month, Number(d.month)); S.dsel = null; return loadRepMonth(m).catch(fail); }
  if (d.dview) { S.dview = d.dview; return render(); }
  if (d.dsel !== undefined) { S.dsel = S.dsel === Number(d.dsel) ? null : Number(d.dsel); haptic(); return render(); }
  if (d.bsel !== undefined) { S.bsel = S.bsel === Number(d.bsel) ? null : Number(d.bsel); haptic(); return render(); }
  if (d.type && S.sheet) { readSheet(); S.sheet.t = d.type; S.sheet.cid = null; return drawSheet(); }
  if (d.cat && S.sheet) { readSheet(); S.sheet.cid = Number(d.cat); haptic(); return drawSheet(); }
  switch (d.act) {
    case "add": {
      const firstCat = (S.boot.categories || []).find(c => c.type === "expense");
      return openSheet({t: "e", a: 0, cid: firstCat ? firstCat.id : null, n: "", d: today(), b: S.boot.balances.length ? S.boot.balances[0].id : null});
    }
    case "edit": {
      const pool = (S.tab === "tx" && S.list ? S.list : []).concat(S.boot.tx);
      const x = pool.find(t => t.id === Number(d.id));
      if (!x) return;
      const cid = x.cid || ((S.boot.categories || []).find(c => c.name === name(x.c)) || {}).id || null;
      return openSheet({...x, cid});
    }
    case "close": return closeSheet();
    case "save": return saveTx();
    case "del": return delTx();
    case "paid": return openSheet({kind: "debtpay", id: Number(d.id)});
    case "debtpay": {
      const id = S.sheet.id, b = d.b ? Number(d.b) : null;
      closeSheet();
      return api(`/api/app/debts/${id}/paid`, {method: "POST", body: {b}})
        .then(() => { haptic("ok"); toast("Qarz qaytarilgan deb belgilandi"); return reloadAll(); }).catch(fail);
    }
    case "csv":
      return api("/api/app/export", {method: "POST", body: {from: S.from, to: S.to, type: S.filter === "all" ? null : S.filter}})
        .then(r => { haptic("ok"); toast(`CSV chatga yuborildi: ${r.count} ta amaliyot`); }).catch(fail);
    case "pay":
      if (S.method === "stars") return payStars();
      S.receiptFile = null; return openSheet({kind: "pay"});
    case "copy": {
      const num = S.boot.card.number.replace(/\s/g, "");
      try { navigator.clipboard.writeText(num).then(() => toast("Karta raqami nusxalandi"), () => toast("Nusxalab bo'lmadi, qo'lda yozing")); }
      catch (err) { toast("Nusxalab bo'lmadi, qo'lda yozing"); }
      return;
    }
    case "sendrcpt": return sendReceipt();
    case "retry": S.err = null; return start();
    case "tgclose": try { tg.close(); } catch (err) {} return;
  }
});
document.addEventListener("keydown", e => { if (e.key === "Escape" && S.sheet) closeSheet(); });

// ---------- Telegram sozlamalari ----------
function applyTheme() {
  const dark = tg && tg.colorScheme ? tg.colorScheme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  if (tg && tg.colorScheme) document.documentElement.dataset.theme = dark ? "dark" : "light";
  try {
    if (tg && tg.isVersionAtLeast("6.1")) { const c = dark ? "#0f1513" : "#f3f5f2"; tg.setHeaderColor(c); tg.setBackgroundColor(c); }
    if (tg && tg.isVersionAtLeast("7.10")) tg.setBottomBarColor(dark ? "#18201d" : "#ffffff");
  } catch (e) {}
}

async function start() {
  if (!INIT && !DEMO) { S.err = "notg"; return render(); }
  try {
    await loadBoot();
    const h = location.hash.replace("#", "");
    if (["home", "tx", "rep", "pro"].includes(h)) S.tab = h;
    if (h === "adm" && S.boot.user.is_admin) { S.tab = "rep"; S.rsec = "adm"; }
    render();
    if (S.tab === "tx") loadList().catch(fail);
  } catch (e) {
    S.err = e && e.status === 401 ? "auth" : "net"; render();
  }
}

if (tg) {
  try { tg.ready(); tg.expand(); } catch (e) {}
  applyTheme();
  try { tg.onEvent("themeChanged", () => { applyTheme(); render(); }); } catch (e) {}
  try { if (tg.isVersionAtLeast("6.1")) tg.BackButton.onClick(closeSheet); } catch (e) {}
}

// ---------- demo rejim (Telegram'siz ko'rib chiqish va testlar uchun) ----------
let demoApi = null;
if (DEMO) {
  const app = $("app"), tag = document.createElement("div");
  tag.className = "demo"; tag.textContent = "Demo: namuna ma'lumotlar"; app.appendChild(tag);
  const EXP = [[1,"🍔","Oziq-ovqat"],[2,"🚌","Transport"],[3,"🏠","Uy-joy"],[4,"💊","Salomatlik"],[5,"🎮","Ko'ngil ochar"],[6,"👗","Kiyim-kechak"],[7,"📚","Ta'lim"],[8,"💡","Kommunal"],[9,"📱","Aloqa"],[10,"🎁","Sovg'alar"],[11,"🏋️","Sport"],[12,"✈️","Sayohat"],[13,"📦","Boshqa"]];
  const INC = [[21,"💼","Maosh"],[22,"💻","Freelance"],[23,"📈","Investitsiya"],[24,"🎁","Sovg'a"],[25,"🏦","Bank foizi"],[26,"🛒","Sotish"],[27,"📦","Boshqa daromad"]];
  const cats = EXP.map(([id, e, n]) => ({id, emoji: e, name: n, type: "expense", parent_id: null})).concat(INC.map(([id, e, n]) => ({id, emoji: e, name: n, type: "income", parent_id: null})));
  const catText = id => { const c = cats.find(x => x.id === id); return c ? `${c.emoji} ${c.name}` : "📦 Boshqa"; };
  const D = {
    balances: [{id: 1, name: "Infinbank", type: "card", amount: 337326, goal: null}, {id: 2, name: "Naqd pul", type: "cash", amount: 2629000, goal: null},
      {id: 3, name: "Hamkorbank", type: "card", amount: 9519, goal: null}, {id: 4, name: "Mashina uchun", type: "savings", amount: 1500000, goal: 20000000}],
    debts: [{id: 1, p: "Jasur", a: 700000, dir: "gave", due: "2026-12-12", paid: false, n: "Mashina ta'miri uchun", b: null},
      {id: 2, p: "Sardor", a: 400000, dir: "gave", due: "2026-12-20", paid: false, n: "Telefon uchun", b: null},
      {id: 3, p: "Akmal aka", a: 300000, dir: "took", due: "2027-01-05", paid: false, n: "Qurilish materiali", b: null},
      {id: 4, p: "Dilshod", a: 250000, dir: "gave", due: "2026-11-30", paid: true, n: "", b: null}],
    tx: [["e",25000,2,"Taksi, ishga","2026-12-17",2],["e",38000,1,"Non, sut","2026-12-17",2],["e",150000,2,"Mashinani moyka qildim","2026-12-16",1],
      ["e",60000,1,"Uyga bozorlik","2026-12-16",2],["e",30000,5,"Choyxona","2026-12-16",2],["e",420000,1,"Korzinka, haftalik xarid","2026-12-15",1],
      ["e",200000,2,"Benzin quydim","2026-12-15",1],["e",180000,5,"Oilaviy kechki ovqat","2026-12-14",1],["e",310000,8,"Gaz va svet","2026-12-12",1],
      ["e",85000,9,"Uzmobile va internet","2026-12-12",3],["i",6500000,21,"Dekabr oyligi","2026-12-10",1],["e",500000,3,"Ta'mirlash materiallari","2026-12-10",2],
      ["e",240000,4,"Dorixona","2026-12-09",2],["e",360000,1,"Makro","2026-12-07",1],["e",120000,10,"Tug'ilgan kunga sovg'a","2026-12-07",2],
      ["e",200000,2,"Benzin","2026-12-05",1],["e",95000,7,"Kitoblar","2026-12-05",2],["e",290000,1,"Bozorlik","2026-12-03",2],["e",45000,2,"Taksi","2026-12-03",2],
      ["i",800000,22,"Telegram bot buyurtmasi","2026-12-02",3],["e",150000,6,"Bolalarga shapka, paypoq","2026-12-02",2],["e",60000,5,"Kino","2026-12-01",1],
      ["e",410000,1,"Bozorlik","2026-11-28",2],["i",6500000,21,"Noyabr oyligi","2026-11-10",1],["e",300000,8,"Kommunal","2026-11-12",1]]
      .map((r, i) => ({id: i + 1, t: r[0], a: r[1], cid: r[2], c: catText(r[2]), n: r[3], d: r[4], b: r[5]})),
    seq: 100
  };
  const seed = (n, lo, hi, s) => Array.from({length: n}, () => { s = s * 16807 % 2147483647; return Math.round(lo + (s % 1000) / 1000 * (hi - lo)); });
  const sorted = () => D.tx.slice().sort((a, b) => b.d.localeCompare(a.d) || b.id - a.id);
  const delay = v => new Promise(r => setTimeout(() => r(JSON.parse(JSON.stringify(v))), 120));
  demoApi = (path, opt) => {
    const [p, qs] = path.split("?"), q = new URLSearchParams(qs || ""), m = opt.method || "GET", b = opt.body || {};
    if (p === "/api/app/bootstrap") {
      const month = q.get("month") || "2026-12", mp = pd(month + "-01");
      const days = new Date(mp.y, mp.m, 0).getDate(), spend30 = {};
      sorted().filter(x => x.t === "e" && x.d >= "2026-11-17").forEach(x => spend30[x.b] = (spend30[x.b] || 0) + x.a);
      return delay({user: {id: 1, name: "Elyorbek", is_admin: true}, premium: {active: true, paid: false, paid_until: null, trial_days_left: 4},
        today: "2026-12-17", plans: [{k: "monthly", name: "Oylik", price: 25000, days: 30, stars: 100}, {k: "quarterly", name: "3 Oylik", price: 60000, days: 90, stars: 240}, {k: "yearly", name: "Yillik", price: 199000, days: 365, stars: 800}],
        card: {number: "8600 1234 5678 9012", owner: "Namuna Egasi"}, month, days_in_month: days, budget: 6000000, streak: 12,
        tx: sorted().filter(x => x.d.startsWith(month)), balances: D.balances, debts: D.debts, spend30, categories: cats});
    }
    if (p === "/api/app/transactions" && m === "GET") return delay({tx: sorted().filter(x => x.d >= q.get("from") && x.d <= q.get("to"))});
    const move = (x, sign) => { const bal = D.balances.find(z => z.id === x.b); if (bal) bal.amount += sign * (x.t === "i" ? x.a : -x.a); };
    if (p === "/api/app/transactions" && m === "POST") { const x = {id: ++D.seq, t: b.t, a: b.a, cid: b.cid, c: catText(b.cid), n: b.n, d: b.d, b: b.b}; D.tx.push(x); move(x, 1); return delay({success: true, transaction_id: x.id}); }
    const mt = p.match(/^\/api\/app\/transactions\/(\d+)$/);
    if (mt) {
      const i = D.tx.findIndex(x => x.id === Number(mt[1]));
      if (i < 0) return Promise.reject(Object.assign(new Error("Topilmadi"), {status: 404}));
      move(D.tx[i], -1);
      if (m === "DELETE") { D.tx.splice(i, 1); return delay({success: true}); }
      const x = {id: ++D.seq, t: b.t, a: b.a, cid: b.cid, c: catText(b.cid), n: b.n, d: b.d, b: b.b}; D.tx[i] = x; move(x, 1); return delay({id: x.id});
    }
    const md = p.match(/^\/api\/app\/debts\/(\d+)\/paid$/);
    if (md) { const dd = D.debts.find(x => x.id === Number(md[1])); dd.paid = true; const bal = D.balances.find(z => z.id === b.b); if (bal) bal.amount += dd.dir === "gave" ? dd.a : -dd.a; return delay({success: true}); }
    if (p === "/api/app/admin") return delay({total: 186, paid: 23, trial: 31, today: 42, week: 97, tx: 8412, debts: 64, newUsers: seed(30, 0, 9, 7), txDaily: seed(30, 180, 340, 11),
      plans: [["Premium", 23], ["Sinov davri", 31], ["Muddati tugagan", 132]], topCats: [["🍔 Oziq-ovqat", 2140], ["🚌 Transport", 1310], ["💡 Kommunal", 690], ["🎮 Ko'ngil ochar", 540], ["💊 Salomatlik", 410]],
      todayAgg: {e: [212, 9840000], i: [18, 21300000]}, stars: {count: 9, sum: 3120}});
    if (p === "/api/app/export") return delay({success: true, count: sorted().filter(x => x.d >= b.from && x.d <= b.to && (!b.type || x.t === b.type)).length});
    if (p === "/api/app/pay/stars") return delay({link: "demo"});
    if (p === "/api/app/pay/card") return delay({success: true});
    return Promise.reject(new Error("Demo: noma'lum so'rov " + p));
  };
}

start();
}
