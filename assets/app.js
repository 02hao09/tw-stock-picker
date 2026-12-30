/* 台股選股系統前端。資料由 fetcher/main.py 產生的 data/out/data.js 提供（window.DATA）。
 * ⚠ computeHeat / recommend / computeOutflow / outflowStocks 的規則必須與 fetcher/strategy.py 保持一致（回測用 Python 版）。
 */
(function () {
  "use strict";
  const D = window.DATA;
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];

  if (!D) {
    document.querySelector("main").innerHTML =
      '<div class="panel empty">找不到資料。請先雙擊 <b>update.bat</b> 執行資料更新（第一次約需 40 分鐘），完成後重新整理此頁。</div>';
    return;
  }

  // ---------------- 設定（存在 localStorage） ----------------
  const DEFAULTS = {
    w_inst: 35, w_ret: 25, w_vol: 25, w_up: 15,
    top_groups: 5, lag_gap: 0, min_vol: 500, req_inst: true, req_month: true, req_ma60: true, rev_hi: 80,
    rsi_lo: 0, rsi_hi: 100, top_n: 20, fund_filter: true,
    out_groups: 5, out_month: false,   // 資金流出頁
    price_lo: 0, price_hi: 0,   // 股價範圍（0 = 不限）：個人資金考量，只影響網頁推薦、不影響回測
  };
  // v2：2026-12 依因子拆解改版規則，舊設定（min_tech 等）不再沿用
  const LS_KEY = "twpicker.settings.v2", LS_WATCH = "twpicker.watch.v1";
  const P = Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem(LS_KEY) || "{}"));
  const save = () => localStorage.setItem(LS_KEY, JSON.stringify(P));
  let watch = JSON.parse(localStorage.getItem(LS_WATCH) || "[]");
  const saveWatch = () => localStorage.setItem(LS_WATCH, JSON.stringify(watch));

  const S = D.stocks;
  const byCode = Object.fromEntries(S.map((s) => [s.code, s]));
  const G = D.groups;
  const byGroup = Object.fromEntries(G.map((g) => [g.id, g]));

  // ---------------- 小工具 ----------------
  const isNum = (x) => typeof x === "number" && isFinite(x);
  const fmt = (x, d = 2) => (isNum(x) ? x.toLocaleString("zh-TW", { minimumFractionDigits: d, maximumFractionDigits: d }) : "–");
  const pct = (x, d = 2) => (isNum(x) ? `<span class="${x > 0 ? "up" : x < 0 ? "down" : ""}">${x > 0 ? "+" : ""}${fmt(x, d)}%</span>` : "–");
  const sgn = (x, d = 0) => (isNum(x) ? `<span class="${x > 0 ? "up" : x < 0 ? "down" : ""}">${x > 0 ? "+" : ""}${fmt(x, d)}</span>` : "–");
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const gname = (id) => id.split(":")[1];

  function pctRank(vals) {
    // 與 numpy argsort().argsort() 相同：NaN 視為最低
    const arr = vals.map((v, i) => [isNum(v) ? v : -Infinity, i]).sort((a, b) => a[0] - b[0]);
    const out = new Array(vals.length);
    const n = Math.max(vals.length - 1, 1);
    arr.forEach(([, i], r) => (out[i] = (r / n) * 100));
    return out;
  }

  // ---------------- 族群熱度 ----------------
  function computeHeat() {
    const inst = pctRank(G.map((g) => g.i3_amt ?? 0));
    const ret = pctRank(G.map((g) => g.ret3));
    const vol = pctRank(G.map((g) => g.vol_ratio));
    const up = pctRank(G.map((g) => g.up_ratio));
    const ws = P.w_inst + P.w_ret + P.w_vol + P.w_up || 1;
    G.forEach((g, i) => {
      g.heat = (inst[i] * P.w_inst + ret[i] * P.w_ret + vol[i] * P.w_vol + up[i] * P.w_up) / ws;
    });
    return [...G].sort((a, b) => b.heat - a.heat);
  }

  const T = (s, k) => (s.tf && s.tf[k]) || null;

  // ---------------- 族群帶動推薦（規則同 fetcher/strategy.py） ----------------
  function recommend(sortedGroups, limit = P.top_n) {
    const top = sortedGroups.slice(0, P.top_groups);
    const rank = Object.fromEntries(top.map((g, i) => [g.id, i]));
    const out = [];
    for (const s of S) {
      const mine = s.groups.filter((g) => g in rank).sort((a, b) => byGroup[b].heat - byGroup[a].heat);
      if (!mine.length || !isNum(s.ret3)) continue;
      const lead = byGroup[mine[0]];
      if (!(s.ret3 <= lead.ret3 - P.lag_gap)) continue;
      if (!(s.avgvol20 >= P.min_vol)) continue;
      if (P.price_lo > 0 && !(s.close >= P.price_lo)) continue;
      if (P.price_hi > 0 && !(s.close <= P.price_hi)) continue;
      const d = T(s, "d") || {}, w = T(s, "w") || {}, m = T(s, "m") || {};
      const tSun = d.state === 1 && isNum(d.since) && d.since <= 2;   // 日級別 3 根內翻日出
      const tWeek = w.state === 1;                                     // 週級別多方
      if (!(tSun || tWeek)) continue;
      const cInst = (s.i3_amt ?? 0) > 0;
      if (P.req_inst && !cInst) continue;
      if (P.req_month && m.state !== 1) continue;
      if (P.req_ma60 && !(isNum(s.ma60) && s.close > s.ma60)) continue;
      const rsi = isNum(d.rsi) ? d.rsi : 50;
      if (rsi < P.rsi_lo || rsi > P.rsi_hi) continue;
      if (P.fund_filter && !((s.rev_yoy ?? -1) > 0 && (s.eps ?? -1) > 0)) continue;
      if (P.rev_hi > 0 && !(s.rev_hi >= P.rev_hi)) continue;   // 最新月營收至少是近 12 個月最高的幾 %
      const cTrust = s.t_streak >= 1 && s.t_streak <= 3;
      const cTrust3 = (s.t3_amt ?? 0) > 0;   // 投信 3 日買超：兩段回測都提高勝率，優先（+30）
      const newsPos = (s.news_score ?? 0) > 0;
      const revStreak = (s.rev_yoy_streak ?? 0) >= 3;
      // 取到小數 6 位：避免加總順序造成的極小誤差被當成高低
      const score = +(tSun * 10 + tWeek * 10 + cInst * 8 + cTrust * 8 + lead.heat * 0.1 + (newsPos ? 5 : 0) + (revStreak ? 5 : 0) + (cTrust3 ? 30 : 0)).toFixed(6);
      const gap = lead.ret3 - s.ret3;
      const reasons = [`<span class="tag hot">${esc(lead.name)} 熱度 ${fmt(lead.heat, 0)}</span>`,
        `<span class="tag hot">${gap >= 0.05 ? `落後族群 ${fmt(gap, 1)}%` : "與族群同步"}</span>`];
      if (tSun) reasons.push(`<span class="tag tech">日級別${d.since === 0 ? "今日" : d.since + "日前"}翻日出</span>`);
      if (tWeek) reasons.push('<span class="tag tech">週級別多方</span>');
      if (m.state === 1) reasons.push('<span class="tag tech">月級別多方</span>');
      if (isNum(s.ma60) && s.close > s.ma60) reasons.push('<span class="tag tech">站上季線</span>');
      if (cInst) reasons.push(`<span class="tag chip">法人3日買超 ${fmt(s.i3_amt, 2)}億</span>`);
      if (cTrust3) reasons.push(`<span class="tag chip">投信3日買超 ${fmt(s.t3_amt, 2)}億（優先）</span>`);
      if (cTrust) reasons.push(`<span class="tag chip">投信連買 ${s.t_streak} 日</span>`);
      if (newsPos) reasons.push(`<span class="tag news">新聞偏多 +${s.news_score}</span>`);
      if (revStreak) reasons.push(`<span class="tag fund">營收連 ${streakTxt(s.rev_yoy_streak)} 月年增</span>`);
      if (isNum(s.rev_hi)) reasons.push(`<span class="tag fund">${s.rev_hi >= 100 ? "營收創近一年新高" : `營收為近一年最高的 ${fmt(s.rev_hi, 0)}%`}</span>`);
      out.push({ s, lead, score, reasons });
    }
    // 同分時看營收接近近一年新高的程度，再看法人 3 日買超佔成交金額的比例（同 fetcher/strategy.py 的 rank_picks）
    const instRatio = (s) => (s.amt3 > 0 ? (s.i3_amt ?? 0) / s.amt3 : 0);
    out.sort((a, b) => b.score - a.score || (b.s.rev_hi ?? 0) - (a.s.rev_hi ?? 0) || instRatio(b.s) - instRatio(a.s));
    return out.slice(0, limit);
  }

  // ---------------- 資金流出（規則同 fetcher/strategy.py 的 outflow_cross_section） ----------------
  function computeOutflow() {
    const neg = (x) => (isNum(x) ? -x : NaN);
    const inst = pctRank(G.map((g) => -(g.i3_amt ?? 0)));
    const ret = pctRank(G.map((g) => neg(g.ret3)));
    const vol = pctRank(G.map((g) => g.vol_ratio));
    const dn = pctRank(G.map((g) => neg(g.up_ratio)));
    const ws = P.w_inst + P.w_ret + P.w_vol + P.w_up || 1;
    G.forEach((g, i) => {
      g.out = (inst[i] * P.w_inst + ret[i] * P.w_ret + vol[i] * P.w_vol + dn[i] * P.w_up) / ws;
    });
    return G.filter((g) => (g.i3_amt ?? 0) < 0 && g.ret3 < 0).sort((a, b) => b.out - a.out);
  }
  const sellRatio = (s) => (isNum(s.i3_amt) && s.amt3 > 0 ? (-s.i3_amt / s.amt3) * 100 : NaN);   // 法人 3 日賣超 ÷ 3 日成交金額 %
  function outflowStocks(top) {
    const ids = new Set(top.map((g) => g.id));
    return S.filter((s) => s.groups.some((g) => ids.has(g)) && s.ret3 < 0 && s.i3_amt < 0 && (T(s, "w") || {}).state === -1
      && isNum(s.ma60) && s.close < s.ma60 && s.avgvol20 >= P.min_vol && (!P.out_month || (T(s, "m") || {}).state === -1))
      .sort((a, b) => sellRatio(b) - sellRatio(a));
  }

  // ---------------- 顯示元件 ----------------
  function sunCell(tf, key) {
    if (!tf) return '<span class="muted">–</span>';
    if (tf.insufficient && tf.insufficient.includes("sun")) return '<span class="muted">資料不足</span>';
    const prov = key !== "d" && D.meta.provisional[key] ? "*" : "";
    if (tf.state === 1) return `<span class="sun bull ${tf.sig === 1 ? "fresh" : ""}">☀${tf.sig === 1 ? "剛日出" : "多方"}${prov}</span>`;
    if (tf.state === -1) return `<span class="sun bear ${tf.sig === -1 ? "fresh" : ""}">🌙${tf.sig === -1 ? "剛日落" : "空方"}${prov}</span>`;
    return '<span class="muted">–</span>';
  }
  // 續抱規則：收盤站上季線（每週最後交易日檢查），必須與 fetcher/analyze.py 的 hold_ok 一致
  const holdTip = "持有中的股票：每週最後交易日收盤還在季線上就續抱，跌破就在下個交易日開盤賣出";
  const holdOk = (s) => isNum(s.close) && isNum(s.ma60) && s.close > s.ma60;
  function holdCell(s) {
    if (!isNum(s.ma60)) return '<span class="muted">–</span>';
    if (holdOk(s)) return '<span class="tag ok">續抱</span>';
    return '<span class="tag bad">出場（破季線）</span>';
  }
  const kdTxt = (t) => (t && isNum(t.k)
    ? `<span class="${t.k > 80 ? "up" : t.k < 20 ? "down" : ""}">${fmt(t.k, 0)}/${fmt(t.d, 0)}</span>${t.kd_cross === "黃金交叉" ? " ↗" : t.kd_cross === "死亡交叉" ? " ↘" : ""}`
    : "–");
  // 處置股：分盤撮合，買賣可能要預收全額款券，實際成交會和「開盤價買賣」差很多
  const dispTag = (s) => (s.disp ? ` <span class="tag disp" title="處置期間 ${s.disp.from} ~ ${s.disp.to}${s.disp.every ? `，約每 ${esc(s.disp.every)} 分鐘撮合一次` : ""}，下單前請先問券商是否要預收款券">處置到 ${+s.disp.to.slice(5, 7)}/${+s.disp.to.slice(8)}</span>` : "");
  const stockLink = (s) => `<a href="#" class="open" data-code="${s.code}" style="color:inherit;text-decoration:none"><b>${s.code}</b> ${esc(s.name)}</a>${dispTag(s)}`;

  // 通用排序表格
  function renderTable(el, cols, rows, opts = {}) {
    const st = el._sort || { k: opts.sortKey, dir: opts.sortDir || -1 };
    el._sort = st;
    let data = rows;
    const col = cols.find((c) => c.k === st.k);
    if (col && col.v) {
      data = [...rows].sort((a, b) => {
        const x = col.v(a), y = col.v(b);
        if (!isNum(x) && !isNum(y)) return String(x ?? "").localeCompare(String(y ?? "")) * st.dir;
        return ((isNum(x) ? x : -Infinity) - (isNum(y) ? y : -Infinity)) * st.dir;
      });
    }
    const page = opts.page ?? null;
    const view = page !== null ? data.slice(page * opts.pageSize, (page + 1) * opts.pageSize) : data;
    el.innerHTML =
      `<thead><tr>${cols.map((c) => `<th class="${c.v ? "" : "nosort"} ${c.l ? "l" : ""}" data-k="${c.k}" title="${esc(c.tip || "")}">${c.t}${st.k === c.k ? (st.dir < 0 ? " ▼" : " ▲") : ""}</th>`).join("")}</tr></thead>` +
      `<tbody>${view.length ? view.map((r) => `<tr class="click" data-code="${r.code || (r.s && r.s.code) || ""}" data-gid="${r.id || ""}">${cols.map((c) => `<td class="${c.l ? "l" : ""}">${c.r(r)}</td>`).join("")}</tr>`).join("") : `<tr><td colspan="${cols.length}" class="empty">沒有符合條件的資料</td></tr>`}</tbody>`;
    $$("th", el).forEach((th) =>
      th.addEventListener("click", () => {
        const k = th.dataset.k;
        const c = cols.find((x) => x.k === k);
        if (!c || !c.v) return;
        st.dir = st.k === k ? -st.dir : -1;
        st.k = k;
        opts.rerender ? opts.rerender() : renderTable(el, cols, rows, opts);
      })
    );
    return data;
  }

  // ---------------- 族群頁 ----------------
  function renderGroups() {
    const sorted = computeHeat();
    const type = $("#g-type").value;
    const rows = sorted.filter((g) => !type || g.type === type);
    const lead = (g) => g.members.slice(0, 4).map((c) => byCode[c]).filter(Boolean)
      .map((s) => `<a href="#" class="open" data-code="${s.code}" style="color:inherit">${esc(s.name)}</a> ${pct(s.ret3, 1)}`).join("　");
    const cols = [
      { k: "rank", t: "#", r: (g) => sorted.indexOf(g) + 1 },
      { k: "name", t: "族群", l: 1, v: (g) => g.name, r: (g) => `<b>${esc(g.name)}</b> <span class="muted">${g.type}·${g.n}檔</span>` },
      { k: "heat", t: "熱度", v: (g) => g.heat, r: (g) => `<span class="heatbar" style="width:${g.heat * 0.6}px"></span>${fmt(g.heat, 0)}` },
      { k: "ret3", t: "3日均漲", v: (g) => g.ret3, r: (g) => pct(g.ret3) },
      { k: "up", t: "上漲家數比", v: (g) => g.up_ratio, r: (g) => fmt(g.up_ratio * 100, 0) + "%" },
      { k: "vol", t: "量能倍數", tip: "近3日成交金額 ÷ 前20日均額×3", v: (g) => g.vol_ratio, r: (g) => fmt(g.vol_ratio) + "x" },
      { k: "inst", t: "法人3日(億)", v: (g) => g.i3_amt, r: (g) => sgn(g.i3_amt, 2) },
      { k: "f", t: "外資", v: (g) => g.f3_amt, r: (g) => sgn(g.f3_amt, 2) },
      { k: "t", t: "投信", v: (g) => g.t3_amt, r: (g) => sgn(g.t3_amt, 2) },
      { k: "d", t: "自營", v: (g) => g.d3_amt, r: (g) => sgn(g.d3_amt, 2) },
      { k: "tb", t: "投信連買家數", tip: "族群內投信連買≥2日的個股數", v: (g) => g.trust_buyers, r: (g) => (g.trust_buyers ? `<span class="tag chip">${g.trust_buyers}</span>` : "–") },
      { k: "lead", t: "領漲股（3日漲幅）", l: 1, r: lead },
    ];
    const el = $("#t-groups");
    renderTable(el, cols, rows, { sortKey: "heat", rerender: renderGroups });
    $$("tbody tr", el).forEach((tr) =>
      tr.addEventListener("click", (e) => {
        if (e.target.closest(".open")) return;
        $('[data-f="group"]').value = tr.dataset.gid;
        switchTab("screen");
        renderScreen();
      })
    );
  }

  // ---------------- 資金流出頁 ----------------
  function renderOut() {
    const all = computeOutflow(), top = all.slice(0, P.out_groups), rows = outflowStocks(top);
    const rank = Object.fromEntries(top.map((g, i) => [g.id, i]));
    const gcols = [
      { k: "rank", t: "#", r: (g) => all.indexOf(g) + 1 },
      { k: "name", t: "族群", l: 1, v: (g) => g.name, r: (g) => `<b>${esc(g.name)}</b> <span class="muted">${g.type}·${g.n}檔</span>` },
      { k: "out", t: "流出強度", v: (g) => g.out, r: (g) => `<span class="heatbar cold" style="width:${g.out * 0.6}px"></span>${fmt(g.out, 0)}` },
      { k: "ret3", t: "3日均漲跌", v: (g) => g.ret3, r: (g) => pct(g.ret3) },
      { k: "dn", t: "未上漲家數比", v: (g) => 1 - g.up_ratio, r: (g) => fmt((1 - g.up_ratio) * 100, 0) + "%" },
      { k: "vol", t: "量能倍數", tip: "近3日成交金額 ÷ 前20日均額×3", v: (g) => g.vol_ratio, r: (g) => fmt(g.vol_ratio) + "x" },
      { k: "inst", t: "法人3日(億)", v: (g) => g.i3_amt, r: (g) => sgn(g.i3_amt, 2) },
      { k: "f", t: "外資", v: (g) => g.f3_amt, r: (g) => sgn(g.f3_amt, 2) },
      { k: "t", t: "投信", v: (g) => g.t3_amt, r: (g) => sgn(g.t3_amt, 2) },
      { k: "d", t: "自營", v: (g) => g.d3_amt, r: (g) => sgn(g.d3_amt, 2) },
      { k: "lead", t: "領跌股（3日漲跌）", l: 1, r: (g) => g.members.slice(-4).reverse().map((c) => byCode[c]).filter(Boolean).map((s) => `${stockLink(s)} ${pct(s.ret3, 1)}`).join("　") },
    ];
    renderTable($("#t-outg"), gcols, top, { sortKey: "out", rerender: renderOut });
    const cols = [
      { k: "code", t: "股票", l: 1, v: (s) => s.code, r: stockLink },
      { k: "close", t: "收盤", v: (s) => s.close, r: (s) => fmt(s.close) },
      { k: "ret3", t: "3日漲跌", v: (s) => s.ret3, r: (s) => pct(s.ret3) },
      { k: "ret20", t: "20日漲跌", v: (s) => s.ret20, r: (s) => pct(s.ret20) },
      { k: "ma60", t: "距季線", v: (s) => s.close / s.ma60 - 1, r: (s) => pct((s.close / s.ma60 - 1) * 100, 1) },
      { k: "inst", t: "法人3日(億)", v: (s) => s.i3_amt, r: (s) => sgn(s.i3_amt, 2) },
      { k: "ratio", t: "賣超佔成交比", tip: "法人 3 日賣超金額 ÷ 3 日成交金額", v: sellRatio, r: (s) => fmt(sellRatio(s), 1) + "%" },
      { k: "fs", t: "外資", tip: "外資連續買賣超天數", v: (s) => s.f_streak, r: (s) => (s.f_streak < 0 ? `連賣 ${-s.f_streak} 日` : s.f_streak > 0 ? `連買 ${s.f_streak} 日` : "–") },
      { k: "d", t: "日", r: (s) => sunCell(T(s, "d"), "d") },
      { k: "w", t: "週", r: (s) => sunCell(T(s, "w"), "w") },
      { k: "m", t: "月", r: (s) => sunCell(T(s, "m"), "m") },
      { k: "g", t: "流出族群", l: 1, r: (s) => s.groups.filter((g) => g in rank).sort((a, b) => rank[a] - rank[b]).map((g) => esc(gname(g))).join("、") },
    ];
    renderTable($("#t-outs"), cols, rows, { sortKey: "ratio", rerender: renderOut });
    $("#out-count").textContent = `共 ${rows.length} 檔`;
    // 持股、自選股有在清單上就提醒
    const inList = new Set(rows.map((s) => s.code));
    const hit = (codes) => [...new Set(codes)].filter((c) => inList.has(c)).map((c) => stockLink(byCode[c])).join("、");
    const h = hit(H.rows.map((r) => r.code)), w = hit(watch);
    $("#out-mine").innerHTML = h || w ? `<div class="rec-bear">⚠ 你關注的股票在下面的清單裡：${h ? `<br>持股：${h}（要不要賣，以「我的持股」頁的出場判斷為準）` : ""}${w ? `<br>自選股：${w}` : ""}</div>` : "";
    // 歷史表現（固定用預設條件、只用官方產業分類，見 fetcher/longtest.py）
    const N = ["5", "10", "20"];
    $("#out-stat").innerHTML = LT ? `<div class="table-wrap"><table><thead><tr><th class="nosort l">上榜後的歷史表現</th>${N.map((n) => `<th class="nosort">${n} 日後下跌</th><th class="nosort">${n} 日後輸給平均</th><th class="nosort">平均差距</th>`).join("")}</tr></thead>
      <tbody>${["new", "seen"].map((k) => `<tr><td class="l">${ym(LT.periods[k].from)}～${ym(LT.periods[k].to)}</td>${N.map((n) => { const q = LT.periods[k].outflow[n]; return `<td>${fmt(q.down, 0)}%</td><td>${fmt(q.lag, 0)}%</td><td>${pct(q.excess)}</td>`; }).join("")}</tr>`).join("")}</tbody></table></div>
      <p class="hint">隔日開盤算起，「平均」是同一天所有流動股的平均，未計交易成本，只用官方產業分類。上榜後有較多股票表現輸給平均，但真正下跌的只有一半左右，差距也小到可能只是運氣。
        <b>所以適合用來避免買進、檢查手上持股，不適合拿來放空，也不代表已經跌夠可以撿便宜。</b></p>` : "";
  }

  // ---------------- 推薦頁 ----------------
  function renderRec() {
    const sorted = computeHeat();
    const rows = recommend(sorted);
    const cols = [
      { k: "i", t: "#", r: (r) => rows.indexOf(r) + 1 },
      { k: "code", t: "股票", l: 1, v: (r) => r.s.code, r: (r) => stockLink(r.s) },
      { k: "score", t: "分數", v: (r) => r.score, r: (r) => `<b>${fmt(r.score, 1)}</b>` },
      { k: "close", t: "收盤", v: (r) => r.s.close, r: (r) => fmt(r.s.close) },
      { k: "ret3", t: "3日漲幅", v: (r) => r.s.ret3, r: (r) => pct(r.s.ret3) },
      { k: "lead", t: "帶動族群(3日)", l: 1, r: (r) => `${esc(r.lead.name)} ${pct(r.lead.ret3, 1)}` },
      { k: "d", t: "日", r: (r) => sunCell(T(r.s, "d"), "d") },
      { k: "w", t: "週", r: (r) => sunCell(T(r.s, "w"), "w") },
      { k: "m", t: "月", r: (r) => sunCell(T(r.s, "m"), "m") },
      { k: "hold", t: "續抱", tip: holdTip, r: (r) => holdCell(r.s) },
      { k: "why", t: "推薦理由", l: 1, r: (r) => r.reasons.join("") },
    ];
    renderTable($("#t-rec"), cols, rows, { sortKey: "score", rerender: renderRec });
    if (!D.meta.chip_ok) $("#t-rec tbody").innerHTML = `<tr><td colspan="${cols.length}" class="empty">法人資料還沒到齊，暫時沒有推薦名單。請晚一點再執行 update.bat。</td></tr>`;
    const mk = D.market, bm = $("#rec-market");
    if (bm) bm.innerHTML = mk && !mk.above
      ? `<div class="rec-bear">⚠ 大盤空頭：0050 ${fmt(mk.close)} 低於 200 日均線 ${fmt(mk.ma200)}（${pct(mk.dist)}）。
          總持股上限 <b>5 檔</b>，已持有 5 檔以上就不買新股；未滿 5 檔才從下表依序補，每檔用資金的 1/10。</div>`
      : "";
    if (bm) {
      const nd = rows.filter((r) => r.s.disp).length;
      if (nd) bm.innerHTML += `<div class="rec-bear">⚠ 下表有 <b>${nd} 檔正在處置</b>：隔幾分鐘才撮合一次，而且可能要先付全額款項，不一定買得到開盤價。回測和實盤追蹤沒有考慮這一點。</div>`;
      else if (D.meta.disp_ok === false) bm.innerHTML += '<div class="rec-bear">⚠ 這次沒抓到處置股名單，買進前請自行查詢。</div>';
      if (D.meta.chip_ok) bm.innerHTML += indWarn(rows.slice(0, mk && !mk.above ? N_BEAR : N_MAX).map((r) => r.s), "排名最前面的");
    }
    renderBacktest();
  }

  // 同產業太集中只提醒，不改名單：回測看不出限制同產業檔數有穩定幫助
  function indWarn(list, what) {
    const by = {};
    list.forEach((s) => { if (s && s.industry) by[s.industry] = (by[s.industry] || 0) + 1; });
    const [ind, n] = Object.entries(by).sort((a, b) => b[1] - a[1])[0] || ["", 0];
    return n >= 3 && n / list.length >= 0.4 ? `<div class="rec-bear">⚠ ${what} ${list.length} 檔裡有 <b>${n} 檔是${esc(ind)}</b>，容易一起漲跌。名單照規則不變；要不要少買幾檔，請自行決定。</div>` : "";
  }

  const ym = (d) => d.slice(0, 7).replace("-", "/");
  // ---------------- 長期檢驗（config/longtest.json，由 fetcher/longtest.py 事先算好） ----------------
  const LT = D.longtest || null;
  const LT_PER = ["new", "seen", "all"], LT_NAME = { new: "前 5 年", seen: "2024/3 之後", all: "全部" };
  const ltLine = [["etf", "#3987e5", "0050"], ["base_split", "#199e70", "網頁推薦規則"], ["bk_day", "#c98500", "領漲股突破"]];
  // 預設只列 0050 和目前選的換股頻率，都用加計滑價的數字
  function longSimple() {
    if (!LT) return "";
    const A = LT.periods.all, N = LT.periods.seen, k = H.every === 2 ? "bi_fri" : "base_fri";
    if (!A[k] || !A[k].slip) return "";
    const row = (name, a, n) => `<tr><td class="l">${name}</td><td>${fmt(100 + a.total, 0)} 萬</td><td>${pct(a.total, 0)}</td><td>${pct(a.mdd, 0)}</td><td>${pct(n.total, 0)}</td></tr>`;
    const lose = [[A[k].slip, A.etf], [N[k].slip, N.etf]].filter(([x, e]) => x.total <= e.total).length;
    return `<h3>這套規則過去的成績 <small>${ym(A.from)}～${ym(A.to)}，已扣手續費、稅和滑價</small></h3>
      ${LT.stale ? '<div class="rec-bear"><b>⚠ 選股規則在這次檢驗之後改過</b>，下面的數字已經不代表現在的規則。</div>' : ""}
      <div class="table-wrap"><table><thead><tr><th class="nosort l">做法</th><th class="nosort">100 萬變成</th><th class="nosort">總報酬</th><th class="nosort">中途最多跌</th><th class="nosort">只看 ${ym(N.from)} 之後</th></tr></thead>
        <tbody>${row("一直抱 0050", A.etf, N.etf)}${row(`照這頁選股，${H.every === 2 ? "每兩週" : "每週"}換股`, A[k].slip, N[k].slip)}</tbody></table></div>
      <p>${lose === 2 ? "<b>選股沒有贏過 0050。</b>" : lose ? "<b>有時贏、有時輸，看不出能穩定贏過 0050。</b>" : "<b>過去贏過 0050，但還不能排除是運氣。</b>"}建議選股資金最多佔兩成，其餘放 0050／正2。</p>`;
  }
  function longHtml() {
    if (!LT) return '<h3>長期檢驗</h3><p class="hint">找不到 config/longtest.json。</p>';
    const P = LT.periods, A = P.all, yrs = fmt((new Date(A.to) - new Date(A.from)) / 31557600000, 1), slip = `${fmt(LT.slip, 1)}%`;
    const span = (k) => `${ym(P[k].from)}～${ym(P[k].to)}`;
    const vs = (x, y) => (x > y ? "贏過" : "輸給");
    const sure = ["base_split", "bk_day", "bk_split"].some((k) => A[k].slip.t >= 3);   // 試過約 300 種規則，門檻要比單一檢驗的 2 高
    const RW = [["etf", "0050 買進持有"], ["base_fri", "網頁推薦規則：每週五換股"], ["base_split", "網頁推薦規則：分五天換股"],
      ["bi_fri", "網頁推薦規則：<b>每兩週</b>五換股 <small class='muted'>（實際排程）</small>"], ["bi_alt", "　└ 換股週剛好錯開一週 <small class='muted'>（比較用）</small>"], ["bi_split", "網頁推薦規則：<b>每兩週</b>，十種排法平均"],
      ["bk_day", "領漲股突破：每天檢查 <small class='muted'>（實盤觀察中）</small>"], ["bk_split", "領漲股突破：分五天換股"]];
    const row = ([k, lbl]) => `<tr><td class="l">${lbl}</td>${LT_PER.map((p) => `<td>${pct(P[p][k].total, 0)}</td><td>${pct(P[p][k].mdd, 0)}</td>`).join("")}
      <td>${A[k].slip ? pct(A[k].slip.total, 0) : "–"}</td><td>${A[k].slip ? pct(A[k].slip.mdd, 0) : "–"}</td></tr>`;
    const shiftRow = (p, k, lbl) => `<tr><td class="l">${lbl}</td><td class="l">${LT_NAME[p]}</td>${P[p].shift[k].map((x) => `<td>${pct(x, 0)}</td>`).join("")}<td>${pct(P[p].etf.total, 0)}</td></tr>`;
    const y22 = LT.years.find((y) => y.y === 2022);
    return `<h3>長期檢驗：${span("all")}（${yrs} 年） <small>${LT.made} 計算的固定結果，不隨每日更新改變</small></h3>
      ${LT.stale ? '<div class="rec-bear"><b>⚠ 選股規則在這次檢驗之後改過</b>，下面的數字已經不代表現在的規則。</div>' : ""}
      <div class="rec-bear"><b>${sure ? "⚠ 過去的成績不代表未來" : "⚠ 目前沒有可靠證據顯示這兩套策略能贏過 0050"}</b>
        <ul><li><b>網頁推薦規則</b>（分五天換股）：前 5 年 ${pct(P.new.base_split.total, 0)}，${vs(P.new.base_split.total, P.new.etf.total)} 0050 的 ${pct(P.new.etf.total, 0)}；2024/3 之後 ${pct(P.seen.base_split.total, 0)}，${vs(P.seen.base_split.total, P.seen.etf.total)} 0050 的 ${pct(P.seen.etf.total, 0)}。加上滑價後，${yrs} 年共 ${pct(A.base_split.slip.total, 0)}，0050 是 ${pct(A.etf.total, 0)}。</li>
          <li><b>領漲股突破</b>（每天檢查）：${yrs} 年 ${pct(A.bk_day.total, 0)}，但最大回撤 ${pct(A.bk_day.mdd, 0)}${y22 ? `，2022 年 ${pct(y22.bk_day, 0)}（0050 ${pct(y22.etf, 0)}）` : ""}。</li>
          ${sure ? "" : "<li>扣掉跟著大盤漲跌的部分後，兩套策略多賺的都不夠明顯。前後試過約 300 種規則，挑出來的本來就容易好看，還不能排除只是運氣。</li>"}
          <li>成績偏樂觀：選股規則是看 2024/3 之後的資料訂的，網頁推薦的出場規則（只看季線）和「營收接近一年新高」條件，是 2026-12-27 和 12-29 看過全部期間後才加的。真正沒看過的資料只有「📒 實盤追蹤」。</li>
          <li>2026-12-30 修正了回測資料（補回下市股票的營收與產業、成交量不再提前反映分割、沒有成交的日子不能買賣），<b>成績比之前顯示的低</b>，以現在這張表為準。</li></ul></div>
      <div class="table-wrap"><table><thead><tr><th class="nosort l" rowspan="2">策略</th>${LT_PER.map((p) => `<th class="nosort" colspan="2">${LT_NAME[p]}<br><span class="muted">${span(p)}</span></th>`).join("")}<th class="nosort" colspan="2">全部，加計滑價<br><span class="muted">買賣各 ${slip}</span></th></tr>
        <tr>${'<th class="nosort">總報酬</th><th class="nosort">最大回撤</th>'.repeat(4)}</tr></thead><tbody>${RW.filter(([k]) => A[k]).map(row).join("")}</tbody></table></div>
      <p class="hint">「分五天換股」是把資金分成五份，各用一個換股日，成績比較不會只靠剛好選到好日子。滑價是實際成交價比開盤價差的部分，買賣越頻繁影響越大：網頁推薦規則每年買賣總額約是資金的 ${fmt(A.base_split.traded, 0)} 倍，領漲股突破約 ${fmt(A.bk_day.traded, 0)} 倍。${A.bi_split ? `<br>
        「每兩週」是規則相同、隔週才檢查一次，中間那週不買也不賣，每年買賣總額約 ${fmt(A.bi_fri.traded, 0)} 倍。<b>「實際排程」是你在「我的持股」選每兩週時真正照著做的那一種</b>；錯開一週只是換個起點，規則完全相同，兩者的差距就是運氣成分。「十種排法」是五種換股日 × 兩種換股週。` : ""}</p>
      <h4 class="bt-h">📈 投入 100 萬的變化 <small class="muted">單位：萬元，未計滑價；縱軸每格是相同的倍數，不是相同的金額</small></h4>
      <div id="lt-legend" class="lt-legend"></div>
      <div id="lt-curve" class="bt-curve"></div>
      <h4 class="bt-h">📅 每年報酬</h4>
      <div class="table-wrap"><table><thead><tr><th class="nosort l">策略</th>${LT.years.map((y) => `<th class="nosort">${y.y}${ym(A.from) === `${y.y}/01` || y.y > +A.from.slice(0, 4) ? "" : `<br><span class="muted">${+A.from.slice(5, 7)} 月起</span>`}</th>`).join("")}</tr></thead>
        <tbody>${[...ltLine, ...(A.bi_alt ? [["base_fri", "", "網頁推薦規則"], ["bi_fri", "", "網頁推薦規則"]] : [])].map(([k, , t]) => `<tr><td class="l">${t}${{ base_split: "（分五天換股）", base_fri: "（每週五換股）", bi_fri: "（每兩週五換股，實際排程）", bk_day: "（每天檢查）" }[k] || ""}</td>${LT.years.map((y) => `<td>${pct(y[k], 0)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
      <h4 class="bt-h">🎲 換股日差幾天，成績差多少 <small class="muted">規則相同，只移動每週的換股日；差距越大，代表成績裡的運氣成分越多</small></h4>
      <div class="table-wrap"><table><thead><tr><th class="nosort l">策略</th><th class="nosort l">期間</th><th class="nosort">每週最後交易日</th>${[1, 2, 3, 4].map((n) => `<th class="nosort">早 ${n} 天</th>`).join("")}<th class="nosort">同期 0050</th></tr></thead>
        <tbody>${shiftRow("new", "rec", "網頁推薦規則")}${shiftRow("seen", "rec", "網頁推薦規則")}${P.new.shift.bi ? shiftRow("new", "bi", "每兩週（實際排程）") + shiftRow("seen", "bi", "每兩週（實際排程）") + shiftRow("new", "bi_alt", "每兩週（錯開一週）") + shiftRow("seen", "bi_alt", "每兩週（錯開一週）") : ""}${shiftRow("new", "bk", "領漲股突破")}${shiftRow("seen", "bk", "領漲股突破")}</tbody></table></div>
      <p class="hint">算法：${fmt(LT.stocks, 0)} 檔普通股，含 ${LT.gone} 檔後來下市的公司；族群只用官方產業分類，不含 config/concepts.json（那份清單是現在整理的，回測會偏高），所以和網頁實際推薦的名單不完全相同。
        收盤後選股、隔日開盤買賣，已扣手續費與證交稅，開盤漲停視為買不到，0050 跌破 200 日均線時最多持有 5 檔，股利再投入。買進時每檔投入總資金的 1/10，之後放著不調整。沒有納入 EPS、新聞與處置股限制。</p>`;
  }
  let ltChart = null;
  function drawLong() {
    const box = $("#lt-curve");
    if (!LT || !box || !box.clientWidth || !window.LightweightCharts) return;
    if (ltChart) { ltChart.remove(); ltChart = null; }
    const cv = LT.curve, last = cv.dates.length - 1;
    ltChart = LightweightCharts.createChart(box, {
      height: 260, layout: { background: { color: "transparent" }, textColor: "#8b98a5" },
      grid: { vertLines: { color: "#1e2731" }, horzLines: { color: "#1e2731" } },
      rightPriceScale: { borderColor: "#2a3540", mode: LightweightCharts.PriceScaleMode.Logarithmic },
      timeScale: { borderColor: "#2a3540" }, localization: { priceFormatter: (p) => p.toFixed(0) },
    });
    ltLine.forEach(([k, color, title]) => ltChart.addLineSeries({ color, lineWidth: 2, title, priceLineVisible: false })
      .setData(cv.dates.map((d, i) => ({ time: d, value: cv[k][i] * 100 }))));
    const legend = (i) => {
      $("#lt-legend").innerHTML = `<span class="muted">${cv.dates[i]}</span>` + ltLine.map(([k, color, t]) => `<span><i style="background:${color}"></i>${t} <b>${fmt(cv[k][i] * 100, 0)}</b> 萬</span>`).join("");
    };
    const at = Object.fromEntries(cv.dates.map((d, i) => [d, i]));
    ltChart.subscribeCrosshairMove((e) => {
      const t = e.time && (typeof e.time === "string" ? e.time : `${e.time.year}-${String(e.time.month).padStart(2, "0")}-${String(e.time.day).padStart(2, "0")}`);
      legend(t in at ? at[t] : last);
    });
    legend(last);
    ltChart.timeScale().fitContent();
  }

  let btRendered = false, btRedraw = null;
  function showLong(el, more) {
    el.innerHTML = `${longSimple()}<details class="bt-old" id="lt-more"${LT ? "" : " open"}><summary>看更多：每年報酬、曲線圖、其他做法的比較</summary>${more}</details>`;
    btRedraw = drawLong;   // 圖表要展開後才量得到寬度
    $("#lt-more").addEventListener("toggle", drawLong);
  }
  function renderBacktest() {
    if (btRendered) return;   // 回測固定用預設值，參數調整時不需重畫
    btRendered = true;
    const bt = D.backtest;
    const el = $("#backtest");
    if (!bt || !bt.periods) {
      showLong(el, longHtml());
      return;
    }
    const PN = { oos: "較早期間", is: "近一年（主要用來訂規則）" };
    const pp = ["oos", "is"].filter((k) => bt.periods[k] && bt.periods[k].days);
    const head = pp.map((k) => `<th class="nosort" colspan="4">${PN[k]}<br><span class="muted">${bt.periods[k].from} ~ ${bt.periods[k].to}</span></th>`).join("");
    const sub = pp.map(() => '<th class="nosort">平均</th><th class="nosort">勝率</th><th class="nosort">超額</th><th class="nosort">持有</th>').join("");
    const rowsDef = [["5", "持有 5 日"], ["10", "持有 10 日"], ["hold20", null], ["sunset", null], ["w_sunset_close", null], ["trend", null]];
    const trRows = rowsDef.map(([k, lbl]) => {
      const any = pp.map((q) => bt.periods[q].summary[k]).find((x) => x && x.trades);
      if (!any) return "";
      const cells = pp.map((q) => {
        const x = bt.periods[q].summary[k];
        if (!x || !x.trades) return "<td colspan=4>–</td>";
        const exc = isNum(x.excess) ? x.excess : isNum(x.bench_avg) ? x.avg + bt.cost - x.bench_avg : null;
        return `<td>${pct(x.avg)}</td><td>${fmt(x.win_rate, 1)}%</td><td>${pct(exc)}</td><td>${isNum(x.avg_hold) ? fmt(x.avg_hold, 1) : k}</td>`;
      }).join("");
      return `<tr><td class="l">${esc(lbl || any.label)}${k === "trend" ? ' <span class="tag ok">建議</span>' : ""}</td>${cells}</tr>`;
    }).join("");

    const AN = [["official", "每週選股＋續抱，<b>只用官方產業分類</b>（較可信）"], ["hold", "每週選股＋續抱，含概念股族群（偏高）"], ["weekly", "每週全部換新，含概念股族群（偏高）"],
      ["etf", "0050 買進持有"], ["ew", "全市場流動股等權重"]];
    const ap = ["oos", "is"].filter((k) => bt.accounts && bt.accounts[k]);
    const accHead = ap.map((k) => `<th class="nosort" colspan="3">${PN[k]}<br><span class="muted">${bt.accounts[k].from} ~ ${bt.accounts[k].to}</span></th>`).join("");
    const accSub = ap.map(() => '<th class="nosort">總報酬</th><th class="nosort">最大回撤</th><th class="nosort">換手</th>').join("");
    const accRows = AN.map(([k, lbl]) => `<tr><td class="l">${lbl}</td>` +
      ap.map((q) => {
        const m = bt.accounts[q][k];
        return m ? `<td>${pct(m.total, 1)}</td><td>${pct(m.mdd, 1)}</td><td>${isNum(m.turnover) ? m.turnover + "%" : "–"}</td>` : "<td colspan=3>–</td>";
      }).join("") + "</tr>").join("");

    // 概念股族群是事後整理的，用官方產業分類的成績對照可能的高估幅度
    const both = ap.length === 2 && ap.every((k) => bt.accounts[k].official && bt.accounts[k].etf);
    const rng = (k) => ap.map((q) => pct(bt.accounts[q][k].total, 0)).join("／");
    const biasHtml = both ? `<p class="hint">含概念股族群的報酬是 ${rng("hold")}，只用官方產業分類是 ${rng("official")}，同期 0050 是 ${rng("etf")}。
        概念股清單是現在才整理的，拿來回測過去等於提早知道哪些題材會紅，所以會偏高；是否真的有用，要看「📒 實盤追蹤」累積的結果。</p>` : "";

    const live = bt.accounts && bt.accounts.is;
    let holdHtml = "";
    if (live && live.holdings) {
      const nm = (c) => (byCode[c] ? `<a href="#" class="open" data-code="${c}" style="color:inherit"><b>${c}</b> ${esc(byCode[c].name)}</a>` : c);
      const hr = live.holdings.map((x) => `<tr><td class="l">${nm(x.code)}</td><td>${x.entry}</td><td>${fmt(x.entry_px)}</td><td>${fmt(x.close)}</td>
        <td>${pct(x.ret)}</td><td>${x.hold_ok ? '<span class="tag ok">續抱</span>' : '<span class="tag bad">週五確認後出場</span>'}</td></tr>`).join("");
      const nx = live.next;
      holdHtml = `<h4 class="bt-h">📋 模擬帳戶目前持股 <small class="muted">照「每週選股＋續抱」規則操作到 ${live.holdings_asof} 的結果；上次換股決定日 ${live.last_rebalance}（週五收盤後），隔個交易日開盤買賣</small></h4>
        <div class="table-wrap"><table><thead><tr><th class="nosort l">股票</th><th class="nosort">買進日</th><th class="nosort">買進價(開盤)</th>
          <th class="nosort">最新收盤</th><th class="nosort">未實現報酬(含息)</th><th class="nosort">狀態</th></tr></thead><tbody>${hr || '<tr><td colspan="6" class="muted">目前空手</td></tr>'}</tbody></table></div>
        ${nx ? `<p>下次換股（${nx.date} 收盤決定${nx.bear ? "，大盤空頭：持股上限 " + nx.target + " 檔" : ""}）：買進 ${nx.buy.map(nm).join("、") || "無"}；賣出 ${nx.sell.map(nm).join("、") || "無"}
          ${nx.backup && nx.backup.length && nx.buy.length ? `<br><span class="muted">開盤漲停買不到時依序遞補：${nx.backup.map(nm).join("、")}</span>` : ""}</p>` : ""}
        <p class="hint">怎麼用：每週五收盤後看這張表。「續抱」的繼續拿；顯示「出場」的（跌破季線）下週一開盤賣掉；
          空出來的位置，用當天「族群帶動推薦」排名最前面、還沒持有的股票補滿 ${bt.port_n} 檔，每檔用總資金的 1/${bt.port_n}（不足 ${bt.port_n} 檔時其餘放現金）。
          <b>0050 跌破 200 日均線時上限改為 5 檔</b>：續抱的不用賣，但持股已有 5 檔就不買新的。開盤就漲停的買不到，改買排名下一檔。平日不用動作。</p>`;
    }

    showLong(el, `${longHtml()}
      ${holdHtml}
      <details class="bt-old"><summary>近 3 年回測細節：概念股族群的影響、不同出場方式的比較</summary>
      <p class="hint">兩段期間都參與過規則的挑選，股票也不含已下市的公司，成績偏樂觀，請以上面的長期檢驗為準。</p>
      ${biasHtml}
      <h4 class="bt-h">💼 模擬帳戶 <small class="muted">每週最後一個交易日收盤後選股，隔日開盤買進，買進時每檔投入 1/10 資金、之後不調整，扣實際換股成本；已計入開盤漲停買不到與大盤濾網</small></h4>
      <div class="table-wrap"><table><thead><tr><th class="nosort l" rowspan="2">策略</th>${accHead}</tr><tr>${accSub}</tr></thead><tbody>${accRows}</tbody></table></div>
      <h4 class="bt-h">🧾 單筆交易與出場方式 <small class="muted">平均已扣成本；超額為相對同期全市場（未扣成本）；持有為平均交易日數</small></h4>
      <div class="table-wrap"><table><thead><tr><th class="nosort l" rowspan="2">出場方式</th>${head}</tr><tr>${sub}</tr></thead><tbody>${trRows}</tbody></table></div>
      <p class="hint">怎麼看：這張表的選股含概念股族群，數字同樣偏高。${both ? `「續抱」每筆的超額報酬是 ${ap.map((q) => pct(bt.periods[q].summary.trend.excess, 1)).join("／")}，
        只用官方產業分類時是 ${ap.map((q) => pct(bt.periods[q].official.trend.excess, 1)).join("／")}：比一般流動股好一點，但不足以贏過 0050。` : ""}
        <b>每週全部換股</b>的成本（每次來回 ${bt.cost}%）會吃掉大部分獲利，所以採用續抱。
        大盤濾網（0050 跌破 200 日線時上限 5 檔）能降低較早期間的回撤，但它是看過結果才選的，未必會重現。</p>
      <p class="hint">${esc(bt.note)} 尚未出場的部位以最後收盤價計算。上方調整的參數不會改變回測結果（回測固定用預設值，每次 update.bat 時重算）。</p></details>`);
  }

  // ---------------- 大盤趨勢 ----------------
  const coreName = (w) => `${fmt((1 - w) * 100, 0)}% 0050＋${fmt(w * 100, 0)}% 正2`;
  function renderMarket() {
    const mk = D.market;
    const el = $("#market");
    if (!mk) { el.remove(); return; }
    const mt = D.markettest, R = mt && mt.rows;
    const mtRow = (k, lbl) => `<tr><td class="l">${lbl}</td><td>${pct(R[k].all.cagr, 1)}</td><td>${pct(R[k].all.mdd, 0)}</td><td>${R[k].trades || "–"}</td>${mt.periods.map((p) => `<td>${pct(R[k][p.key].cagr, 1)}</td>`).join("")}</tr>`;
    const yrs = mt ? Math.round((new Date(mt.to) - new Date(mt.from)) / 31557600000) : 0;
    const longTest = mt ? `<details class="bt-old"><summary>${yrs} 年長期檢驗：跌破 200 日線就空手，真的有用嗎？</summary>
      <div class="table-wrap"><table><thead><tr><th class="nosort l">做法</th><th class="nosort">年化報酬</th><th class="nosort">最大回撤</th><th class="nosort">買賣次數</th>${mt.periods.map((p) => `<th class="nosort">${p.name}<br><span class="muted">${ym(p.from)}～${ym(p.to)}</span></th>`).join("")}</tr></thead>
        <tbody>${mtRow("hold", "一直持有")}${mtRow("day", "跌破 200 日線空手，每天檢查")}${mtRow("month", "跌破 200 日線空手，每月檢查一次")}${mtRow("lev", "正2 一直持有")}${mtRow("lev_day", "正2，跌破 200 日線空手，每天檢查")}${R.core ? mtRow("core", `${coreName(mt.core_w)}，跌破時正2 換回 0050，每月檢查`) : ""}</tbody></table></div>
      <p class="hint"><b>怎麼看</b>：空手規則的作用是少跌，不是多賺。兩次大崩盤時幫助很大，但長期多頭時會因為反覆進出而少賺很多。
        能承受資產腰斬、又不會中途賣掉的人，一直持有就好；怕撐不住的人，每月檢查一次就夠，不必每天進出。<b>正2 一直持有曾經跌掉九成。</b><br>
        用證交所大盤指數計算（${ym(mt.from)}～${ym(mt.to)}；2003 年起含息，之前不含），不是 0050 的實際價格。收盤判斷、隔天收盤買賣，已扣 ETF 交易成本，空手期間不計利息。
        每月檢查是不同檢查日的平均。00631L 在 2014 年才上市，這張表的正2 是用大盤每日漲跌 × 2、扣每年 2.5% 費用估算。各期間欄位是年化報酬。</p></details>` : "";
    el.innerHTML = `<h3>🧭 大盤趨勢（核心部位進出參考） <small>以 0050 判斷；資料日 ${mk.date}</small></h3>
      <div class="mk-grid">
        <div class="mk-main ${mk.above ? "bull" : "bear"}">
          <div class="big">${mk.above ? "▲ 站上 200 日均線" : "▼ 跌破 200 日均線"}</div>
          <div>0050 收盤 <b>${fmt(mk.close)}</b>　200 日均線 <b>${fmt(mk.ma200)}</b>（${mk.ma200_up ? "上升中" : "下彎"}）　乖離 ${pct(mk.dist)}</div>
          <div class="muted">自 ${mk.since} 起${mk.above ? "站上" : "跌破"}，已 ${mk.since_days} 個交易日</div>
        </div>
        <div>
          <div>日 ${sunCell(mk.tf.d, "d")}　週 ${sunCell(mk.tf.w, "w")}　月 ${sunCell(mk.tf.m, "m")}</div>
          <div>近 20 日：0050 ${pct(mk.ret20.etf, 1)}　正2 ${pct(mk.ret20.lev, 1)}</div>
          ${mk.ytd && isNum(mk.ytd.etf) ? `<div>今年以來：0050 ${pct(mk.ytd.etf, 1)}　正2 ${pct(mk.ytd.lev, 1)}</div>` : ""}
        </div>
        <div class="muted">
          ${mt ? `<div>跌破 200 日線就空手（${yrs} 年檢驗）</div>
          <div>最大回撤 ${pct(R.hold.all.mdd, 0)} → ${pct(R.day.all.mdd, 0)}</div>
          <div>年化報酬 ${pct(R.hold.all.cagr, 1)} → ${pct(R.day.all.cagr, 1)}</div>` : ""}
        </div>
      </div>
      <p class="hint">${mk.above
        ? "0050 站上 200 日均線：長期趨勢偏多，核心部位（0050／正2）可續抱。"
        : "0050 跌破 200 日均線：長期趨勢轉弱，不要新買正2；個股推薦也應降低部位。"}
        有搭配正2 的話，每月最後一個交易日檢查一次，跌破就換回 0050，要換幾股看「💼 我的持股」的 0050／正2 試算。<br>
        正2 是 00631L 的實際收盤價（已還原分割）。它主要持有大盤期貨，台積電獨強時會跟不上 0050 的兩倍；盤整與空頭時耗損會加快，請自行評估能否承受資產腰斬。</p>${longTest}`;
  }

  // ---------------- 篩選頁 ----------------
  const SUN_OPTS = [["", "不限"], ["bull", "☀ 多方"], ["bear", "🌙 空方"], ["fresh_bull", "☀ 剛翻日出(3根內)"], ["fresh_bear", "🌙 剛翻日落(3根內)"], ["stamina", "☀ 日出且續航確認"]];
  $$('select[data-f^="sun_"]').forEach((sel) => (sel.innerHTML = SUN_OPTS.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")));
  $('[data-f="group"]').innerHTML += [...G].sort((a, b) => a.id.localeCompare(b.id, "zh-Hant"))
    .map((g) => `<option value="${esc(g.id)}">${g.type === "概念" ? "★" : ""}${esc(g.name)}（${g.n}）</option>`).join("");

  function readFilters() {
    const f = {};
    $$("[data-f]").forEach((el) => {
      const k = el.dataset.f;
      if (el.type === "checkbox") f[k] = el.checked;
      else if (el.type === "number") f[k] = el.value === "" ? null : Number(el.value);
      else f[k] = el.value.trim();
    });
    return f;
  }
  function sunMatch(tf, mode) {
    if (!mode) return true;
    if (!tf) return false;
    if (mode === "bull") return tf.state === 1;
    if (mode === "bear") return tf.state === -1;
    if (mode === "fresh_bull") return tf.state === 1 && tf.since !== null && tf.since <= 2;
    if (mode === "fresh_bear") return tf.state === -1 && tf.since !== null && tf.since <= 2;
    if (mode === "stamina") return tf.state === 1 && tf.stamina === "確認";
    return true;
  }
  const ge = (x, m) => m === null || (isNum(x) && x >= m);
  const le = (x, m) => m === null || (isNum(x) && x <= m);
  function applyFilters(f) {
    const q = f.q.toLowerCase();
    return S.filter((s) => {
      const d = T(s, "d") || {};
      if (q && !(s.code.includes(q) || s.name.toLowerCase().includes(q))) return false;
      if (f.market && s.market !== f.market) return false;
      if (f.group && !s.groups.includes(f.group)) return false;
      if (!ge(s.close, f.price_min) || !le(s.close, f.price_max)) return false;
      if (!ge(s.avgvol20, f.vol_min) || !ge(s.ret3, f.ret3_min) || !le(s.ret3, f.ret3_max)) return false;
      if (!ge(s.rev_yoy, f.rev_yoy_min) || !ge(s.rev_yoy_streak, f.rev_streak_min)) return false;
      if (!le(s.pe, f.pe_max) || !ge(s.yield, f.yield_min) || !le(s.pb, f.pb_max) || !ge(s.gm, f.gm_min)) return false;
      if (f.eps_pos && !((s.eps ?? -1) > 0)) return false;
      if (!sunMatch(T(s, "d"), f.sun_d) || !sunMatch(T(s, "w"), f.sun_w) || !sunMatch(T(s, "m"), f.sun_m)) return false;
      if (f.resonance && !["d", "w", "m"].every((k) => (T(s, k) || {}).state === 1)) return false;
      if (!ge(d.rsi, f.rsi_min) || !le(d.rsi, f.rsi_max)) return false;
      if (f.macd === "golden" && d.cross !== "黃金交叉") return false;
      if (f.macd === "turn" && !(isNum(d.hist) && isNum(d.hist_prev) && ((d.hist_prev <= 0 && d.hist > 0) || (d.hist < 0 && d.hist > d.hist_prev)))) return false;
      if (f.macd === "above0" && !(d.dif > 0)) return false;
      if (f.macd === "hist_pos" && !(d.hist > 0)) return false;
      if (f.kd) {
        const kx = d.k, dx = d.d;
        if (!isNum(kx) || !isNum(dx)) return false;
        if (f.kd === "golden" && d.kd_cross !== "黃金交叉") return false;
        if (f.kd === "low_golden" && !(d.kd_cross === "黃金交叉" && kx < 30)) return false;
        if (f.kd === "k_gt_d" && !(kx > dx)) return false;
        if (f.kd === "low" && !(kx < 20)) return false;
        if (f.kd === "high" && !(kx > 80)) return false;
      }
      if (f.boll === "near_mid" && !(isNum(d.pctb) && d.pctb >= 0.4 && d.pctb <= 0.6)) return false;
      if (f.boll && f.boll !== "near_mid" && d.bpos !== f.boll) return false;
      if (f.above_ma20 && !(s.close > s.ma20)) return false;
      if (f.above_ma60 && !(s.close > s.ma60)) return false;
      if (f.inst_buy && !((s.i3_amt ?? 0) > 0)) return false;
      if (!ge(s.f_streak, f.f_streak_min) || !ge(s.t_streak, f.t_streak_min) || !ge(s.t3, f.t3_min)) return false;
      if (!ge(s.news_score ?? 0, f.news_min)) return false;
      if (f.has_news && !s.news_count) return false;
      return true;
    });
  }

  const stockCols = () => [
    { k: "code", t: "股票", l: 1, v: (s) => s.code, r: stockLink },
    { k: "ind", t: "產業", l: 1, v: (s) => s.industry, r: (s) => `<span class="muted">${esc(s.industry)}</span>` },
    { k: "close", t: "收盤", v: (s) => s.close, r: (s) => fmt(s.close) },
    { k: "chg", t: "漲跌%", v: (s) => s.chg, r: (s) => pct(s.chg) },
    { k: "ret3", t: "3日%", v: (s) => s.ret3, r: (s) => pct(s.ret3) },
    { k: "vol", t: "量(張)", v: (s) => s.vol, r: (s) => fmt(s.vol, 0) },
    { k: "d", t: "日", v: (s) => (T(s, "d") || {}).state, r: (s) => sunCell(T(s, "d"), "d") },
    { k: "w", t: "週", v: (s) => (T(s, "w") || {}).state, r: (s) => sunCell(T(s, "w"), "w") },
    { k: "m", t: "月", v: (s) => (T(s, "m") || {}).state, r: (s) => sunCell(T(s, "m"), "m") },
    { k: "hold", t: "續抱", tip: holdTip, v: (s) => (holdOk(s) ? 1 : 0), r: holdCell },
    { k: "rsi", t: "RSI", v: (s) => (T(s, "d") || {}).rsi, r: (s) => fmt((T(s, "d") || {}).rsi, 0) },
    { k: "kd", t: "K/D", tip: "KD(9,3,3) 日線", v: (s) => (T(s, "d") || {}).k, r: (s) => kdTxt(T(s, "d")) },
    { k: "hist", t: "MACD柱", v: (s) => (T(s, "d") || {}).hist, r: (s) => sgn((T(s, "d") || {}).hist, 2) },
    { k: "pctb", t: "布林%b", v: (s) => (T(s, "d") || {}).pctb, r: (s) => fmt((T(s, "d") || {}).pctb, 2) },
    { k: "i3", t: "法人3日(張)", v: (s) => s.i3, r: (s) => sgn(s.i3) },
    { k: "t_streak", t: "投信連買", v: (s) => s.t_streak, r: (s) => sgn(s.t_streak) },
    { k: "rev_yoy", t: "營收年增", v: (s) => s.rev_yoy, r: (s) => pct(s.rev_yoy, 1) },
    { k: "pe", t: "本益比", v: (s) => s.pe, r: (s) => fmt(s.pe, 1) },
    { k: "eps", t: "EPS", v: (s) => s.eps, r: (s) => fmt(s.eps) },
    { k: "news", t: "新聞", v: (s) => s.news_score, r: (s) => (s.news_count ? `${sgn(s.news_score)}<span class="muted">/${s.news_count}則</span>` : "–") },
  ];

  let screenPage = 0;
  const PAGE = 100;
  function renderScreen(resetPage = true) {
    if (resetPage) screenPage = 0;
    const rows = applyFilters(readFilters());
    $("#screen-count").textContent = `符合 ${rows.length} 檔（共 ${S.length} 檔）`;
    const el = $("#t-screen");
    renderTable(el, stockCols(), rows, { sortKey: "ret3", page: screenPage, pageSize: PAGE, rerender: () => renderScreen(false) });
    const pages = Math.ceil(rows.length / PAGE);
    $("#screen-pager").innerHTML = pages > 1 ? Array.from({ length: pages }, (_, i) => `<button class="${i === screenPage ? "cur" : ""}" data-p="${i}">${i + 1}</button>`).join("") : "";
    $$("#screen-pager button").forEach((b) => b.addEventListener("click", () => { screenPage = +b.dataset.p; renderScreen(false); }));
  }

  function renderWatch() {
    const rows = watch.map((c) => byCode[c]).filter(Boolean);
    renderTable($("#t-watch"), stockCols(), rows, { sortKey: "ret3", rerender: renderWatch });
  }

  // ---------------- 個股詳情 ----------------
  let chart = null;
  const klineCache = {};
  window.__kline = (code, rows) => { klineCache[code] = rows; };
  function loadKline(code) {
    return new Promise((resolve, reject) => {
      if (klineCache[code]) return resolve(klineCache[code]);
      const sc = document.createElement("script");
      sc.src = `data/out/kline/${code}.js`;
      sc.onload = () => (klineCache[code] ? resolve(klineCache[code]) : reject());
      sc.onerror = reject;
      document.body.appendChild(sc);
    });
  }

  // 分 K：向本機小服務（fetcher/minute.py）要資料
  const MIN_URL = "http://127.0.0.1:18917/min";
  let minTimer = null, viewSeq = 0;   // viewSeq：換股票、換週期、關視窗後，舊的回應就不再畫
  const minStop = () => { clearInterval(minTimer); minTimer = null; viewSeq++; };
  const minTime = (t) => new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ");
  const MIN_SPAN = { 1: "5 個交易日", 5: "1 個月", 15: "60 個交易日", 30: "60 個交易日", 60: "半年" };
  const isMin = (tf) => tf in MIN_SPAN;
  // 逐日對齊官方日 K：①還原權息 ②Yahoo 會漏掉過去日子 13:30 的收盤撮合，用官方收盤價補上
  function alignDaily(rows, daily, iv) {
    const official = Object.fromEntries(daily.map((r) => [r[0], r])), days = {}, out = [];
    rows.forEach((r) => { const d = minTime(r[0]).slice(0, 10); (days[d] = days[d] || []).push(r.slice()); });
    for (const ds in days) {
      const b = days[ds], o = official[ds], end = Date.parse(`${ds}T13:30:00Z`) / 1000, slot = iv === 1 ? end : end - (iv === 60 ? 30 : iv) * 60;
      // 13:30 那筆併進當天最後一根（1 分 K 維持獨立一根）
      let z = b[b.length - 1];
      if (iv > 1 && b.length > 1 && z[0] >= end) {
        b.pop();
        const y = b[b.length - 1];
        if (y[0] < slot) { z[0] = slot; b.push(z); } else { y[2] = Math.max(y[2], z[2]); y[3] = Math.min(y[3], z[3]); y[4] = z[4]; y[5] += z[5]; }
      }
      if (o) {
        // 開、高、低三個比例取中間值，其中一個有誤也不受影響
        const q = [o[1] / b[0][1], o[2] / Math.max(...b.map((r) => r[2])), o[3] / Math.min(...b.map((r) => r[3]))].sort((x, y) => x - y)[1];
        if (Math.abs(q - 1) > 1e-4) b.forEach((r) => { for (let i = 1; i < 5; i++) r[i] = Math.round(r[i] * q * 100) / 100; });
        z = b[b.length - 1];
        if (z[0] < slot) b.push([slot, o[4], o[4], o[4], o[4], 0]);
        else { z[4] = o[4]; z[2] = Math.max(z[2], o[4]); z[3] = Math.min(z[3], o[4]); }
      }
      out.push(...b);
    }
    return out;
  }
  window.__alignDaily = alignDaily;   // 測試用
  const inSession = () => {
    const t = new Date(Date.now() + 288e5), min = t.getUTCHours() * 60 + t.getUTCMinutes();
    return t.getUTCDay() % 6 > 0 && min >= 540 && min <= 835;   // 平日 09:00～13:55
  };
  function openMinute(s, daily, tf) {
    const seq = viewSeq, iv = +tf;
    const msg = (t) => { if (chart) { chart.remove(); chart = null; } $("#chart").innerHTML = `<div class="empty">${t}</div>`; };
    const load = async (first) => {
      const res = await fetch(`${MIN_URL}?code=${s.code}&m=${s.market === "上櫃" ? "TWO" : "TW"}&iv=${iv}`).catch(() => null);
      const js = res && res.ok ? await res.json().catch(() => null) : null;
      if (seq !== viewSeq) return;
      if (js && js.rows.length) return drawChart(alignDaily(js.rows, daily, iv), tf, chart && !first);
      if (!first && chart) return;   // 自動更新失敗就保留原圖，下一分鐘再試
      msg(!res ? `分 K 的背景服務沒有執行。請先執行 <b>open.bat</b>，再按一次「${iv}分」。`
        : js ? `最近 ${MIN_SPAN[iv]}沒有 ${iv} 分 K 資料。` : `暫時抓不到 ${iv} 分 K，請稍後再按一次「${iv}分」。`);
    };
    msg(`載入 ${iv} 分 K…`);
    load(true);
    minTimer = setInterval(() => { if (inSession() && !document.hidden) load(false); }, 60000);
  }

  function lightsTable(s) {
    const row = (k, label) => {
      const t = T(s, k);
      if (!t) return `<tr><th>${label}</th><td colspan="5" class="muted">無資料</td></tr>`;
      const ins = (n) => t.insufficient && t.insufficient.includes(n);
      const rsiC = ins("rsi") ? '<span class="muted">資料不足</span>'
        : `<span class="${t.rsi > 70 ? "up" : t.rsi < 30 ? "down" : ""}">${fmt(t.rsi, 1)}${t.rsi > 70 ? " 超買" : t.rsi < 30 ? " 超賣" : ""}</span>`;
      const macdC = ins("macd") ? '<span class="muted">資料不足</span>'
        : `${sgn(t.hist, 2)} ${t.hist > t.hist_prev ? "↑" : "↓"}${t.cross ? ` <span class="tag ${t.cross === "黃金交叉" ? "tech" : ""}">${t.cross}</span>` : ""}`;
      const kdC = ins("kd") || !isNum(t.k) ? '<span class="muted">資料不足</span>'
        : `<span class="${t.k > 80 ? "up" : t.k < 20 ? "down" : ""}">${fmt(t.k, 0)} / ${fmt(t.d, 0)}${t.k > 80 ? " 超買" : t.k < 20 ? " 超賣" : ""}</span>`
          + (t.kd_cross ? ` <span class="tag ${t.kd_cross === "黃金交叉" ? "tech" : ""}">${t.kd_cross}</span>` : "");
      const bbC = ins("boll") ? '<span class="muted">資料不足</span>' : `${t.bpos || "–"} <span class="muted">%b ${fmt(t.pctb, 2)}</span>`;
      const st = t.sig_date ? `<div class="muted" style="font-size:12px">${t.sig_type === 1 ? "翻日出" : "翻日落"} ${t.sig_date}（${t.since} 根前）${t.stamina ? "·續航" + t.stamina : ""}</div>` : "";
      return `<tr><th>${label}${k !== "d" && D.meta.provisional[k] ? '<span class="badge warn">暫定</span>' : ""}</th><td>${sunCell(t, k)}${st}</td><td>${rsiC}</td><td>${kdC}</td><td>${macdC}</td><td>${bbC}</td></tr>`;
    };
    return `<table class="lights"><thead><tr><th class="nosort">週期</th><th class="nosort">日出日落</th><th class="nosort">RSI(14)</th><th class="nosort">KD(9,3,3)</th><th class="nosort">MACD柱(12,26,9)</th><th class="nosort">布林(20,2)</th></tr></thead>
      <tbody>${row("d", "日")}${row("w", "週")}${row("m", "月")}</tbody></table>`;
  }

  const maTxt = (label, ma, up, close) =>
    isNum(ma) ? `${label} ${fmt(ma)}${up ? "↑" : "↓"}（${close > ma ? "站上" : "跌破"}）` : `${label} 資料不足`;
  const streakTxt = (n) => (n >= 14 ? "14+" : n); // 只抓 14 個月營收

  function openDetail(code) {
    const s = byCode[code];
    if (!s) return;
    const starred = watch.includes(code);
    const kv = (pairs) => `<div class="kv">${pairs.map(([k, v]) => `<span>${k}</span><span>${v}</span>`).join("")}</div>`;
    const news = (s.news || []).map((n) =>
      `<li>${n.s > 0 ? '<span class="up">▲</span>' : n.s < 0 ? '<span class="down">▼</span>' : "・"} <a href="${esc(n.url)}" target="_blank">${esc(n.t)}</a> <span class="muted">${new Date(n.ts * 1000).toLocaleString("zh-TW", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}</span></li>`).join("");
    $("#detail").innerHTML = `
      <div class="d-head"><span class="nm">${s.code} ${esc(s.name)}</span>
        <span class="muted">${s.market}·${esc(s.industry)}</span>
        <span class="px ${s.chg > 0 ? "up" : s.chg < 0 ? "down" : ""}">${fmt(s.close)}</span> ${pct(s.chg)}
        <button class="star" id="star">${starred ? "★ 已加入自選" : "☆ 加入自選"}</button></div>
      <div>${s.groups.map((g) => `<span class="tag ${g.startsWith("概念") ? "hot" : ""}">${esc(gname(g))}</span>`).join("")}</div>
      <div class="panel" style="margin-top:10px">${lightsTable(s)}
        <p class="hint">${maTxt("月線(20MA)", s.ma20, s.ma20_up, s.close)}　${maTxt("季線(60MA)", s.ma60, s.ma60_up, s.close)}　* 週/月 K 尚未收完為暫定狀態</p></div>
      <div class="tf-switch">K 線：${Object.keys(MIN_SPAN).map((k) => `<button data-tf="${k}">${k}分</button>`).join("")}<button data-tf="d" class="on">日</button><button data-tf="w">週</button><button data-tf="m">月</button>
        <span class="muted" id="tf-hint" style="margin-left:8px"></span></div>
      <div id="chart"></div>
      <div class="d-grid" style="margin-top:12px">
        <div class="panel"><h3>📊 基本面</h3>${kv([
          ["月營收年增", pct(s.rev_yoy, 1)], ["月營收月增", pct(s.rev_mom, 1)],
          ["連續年增", isNum(s.rev_yoy_streak) ? streakTxt(s.rev_yoy_streak) + " 個月" : "–"], ["營收月份", s.rev_month || "–"],
          ["佔近一年最高營收", isNum(s.rev_hi) ? fmt(s.rev_hi, 0) + "%" : "–"],
          ["本益比", fmt(s.pe, 1)], ["殖利率", isNum(s.yield) ? fmt(s.yield) + "%" : "–"],
          ["股價淨值比", fmt(s.pb)], [`EPS ${s.eps_q || ""}`, fmt(s.eps)],
          ["毛利率", isNum(s.gm) ? fmt(s.gm) + "%" : "–"], ["營益率", isNum(s.opm) ? fmt(s.opm) + "%" : "–"]])}</div>
        <div class="panel"><h3>💰 籌碼面（張）</h3>${kv([
          ["外資 今日", sgn(s.f1)], ["外資 3日", sgn(s.f3)], ["投信 今日", sgn(s.t1)], ["投信 3日", sgn(s.t3)],
          ["自營 今日", sgn(s.d1)], ["自營 3日", sgn(s.d3)], ["外資連買", sgn(s.f_streak) + " 日"], ["投信連買", sgn(s.t_streak) + " 日"],
          ["法人3日金額", isNum(s.i3_amt) ? sgn(s.i3_amt, 2) + " 億" : "–"], ["20日均量", fmt(s.avgvol20, 0)]])}</div>
        <div class="panel"><h3>📰 消息面 <small>近 3 日分數 ${sgn(s.news_score ?? 0)}</small></h3>
          ${news ? `<ul class="news-list">${news}</ul>` : '<p class="muted">近 3 日無相關新聞</p>'}</div>
      </div>`;
    $("#modal").classList.remove("hidden");
    $("#star").addEventListener("click", () => {
      watch = watch.includes(code) ? watch.filter((c) => c !== code) : [...watch, code];
      saveWatch();
      $("#star").textContent = watch.includes(code) ? "★ 已加入自選" : "☆ 加入自選";
      renderWatch();
    });
    minStop();
    const seq = viewSeq;
    const hint = (tf) => {
      $("#tf-hint").textContent = (isMin(tf)
        ? `最近 ${MIN_SPAN[tf]}，價格已還原權息　盤中報價可能延遲，每分鐘自動更新　開盤與收盤撮合的量可能沒算到　雜訊多，不標日出日落`
        : "價格已還原權息　▲日出（空翻多） ▼日落（多翻空）") + "　虛線為布林通道　下方依序為成交量、KD(9,3,3)　游標移到 K 棒上可看數值";
    };
    hint("d");
    loadKline(code).then((rows) => {
      if (seq !== viewSeq) return;
      drawChart(rows, "d");
      $$(".tf-switch button").forEach((b) => b.addEventListener("click", () => {
        $$(".tf-switch button").forEach((x) => x.classList.toggle("on", x === b));
        minStop();
        hint(b.dataset.tf);
        if (isMin(b.dataset.tf)) openMinute(s, rows, b.dataset.tf); else drawChart(rows, b.dataset.tf);
      }));
    }).catch(() => seq === viewSeq && ($("#chart").innerHTML = '<div class="empty">找不到 K 線資料，請重新執行 update.bat</div>'));
  }

  // ---------------- K 線（日出日落規則同 fetcher/indicators.py） ----------------
  function isoWeekKey(ds) {
    const d = new Date(ds + "T00:00:00Z");
    const day = (d.getUTCDay() + 6) % 7;
    d.setUTCDate(d.getUTCDate() - day + 3);
    const y = d.getUTCFullYear();
    const w1 = new Date(Date.UTC(y, 0, 4));
    return y * 100 + 1 + Math.round(((d - w1) / 86400000 - 3 + ((w1.getUTCDay() + 6) % 7)) / 7);
  }
  function aggregate(rows, tf) {
    if (tf === "d" || isMin(tf)) return rows.map((r) => ({ time: r[0], open: r[1], high: r[2], low: r[3], close: r[4], v: r[5] }));
    const key = tf === "w" ? (r) => isoWeekKey(r[0]) : (r) => r[0].slice(0, 7);
    const out = [];
    let cur = null, k0 = null;
    for (const r of rows) {
      const k = key(r);
      if (k !== k0) {
        if (cur) out.push(cur);
        cur = { time: r[0], open: r[1], high: r[2], low: r[3], close: r[4], v: r[5] };
        k0 = k;
      } else {
        cur.high = Math.max(cur.high, r[2]); cur.low = Math.min(cur.low, r[3]); cur.close = r[4]; cur.v += r[5];
      }
    }
    if (cur) out.push(cur);
    return out;
  }
  function drawChart(rows, tf, keep) {
    const bars = aggregate(rows, tf);
    // 自動更新時，往回看舊資料的人不要被拉回最右邊
    const range = keep && chart && chart.timeScale().scrollPosition() < 0 ? chart.timeScale().getVisibleRange() : null;
    const el = $("#chart");
    if (chart) { chart.remove(); chart = null; }
    el.innerHTML = "";
    chart = LightweightCharts.createChart(el, {
      layout: { background: { color: "#0f1419" }, textColor: "#8b98a5" },
      grid: { vertLines: { color: "#1c252e" }, horzLines: { color: "#1c252e" } },
      rightPriceScale: { borderColor: "#2a3540" }, timeScale: { borderColor: "#2a3540" },
      crosshair: { mode: 0 }, autoSize: true,
    });
    const candle = chart.addCandlestickSeries({
      upColor: "#ff4d4f", downColor: "#22c55e", borderUpColor: "#ff4d4f", borderDownColor: "#22c55e", wickUpColor: "#ff4d4f", wickDownColor: "#22c55e",
    });
    if (isMin(tf)) chart.timeScale().applyOptions({ timeVisible: true, secondsVisible: false });
    candle.setData(bars.map(({ v, ...b }) => b));
    candle.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.4 } });
    // 成交量（中段，左側刻度顯示張數）
    const vol = chart.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.62, bottom: 0.22 } });
    vol.setData(bars.map((b) => ({ time: b.time, value: b.v, color: b.close >= b.open ? "rgba(255,77,79,.45)" : "rgba(34,197,94,.45)" })));
    // 布林通道
    const N = 20, mid = [], up = [], lo = [];
    for (let i = N - 1; i < bars.length; i++) {
      const w = bars.slice(i - N + 1, i + 1).map((b) => b.close);
      const m = w.reduce((a, b) => a + b, 0) / N;
      const sd = Math.sqrt(w.reduce((a, b) => a + (b - m) ** 2, 0) / N);
      mid.push({ time: bars[i].time, value: m }); up.push({ time: bars[i].time, value: m + 2 * sd }); lo.push({ time: bars[i].time, value: m - 2 * sd });
    }
    const line = (color, style) => chart.addLineSeries({ color, lineWidth: 1, lineStyle: style, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    line("#f5a524", 0).setData(mid); line("#4ea1ff", 2).setData(up); line("#4ea1ff", 2).setData(lo);
    // 日出日落翻轉點
    const markers = [];
    let state = 0;
    for (let i = 1; i < bars.length && !isMin(tf); i++) {
      const sig = bars[i].close > bars[i - 1].high ? 1 : bars[i].close < bars[i - 1].low ? -1 : 0;
      if (sig && sig !== state) {
        markers.push(sig === 1
          ? { time: bars[i].time, position: "belowBar", color: "#ff4d4f", shape: "arrowUp", text: "日出" }
          : { time: bars[i].time, position: "aboveBar", color: "#22c55e", shape: "arrowDown", text: "日落" });
      }
      if (sig) state = sig;
    }
    candle.setMarkers(markers);
    // KD(9,3,3)（最下方）
    const kdK = [], kdD = [];
    let k = 50, d = 50, started = false;
    for (let i = 0; i < bars.length; i++) {
      if (i >= 8) {
        const w = bars.slice(i - 8, i + 1);
        const hh = Math.max(...w.map((b) => b.high)), ll = Math.min(...w.map((b) => b.low));
        if (hh > ll) {
          const rsv = ((bars[i].close - ll) / (hh - ll)) * 100;
          k = (k * 2) / 3 + rsv / 3; d = (d * 2) / 3 + k / 3; started = true;
        }
      }
      kdK.push(started ? k : null); kdD.push(started ? d : null);
    }
    const kdOpt = { priceScaleId: "kd", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    const kLine = chart.addLineSeries({ ...kdOpt, color: "#f5a524" });
    const dLine = chart.addLineSeries({ ...kdOpt, color: "#4ea1ff" });
    chart.priceScale("kd").applyOptions({ scaleMargins: { top: 0.82, bottom: 0.02 } });
    kLine.setData(bars.map((b, i) => (kdK[i] == null ? { time: b.time } : { time: b.time, value: kdK[i] })));
    dLine.setData(bars.map((b, i) => (kdD[i] == null ? { time: b.time } : { time: b.time, value: kdD[i] })));
    [80, 20].forEach((p) => kLine.createPriceLine({ price: p, color: "#3a4653", lineWidth: 1, lineStyle: 2, axisLabelVisible: false }));
    // 游標資訊列：OHLC、漲跌、成交量、KD
    const lg = document.createElement("div");
    lg.className = "chart-legend";
    el.appendChild(lg);
    const show = (i) => {
      if (i == null || i < 0 || i >= bars.length) i = bars.length - 1;
      const b = bars[i], prev = bars[i - 1];
      const ch = prev ? (b.close / prev.close - 1) * 100 : null;
      const cls = b.close >= b.open ? "up" : "down";
      lg.innerHTML = `<span class="muted">${typeof b.time === "string" ? b.time : minTime(b.time)}</span>
        開 <b class="${cls}">${fmt(b.open)}</b> 高 <b class="${cls}">${fmt(b.high)}</b> 低 <b class="${cls}">${fmt(b.low)}</b> 收 <b class="${cls}">${fmt(b.close)}</b>
        ${pct(ch)}　量 <b>${fmt(b.v, 0)}</b> 張
        ${kdK[i] != null ? `　<span class="k">K ${fmt(kdK[i], 1)}</span> <span class="d">D ${fmt(kdD[i], 1)}</span>` : ""}`;
    };
    show(null);
    chart.subscribeCrosshairMove((p) => show(p && p.point && p.logical != null ? Math.round(p.logical) : null));
    const nShow = { 1: 270, 5: 162, 15: 144, 30: 135, 60: 125, d: 120, w: 80, m: 36 }[tf];
    if (range) chart.timeScale().setVisibleRange(range);
    else chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, bars.length - nShow), to: bars.length + 2 });
  }

  // ---------------- 我的持股（只存在這台電腦的瀏覽器） ----------------
  const LS_HOLD = "twpicker.hold.v1";
  const N_MAX = (D.backtest && D.backtest.port_n) || 10;
  const N_BEAR = (D.backtest && D.backtest.account_rule && D.backtest.account_rule.bear_n) ?? 5;
  // sat＝選股佔總資金的比例、todo＝還沒記錄成交的換股清單、skip＝已決定不買賣的清單日期、backup＝上次匯出備份的日期
  let H = Object.assign({ cash: 0, realized: 0, disc: 10, minfee: 20, every: 1, sat: 20, rows: [], due: [], todo: null, skip: "", backup: "" }, JSON.parse(localStorage.getItem(LS_HOLD) || "{}"));
  const isDay = (d) => /^\d{4}-\d\d-\d\d$/.test(d);
  const dayTxt = (d) => `${+d.slice(5, 7)}/${+d.slice(8)}（${"日一二三四五六"[new Date(d).getUTCDay()]}）`;
  const CORE_W = 30;   // 正2 預設佔核心部位三成（同 fetcher/markettest.py 的 CORE）
  const cleanCore = (x) => ({ etf: Math.floor(x.etf) || 0, lev: Math.floor(x.lev) || 0, cash: +x.cash || 0, w: x.w >= 0 && x.w <= 50 ? +x.w : CORE_W, at: isDay(x.at) ? x.at : "",
    // due＝0050 還沒入帳的配息、paid＝已算過的除息日、todo＝還沒記錄的買賣、did＝已處理完的檢查日
    due: (Array.isArray(x.due) ? x.due : []).filter((d) => d && isDay(d.date) && isNum(d.cash)).map((d) => ({ date: d.date, cash: d.cash })),
    paid: (Array.isArray(x.paid) ? x.paid : []).filter(isDay), todo: x.todo || null, did: isDay(x.did) ? x.did : "" });
  H.core = cleanCore(H.core || {});
  const twToday = () => new Date(Date.now() + 288e5).toISOString().slice(0, 10);
  // 買進手續費（折數、每筆最低金額可在頁面設定）；賣出另加 0.3% 證交稅
  const buyFee = (amt) => (amt > 0 ? Math.max(H.minfee, amt * 0.001425 * H.disc / 10) : 0);
  const sellFee = (amt) => (amt > 0 ? buyFee(amt) + amt * 0.003 : 0);
  const saveHold = () => localStorage.setItem(LS_HOLD, JSON.stringify(H));
  const money = (x) => fmt(x, 0);
  const sharesTxt = (n) => {
    const lot = Math.floor(n / 1000), odd = n % 1000;
    return [lot ? `${lot} 張` : "", odd ? `${odd} 股` : ""].filter(Boolean).join(" ＋ ") || "0 股";
  };
  // 與回測帳戶相同的續抱條件：站上季線、20 日均量 ≥ 500 張
  function exitWhy(s) {
    if (!s) return "";
    if (!isNum(s.ma60)) return "資料不足";
    if (!holdOk(s)) return "跌破季線";
    if (!(s.avgvol20 >= DEFAULTS.min_vol)) return "成交量太低";
    return "";
  }

  // ---- 除權息、分割、減資（D.events：[日期, 種類, 每股現金, 1 股變幾股]，null＝官方表格看不出來，要照券商通知填） ----
  // 每筆持股：done＝處理過的事件、div＝已認列的現金股利與退還股款；H.due＝賣出或加碼時還沒入帳的股利
  const evKey = (e) => `${e[0]}|${e[1]}`;
  const evShares = (e) => e[2] === null || e[3] !== 1;   // 股數會變（或不確定會不會變）
  function pendingEvents(r, day) {   // day：只看這天以前的（補記之前的成交時用）
    if (!r.date) return [];
    const out = [];
    for (const e of (D.events || {})[r.code] || []) {
      if (day && e[0] > day) break;
      if (e[0] <= r.date || (r.done || []).includes(evKey(e))) continue;   // 除權息當天才買的沒有股利
      out.push(e);
      if (evShares(e)) break;   // 後面的股利要用調整後的股數算，先處理這一筆
    }
    return out;
  }
  const blocked = (r, day) => pendingEvents(r, day).some(evShares);
  const dueCash = (r) => (blocked(r) ? 0 : pendingEvents(r).reduce((a, e) => a + Math.floor(e[2] * r.shares), 0));
  const markDone = (r, e) => (r.done = [...(r.done || []), evKey(e)]);
  // 賣出、加碼前：把還沒入帳的股利依目前股數記成應收，之後股數改變也不會算錯
  function settle(r, day) {
    for (const e of pendingEvents(r, day)) {
      const cash = Math.floor(e[2] * r.shares);
      H.due.push({ code: r.code, date: e[0], cash });
      r.div = (r.div || 0) + cash;
      markDone(r, e);
    }
  }
  const costOf = (r) => (r.shares > 0 ? r.shares * r.px + buyFee(r.shares * r.px) : 0);
  function doSell(r, n, px, day) {
    settle(r, day);
    const got = n * px - sellFee(n * px), before = costOf(r), div = Math.round(((r.div || 0) * n) / r.shares);
    r.shares -= n;
    if (r.div) r.div -= div;
    H.cash = Math.round(H.cash + got);
    H.realized = Math.round(H.realized + got + div - (before - costOf(r)));
    if (!r.shares) H.rows.splice(H.rows.indexOf(r), 1);
  }
  function doBuy(s, n, px, day, deduct) {   // 現金可能變成負的，由呼叫端處理
    const same = H.rows.find((r) => r.code === s.code);
    if (deduct) H.cash = Math.round(H.cash - n * px - buyFee(n * px));
    if (same) {   // 同一檔加碼：合併成加權平均成本
      settle(same, day);
      same.px = Math.round(((same.px * same.shares + px * n) / (same.shares + n)) * 10000) / 10000;
      same.shares += n;
    } else H.rows.push({ code: s.code, px, shares: n, date: day });
  }

  // 每兩週換股：換股週由 fetcher/holidays.py 的 BIWEEK 決定，和實盤追蹤相同
  const biOff = () => H.every === 2 && !!D.meta.biweek && !D.meta.biweek.on;

  // 依「續抱＋補滿」規則產生換股清單
  function holdPlan() {
    const bear = !!(D.market && !D.market.above);
    const off = biOff(), sells = [], keeps = [];   // 每兩週換股的中間那週：不買也不賣
    H.rows.forEach((r) => (!off && exitWhy(byCode[r.code]) ? sells : keeps).push(r));
    const value = (r) => r.shares * (byCode[r.code] ? byCode[r.code].close : r.px);
    const due = H.due.reduce((a, x) => a + x.cash, 0) + H.rows.reduce((a, r) => a + dueCash(r), 0);   // 還沒入帳的股利：算總資產，但不能拿來買股票
    const total = H.cash + due + H.rows.reduce((a, r) => a + value(r), 0);
    let cost = sells.reduce((a, r) => a + sellFee(value(r)), 0), traded = sells.reduce((a, r) => a + value(r), 0);
    let cash = H.cash + traded - cost;
    const slot = total / N_MAX, target = Math.max(bear ? N_BEAR : N_MAX, keeps.length);
    const room = off ? 0 : target - keeps.length, buys = [], backup = [];
    const held = new Set(H.rows.map((r) => r.code));
    for (const r of D.meta.chip_ok ? recommend(computeHeat(), 100) : []) {   // 法人資料沒到齊時名單不完整，不列買進
      if (held.has(r.s.code)) continue;
      if (buys.length >= room) { if (room && backup.length < 5) backup.push(r.s); continue; }
      const have = Math.min(slot, cash), n = Math.floor(Math.min(have / (1 + 0.001425 * H.disc / 10), have - H.minfee) / r.s.close);
      if (n < 1 || have < slot * 0.05) continue;   // 剩餘現金太少就不買（同 fetcher/analyze.py 的 MIN_SLOT）
      const amt = n * r.s.close, fee = buyFee(amt);
      cash -= amt + fee; cost += fee; traded += amt;
      buys.push({ s: r.s, n });
    }
    return { off, bear, sells, keeps, total, slot, target, room, buys, backup, cash, value, cost, traded, due };
  }

  // ---- 0050／正2 試算（規則同 fetcher/markettest.py 的 core()）：每月最後一個交易日檢查，站上 200 日線時正2 佔 w%、其餘 0050，
  //      跌破就把正2 換成 0050。平常放著不動，每年 12 月那次檢查調回比例。H.core.at＝最後一次改股數的日期，用來判斷之後有沒有分割
  const etfSellFee = (amt) => (amt > 0 ? buyFee(amt) + amt * 0.001 : 0);   // ETF 的證交稅是 0.1%
  function corePlan() {
    const mk = D.market, mo = mk && mk.month, c = H.core;
    if (!mo) return null;
    const px = { etf: mk.close, lev: mk.lev ? mk.lev.close : null }, w = c.w / 100;
    const out = { mo, px, split: (mk.splits || []).filter(([d, code]) => c.at && d > c.at && (code === "0050" ? c.etf : c.lev) > 0) };
    if (!px.lev && (c.lev > 0 || w > 0)) return { ...out, noPx: true };
    const val = { etf: c.etf * px.etf, lev: c.lev * (px.lev || 0) }, total = val.etf + val.lev + c.cash;
    const dec = mo.done && mo.date.slice(5, 7) === "12";
    // on：檢查結果是不是站上；回傳照規則要做的買賣（用收盤價估股數）
    const trades = (on, yearly) => {
      const want = on ? w : 0, full = on ? !c.lev || yearly || !want : c.lev > 0;   // 狀態改變或年底：整個調到目標；否則只把新的現金投進去
      const goal = full ? { lev: total * want, etf: total * (1 - want) } : { lev: val.lev + c.cash * want, etf: val.etf + c.cash * (1 - want) };
      const list = [], after = { etf: c.etf, lev: c.lev }, near = total * 0.01;   // 差不到 1% 就不動
      let cash = c.cash, cost = 0;
      for (const k of ["lev", "etf"]) {
        const over = val[k] - goal[k], n = goal[k] === 0 ? c[k] : Math.min(c[k], Math.floor(over / px[k]));
        if (n > 0 && (goal[k] === 0 || over > near)) {
          const amt = n * px[k], fee = etfSellFee(amt);
          cash += amt - fee; cost += fee; after[k] -= n; list.push({ side: "賣出", k, n, amt });
        }
      }
      for (const k of ["lev", "etf"]) {
        const have = Math.min(goal[k] - val[k], cash);
        if (have <= near) continue;
        const n = Math.floor(Math.min(have / (1 + 0.001425 * H.disc / 10), have - H.minfee) / px[k]);
        if (n < 1) continue;
        const amt = n * px[k], fee = buyFee(amt);
        cash -= amt + fee; cost += fee; after[k] += n; list.push({ side: "買進", k, n, amt });
      }
      return { on, list, after: { ...after, cash: Math.round(cash) }, cost };
    };
    // 檢查日照結果做；過了檢查日才更新，而且上次的結果是跌破、手上還有正2 時，補做那一次的賣出
    const late = !mo.done && !mo.above && c.lev > 0, did = c.did === mo.date;
    return { ...out, val, total, late, act: (mo.done || late) && !did ? trades(mo.above, dec) : null, preview: mo.done ? null : trades(D.market.above, mo.next.slice(5, 7) === "12") };
  }

  // 0050 配息：除息後先依當時的股數記成應收，使用者按「已入帳」才加進核心現金（正2 不配息）
  function coreDivs(day) {
    const c = H.core, mk = D.market;
    if (!mk || !c.at || !c.etf) return;
    for (const [d, per] of mk.divs || []) {
      if (d <= c.at || (day && d > day) || c.paid.includes(d)) continue;
      const k = (mk.splits || []).filter(([x, code]) => code === "0050" && x > c.at && x <= d).reduce((a, x) => a * x[2], 1);
      c.due.push({ date: d, cash: Math.floor(per * Math.round(c.etf * k) + 1e-6) });
      c.paid.push(d);
    }
  }

  // ---- 待辦清單：要留到記錄成交為止。資料更新到隔天以後，用新資料算不出當時的清單 ----
  function syncTodo() {
    const before = JSON.stringify(H), date = D.meta.date, exec = (D.meta.sessions || [])[0] || "", c = H.core;
    if (!c.todo) coreDivs();   // 還有買賣沒記錄時先不算配息：除息日可能在買賣之後，要等股數更新
    if (!c.todo || c.todo.date === date) {
      const p = corePlan(), a = p && !p.split.length && p.act;
      c.todo = a && a.list.length ? { date, exec, check: p.mo.date, late: p.late, on: a.on, cost: Math.round(a.cost), list: a.list.map(({ side, k, n }) => ({ side, k, n, px: p.px[k] })) } : null;
    }
    if (!H.todo || H.todo.date === date) {
      const pl = holdPlan(), ok = !D.meta.provisional.w && !pl.off && D.meta.chip_ok && H.skip !== date && !H.rows.some((r) => blocked(r));
      const item = (side, s, n, bk) => ({ side, code: s.code, n, px: s.close, ...(bk ? { bk } : {}) });
      H.todo = ok && (pl.sells.length || pl.buys.length) ? { date, exec, need: pl.buys.length, rows: [...pl.sells.map((r) => item("賣出", byCode[r.code], r.shares)), ...pl.buys.map((b) => item("買進", b.s, b.n)),
        ...(pl.buys.length ? pl.backup.map((s) => item("買進", s, Math.max(1, Math.floor((pl.buys[0].n * pl.buys[0].s.close) / s.close)), true)) : [])] } : null;
    } else if (!todoLeft()) H.todo = null;
    if (JSON.stringify(H) !== before) saveHold();
  }
  // 清單裡還沒記錄的部分；old＝資料已經更新到清單之後的日期
  function todoLeft() {
    const t = H.todo;
    if (!t) return null;
    const held = new Set(H.rows.map((r) => r.code)), left = t.need - t.rows.filter((x) => x.side === "買進" && held.has(x.code)).length;
    const sells = t.rows.filter((x) => x.side === "賣出" && held.has(x.code)), buys = left > 0 ? t.rows.filter((x) => x.side === "買進" && !held.has(x.code)) : [];
    return sells.length || buys.length ? { ...t, old: t.date !== D.meta.date, sells, buys: buys.filter((x) => !x.bk), backup: buys.filter((x) => x.bk) } : null;
  }

  // ---- 記錄成交：把清單上的買賣一次填完存檔 ----
  const ETF_NAME = { etf: "0050", lev: "正2（00631L）" };
  let draft = {}, recDay = "", flash = "";   // draft：還沒存的輸入，切換分頁也不會消失
  function recRows() {
    const c = H.core, p = corePlan(), v = todoLeft(), out = [];
    if (c.todo && p && !p.split.length) c.todo.list.forEach((x) => out.push({ ...x, id: `0|${x.side}|${x.k}`, core: true, name: `<b>${ETF_NAME[x.k]}</b>`, code: ETF_NAME[x.k], on: true }));
    if (v) [...v.sells, ...v.buys, ...v.backup].forEach((x) => out.push({ ...x, id: `1|${x.side}|${x.code}`, name: byCode[x.code] ? stockLink(byCode[x.code]) : esc(x.code), on: !x.bk }));
    return out.map((x) => ({ ...x, ...(draft[x.id] || {}) }));
  }
  function recHtml() {
    const rows = recRows(), exec = [H.core.todo, H.todo].filter(Boolean).map((t) => t.exec).sort()[0], now = twToday();
    if (!rows.length) return "";
    return `<div class="panel" id="rec-panel"><h3>✍ 記錄成交 <small>買賣完再填，一次存好；沒有成交的取消勾選</small></h3>
      ${exec && now < exec ? `<p class="muted">${dayTxt(exec)} 開盤買賣完，再回來填這張表。</p>` : ""}
      <label>成交日 <input type="date" id="rec-day" value="${recDay || (exec && now >= exec ? exec : now)}"></label>
      <div class="table-wrap fit"><table class="rec"><thead><tr><th class="nosort l">有成交</th><th class="nosort">股數</th><th class="nosort">成交價</th></tr></thead><tbody>
        ${rows.map((x) => `<tr><td class="l"><label><input type="checkbox" data-r="${x.id}" data-f="on"${x.on ? " checked" : ""}> ${x.side}</label> ${x.name}${x.bk ? ' <span class="muted">候補</span>' : ""}</td>
          <td><input type="number" min="1" step="1" data-r="${x.id}" data-f="n" value="${x.n}"></td>
          <td><input type="number" min="0" step="0.01" data-r="${x.id}" data-f="fill" value="${x.fill || ""}" placeholder="收盤 ${x.px}"></td></tr>`).join("")}</tbody></table></div>
      <p class="hint">股數可以改：開盤比較貴、錢不夠時就少買幾股，填實際買到的股數。</p>
      <p id="rec-msg" class="warn-txt"></p>
      <p><button class="ghost main" id="rec-save">全部存好</button> <button class="ghost" id="rec-drop">不買賣了，清掉清單</button></p></div>`;
  }
  function saveRec() {
    const bad = (t) => ($("#rec-msg").textContent = t), day = $("#rec-day").value, rows = recRows().filter((x) => x.on), c = H.core;
    if (!isDay(day) || day > twToday()) return bad("成交日要填今天或之前的日期。");
    if (!rows.length) return bad("還沒有勾選任何一筆。");
    for (const x of rows) {
      const r = !x.core && H.rows.find((y) => y.code === x.code), max = x.side === "賣出" ? (x.core ? c[x.k] : r.shares) : Infinity;
      if (!(x.fill > 0)) return bad(`${x.code} 還沒填成交價。沒有成交的話，請取消勾選。`);
      if (!(Number.isInteger(x.n) && x.n > 0 && x.n <= max)) return bad(`${x.code} 的股數不對${max < Infinity ? `，最多 ${max} 股` : ""}。`);
      if (r && blocked(r, day)) return bad(`${x.code} 的股數有變動，請先在上面的「除權息與股數變動」確認。`);
    }
    const odd = rows.filter((x) => Math.abs(x.fill / x.px - 1) > 0.2);
    if (odd.length && !confirm(`${odd.map((x) => `${x.code} 成交價 ${x.fill}（清單收盤 ${x.px}）`).join("、")}，差了兩成以上。確定沒有填錯嗎？`)) return;
    const undo = JSON.stringify(H);
    coreDivs(day);   // 買賣前的配息用原本的股數算
    for (const side of ["賣出", "買進"]) for (const x of rows.filter((y) => y.side === side)) {
      const amt = x.n * x.fill, sell = side === "賣出";
      if (x.core) {
        c[x.k] += sell ? -x.n : x.n;
        c.cash += sell ? amt - etfSellFee(amt) : -amt - buyFee(amt);
      } else if (sell) doSell(H.rows.find((r) => r.code === x.code), x.n, x.fill, day);
      else doBuy(x, x.n, x.fill, day, true);
    }
    c.cash = Math.round(c.cash);
    const short = [["核心現金", c.cash], ["可用現金", H.cash]].filter(([, v]) => v < 0);
    if (short.some(([, v]) => v < -1) && !confirm(`照這些成交價，${short.map(([k, v]) => `${k}不夠 ${money(-v)} 元`).join("、")}。要當成 0 並存檔嗎？按取消可以回去改。`)) { H = JSON.parse(undo); return; }
    c.cash = Math.max(0, c.cash);
    H.cash = Math.max(0, H.cash);
    if (rows.some((x) => x.core)) {
      const done = new Set(rows.map((x) => x.id));
      c.at = day;
      c.todo.list = c.todo.list.filter((x) => !done.has(`0|${x.side}|${x.k}`));
      if (!c.todo.list.length) { c.did = c.todo.check; c.todo = null; }
    }
    draft = {}; recDay = ""; selling = null;
    saveHold(); syncTodo();
    let rest = recRows().filter((x) => !x.bk);
    if (rest.length && confirm(`已存好 ${rows.length} 筆。沒勾選的 ${rest.map((x) => x.side + x.code).join("、")} 就不買賣了嗎？\n\n確定：從清單拿掉\n取消：先留著，之後再記錄`)) { clearTodo(); rest = []; }
    flash = `✔ 已記錄 ${rows.length} 筆成交，持股和現金都更新了。${rest.length ? `還有 ${rest.length} 筆留在清單上。` : "這次的清單都做完了。"}`;
    renderHold();
  }
  function clearTodo() {
    const c = H.core;
    if (c.todo) { c.did = c.todo.check; c.todo = null; }
    if (H.todo) { H.skip = H.todo.date; H.todo = null; }
    draft = {}; recDay = "";
    saveHold();
  }
  function dropTodo() {
    if (!confirm("清掉清單上還沒記錄的買賣？持股和現金不會改變。")) return;
    clearTodo();
    flash = "✔ 已清掉清單。";
    renderHold();
  }
  function renderCore() {
    const el = $("#core-body"), c = H.core, p = corePlan(), nm = ETF_NAME, md = (d) => `${+d.slice(5, 7)}/${+d.slice(8)}`, t = c.todo;
    $("#c-etf").value = c.etf || ""; $("#c-lev").value = c.lev || ""; $("#c-cash").value = c.cash || ""; $("#c-w").value = c.w;
    if (!p) { el.innerHTML = '<p class="muted">沒有大盤資料，請先執行 update.bat。</p>'; return; }
    const mt = D.markettest, rl = mt && mt.real, core = mt && mt.rows.core;
    const li = (t) => t.list.map((x) => `<li><b>${x.side}</b> ${nm[x.k]} <b>${sharesTxt(x.n)}</b>　約 ${money(x.n * (x.px || p.px[x.k]))} 元（以收盤 ${fmt(x.px || p.px[x.k])} 估算）</li>`).join("") || "<li>不用買賣。</li>";
    const state = (on) => (on ? "站上 200 日線" : "跌破 200 日線");
    const dueHtml = c.due.map((x, i) => `<div class="ev">🔔 0050 在 ${dayTxt(x.date)} 除息，估計配息 <input type="number" min="0" data-cdue="${i}" value="${x.cash}"> 元。
      <button class="ghost mini" data-cdueok="${i}">已入帳，加進核心現金</button> <button class="ghost mini" data-cdueno="${i}">不用記</button></div>`).join("");
    let body;
    if (p.split.length) body = p.split.map(([d, code, k]) => `<div class="rec-bear">⚠ ${code} 在 ${d} ${k > 1 ? "分割" : "反分割"}，1 股變 ${+k.toFixed(4)} 股。<b>請先把上面的股數改成現在的股數</b>，再看要買賣多少。</div>`).join("");
    else if (p.noPx) body = '<div class="rec-bear">⚠ 這次沒有抓到正2 的價格，請再執行一次 update.bat。</div>';
    else if (!(p.total > 0)) body = `<p class="muted">填入 0050、正2 的股數和核心現金，這裡就會算出每月檢查日要不要換、各買賣幾股。</p>
      <p>${p.mo.done ? `今天是檢查日，結果是<b>${state(p.mo.above)}</b>` : `下一次檢查日是 <b>${p.mo.next}</b>；${md(D.market.date)} 收盤是<b>${state(D.market.above)}</b>`}。</p>`;
    else {
      const lev = p.val.lev / p.total, times = (p.val.etf + 2 * p.val.lev) / p.total;
      body = `<p>核心部位 <b>${money(p.total)}</b> 元：0050 ${fmt((p.val.etf / p.total) * 100, 0)}%、正2 ${fmt(lev * 100, 0)}%、現金 ${fmt((c.cash / p.total) * 100, 0)}%，漲跌約是大盤的 ${fmt(times, 1)} 倍。</p>
        ${t ? `<p><b>${t.late ? `上次檢查日（${dayTxt(t.check)}）是跌破 200 日線，正2 還沒換掉。` : `${dayTxt(t.check)} 檢查：${state(t.on)}。`}</b>${t.exec ? `${dayTxt(t.exec)} ` : "下一個交易日"}照這張清單做，做完在下面「記錄成交」填成交價：</p>
          <ul class="todo">${li(t)}</ul><p>手續費和證交稅約 <b>${money(t.cost)}</b> 元。</p>`
        : `<p><b>現在不用買賣。</b>${p.mo.done ? `${dayTxt(p.mo.date)} 的檢查${c.did === p.mo.date ? "已經處理完" : `結果是${state(p.mo.above)}，目前的比例不用調整`}。` : ""}下一次檢查日是 <b>${p.mo.next}</b>，當天收盤後更新資料再看。</p>
          ${p.preview ? `<p class="muted">先試算：如果到時候和 ${md(D.market.date)} 一樣是${state(p.preview.on)}，要做的是</p><ul class="todo muted">${li(p.preview)}</ul>` : ""}`}`;
    }
    if (D.market.lev && D.market.lev.date !== D.meta.date) body += `<div class="rec-bear">⚠ 正2 的價格停在 ${D.market.lev.date}，股數只是估算。</div>`;
    el.innerHTML = `${dueHtml}${body}
      <details class="bt-old"><summary>這樣做過去的成績和風險</summary>
      <ul>${rl ? `<li>${ym(rl.from)}～${ym(rl.to)} 用實際價格算，已扣成本，${coreName(mt.core_w)}：<b>${pct(rl.core.total, 0)}</b>、最大回撤 ${pct(rl.core.mdd, 0)}；一直持有 0050：${pct(rl.hold.total, 0)}、${pct(rl.hold.mdd, 0)}。換一天檢查，結果在 ${pct(rl.core.min, 0)}～${pct(rl.core.max, 0)} 之間。<span class="muted">（用收盤價算，所以 0050 和推薦頁的長期檢驗差一點）</span></li>` : ""}
        ${core ? `<li>${ym(mt.from)} 至今用大盤指數估算：年化 ${pct(core.all.cagr, 1)}，一直持有是 ${pct(mt.rows.hold.all.cagr, 1)}；但<b>最慘曾經跌掉 ${fmt(-core.all.mdd, 0)}%</b>，一直持有是 ${fmt(-mt.rows.hold.all.mdd, 0)}%。</li>` : ""}
        <li>多賺的部分是多承擔風險換來的，不是判斷比較準。大盤長期下跌時會輸給只抱 0050。</li>
        <li>另外存入的錢請加到「核心現金」，或在最上面重新填總資金；下一次檢查日會一起算進去。</li></ul></details>`;
    $$("[data-cdueok]", el).forEach((b) => b.addEventListener("click", () => {
      const v = $(`[data-cdue="${b.dataset.cdueok}"]`, el).value, cash = Number(v);
      if (v === "" || !(cash >= 0)) return;
      c.cash = Math.round(c.cash + cash);
      c.due.splice(+b.dataset.cdueok, 1);
      saveHold(); renderHold();
    }));
    $$("[data-cdueno]", el).forEach((b) => b.addEventListener("click", () => {
      if (!confirm("不再提醒這筆配息，核心現金不會改變。確定嗎？")) return;
      c.due.splice(+b.dataset.cdueno, 1);
      saveHold(); renderHold();
    }));
  }

  // ---- 總資金：分成 0050／正2 和選股兩份；只調整兩邊的現金，不會為了比例要你賣股票 ----
  function assets() {
    const c = H.core, p = corePlan(), pl = holdPlan(), due = c.due.reduce((a, x) => a + x.cash, 0);
    const bad = !p && (c.etf || c.lev) ? "沒有 0050 的價格" : p && p.noPx && c.lev ? "沒有正2 的價格" : (p && p.split.length) || H.rows.some((r) => blocked(r)) ? "有股票的股數變動還沒確認" : "";
    const held = (p && p.val ? p.val.etf + p.val.lev : p ? c.etf * p.px.etf : 0) + due;   // 0050／正2 市值＋還沒入帳的配息
    return { bad, coreHeld: held, core: held + c.cash, satHeld: pl.total - H.cash, sat: pl.total };
  }
  let split = "";   // 剛按完「分配」的說明，顯示一次
  function renderTotal() {
    const a = assets(), all = a.core + a.sat, share = all > 0 ? (a.sat / all) * 100 : 0;
    $("#t-all").value = all > 0 && !a.bad ? Math.round(all) : "";
    $("#t-sat").value = H.sat;
    $("#total-body").innerHTML = a.bad ? `<p class="muted">${a.bad}，處理完才能計算總資金。</p>`
      : !(all > 0) ? '<p class="muted">第一次使用：填你打算投入的總金額，按「分配」就好。已經有 0050 或股票的話，先在下面填好股數，再回來填總資金（要包含那些股票）。</p>'
      : `<p>0050／正2 <b>${money(a.core)}</b> 元（${fmt(100 - share, 0)}%）、選股 <b>${money(a.sat)}</b> 元（${fmt(share, 0)}%）。${share > 20.5 ? "<b>選股超過建議的兩成</b>：成績起伏大，目前沒有證據能穩定贏過 0050。" : ""}</p>${split}`;
    split = "";
  }
  $("#t-go").addEventListener("click", () => {
    const T = Number($("#t-all").value), w = Math.min(100, Math.max(0, Number($("#t-sat").value) || 0)), a = assets(), say = (t) => ($("#total-body").innerHTML = `<p class="warn-txt">${t}</p>`);
    if (a.bad) return;
    if (!(T > 0)) return say("請先填總資金。");
    let sat = (T * w) / 100 - a.satHeld, core = T - (T * w) / 100 - a.coreHeld, note = "";
    if (sat + core < -1) return say(`手上的股票市值已經有 ${money(a.satHeld + a.coreHeld)} 元，總資金要包含它們，請填大一點的數字。`);
    if (sat < 0) { core += sat; sat = 0; note = "手上的選股已經超過這個比例，剩下的現金都分給 0050／正2；不用為了比例賣股票。"; }
    if (core < 0) { sat += core; core = 0; note = "手上的 0050／正2 已經超過這個比例，剩下的現金都分給選股；不用為了比例賣掉。"; }
    [sat, core] = [Math.max(0, Math.round(sat)), Math.max(0, Math.round(core))];
    if ((H.cash || H.core.cash) && (sat !== H.cash || core !== H.core.cash) && !confirm(`選股的可用現金會從 ${money(H.cash)} 改成 ${money(sat)} 元，核心現金從 ${money(H.core.cash)} 改成 ${money(core)} 元。確定嗎？`)) return;
    Object.assign(H, { sat: w, cash: sat });
    Object.assign(H.core, { cash: core, did: "" });
    split = `<p class="ok-note">✔ 已分配。${note}要買賣哪些、各幾股，看下面的說明。</p>`;
    saveHold(); renderHold();
  });

  // ---- 今天要做什麼（首頁最上方） ----
  function nextSwap() {   // 下一個換股決定日
    const m = D.meta, ss = m.sessions || [], week = (d) => Math.floor((Date.parse(d) / 86400000 + 3) / 7);
    if (H.every === 2 && m.biweek) return m.biweek.next;
    return m.provisional.w ? m.week_last : ss.filter((d) => week(d) === week(ss[0])).pop() || "";
  }
  function renderToday() {
    const el = $("#today"), m = D.meta, c = H.core, now = twToday(), v = todoLeft(), t = c.todo, ss = m.sessions || [], p = corePlan();
    const miss = ss.filter((d) => Date.now() >= Date.parse(`${d}T16:30:00+08:00`)), useCore = c.etf > 0 || c.lev > 0 || c.cash > 0, useSat = H.rows.length > 0 || H.cash > 0;
    const go = (id, txt) => ` <button class="ghost mini" data-go="${id}">${txt}</button>`, li = [], nameOf = (code) => (byCode[code] ? stockLink(byCode[code]) : esc(code));
    const names = (list, k) => { const x = list.filter((y) => y.side === k); return x.length ? `<b>${k}</b> ${x.map((y) => `${y.k ? ETF_NAME[y.k] : nameOf(y.code)} ${sharesTxt(y.n)}`).join("、")}` : ""; };
    const both = (list) => [names(list, "賣出"), names(list, "買進")].filter(Boolean).join("；");
    let head = "今天不用買賣";
    if (v || t) {
      const exec = [v, t].filter(Boolean).map((x) => x.exec).sort()[0];
      head = !exec || now < exec ? `${exec ? dayTxt(exec) : "下一個交易日"}開盤後要買賣` : now === exec ? "今天要買賣，做完記錄成交" : `${dayTxt(exec)}的買賣還沒記錄`;
      if (t) li.push(`0050／正2：${both(t.list)}`);
      if (v) li.push(`選股：${both([...v.sells, ...v.buys])}`);
      li.push(`買賣完填成交價；沒有照做的話，把清單清掉。${go("rec-panel", "看清單、記錄成交")}`);
    } else if (!useCore && !useSat) {
      head = "先填總資金";
      li.push(`填一個金額，就會算出 0050、正2 和選股各要買多少。${go("t-all", "去填總資金")}`);
    } else if (miss.length) head = "先更新資料";
    else if (useSat && !m.chip_ok && !m.provisional.w && !biOff()) head = "換股清單還沒好";
    if (miss.length) li.push(autoSoon(miss) ? `${dayTxt(miss[0])}的資料會在 20:30 自動更新，之後重新整理這一頁。` : `資料還停在 ${dayTxt(m.date)}。請執行 update.bat；已經更新過的話，重新整理這一頁。`);
    else if (!m.chip_ok) li.push("法人資料還沒到齊，買進清單要等晚一點更新才會出現。");
    const wait = H.rows.filter((r) => blocked(r)), pay = H.rows.reduce((a, r) => a + (blocked(r) ? 0 : pendingEvents(r).length), 0) + H.due.length;
    if (wait.length) li.push(`${wait.map((r) => nameOf(r.code)).join("、")} 的股數有變動，先確認才能算清單。${go("ev-panel", "去確認")}`);
    if (p && p.split.length) li.push(`${p.split.map((x) => esc(x[1])).join("、")} 分割了，先改成現在的股數才能計算。${go("c-etf", "去改")}`);
    if (pay) li.push(`選股有 ${pay} 筆股利，真的入帳後再按「已入帳」。${go("ev-panel", "去看")}`);
    if (c.due.length) li.push(`0050 有 ${c.due.length} 筆配息，真的入帳後再按「已入帳」。${go("core-body", "去看")}`);
    if ((H.rows.length || c.etf || c.lev) && !(H.backup && (Date.parse(now) - Date.parse(H.backup)) / 864e5 <= 30)) li.push(`${H.backup ? `上次備份是 ${dayTxt(H.backup)}` : "持股紀錄還沒有備份過"}，清除瀏覽資料會不見。 <button class="ghost mini" data-export>匯出備份</button>`);
    // 下次要看的日子：同一天的合併
    const mo = D.market && D.market.month, plan = {};
    const add = (d, what) => { if (d) (plan[d] = plan[d] || []).push(what); };
    if (useSat || !useCore) add(nextSwap(), H.every === 2 ? "每兩週換股清單" : "每週換股清單");
    if (mo && (useCore || !useSat)) add(mo.next, "0050／正2 每月檢查");
    const next = Object.keys(plan).filter((d) => d >= now).sort().map((d) => { const x = ss.find((y) => y > d); return `<li><b>${dayTxt(d)}</b>晚上：看${plan[d].join("、")}${x ? `；有要買賣的話，${dayTxt(x)}開盤做` : ""}</li>`; }).join("");
    el.innerHTML = `<h3>📌 今天要做什麼 <small>資料到 ${dayTxt(m.date)}${m.auto ? "，平日 20:30 自動更新" : "；雙擊 auto_on.bat 可以改成每天自動更新"}</small></h3>
      <div class="big">${head}</div>${li.length ? `<ul class="todo">${li.map((x) => `<li>${x}</li>`).join("")}</ul>` : ""}
      ${next ? `<div class="muted">下次要看</div><ul class="todo">${next}</ul>` : ""}`;
    $$("[data-go]", el).forEach((b) => b.addEventListener("click", () => {
      switchTab("hold");
      const x = $("#" + b.dataset.go) || $("#hold-body");
      x.scrollIntoView({ block: "center" });
      if (x.matches("input")) x.focus({ preventScroll: true });
    }));
    $$("[data-export]", el).forEach((b) => b.addEventListener("click", exportHold));
  }

  let selling = null;   // 正在填賣出股數的那筆持股
  const REC_KEYS = Object.keys(DEFAULTS).filter((k) => k !== "top_n" && !k.startsWith("out_"));
  function renderHold() {
    syncTodo();
    renderTotal();
    renderCore();
    renderToday();
    const pl = holdPlan(), el = $("#hold-body"), td = todoLeft(), early = D.meta.provisional.w && !pl.off;
    const custom = REC_KEYS.some((k) => P[k] !== DEFAULTS[k]);
    const old = (Date.now() - new Date(D.meta.date + "T00:00:00+08:00")) / 86400000 > 5;
    const warn = [];
    if (old) warn.push(`資料停在 ${D.meta.date}，請先執行 update.bat 再看換股清單。`);
    if (custom) warn.push("你改過推薦頁的條件，買進清單會照你的條件挑，和回測、實盤追蹤用的預設條件不同。");
    const wait = H.rows.filter((r) => blocked(r));
    let cost = 0, mkt = 0;
    const rows = H.rows.map((r, i) => {
      const s = byCode[r.code], c = costOf(r), v = pl.value(r) - sellFee(pl.value(r)) + (r.div || 0) + dueCash(r), why = exitWhy(s), wrong = wait.includes(r);
      if (s && !wrong) { cost += c; mkt += v; }
      return `<tr><td class="l">${s ? stockLink(s) : `<b>${esc(r.code)}</b> <span class="muted">無資料</span>`}</td><td>${r.date ? esc(r.date) : `<input type="date" data-date="${i}" title="填了才能檢查除權息與分割">`}</td><td>${fmt(r.px)}</td>
        <td>${sharesTxt(r.shares)}</td><td>${s ? fmt(s.close) : "–"}</td><td>${money(pl.value(r))}</td><td>${wrong ? '<span class="muted">先確認股數</span>' : s ? `${sgn(v - c)}（${pct((v / c - 1) * 100, 1)}）` : "–"}</td>
        <td>${pl.total > 0 && !wait.length ? fmt((pl.value(r) / pl.total) * 100, 1) + "%" : "–"}</td>
        <td>${!s ? '<span class="muted">請自行判斷</span>' : why ? `<span class="tag bad">${pl.off || early || (td && td.old) ? `${why}，換股日還是這樣就賣` : `出場（${why}）`}</span>` : '<span class="tag ok">續抱</span>'}</td>
        <td>${selling === r ? `<span class="sellbox">賣 <input type="number" id="s-n" min="1" max="${r.shares}" value="${r.shares}"> 股，成交價 <input type="number" id="s-px" min="0" step="0.01" value="${s ? s.close : r.px}">
          <button class="ghost mini" id="s-ok">確認</button> <button class="ghost mini" id="s-no">取消</button></span>`
          : `<button class="ghost mini" data-sell="${i}">記錄賣出</button> <button class="ghost mini" data-del="${i}">刪除</button>`}</td></tr>`;
    }).join("");
    const big = pl.keeps.filter((r) => pl.total > 0 && pl.value(r) / pl.total >= 0.2);
    const bigHtml = big.length ? `<p class="hint">⚠ ${big.map((r) => `${byCode[r.code] ? stockLink(byCode[r.code]) : esc(r.code)} 佔 ${fmt((pl.value(r) / pl.total) * 100, 0)}%`).join("、")}，已超過一檔份額（1/${N_MAX}）的兩倍。規則是續抱不調整，但這檔大跌時對總資產的影響也會變大；要不要先賣一部分，請自行決定。</p>` : "";
    const sellHtml = pl.sells.map((r) => `<li><b>賣出</b> ${stockLink(byCode[r.code])} 全部 ${sharesTxt(r.shares)}　<span class="tag bad">${exitWhy(byCode[r.code])}</span></li>`).join("");
    const buyHtml = pl.buys.map((b) => `<li><b>買進</b> ${stockLink(b.s)} <b>${sharesTxt(b.n)}</b>　約 ${money(b.n * b.s.close)} 元（以收盤 ${fmt(b.s.close)} 估算）</li>`).join("");
    // 資料已經更新，但上一張清單還沒記錄：先顯示當時的清單
    const nameOf = (x) => (byCode[x.code] ? stockLink(byCode[x.code]) : esc(x.code)), stocks = (list) => list.map((x) => byCode[x.code]);
    const oldHtml = td && td.old ? `<p>這是 <b>${dayTxt(td.date)}</b>收盤算出、${td.exec ? dayTxt(td.exec) : "下一個交易日"}要做的清單。<b>記錄成交或清掉之後</b>，才會用新資料算下一次。</p>
      <ul class="todo">${[...td.sells, ...td.buys].map((x) => `<li><b>${x.side}</b> ${nameOf(x)} <b>${sharesTxt(x.n)}</b>　約 ${money(x.n * x.px)} 元（以當時收盤 ${fmt(x.px)} 估算）</li>`).join("")}</ul>
      ${indWarn([...stocks(H.rows.filter((r) => !td.sells.some((x) => x.code === r.code))), ...stocks(td.buys)], "照做之後，持股")}
      ${td.backup.length ? `<p>開盤漲停買不到時，依序改買：${td.backup.map(nameOf).join("、")}</p>` : ""}` : "";
    const none = !H.rows.length && !(H.cash > 0);
    // 除權息、分割、減資：列出建議數字，使用者確認後才寫進持股
    const evs = H.rows.flatMap((r) => pendingEvents(r).map((e) => ({ r, e })));
    const evText = (r, [d, kind, cash, k]) => {
      const nm = `${byCode[r.code] ? stockLink(byCode[r.code]) : esc(r.code)} ${+d.slice(5, 7)}/${+d.slice(8)} `;
      if (cash === null) return `${nm}<b>${kind === "減資" ? "減資並退還股款" : "同時配息和配股"}</b>，官方表格沒有分開列，請照券商通知填`;
      const c = cash ? `每股 ${fmt(cash, cash < 1 ? 4 : 2)} 元` : "";
      if (kind === "息") return `${nm}<b>除息</b>，${c}`;
      return `${nm}<b>${{ 權: "除權（配股）", 權息: "除權息", 分割: "股票分割", 減資: "減資" }[kind]}</b>，1 股變 ${+k.toFixed(4)} 股${c ? `，另發現金${c}` : ""}`;
    };
    const evHtml = evs.length || H.due.length ? `<div class="panel ev" id="ev-panel"><h3>🔔 除權息與股數變動 <small>確認後才會更新持股和現金</small></h3><ul class="todo">
      ${evs.map(({ r, e }, n) => `<li>${evText(r, e)}<br>
        ${evShares(e) ? `股數 ${sharesTxt(r.shares)} → <input type="number" min="1" data-evn="${n}" value="${e[3] === null ? "" : Math.floor(r.shares * e[3] + 1e-3)}"> 股　` : ""}
        ${e[2] !== 0 ? `實收現金 <input type="number" min="0" data-evc="${n}" value="${e[2] === null ? "" : Math.floor(r.shares * e[2])}"> 元　` : ""}
        <button class="ghost mini" data-evok="${n}">${evShares(e) ? "確認調整" : "已入帳"}</button> <button class="ghost mini" data-evno="${n}">之前已自己調整過</button></li>`).join("")}
      ${H.due.map((x, n) => `<li>${byCode[x.code] ? stockLink(byCode[x.code]) : esc(x.code)} ${+x.date.slice(5, 7)}/${+x.date.slice(8)} <b>除息</b>，還沒入帳<br>實收現金 <input type="number" min="0" data-duec="${n}" value="${x.cash}"> 元　<button class="ghost mini" data-dueok="${n}">已入帳</button></li>`).join("")}</ul>
      <p class="hint">現金股利通常在除息後一個多月才入帳，<b>真的收到再按「已入帳」</b>；在那之前會先算進總資產和損益，但不算可用現金。金額沒扣匯費和健保補充保費，請改成實際收到的數字。
        配股也要等一個多月才會進帳戶，進帳前那些股數還不能賣。</p></div>` : "";
    const noDate = H.rows.some((r) => !r.date);
    const listHtml = `
        <p>總資產 <b>${money(pl.total)}</b> 元，每檔分配 <b>${money(pl.slot)}</b> 元（1/${N_MAX}）。${pl.due > 0 ? `總資產包含還沒入帳的股利約 ${money(pl.due)} 元。` : ""}
          持股上限 <b>${pl.bear ? N_BEAR : N_MAX}</b> 檔${pl.bear ? "（0050 在 200 日均線下）" : ""}，續抱 ${pl.keeps.length} 檔、出場 ${pl.sells.length} 檔、可補 ${pl.room} 檔。${H.every === 2 && D.meta.biweek && !D.meta.provisional.w ? `這週是換股週，再下一次是 ${D.meta.biweek.next}。` : ""}</p>
        <ul class="todo">${sellHtml}${buyHtml}${!D.meta.chip_ok && pl.room ? "<li><b>還不能決定要買什麼</b>：法人資料還沒到齊。晚一點再執行 update.bat，買進清單就會出現。</li>" : sellHtml || buyHtml ? "" : "<li>這次不用買賣。</li>"}</ul>
        ${bigHtml}${indWarn([...stocks(pl.keeps), ...pl.buys.map((b) => b.s)], "照做之後，持股")}
        ${D.meta.chip_ok && pl.buys.length < pl.room ? `<p class="hint">可補 ${pl.room} 檔，但只列出 ${pl.buys.length} 檔：符合條件的股票或現金不夠，剩下的先放現金。</p>` : ""}
        ${pl.buys.some((b) => b.s.disp) ? '<p class="hint">標示「處置」的股票是分盤撮合，可能要先付全額款項。買不到或不想買，可以改買後面的候補。</p>' : ""}
        ${pl.buys.length && pl.backup.length ? `<p>開盤漲停買不到時，依序改買：${pl.backup.map(stockLink).join("、")}</p>` : ""}
        <p>照做之後，現金約剩 <b>${money(pl.cash)}</b> 元。${pl.traded > 0 ? `這次的手續費和證交稅約 <b>${money(pl.cost)}</b> 元，是買賣金額的 ${fmt((pl.cost / pl.traded) * 100, 2)}%。` : ""}</p>
        <p class="hint">股數用收盤價估算，實際成交價會不同。不到 1 張的部分要用零股下單，盤中零股 9:10 才開始撮合，成交價可能和開盤價有落差；單筆金額很小時，券商最低手續費的影響會變大。</p>`;
    el.innerHTML = `
      ${flash ? `<div class="ok-note">${flash}</div>` : ""}
      ${warn.map((w) => `<div class="rec-bear">⚠ ${w}</div>`).join("")}
      ${evHtml}
      <div class="panel"><h3>📋 換股清單 <small>依 ${td ? td.date : D.meta.date} 收盤計算，下一個交易日開盤執行</small></h3>
        ${oldHtml ? oldHtml : none ? '<p class="muted">先在最上面填總資金並按「分配」，這裡就會算出要買賣哪些股票。</p>' : wait.length ? `<p>${wait.map((r) => (byCode[r.code] ? stockLink(byCode[r.code]) : esc(r.code))).join("、")} 的股數有變動，<b>請先在上面確認</b>，總資產和每檔要買多少才會正確。</p>` : pl.off ? `<p><b>這週不用買賣。</b>你選的是每兩週換股，下一次換股日是 <b>${D.meta.biweek.next}</b>，當天收盤後更新資料再看清單。</p>
        <p>總資產 <b>${money(pl.total)}</b> 元，持有 ${pl.keeps.length} 檔。</p>` : early ? `<p><b>現在不用買賣。</b>這次的換股日是 <b>${dayTxt(D.meta.week_last)}</b>，當天晚上更新資料後再看清單。</p>
        <details class="bt-old"><summary>先看目前的預覽（到換股日可能會變，不要照著買賣）</summary>${listHtml}</details>`
        : H.skip === D.meta.date ? '<p>這次的清單已經清掉，等下一次換股日再看。<button class="ghost mini" id="todo-back">重新列出清單</button></p>' : listHtml}</div>
      ${recHtml()}
      <div class="table-wrap"><table><thead><tr>${["股票", "買進日", "買進均價", "股數", "收盤", "市值", "未實現損益", "佔總資產", "訊號", ""].map((t, i) => `<th class="nosort ${i ? "" : "l"}">${t}</th>`).join("")}</tr></thead>
        <tbody>${rows || '<tr><td colspan="10" class="empty">還沒有持股</td></tr>'}</tbody></table></div>
      <p class="hint">${H.rows.length ? `合計未實現損益 ${sgn(mkt - cost)} 元（已扣買賣手續費與證交稅，手續費照下面設定的折數，已計入上面提醒過的股利${wait.length ? "；不含股數待確認的股票" : ""}）。　` : ""}已實現損益 ${sgn(H.realized)} 元${noDate ? "<br>有持股沒填買進日，系統沒辦法提醒它的除權息和分割，請在表格裡補上。" : ""}</p>`;
    $("#h-cash").value = H.cash || "";
    $("#h-every").value = H.every;
    $("#h-disc").value = H.disc; $("#h-minfee").value = H.minfee;
    flash = "";
    $$("[data-r]", el).forEach((x) => x.addEventListener("input", () => {
      const f = x.dataset.f;
      (draft[x.dataset.r] = draft[x.dataset.r] || {})[f] = f === "on" ? x.checked : Number(x.value);
    }));
    if ($("#rec-save")) {
      $("#rec-day").addEventListener("change", (e) => (recDay = e.target.value));
      $("#rec-save").addEventListener("click", saveRec);
      $("#rec-drop").addEventListener("click", dropTodo);
    }
    if ($("#todo-back")) $("#todo-back").addEventListener("click", () => { H.skip = ""; saveHold(); renderHold(); });
    $$("[data-sell]", el).forEach((b) => b.addEventListener("click", () => {
      const r = H.rows[+b.dataset.sell];
      if (blocked(r)) { alert(`${r.code} 的股數有變動，請先在上面的「除權息與股數變動」確認。`); return; }
      selling = r;
      renderHold();
      $("#s-n").select();
    }));
    if ($("#s-ok")) {
      $("#s-no").addEventListener("click", () => { selling = null; renderHold(); });
      $("#s-ok").addEventListener("click", () => {
        const r = selling, n = Number($("#s-n").value), px = Number($("#s-px").value);
        if (!(Number.isInteger(n) && n > 0 && n <= r.shares) || !(px > 0)) { alert(`請填成交價，股數要在 1～${r.shares} 之間。`); return; }
        doSell(r, n, px);
        selling = null;
        saveHold(); renderHold();
      });
    }
    $$("[data-date]", el).forEach((x) => x.addEventListener("change", () => {
      if (!x.value) return;
      H.rows[+x.dataset.date].date = x.value;
      saveHold(); renderHold();
    }));
    $$("[data-evok]", el).forEach((b) => b.addEventListener("click", () => {
      const { r, e } = evs[+b.dataset.evok];
      const get = (k, none) => { const x = $(`[data-${k}="${b.dataset.evok}"]`, el); return !x ? none : x.value === "" ? NaN : Number(x.value); };
      const n = get("evn", r.shares), cash = get("evc", 0);
      if (!(Number.isInteger(n) && n > 0) || !(cash >= 0)) { alert("請填股數和實收現金；沒有發現金就填 0。"); return; }
      r.px = Math.round(((r.px * r.shares) / n) * 1e6) / 1e6;   // 總成本不變，換算成新的每股成本
      r.shares = n;
      r.div = (r.div || 0) + cash;
      H.cash = Math.round(H.cash + cash);
      markDone(r, e);
      saveHold(); renderHold();
    }));
    $$("[data-evno]", el).forEach((b) => b.addEventListener("click", () => {
      const { r, e } = evs[+b.dataset.evno];
      if (!confirm("不再提醒這一筆，持股和現金都不會改變。確定已經自己調整過了嗎？")) return;
      markDone(r, e);
      saveHold(); renderHold();
    }));
    $$("[data-dueok]", el).forEach((b) => b.addEventListener("click", () => {
      const x = H.due[+b.dataset.dueok], v = $(`[data-duec="${b.dataset.dueok}"]`, el).value, cash = Number(v);
      if (v === "" || !(cash >= 0)) return;
      const r = H.rows.find((y) => y.code === x.code);   // 實收和估算的差額也要反映在損益
      if (r) r.div = (r.div || 0) + cash - x.cash; else H.realized = Math.round(H.realized + cash - x.cash);
      H.cash = Math.round(H.cash + cash);
      H.due.splice(+b.dataset.dueok, 1);
      saveHold(); renderHold();
    }));
    $$("[data-del]", el).forEach((b) => b.addEventListener("click", () => {
      const r = H.rows[+b.dataset.del];
      if (!confirm(`刪除 ${r.code} 這筆紀錄？不會計入損益，也不會改變現金。`)) return;
      H.rows.splice(+b.dataset.del, 1);
      saveHold(); renderHold();
    }));
  }
  [["etf", 1], ["lev", 1], ["cash", 0], ["w", 0]].forEach(([k, shares]) => $("#c-" + k).addEventListener("change", (e) => {
    const x = Math.max(0, Number(e.target.value) || 0);
    if (shares) coreDivs();   // 之前的配息用原本的股數算
    H.core[k] = k === "w" ? Math.min(50, x) : shares ? Math.floor(x) : x;
    H.core.did = "";
    if (shares) Object.assign(H.core, { at: twToday(), todo: null });
    saveHold(); renderHold();
  }));
  $("#h-cash").addEventListener("change", (e) => { H.cash = Math.max(0, Number(e.target.value) || 0); saveHold(); renderHold(); });
  $("#h-every").addEventListener("change", (e) => { H.every = e.target.value === "2" ? 2 : 1; saveHold(); renderHold(); btRendered = false; renderBacktest(); });
  $("#h-disc").addEventListener("change", (e) => { const x = Number(e.target.value); H.disc = x > 0 && x <= 10 ? x : 10; saveHold(); renderHold(); });
  $("#h-minfee").addEventListener("change", (e) => { H.minfee = Math.max(0, Number(e.target.value) || 0); saveHold(); renderHold(); });
  $("#h-add").addEventListener("click", () => {
    const q = $("#h-code").value.trim(), px = Number($("#h-px").value), n = Math.floor(Number($("#h-n").value));
    const s = byCode[q] || S.find((x) => x.name === q), msg = $("#h-msg");
    if (!s) { msg.textContent = "找不到這檔股票。只支援上市櫃普通股，不含 ETF。"; return; }
    if (!(px > 0) || !(n > 0)) { msg.textContent = "請填買進價和股數（1 張 = 1000 股）。"; return; }
    const pay = n * px + buyFee(n * px), same = H.rows.find((r) => r.code === s.code);
    if (same && blocked(same)) { msg.textContent = `${s.code} 的股數有變動，請先在上面的「除權息與股數變動」確認，再加入新買的。`; return; }
    const deduct = $("#h-deduct").checked;
    if (deduct && pay > H.cash + 1) { msg.textContent = `現金不足：需要 ${money(pay)} 元，目前只有 ${money(H.cash)} 元。`; return; }
    // 從現金扣除＝剛買的，沒填買進日就當作今天（台灣時間）
    doBuy(s, n, px, $("#h-date").value || (deduct ? twToday() : ""), deduct);
    H.cash = Math.max(0, H.cash);
    saveHold(); renderHold();
    msg.textContent = `已加入 ${s.code} ${s.name} ${sharesTxt(n)}。`;
    ["#h-code", "#h-px", "#h-n"].forEach((k) => ($(k).value = ""));
  });
  function exportHold() {
    H.backup = twToday();
    saveHold(); renderToday();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(H, null, 1)], { type: "application/json" }));
    a.download = `我的持股_${H.backup}.json`;
    a.click();
  }
  $("#h-export").addEventListener("click", exportHold);
  $("#h-import").addEventListener("change", async (e) => {
    const f = e.target.files[0], msg = $("#h-msg");
    if (!f) return;
    try {
      const x = JSON.parse(await f.text());
      const good = x && isNum(x.cash) && Array.isArray(x.rows) && x.rows.every((r) => typeof r.code === "string" && r.px > 0 && r.shares > 0);
      if (!good) throw new Error("format");
      if ((H.rows.length || H.core.etf || H.core.lev) && !confirm("匯入會取代目前的持股紀錄，要繼續嗎？")) return;
      // 舊的備份沒有 0050／正2，保留目前填的；待辦清單不匯入，用現在的資料重新算
      H = { core: x.core ? cleanCore({ ...x.core, todo: null }) : H.core, todo: null, skip: isDay(x.skip) ? x.skip : "", backup: isDay(x.backup) ? x.backup : "", sat: x.sat >= 0 && x.sat <= 100 ? +x.sat : 20,
        cash: x.cash, realized: isNum(x.realized) ? x.realized : 0,
        disc: x.disc > 0 && x.disc <= 10 ? x.disc : H.disc, minfee: x.minfee >= 0 ? x.minfee : H.minfee, every: x.every === 2 ? 2 : x.every === 1 ? 1 : H.every,
        rows: x.rows.map((r) => ({ code: r.code, px: +r.px, shares: Math.floor(+r.shares), date: String(r.date || ""),
          ...(isNum(r.div) ? { div: r.div } : {}), ...(Array.isArray(r.done) ? { done: r.done.map(String) } : {}) })),
        due: (Array.isArray(x.due) ? x.due : []).filter((d) => d && isNum(d.cash)).map((d) => ({ code: String(d.code), date: String(d.date), cash: d.cash })) };
      saveHold(); renderHold();
      msg.textContent = "已匯入。";
    } catch (err) {
      msg.textContent = "這個檔案不是持股備份，沒有匯入。";
    } finally { e.target.value = ""; }
  });

  // ---------------- 實盤追蹤 ----------------
  function renderTrack() {
    const t = D.track, el = $("#track");
    if (!t) { el.innerHTML = '<div class="panel empty">還沒有紀錄，請執行 update.bat。</div>'; return; }
    const nm = (c) => (byCode[c] ? stockLink(byCode[c]) : esc(c));
    const has = isNum(t.total), of = t.official || {}, bi = t.biweek || {}, biWeek = Object.fromEntries((bi.weeks || []).map((w) => [w.date, w]));
    const ofWeek = Object.fromEntries((of.weeks || []).map((w) => [w.date, w]));
    const bk = t.breakout || {}, bkWeek = Object.fromEntries((bk.weeks || []).map((w) => [w.date, w]));
    const wkly = [["bw", "每週檢查，跌破季線才賣"], ["b90", "每週檢查，再加營收達近一年最高的 90%"]].map(([k, name]) => ({ k, name, ...((bk.weekly || {})[k] || {}) })).filter((x) => x.start);
    const wkWeek = Object.fromEntries(wkly.map((x) => [x.k, Object.fromEntries(x.weeks.map((w) => [w.date, w]))]));
    const bkRow = (name, x, lt, note) => `<tr><td class="l">${name}</td><td>${x.from || `<span class="muted">${x.start} 收盤後開始</span>`}</td><td>${pct(x.total)}</td><td>${pct(x.mdd)}</td><td>${pct(x.etf)}</td>
        ${lt && lt.slip ? `<td>${pct(lt.slip.total, 0)}</td><td>${pct(lt.slip.mdd, 0)}</td>` : "<td>–</td><td>–</td>"}<td class="l wrap">${x.signals.map(nm).join("、") || "沒有"}</td></tr>`;
    const LA = LT && LT.periods.all, LS = LT && LT.periods.seen;
    const holdTable = (rows) => `<div class="table-wrap"><table><thead><tr><th class="nosort l">股票</th><th class="nosort">買進日</th><th class="nosort">買進價</th><th class="nosort">收盤</th><th class="nosort">報酬</th></tr></thead>
        <tbody>${rows.map((x) => `<tr><td class="l">${nm(x.code)}</td><td>${x.entry}</td><td>${fmt(x.entry_px)}</td><td>${fmt(x.close)}</td><td>${pct(x.ret)}</td></tr>`).join("")}</tbody></table></div>`;
    const bkHtml = bk.start ? `<h4 class="bt-h">🔭 觀察中：領漲股突破 <small class="muted">只觀察，不影響網頁推薦；從 ${bk.start} 收盤後開始</small></h4>
      <div class="panel"><p>${isNum(bk.total) ? `累計 <b>${pct(bk.total)}</b>（${bk.from} 起，${bk.days} 個交易日），最大回撤 ${pct(bk.mdd)}，同期 0050 ${pct(bk.etf)}` : "還沒開始計算成績。"}</p>
        <p>${bk.asof} 收盤出現的訊號：${bk.signals.map(nm).join("、") || "沒有"}</p>
        <p class="hint"><b>進場</b>：收盤創 60 日新高、量是前 20 日均量 1.5 倍以上、近 60 日漲幅前 10%、法人 3 日買超、營收年增。<b>出場</b>：週級別轉空或跌破季線。每天收盤檢查，隔天開盤買賣，資金分配和大盤濾網與網頁推薦相同。<br>
          規則在 2026-12-23 固定，不用每天更新，漏掉的日子會自動用每日資料補算。${wkly.length ? `<br>
          <b>兩種每週版</b>（2026-12-30 固定）：進場條件相同，但只在每週最後交易日檢查，還在季線上就續抱，買賣金額約是每天檢查的三分之一；其中一種再要求月營收至少是近 12 個月最高的 90%。` : ""}<br>
          <b>先不要照著買</b>：${LT ? `長期檢驗（${ym(LT.periods.all.from)} 起）報酬 ${pct(LT.periods.all.bk_day.total, 0)}，高於 0050 的 ${pct(LT.periods.all.etf.total, 0)}，但中途最多跌過 ${pct(LT.periods.all.bk_day.mdd, 0)}（0050 ${pct(LT.periods.all.etf.mdd, 0)}），買賣各多 ${fmt(LT.slip, 1)}% 滑價時報酬只剩 ${pct(LT.periods.all.bk_day.slip.total, 0)}。` : ""}多賺的部分還不能排除是運氣。${LA && LA.b90_split ? `
          兩種每週版是看過全部資料後才挑的，成績更偏樂觀：加營收條件的版本 2024/3 之後，每週最後交易日換股計入滑價是 ${pct(LS.b90_fri.slip.total, 0)}，0050 是 ${pct(LS.etf.total, 0)}，最大回撤卻有 ${pct(LS.b90_fri.slip.mdd, 0)}。` : ""}</p>
        ${wkly.length ? `<div class="table-wrap"><table><thead><tr><th class="nosort l" rowspan="2">版本</th><th class="nosort" colspan="4">實盤追蹤</th><th class="nosort" colspan="2">${LA ? `長期檢驗（${ym(LA.from)} 起，計入滑價）` : "長期檢驗"}</th><th class="nosort l" rowspan="2">${bk.asof} 收盤的訊號</th></tr>
          <tr><th class="nosort">起算</th><th class="nosort">累計</th><th class="nosort">最大回撤</th><th class="nosort">同期 0050</th><th class="nosort">總報酬</th><th class="nosort">最大回撤</th></tr></thead>
          <tbody>${bkRow("每天檢查（原版）", bk, LA && LA.bk_day)}${wkly.map((x) => bkRow(x.name, x, LA && LA[x.k + "_fri"])).join("")}</tbody></table></div>
        <p class="hint">長期檢驗的每週版用每週最後交易日換股，和這裡的追蹤相同。</p>` : ""}</div>
      ${bk.holdings.length ? `<h4 class="bt-h">突破（每天檢查）目前持股</h4>${holdTable(bk.holdings)}` : ""}
      ${wkly.filter((x) => x.holdings.length).map((x) => `<h4 class="bt-h">突破（${x.name}）目前持股</h4>${holdTable(x.holdings)}`).join("")}` : "";
    el.innerHTML = `<div class="panel"><h3>📒 實盤追蹤 <small>從 ${t.started} 開始，每次更新自動記下當時的推薦，之後不再修改</small></h3>
      ${has ? `<div class="mk-grid"><div class="mk-main"><div class="muted">網頁推薦（${t.from} 起，${t.days} 個交易日）</div><div class="big">${pct(t.total)}</div><div>最大回撤 ${pct(t.mdd)}</div></div>
        <div><div class="muted">對照組：只用官方產業</div><div class="big">${pct(of.total)}</div><div>最大回撤 ${pct(of.mdd)}</div></div>
        ${isNum(bk.total) ? `<div><div class="muted">觀察中：領漲股突破</div><div class="big">${pct(bk.total)}</div><div>最大回撤 ${pct(bk.mdd)}</div></div>` : ""}
        ${isNum(bi.total) ? `<div><div class="muted">每兩週換股（${bi.from} 起）</div><div class="big">${pct(bi.total)}</div><div>最大回撤 ${pct(bi.mdd)}，同期 0050 ${pct(bi.etf)}</div></div>` : ""}
        <div><div class="muted">同期 0050</div><div class="big">${pct(t.etf)}</div></div>
        <div><div class="muted">網頁推薦 − 0050</div><div class="big">${pct(t.total - t.etf)}</div></div></div>`
      : `<p>${t.weeks.length ? "第一份換股名單已記錄，下一個交易日開盤後開始計算成績。" : `已記錄 ${t.snaps} 天的推薦。等本週最後一個交易日的名單記錄後，就會開始計算成績。`}</p>`}
      ${t.missed ? `<p class="hint">有 ${t.missed} 週沒有在開盤前更新，那幾週不買新股，只執行續抱與出場。</p>` : ""}
      ${t.rule_changes && t.rule_changes.length ? `<p class="hint">選股規則或自訂族群在 ${t.rule_changes.join("、")} 有變更，變更前後的成績不能當成同一套規則。</p>` : ""}
      <p class="hint">這裡和回測不同：名單是當時記下的，不受之後改規則影響，所以最能反映策略真正的表現。
        不到半年的成績大多是運氣，建議累積半年到一年，再拿來判斷要不要繼續用。
        每週最後一個交易日 16:30 之後、下一個交易日 9:00 之前要更新一次，當週才算數。成績已扣交易成本，策略和 0050 都以股利再投入計算；買進時每檔投入 1/${t.port_n} 資金，之後放著不調整。<br>
        對照組的規則相同，只是族群改用官方產業分類。如果網頁推薦長期贏過對照組，才代表自訂的概念股族群真的有用。<br>
        每兩週換股用同一份網頁推薦名單，只在換股週買賣，中間那週不動。第一次換股決定日是 2026-12-31，${isNum(bi.total) ? "比每週換股晚一週開始，要和它自己的「同期 0050」比" : "之後才會開始有成績"}。</p></div>
      ${bi.holdings && bi.holdings.length ? `<h4 class="bt-h">每兩週換股帳戶目前持股 <small class="muted">${bi.asof} 收盤</small></h4>${holdTable(bi.holdings)}` : ""}
      ${t.holdings.length ? `<h4 class="bt-h">追蹤帳戶目前持股 <small class="muted">${t.asof} 收盤</small></h4>${holdTable(t.holdings)}` : ""}
      ${bkHtml}
      ${t.weeks.length ? `<h4 class="bt-h">每週紀錄</h4><div class="table-wrap"><table><thead><tr><th class="nosort l">換股決定日</th><th class="nosort">記錄時間</th><th class="nosort">大盤</th><th class="nosort">網頁推薦累計</th><th class="nosort">每兩週累計</th><th class="nosort">對照組累計</th><th class="nosort">突破累計</th>${wkly.map((x) => `<th class="nosort">${{ bw: "突破每週版累計", b90: "突破每週版＋營收 90% 累計" }[x.k]}</th>`).join("")}<th class="nosort">0050 累計</th><th class="nosort l">當時推薦前 ${t.port_n} 名</th></tr></thead>
        <tbody>${[...t.weeks].reverse().map((w) => `<tr><td class="l">${w.date}</td><td>${w.at || '<span class="muted">漏記</span>'}</td><td>${w.bear ? "空頭" : "多頭"}</td><td>${pct(w.nav)}</td><td>${pct((biWeek[w.date] || {}).nav)}</td><td>${pct((ofWeek[w.date] || {}).nav)}</td><td>${pct((bkWeek[w.date] || {}).nav)}</td>${wkly.map((x) => `<td>${pct((wkWeek[x.k][w.date] || {}).nav)}</td>`).join("")}<td>${pct(w.etf)}</td><td class="l wrap">${w.picks.map(nm).join("、") || "–"}</td></tr>`).join("")}</tbody></table></div>` : ""}
      <h4 class="bt-h">最近一次記錄 <small class="muted">資料日 ${t.latest.date}，記錄於 ${t.latest.at}</small></h4>
      <div class="panel">${t.latest.picks.map((x, i) => `${i + 1}. ${nm(x[0])}`).join("　") || "當天沒有符合條件的股票"}
        ${t.latest.official ? `<p class="hint">對照組：${t.latest.official.map((x, i) => `${i + 1}. ${nm(x[0])}`).join("　") || "沒有符合條件的股票"}</p>` : ""}</div>`;
  }

  // ---------------- 說明 ----------------
  $("#help").innerHTML = `
    <h4>☀ 日出日落（蔡正華分析師理論，依公開資料整理）</h4>
    <ul><li><b>日出</b>：收盤價站上「前一根 K 線最高價」→ 空翻多。</li>
      <li><b>日落</b>：收盤價跌破「前一根 K 線最低價」→ 多翻空。</li>
      <li>狀態延續到出現反向訊號為止；多方中再出現站上前高只是延續，不算新的日出。</li>
      <li><b>續航力</b>：翻轉後 3 根 K 線內沒出現反向訊號、且收盤沒跌回翻轉 K 棒低點（日落則為沒站回高點）＝確認；未滿 3 根＝觀察中。</li>
      <li>週、月級別用週 K、月 K 判斷；當週/當月尚未結束時以「到今天為止」的 K 棒計算，標示 * 或「暫定」。</li></ul>
    <h4>🔥 資金流向族群熱度</h4>
    <p>每個族群（官方產業別＋config/concepts.json 自訂概念股）計算近 3 個交易日的：法人合計買超金額、成員平均漲幅、成交金額相對前 20 日的放大倍數、上漲家數比例；
      每項換算成在所有族群中的百分位（0~100）後依權重加總。只計入成員 ≥ 3 檔的族群。</p>
    <h4>🚀 族群帶動推薦</h4>
    <p>在熱度前 N 名族群中，找出漲幅沒有超過族群平均、日級別剛翻日出或週級別多方、法人 3 日買超、月級別多方、站上季線，而且最新月營收至少有近 12 個月最高值 80% 的個股，依分數排序。</p>
    <p>規則依歷史資料的因子拆解訂定，並用 3 年資料分兩段比較（近 1 年與之前約 2 年；兩段都參與過挑選，不算真正的樣本外）：
      族群熱度、法人買超、<b>投信 3 日買超（排序優先）</b>、<b>營收年增 &gt; 0</b>、週／月多方、站上季線，在兩段期間都有幫助；KD、RSI&gt;60、接近 52 週新高只在其中一段有效，不納入；日級別剛翻日出只在近 1 年有效；
      RSI 40~60、MACD 縮腳、布林中軌附近沒有幫助甚至較差，因此不列入。</p>
    <p><b>營收接近一年新高</b>（2026-12-29 新增）：沒被推薦的股票也看得到「營收愈接近新高、之後表現愈好」的現象，所以加入。但 2026-12-30 修正回測資料後，幫助比當初算的小：
      2019 年至今加計滑價、分五天換股是 +317% → +370%，只看 2024/3 之後反而是 +93% → +70%。
      它是看過全部資料後才選的，有沒有用要看之後的實盤追蹤。</p>
    <p><b>同分時的順序</b>：先看營收接近近一年新高的程度，再看法人 3 日買超佔成交金額的比例（2026-12-30 以前是代號小的優先）。這是為了公平，不是為了提高報酬：
      和隨機排序比，成績沒有比較好。同分很常見，隨機換順序就能讓每週五換股的成績在 +409%～+607% 之間變動，所以<b>報酬數字看個大概就好</b>。</p>
    <p><b>持有規則</b>：買進後每週最後一個交易日收盤檢查，還在季線上就續抱，跌破就在下個交易日開盤賣出。平日不用動作。每週全部換成新名單的成本太高，較早期間會由賺轉賠。
      </p>
    <p><b>長期檢驗</b>：用 2019 年至今的資料檢查，含已下市股票，只用官方產業分類。
      結論是目前沒有可靠證據顯示能贏過 0050，建議當觀察名單，核心資金放大盤。</p>
    <h4>📉 資金流出</h4>
    <p>族群帶動推薦的反向版：找出法人賣超且下跌的族群，再列出其中週級別轉空、跌破季線的個股。用來避開弱勢股和檢查持股；歷史資料看不出放空能穩定獲利。</p>
    <h4>🧭 大盤趨勢</h4>
    <p>以 0050 是否站上 200 日均線判斷長期趨勢。用 1999 年至今的大盤檢驗，「跌破就空手」能把最大回撤減少一半左右，但不會多賺，長期多頭時還會少賺很多。
      詳細數字在大盤趨勢區塊的「長期檢驗」。這是核心部位的參考，個股推薦適合作為小比例的衛星部位。</p>
    <h4>📌 今天要做什麼</h4>
    <p>首頁最上方直接寫今天要不要買賣、下次哪天要看。換股日和 0050／正2 檢查日的清單會<b>保留到你記錄成交或按「清掉清單」為止</b>，隔天資料更新也不會不見。</p>
    <h4>💼 我的持股</h4>
    <p><b>總資金</b>：填一個總數和選股比例（預設 20%），按「分配」就會分成 0050／正2 和選股兩份現金。總數要包含手上已經有的股票；只會調整現金，不會為了比例要你賣股票。</p>
    <p><b>記錄成交</b>：有清單時會出現一張表，買賣完把成交價填進去，一次存好。沒有成交的取消勾選；買到候補的話，勾候補那一列。</p>
    <p><b>0050／正2 試算</b>：每月最後一個交易日收盤檢查一次。0050 站上 200 日線，核心部位放七成 0050、三成正2（比例可調）；跌破就把正2 全部換回 0050，不留現金。
      平常放著不調整，每年 12 月那次檢查再調回比例。過去能贏過 0050 是因為多承擔風險，跌的時候也會比較深。</p>
    <p><b>換股頻率</b>可以選每週或每兩週。每兩週是隔週才照規則檢查一次，中間那週不買也不賣，跌破季線也等到換股日再處理。好處是少操作一半、買賣少一到兩成，回測看不出哪一種賺得比較多：每兩週只要起點錯開一週，成績就差很多（見推薦頁的長期檢驗）。不要看哪邊漂亮就換來換去，那樣兩種規則都不算。</p>
    <p>資料只存在這台電腦的瀏覽器，清除瀏覽資料會一併刪除；超過 30 天沒有備份，首頁會提醒。
      持股（包括 0050）遇到除權息、股票分割或減資時，頁面會列出建議的股數和金額，按確認後才會更新。</p>
    <p><b>同產業太集中</b>：換股清單或推薦名單裡，同一個產業有 3 檔以上、而且佔四成以上時會提醒。只是提醒，名單照規則不變。</p>
    <h4>📒 實盤追蹤</h4>
    <p>每次更新會把當時的推薦追加到 <b>track/picks.jsonl</b>，不再修改，用來檢驗規則對未來是否真的有效。請不要手動編輯或刪除這個檔案。</p>
    <h4>🔄 更新資料</h4>
    <p>雙擊一次 <b>auto_on.bat</b>，之後平日 20:30 會在背景自動更新（電腦當時沒開，下次開機登入後補跑），打開或重新整理這一頁就是新資料；要關閉就雙擊 <b>auto_off.bat</b>。
      想早點看，可以在 16:30 以後（三大法人資料公布後）自己雙擊 <b>update.bat</b>。自訂概念股請編輯 <b>config/concepts.json</b>，新聞關鍵字在 <b>config/news_keywords.json</b>。</p>
    <h4>⚠ 限制</h4>
    <ul><li>K 線與指標已還原除權息、股票分割與減資，所以過去的價格會比當時實際看到的低；最新收盤價不受影響。</li>
      <li><b>概念股族群有後見之明</b>：config/concepts.json 是現在才整理的，近 3 年回測會因此偏高，請以不含概念股的「長期檢驗」為準。</li>
      <li>月 K 只有約 36 根，月級別 MACD 前段數值較不準；新上市股票會標示「資料不足」。</li>
      <li>消息面只看標題與摘要的關鍵字，無法理解語意。</li></ul>`;

  // ---------------- 事件綁定 ----------------
  function switchTab(name) {
    $$("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
    if (name === "rec" && btRedraw) btRedraw();
    if (name === "out") renderOut();     // 權重、持股、自選股可能剛改過
    if (name === "hold") renderHold();   // 推薦條件可能剛改過
  }
  $$("nav button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

  $$("[data-w]").forEach((inp) => {
    const k = inp.dataset.w;
    inp.value = P[k];
    inp.nextElementSibling.textContent = P[k];
    inp.addEventListener("input", () => {
      P[k] = +inp.value; inp.nextElementSibling.textContent = P[k]; save(); renderGroups(); renderRec();
    });
  });
  $("#g-type").addEventListener("change", renderGroups);
  $("#w-reset").addEventListener("click", () => {
    ["w_inst", "w_ret", "w_vol", "w_up"].forEach((k) => (P[k] = DEFAULTS[k]));
    save();
    $$("[data-w]").forEach((inp) => { inp.value = P[inp.dataset.w]; inp.nextElementSibling.textContent = P[inp.dataset.w]; });
    renderGroups(); renderRec();
  });
  $$("[data-p]").forEach((inp) => {
    const k = inp.dataset.p;
    if (inp.type === "checkbox") inp.checked = !!P[k]; else inp.value = P[k];
    inp.addEventListener("change", () => {
      P[k] = inp.type === "checkbox" ? inp.checked : Number(inp.value);
      save(); renderRec(); renderOut();
    });
  });
  $("#o-reset").addEventListener("click", () => {
    ["out_groups", "out_month"].forEach((k) => (P[k] = DEFAULTS[k]));
    save();
    $$('[data-p^="out_"]').forEach((inp) => { if (inp.type === "checkbox") inp.checked = P[inp.dataset.p]; else inp.value = P[inp.dataset.p]; });
    renderOut();
  });
  $("#p-reset").addEventListener("click", () => {
    Object.keys(DEFAULTS).filter((k) => !k.startsWith("w_") && !k.startsWith("out_")).forEach((k) => (P[k] = DEFAULTS[k]));
    save();
    $$("[data-p]").forEach((inp) => { if (inp.type === "checkbox") inp.checked = !!P[inp.dataset.p]; else inp.value = P[inp.dataset.p]; });
    renderRec();
  });
  $$("[data-f]").forEach((el) => el.addEventListener(el.type === "text" ? "input" : "change", () => renderScreen()));
  $("#f-reset").addEventListener("click", () => {
    $$("[data-f]").forEach((el) => (el.type === "checkbox" ? (el.checked = false) : (el.value = "")));
    renderScreen();
  });
  document.addEventListener("click", (e) => {
    const a = e.target.closest(".open, tr.click[data-code]");
    if (a && a.dataset.code) { e.preventDefault(); openDetail(a.dataset.code); }
  });
  const closeModal = () => { $("#modal").classList.add("hidden"); minStop(); if (chart) { chart.remove(); chart = null; } };
  $("#modal-close").addEventListener("click", closeModal);
  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

  // ---------------- 標頭 ----------------
  const m = D.meta;
  $("#meta").innerHTML = `資料日期 <b>${m.date}</b>　法人 <b>${m.chip_date || "–"}</b>${m.chip_ok ? "" : '<span class="badge warn">法人資料未更新</span>'}
    ${D.market ? `<span class="badge ${D.market.above ? "" : "warn"}" title="0050 相對 200 日均線">0050 ${D.market.above ? "▲站上" : "▼跌破"} 200 日線</span>` : ""}
    ${m.provisional.w ? '<span class="badge warn">週K暫定</span>' : ""}${m.provisional.m ? '<span class="badge warn">月K暫定</span>' : ""}
    　<span title="歷史資料起始 ${m.history_from}">更新於 ${m.generated}</span>`;

  // 資料過期、名單漏記的提醒（依證交所休市日曆判斷）
  function autoSoon(miss, now = Date.now()) {   // 只差今天、還沒到自動更新的時間
    return !!m.auto && miss.length === 1 && now < Date.parse(`${miss[0]}T21:00:00+08:00`);
  }
  function notices(now) {
    const ss = m.sessions || [], at = (d, t) => new Date(`${d}T${t}:00+08:00`), md = (d) => `${+d.slice(5, 7)}/${+d.slice(8)}`;
    const week = (d) => Math.floor((Date.parse(d) / 86400000 + 3) / 7), all = [m.date, ...ss], out = [];
    if (!m.chip_ok) out.push(`${md(m.date)} 的法人買賣超還沒到齊（目前到 ${m.chip_date ? md(m.chip_date) : "–"}），<b>資金流向、推薦、資金流出和買進清單都還不能用</b>。法人資料通常 16:30 以後公布，請晚一點再執行 update.bat。`);
    const miss = ss.filter((d) => now >= at(d, "16:30"));
    const soon = autoSoon(miss, +now);
    if (soon) out.push(`${md(miss[0])} 的資料還沒更新，20:30 會自動更新，之後重新整理這一頁。想早點看的話，現在執行 update.bat 也可以。`);
    else if (miss.length) out.push(`資料停在 ${md(m.date)}，之後已經有 ${miss.length}${miss.length === ss.length ? " 個以上的" : " 個"}交易日，下面的名單和訊號都過期了。請執行 update.bat。`);
    // 每週最後交易日的名單要在下個交易日開盤前記錄才算數
    for (let i = 0; i + 1 < all.length; i++) {
      const d = all[i], nx = all[i + 1];
      const noRec = i ? now >= at(d, "16:30") : D.track && D.track.latest && D.track.latest.date < d;
      if (noRec && !(soon && i) && week(d) !== week(nx) && now < at(nx, "09:00")) out.push(`${md(d)}（該週最後交易日）的換股名單還沒記錄，請在 <b>${md(nx)} 09:00 前</b>${i ? "" : "再"}執行 update.bat，錯過就不會算進實盤追蹤。`);
    }
    return out;
  }
  $("#notice").innerHTML = notices(new Date()).map((x) => `<div class="rec-bear">⚠ ${x}</div>`).join("");
  window.__notices = notices;   // 測試用

  renderMarket();
  renderGroups();
  renderRec();
  renderOut();
  renderScreen();
  renderWatch();
  renderHold();
  renderTrack();
})();
