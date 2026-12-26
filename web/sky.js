// 星图：四颗星对应四家模型。球的大小看近 5 小时的调用次数；光晕和光点只在真的有任务在跑时出现。
// full 是面板用的整屏版本，带名字和刻度；另一种是首页背后的安静版本。
export const IDS = ["claude", "gpt", "gemini", "deepseek"];

export function sky(canvas, { full }) {
  const ctx = canvas.getContext("2d"), still = matchMedia("(prefers-reduced-motion: reduce)");
  let data = { bodies: [], live: [], says: {} }, yaw = 0.5, tilt = 0.5, zoom = 1, spin = 0, timer = 0, last = 0, drag = null, seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  const stars = Array.from({ length: full ? 420 : 170 }, () => ({ a: rnd() * 6.283, y: rnd() * 2 - 1, r: 0.35 + rnd() * 0.9, s: 0.4 + rnd() * 1.1, o: 0.15 + rnd() * 0.65 }));
  const mix = (c, to, p) => `color-mix(in srgb, ${c} ${100 - p}%, ${to})`;

  function draw(t = 0) {
    const css = getComputedStyle(canvas), v = (n) => css.getPropertyValue(n).trim(), w = canvas.clientWidth, H = canvas.clientHeight, dpr = devicePixelRatio || 1;
    if (!w || !H) return;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(H * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(H * dpr); }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, H);
    const ink = v("--ink"), line = v("--line"), cx = w / 2, cy = H * (full ? 0.43 : 0.25), R = full ? Math.min(w * 0.23, H * 0.36) : Math.min(w * 0.33, H * 0.36, 300), F = R * 3.2;
    const place = (angle, r, y = 0) => {
      const a = angle + yaw, x = Math.cos(a) * r, z = Math.sin(a) * r, depth = z * Math.cos(tilt) - y * Math.sin(tilt), k = (F / (F - depth)) * zoom;
      return { x: cx + x * k, y: cy + (y * Math.cos(tilt) + z * Math.sin(tilt)) * k, k, depth };
    };
    for (const s of stars) { const a = s.a + yaw * 0.12 + spin * 0.02; ctx.globalAlpha = s.o * (full ? 1 : 0.6); ctx.fillStyle = ink; ctx.fillRect(((a / 6.283) % 1) * w, ((s.y + 1) / 2) * H, s.s, s.s); }
    const ringAt = (r, alpha, ticks) => {
      ctx.globalAlpha = alpha; ctx.strokeStyle = line; ctx.lineWidth = 1; ctx.beginPath();
      for (let i = 0; i <= 120; i++) { const p = place((i / 120) * 6.283, r); i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y); }
      ctx.stroke();
      if (ticks) { ctx.beginPath(); for (let i = 0; i < 72; i++) { const a = (i / 72) * 6.283, p = place(a, r), q = place(a, r * (i % 6 ? 1.025 : 1.06)); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); } ctx.stroke(); }
    };
    ringAt(R, 1, full); if (full) { ringAt(R * 0.62, 0.7); ringAt(R * 0.3, 0.5); ringAt(R * 1.45, 0.55); }
    const most = Math.max(1, ...data.bodies.map((b) => b.calls_5h)), unit = full ? Math.min(1.15, R / 230) : 0.5;
    const at = data.bodies.map((b, i) => { const p = place(spin * 0.2 + (i * Math.PI * 2) / data.bodies.length, R); return { b, p, r: (20 + 24 * Math.sqrt(b.calls_5h / most)) * unit * p.k, c: v(`--${b.id}`), busy: data.live.some((x) => x.body === b.id) }; });
    const lead = at[0];
    for (const x of at) {
      if (x === lead || !x.busy) continue;
      const a = lead.p, b = x.p, mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2 - R * 0.25;
      ctx.strokeStyle = x.c; ctx.globalAlpha = 0.55; ctx.lineWidth = 1.6; ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.quadraticCurveTo(mx, my, b.x, b.y); ctx.stroke(); ctx.globalAlpha = 1; ctx.fillStyle = x.c;
      for (let n = 0; n < 4; n++) { const u = still.matches ? (n + 1) / 5 : (t / 1700 + n / 4) % 1, q = 1 - u; ctx.beginPath(); ctx.arc(q * q * a.x + 2 * q * u * mx + u * u * b.x, q * q * a.y + 2 * q * u * my + u * u * b.y, 2.6, 0, 7); ctx.fill(); }
    }
    for (const { b, p, r, c, busy } of [...at].sort((m, n) => m.p.depth - n.p.depth)) {
      const on = b.state === "ready", far = busy ? 2.4 : 1.55, halo = ctx.createRadialGradient(p.x, p.y, r * 0.8, p.x, p.y, r * far);
      halo.addColorStop(0, mix(c, "transparent", busy ? 40 : 72)); halo.addColorStop(1, "transparent"); ctx.globalAlpha = on ? 1 : 0.3;
      ctx.fillStyle = halo; ctx.beginPath(); ctx.arc(p.x, p.y, r * far, 0, 7); ctx.fill();
      const g = ctx.createRadialGradient(p.x - r * 0.4, p.y - r * 0.45, r * 0.05, p.x, p.y, r);
      g.addColorStop(0, mix(c, "white", 45)); g.addColorStop(0.45, c); g.addColorStop(1, mix(c, "#04070d", 82)); ctx.fillStyle = g; ctx.beginPath(); ctx.arc(p.x, p.y, r, 0, 7); ctx.fill();
      if (full) {
        ctx.globalAlpha = on ? 0.24 : 0.1; ctx.strokeStyle = "white"; ctx.lineWidth = 0.8;
        for (const f of [-0.55, 0, 0.55]) { const e = Math.sqrt(1 - f * f); ctx.beginPath(); ctx.ellipse(p.x, p.y + f * r, r * e, r * 0.2 * e, 0, 0, Math.PI); ctx.stroke(); }
        for (let i = 0; i < 3; i++) { const m = Math.cos(spin * 3 + (i * Math.PI) / 3); ctx.beginPath(); ctx.ellipse(p.x, p.y, Math.abs(m) * r, r, 0, m > 0 ? -1.57 : 1.57, m > 0 ? 1.57 : 4.71); ctx.stroke(); }
        ctx.globalAlpha = 1; ctx.textAlign = "center"; ctx.fillStyle = ink; ctx.font = '600 14px Bahnschrift,"Microsoft YaHei UI",sans-serif'; ctx.fillText(b.label, p.x, p.y + r + 20);
        if (data.says[b.id]) { ctx.fillStyle = busy ? c : v("--soft"); ctx.font = '12.5px "Microsoft YaHei UI",sans-serif'; ctx.fillText(data.says[b.id], p.x, p.y + r + 38); }
      }
    }
    ctx.globalAlpha = 1;
  }
  function loop(t) {
    timer = 0;
    if (!canvas.isConnected || still.matches) return; // 离开页面就停，不白费电
    if (t - last > 33) { spin += Math.min(0.05, (t - last) / 1000) * (data.live.length ? 0.6 : 0.2); last = t; draw(t); }
    timer = requestAnimationFrame(loop);
  }
  if (full) {
    canvas.addEventListener("pointerdown", (e) => { canvas.setPointerCapture(e.pointerId); drag = [e.clientX, e.clientY, yaw, tilt]; });
    canvas.addEventListener("pointermove", (e) => { if (!drag) return; yaw = drag[2] - (e.clientX - drag[0]) / 260; tilt = Math.max(0.12, Math.min(1.35, drag[3] + (e.clientY - drag[1]) / 300)); draw(last); });
    for (const n of ["pointerup", "pointercancel"]) canvas.addEventListener(n, () => (drag = null));
    canvas.addEventListener("dblclick", () => { yaw = 0.5; tilt = 0.5; zoom = 1; draw(last); });
    canvas.addEventListener("wheel", (e) => { e.preventDefault(); zoom = Math.max(0.6, Math.min(1.6, zoom * (e.deltaY < 0 ? 1.07 : 0.94))); draw(last); }, { passive: false });
  }
  addEventListener("resize", () => canvas.isConnected && draw(last));
  return (next) => { data = next; draw(last); if (!timer) timer = requestAnimationFrame(loop); };
}
