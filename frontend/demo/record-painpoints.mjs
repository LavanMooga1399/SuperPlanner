#!/usr/bin/env node
/**
 * Records the "Production planning without the firefighting" video: customer pain point -> how SuperPlanner resolves
 * it, on the fictional `meddev_m10` organisation sample (Quebec City plant = meddev_m8, a US needle plant, a US DC and
 * the network workspace). Same pipeline as record-demo.mjs (lib.mjs servers, captions, cards, pointer); see README.
 *
 *   node demo/record-painpoints.mjs [--out ../docs/demo] [--only 1,4] [--pace 1.15] [--keep-servers]
 *
 * Writes superplanner-painpoints.mp4 (H.264, 1920x1080) and painpoints-scenes.json. All data, people and companies are
 * fictional; captions avoid compliance or validation claims.
 */
import { chromium } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import { API, BASE, CAPTION_INIT, Session, api, backendDir, caption, captionAtTop, card, frontendDir, glide, settle, startServers, uncard, useSession, waitRun } from "./lib.mjs";

const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : dflt;
};
const OUT = path.resolve(frontendDir, opt("out", "../docs/demo"));
const ONLY = opt("only", "") ? new Set(opt("only", "").split(",").map((s) => s.trim())) : null;
const VIEW = { width: 1440, height: 810 };
const OUT_SIZE = "1920x1080";
const PACE = Number(opt("pace", 1.15));
const PAINS = 9;
const GANTT_GROUP = opt("gantt-group", "ASSY");

/** Short holds are plain pauses; longer ones wait for the narration of the current beat to finish (plus a breath). */
const hold = async (page, ms) => {
  if (ms < 1000) return page.waitForTimeout(ms * PACE);
  const rest = (ctx.sayUntil ?? 0) - Date.now() + 500;
  return page.waitForTimeout(Math.max(rest, ms * PACE * 0.2));
};
const tid = (page, id) => page.getByTestId(id);

const ctx = {};
const PASSWORD = "fictional demo passphrase 2026";
const PLANNER = { email: "claire.gagnon@example.com", name: "Claire Gagnon" }; // fictional person
const ORG = { name: "Demo device network", slug: "demo-meddev" };

// ---------------------------------------------------------------- narration (voice-over)

/**
 * Voice-over, one entry per beat (`say(page, id)` in the scenes). Synthesised before recording with Piper when
 * `--piper <bin> --voice <model.onnx>` (or SP_TTS_PIPER / SP_TTS_VOICE) are given; each beat starts when the
 * previous one has finished, so the on-screen pacing follows the narration. Without a voice the video is silent.
 */
export const NARRATION = {
  title: "Production planning without the firefighting. Here are nine problems that planners in a medical-device plant face every week, and how SuperPlanner handles each one. All data shown is fictional.",
  p1: "Pain point one. Nobody can say which orders are late, or why. So every morning starts with phone calls and spreadsheets.",
  p1a: "The plant dashboard shows on-time delivery, capacity load, and material risk, in one place.",
  p1b: "One MRP run nets the forecast and customer orders through the bill of materials.",
  p1c: "And every late order explains itself: the limiting part, and the reason, down the BOM.",
  p1r: "The late list and its root cause are on screen in minutes.",
  p2: "Pain point two. Forecasts are guesses, and overrides live in someone's inbox.",
  p2a: "Statistical forecasts are fitted for each product from its shipment history, with no settings to tune.",
  p2b: "When the planner knows better, like a tender win, she overrides the month and records why.",
  p2r: "One forecast, with every override and its reason kept next to the number.",
  p3: "Pain point three. Stockouts on one product, excess on another, because safety stock was set by gut feel.",
  p3a: "SuperPlanner proposes safety stock per class, from forecast error, lead time, and a target service level.",
  p3b: "Nothing changes until a manager approves, with a recorded reason.",
  p3r: "Stock sits where the service risk actually is.",
  p4: "Pain point four. Capacity surprises. When a press goes down, the schedule gets rebuilt in spreadsheets.",
  p4a: "Here, a finite-capacity schedule on the real shifts is one click away.",
  p4b: "The Gantt chart shows each work centre, shift by shift, so bottlenecks are visible early.",
  p4c: "Need overtime? Re-run with it allowed, and compare the lateness saved against the overtime cost.",
  p4r: "Replanning becomes a re-run and a side-by-side comparison.",
  p5: "Pain point five. Changeovers and cleanroom cleaning quietly eat capacity.",
  p5a: "Rate planning groups flow-line production into campaigns, with changeovers and cleaning planned in.",
  p5b: "The campaign view shows long runs of one size, and every changeover, explicitly.",
  p5r: "Fewer changeovers, and their cost visible before the plan is published.",
  p6: "Pain point six. Sterilisation is the bottleneck nobody schedules.",
  p6a: "SuperPlanner plans E T O loads per chamber: the cycle, aeration, and QA release, on one timeline.",
  p6b: "Releasing a load is an electronic signature, and its lots come off hold straight away.",
  p6r: "Finished goods no longer wait unseen.",
  p7: "Pain point seven. Several plants, one customer, and tariffs that change overnight.",
  p7a: "The network view shows both plants, the distribution centre, and the lanes between them.",
  p7b: "In the monthly S and O P cycle, options like a new line or dual sourcing are compared side by side.",
  p7c: "And domestic-content tracking flags the lots that fall below a sourcing milestone.",
  p7r: "Sourcing, capacity, and duty exposure are weighed before you decide.",
  p8: "Pain point eight. Paper batch records hold up lot release.",
  p8a: "SuperPlanner assembles each device history record automatically, from shop-floor data.",
  p8b: "Review is by exception: the reviewer sees only the deviations, and gives each one a disposition.",
  p8c: "Release takes two signed steps, by two different people.",
  p8r: "QA reviews the exceptions, not the paperwork.",
  p9: "Pain point nine. Label mix-ups get found by the customer.",
  p9a: "Every print job is tied to its lot, its template, and its device identifier.",
  p9b: "Printed, used, and destroyed labels must reconcile, and any difference needs a signed explanation.",
  p9r: "Every printed label is accounted for before the lot ships.",
  end: "SuperPlanner. See what's late and why. Plan capacity and sterilisation. Weigh the network, and release lots by exception. Production planning, without the firefighting.",
};
const PIPER = opt("piper", process.env.SP_TTS_PIPER ?? "");
const VOICE_MODEL = opt("voice", process.env.SP_TTS_VOICE ?? "");
const DUR = {};

function synthesise(dir) {
  if (!PIPER || !VOICE_MODEL) {
    console.log("no --piper/--voice: recording without voice-over");
    return;
  }
  fs.mkdirSync(dir, { recursive: true });
  for (const [id, text] of Object.entries(NARRATION)) {
    const wav = path.join(dir, `${id}.wav`);
    execFileSync(PIPER, ["-m", VOICE_MODEL, "-f", wav, "--length-scale", "1.0", "--sentence-silence", "0.35"], { input: text, stdio: ["pipe", "ignore", "ignore"] });
    DUR[id] = Number(execFileSync("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav], { encoding: "utf8" }).trim());
  }
  ctx.voiceDir = dir;
  console.log(`voice-over: ${Object.keys(DUR).length} beats, ${Object.values(DUR).reduce((a, b) => a + b, 0).toFixed(0)} s of speech`);
}

/** Start narration beat `id` once the previous beat has finished; its start time is kept for the audio mix. */
async function say(page, id) {
  const wait = (ctx.sayUntil ?? 0) - Date.now();
  if (wait > 0) await page.waitForTimeout(wait);
  (ctx.voice ??= []).push({ id, t: (Date.now() - ctx.videoStart) / 1000 });
  ctx.sayUntil = Date.now() + ((DUR[id] ?? 2.5) + 0.3) * 1000;
}

async function sayDone(page, extra = 400) {
  const wait = (ctx.sayUntil ?? 0) - Date.now() + extra;
  if (wait > 0) await page.waitForTimeout(wait);
}

// ---------------------------------------------------------------- overlays: pain cards, result banner, callouts

const EXTRA_INIT = `(() => {
  const css = \`
    #sp-demo-card .eyebrow { margin: 0 0 18px; font-size: 18px; font-weight: 650; letter-spacing: 1.6px; text-transform: uppercase;
      color: var(--accent, #1f5fbf); }
    #sp-demo-card .cost { margin-top: 22px; padding: 14px 18px; border-radius: 8px; background: var(--surface-2, #f3f4f6);
      font-size: 22px; color: var(--text, #161b26); display: flex; gap: 12px; align-items: baseline; }
    #sp-demo-card .cost b { white-space: nowrap; }
    #sp-demo-card.pain h1 { font-size: 46px; line-height: 1.15; }
    #sp-demo-result { position: fixed; left: 50%; bottom: 96px; transform: translateX(-50%); z-index: 2147483000; max-width: min(1000px, 84vw);
      padding: 16px 26px; border-radius: 10px; background: var(--surface, #fff); color: var(--text, #161b26);
      border: 2px solid var(--accent, #1f5fbf); box-shadow: 0 10px 36px rgba(0,0,0,.22); display: flex; gap: 14px; align-items: center;
      font: 500 21px/1.35 var(--font, Inter, system-ui, sans-serif); pointer-events: none; transition: opacity .35s ease; }
    #sp-demo-result .tag { flex: none; display: inline-flex; align-items: center; gap: 6px; padding: 4px 12px; border-radius: 999px;
      background: var(--accent, #1f5fbf); color: #fff; font-weight: 650; font-size: 17px; letter-spacing: .4px; text-transform: uppercase; }
    .toaster { display: none !important; }
    .sp-demo-ripple { position: fixed; z-index: 2147483003; width: 16px; height: 16px; margin: -8px 0 0 -8px; border-radius: 50%;
      border: 2px solid var(--accent, #1f5fbf); pointer-events: none; animation: sp-ripple .55s ease-out forwards; }
    @keyframes sp-ripple { to { transform: scale(3.2); opacity: 0; } }
    .sp-demo-spot.inside span { top: 6px; left: 6px; }
    .sp-demo-spot { position: fixed; z-index: 2147482999; border: 3px solid var(--accent, #1f5fbf); border-radius: 10px; pointer-events: none;
      box-shadow: 0 0 0 4px rgba(31,95,191,.18); transition: opacity .3s ease; }
    .sp-demo-spot span { position: absolute; left: -3px; top: -32px; padding: 3px 10px; border-radius: 6px; background: var(--accent, #1f5fbf);
      color: #fff; font: 600 15px/1.4 var(--font, Inter, system-ui, sans-serif); white-space: nowrap; }
  \`;
  const add = () => {
    if (document.getElementById("sp-demo-extra-css")) return;
    const s = document.createElement("style");
    s.id = "sp-demo-extra-css";
    s.textContent = css;
    document.head.appendChild(s);
  };
  if (document.head) add(); else document.addEventListener("DOMContentLoaded", add);
  if (!window.__spRipple) {
    window.__spRipple = true;
    window.addEventListener("mousedown", (e) => {
      const r = document.createElement("div");
      r.className = "sp-demo-ripple";
      r.style.left = e.clientX + "px";
      r.style.top = e.clientY + "px";
      document.body.appendChild(r);
      setTimeout(() => r.remove(), 700);
    }, true);
  }
})();`;

async function ensureExtra(page) {
  await page.evaluate((init) => (0, eval)(init), EXTRA_INIT);
}

async function painCard(page, n, problem, cost, ready = null) {
  await caption(page, "").catch(() => undefined);
  await clearResult(page);
  await card(page, problem, [], null, 0);
  await ensureExtra(page);
  await page.evaluate(([n, total, cost]) => {
    const d = document.getElementById("sp-demo-card");
    d.classList.add("pain");
    const box = d.querySelector(".box");
    const eb = document.createElement("p");
    eb.className = "eyebrow";
    eb.textContent = `Pain point ${n} of ${total}`;
    box.prepend(eb);
    const c = document.createElement("p");
    c.className = "cost";
    const b = document.createElement("b");
    b.textContent = "⚠ The cost:";
    const s = document.createElement("span");
    s.textContent = cost;
    c.append(b, s);
    box.appendChild(c);
  }, [n, PAINS, cost]);
  ctx.pain = n;
  await page.waitForTimeout(500);
  await say(page, `p${n}`);
  await sayDone(page, 500);
  if (ready) await ready.first().waitFor({ timeout: 30_000 }).catch(() => undefined);
  await settle(page, 300);
  await uncard(page);
}

async function result(page, text, ms = 4500) {
  await caption(page, "");
  await ensureExtra(page);
  await page.evaluate((t) => {
    document.getElementById("sp-demo-result")?.remove();
    const d = document.createElement("div");
    d.id = "sp-demo-result";
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = "✓ Result";
    const s = document.createElement("span");
    s.textContent = t;
    d.append(tag, s);
    document.body.appendChild(d);
  }, text);
  await say(page, `p${ctx.pain}r`);
  await sayDone(page, 700);
  await clearResult(page);
}

async function clearResult(page) {
  await page.evaluate(() => document.getElementById("sp-demo-result")?.remove()).catch(() => undefined);
}

/** Outline an element with an accent ring and a short label (a callout); removed by unspot or the next spot. */
async function spot(page, locator, label = "") {
  try {
    const l = locator.first();
    await l.waitFor({ state: "visible", timeout: 5000 });
    await l.scrollIntoViewIfNeeded().catch(() => undefined);
    const box = await l.boundingBox();
    if (!box) return;
    await ensureExtra(page);
    await page.evaluate(([b, label]) => {
      document.querySelectorAll(".sp-demo-spot").forEach((e) => e.remove());
      const d = document.createElement("div");
      d.className = "sp-demo-spot";
      const top = Math.max(b.y - 6, 36);
      if (top < 110) d.classList.add("inside");
      d.style.cssText = `left:${b.x - 6}px;top:${top}px;width:${b.width + 12}px;height:${Math.min(b.height + 12, window.innerHeight - top - 120)}px`;
      if (label) {
        const s = document.createElement("span");
        s.textContent = label;
        d.appendChild(s);
      }
      document.body.appendChild(d);
    }, [box, label]);
  } catch {
    /* callout is decoration only */
  }
}

async function unspot(page) {
  await page.evaluate(() => document.querySelectorAll(".sp-demo-spot").forEach((e) => e.remove())).catch(() => undefined);
}

// ---------------------------------------------------------------- navigation

async function go(page, url) {
  await caption(page, "").catch(() => undefined);
  await unspot(page);
  if (page.url().startsWith(BASE) && !page.url().startsWith(`${BASE}/m/`)) {
    await page.evaluate((u) => {
      window.history.pushState({}, "", u);
      window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
    }, url);
    await page.waitForTimeout(150);
  } else {
    await page.goto(`${BASE}${url}`);
  }
  await settle(page);
}

/** Switch the selected workspace (plant or network) with a page load; a card can cover the load. */
async function goWs(page, ws, url) {
  await caption(page, "").catch(() => undefined);
  await unspot(page);
  await page.evaluate((w) => sessionStorage.setItem("sp.mfg.workspace", w), ws);
  await page.goto(`${BASE}${url}`);
  await settle(page);
}

/** Part 11 "Reason for change" dialog, when the plant asks for one. */
async function reasonDialog(page, text) {
  const dlg = page.getByRole("dialog").filter({ hasText: /Reason for change/ });
  if (!(await dlg.waitFor({ timeout: 3000 }).then(() => true, () => false))) return;
  await captionAtTop(page, true);
  await dlg.locator("textarea, input[type=text]").first().click();
  await page.keyboard.type(text, { delay: 12 });
  await glide(page, dlg.getByRole("button", { name: /Save with reason|Save|Confirm/ }).last(), { click: true });
  await dlg.waitFor({ state: "hidden", timeout: 15_000 }).catch(() => page.keyboard.press("Escape"));
  await captionAtTop(page, false);
  await settle(page, 800);
}

/** Fill and submit the electronic-signature dialog that is open. */
async function sign(page, comment) {
  const dlg = tid(page, "esig-dialog");
  await dlg.waitFor({ timeout: 15_000 });
  await captionAtTop(page, true);
  await settle(page, 600);
  await glide(page, tid(page, "esig-meaning"), { optional: true });
  const user = tid(page, "esig-username");
  if ((await user.count()) && !(await user.inputValue())) await user.fill(PLANNER.email);
  const pw = tid(page, "esig-password");
  if (await pw.count()) {
    await pw.click();
    await page.keyboard.type(PASSWORD, { delay: 12 });
  }
  const c = tid(page, "esig-comment");
  if (comment && (await c.count())) {
    await c.click();
    await page.keyboard.type(comment, { delay: 12 });
  }
  await hold(page, 900);
  await glide(page, tid(page, "esig-submit"), { click: true });
  await dlg.waitFor({ state: "hidden", timeout: 30_000 }).catch(async () => {
    await page.keyboard.press("Escape");
  });
  await captionAtTop(page, false);
  await settle(page, 1200);
}

// ---------------------------------------------------------------- scenes

async function sceneTitle(page) {
  await page.goto(`${BASE}/mfg`);
  await card(page, "Production planning without the firefighting", ["Nine everyday planning problems in a medical-device plant, and how SuperPlanner handles each one."],
    "Demo with fictional data. All plants, products, people, customers and suppliers are invented.", 0);
  ctx.trimStart = (Date.now() - ctx.videoStart) / 1000;
  await settle(page, 0);
  await page.waitForTimeout(800);
  await say(page, "title");
  await sayDone(page, 700);
  await uncard(page);
}

async function painLate(page) {
  await go(page, "/mfg/dashboard");
  await painCard(page, 1, "Nobody can say which orders are late, or why.",
    "Every morning starts with phone calls and spreadsheets to find the problem before the customer does.");
  await tid(page, "tile-otd").waitFor({ timeout: 30_000 });
  await say(page, "p1a");
  await caption(page, "One dashboard for the plant: on-time delivery, load against capacity, material risk and quality.");
  await spot(page, tid(page, "tile-otd"), "On-time delivery");
  await glide(page, tid(page, "tile-otd").getByTestId("tile-status"), { scroll: false });
  await hold(page, 3000);
  await spot(page, tid(page, "tile-material_risk"), "Material risk");
  await glide(page, tid(page, "tile-material_risk").getByTestId("tile-status"), { scroll: false });
  await hold(page, 2500);
  await go(page, "/mfg/mrp");
  await say(page, "p1b");
  await caption(page, "MRP nets forecast and customer orders through the bill of materials, in one run.");
  await glide(page, tid(page, "mrp-new-run"), { click: true });
  await tid(page, "mrp-run-form").waitFor();
  await tid(page, "mrp-label").fill("Monday MRP");
  await glide(page, tid(page, "mrp-run-submit"), { click: true });
  await page.waitForURL(/\/mfg\/mrp\/runs\/[^/]+/, { timeout: 120_000 });
  await tid(page, "run-summary").waitFor({ timeout: 120_000 });
  await settle(page);
  await say(page, "p1c");
  await caption(page, "Each late order shows why: the limiting part and the reason, traced down the BOM.");
  await spot(page, tid(page, "run-late-demand"), "Why late");
  await glide(page, tid(page, "run-late-demand"));
  await hold(page, 5500);
  await result(page, "The late list and its root cause are on screen in minutes, not rebuilt by hand each morning.");
}

async function painForecast(page) {
  await go(page, "/mfg/forecast");
  await painCard(page, 2, "Forecasts are guesses, and overrides live in someone's inbox.",
    "Nobody knows which number was changed, by whom, or why, so the plan is argued about instead of used.");
  await say(page, "p2a");
  await caption(page, "Statistical forecasts are fitted per product from shipment history; no model settings needed.");
  if ((await tid(page, "fc-version-status").first().getAttribute("data-status").catch(() => null)) !== "draft") {
    const sel = page.locator("select").filter({ has: page.locator("option", { hasText: /Draft/ }) }).first();
    const v = await sel.locator("option").evaluateAll((o) => o.filter((x) => /Draft/i.test(x.textContent ?? "")).map((x) => x.value)).catch(() => []);
    if (v[0]) await sel.selectOption(v[0]);
    await settle(page, 800);
  }
  await tid(page, "fc-search").fill(ctx.syr10.part_number);
  await hold(page, 500);
  await glide(page, tid(page, "fc-item-row").filter({ hasText: ctx.syr10.part_number }), { click: true });
  await tid(page, "fc-panel").waitFor();
  await settle(page, 800);
  await say(page, "p2b");
  await caption(page, "History, model fit and forecast side by side. The planner overrides one month and states why.");
  await hold(page, 2500);
  const cell = tid(page, "fc-final-cell").nth(2);
  await glide(page, cell, { click: true });
  await tid(page, "fc-ov-value").fill("3200000");
  await tid(page, "fc-ov-reason").click();
  await page.keyboard.type("Provincial tender awarded for Q1", { delay: 15 });
  await hold(page, 500);
  await glide(page, tid(page, "fc-override-save"), { click: true });
  await reasonDialog(page, "Provincial tender awarded for Q1");
  await settle(page, 1500);
  await spot(page, tid(page, "fc-overrides"), "Override with reason");
  await glide(page, tid(page, "fc-overrides"), { optional: true });
  await hold(page, 3000);
  await result(page, "One forecast, with every override, its author and its reason kept next to the number.");
}

async function painStock(page) {
  await go(page, "/mfg/invopt");
  await painCard(page, 3, "Stockouts on one product, shelves full of another.",
    "Safety stock was set years ago by gut feel, so cash is tied up in the wrong items while lines wait for the right ones.");
  await tid(page, "ss-matrix").waitFor({ timeout: 30_000 });
  await say(page, "p3a");
  await caption(page, "Safety stock proposals by ABC / XYZ class, from forecast error, lead time and a target service level.");
  await spot(page, tid(page, "ss-matrix"), "Service level by class");
  await glide(page, tid(page, "ss-matrix"));
  await hold(page, 4000);
  await unspot(page);
  const all = tid(page, "ss-page").getByTestId("vt-select-all");
  await glide(page, all, { click: true });
  await tid(page, "ss-bulk").waitFor();
  await say(page, "p3b");
  await caption(page, "Nothing changes until a manager approves; the approval and its reason are recorded.");
  await glide(page, tid(page, "ss-approve"), { click: true });
  await tid(page, "ss-reason").waitFor();
  await captionAtTop(page, true);
  await page.keyboard.type("Reviewed with materials team, weekly S&OP", { delay: 15 });
  await hold(page, 500);
  await glide(page, page.getByRole("dialog").getByRole("button", { name: "Approve" }), { click: true });
  if (await tid(page, "esig-dialog").count()) await sign(page, "Safety stock proposals reviewed");
  await captionAtTop(page, false);
  await settle(page, 1500);
  await result(page, "Buffers sized per item from data, so stock sits where the service risk is.");
}

async function painCapacity(page) {
  await go(page, "/mfg/schedule");
  await painCard(page, 4, "Capacity surprises show up on the shop floor, not in the plan.",
    "A press goes down and planners rebuild the schedule in spreadsheets while orders slip.");
  await say(page, "p4a");
  await caption(page, "A finite-capacity schedule of presses and assembly lines on their real shifts, in one click.");
  const runLink = page.getByRole("link", { name: /Replan after press outage/ }).first();
  if (!(await glide(page, runLink, { click: true, optional: true }))) await go(page, `/mfg/schedule/runs/${ctx.apsRun}`);
  await page.waitForURL(/\/mfg\/schedule\/runs\/[^/]+/, { timeout: 120_000 });
  await tid(page, "aps-summary").waitFor({ timeout: 120_000 });
  await settle(page);
  await spot(page, tid(page, "aps-summary"), "Late orders and load");
  await hold(page, 2500);
  await unspot(page);
  await glide(page, tid(page, "aps-tab-gantt"), { click: true });
  await tid(page, "gantt-canvas").waitFor();
  const grp = (code) => ctx.groups.find((g) => g.code === code)?.id;
  if (grp(GANTT_GROUP)) await tid(page, "gantt-group").selectOption(grp(GANTT_GROUP)).catch(() => undefined);
  await settle(page, 800);
  await say(page, "p4b");
  await caption(page, "The Gantt shows every work centre, shift by shift, so the bottleneck is visible before it bites.");
  await hold(page, 4000);
  const allow = tid(page, "aps-rerun-allow");
  if (await allow.count()) {
    await say(page, "p4c");
    await caption(page, "What if we add overtime? Re-run and compare: lateness saved against overtime hours and cost.");
    await glide(page, allow, { click: true });
    await page.waitForURL(/\/compare/, { timeout: 120_000 });
    await tid(page, "aps-tradeoff").waitFor({ timeout: 120_000 });
    await settle(page);
    await spot(page, tid(page, "aps-tradeoff"), "Trade-off");
    await glide(page, tid(page, "aps-tradeoff"));
    await hold(page, 5000);
  }
  await result(page, "Replanning is a re-run and a side-by-side comparison, not a weekend in a spreadsheet.");
}

async function painChangeover(page) {
  await go(page, "/mfg/rate");
  await painCard(page, 5, "Changeovers and cleanroom cleaning quietly eat capacity.",
    "Lines switch sizes too often, and every changeover is hours of lost output nobody planned for.");
  await say(page, "p5a");
  await caption(page, "Rate planning groups production into campaigns by size and gauge, with changeovers and cleaning planned in.");
  await hold(page, 2500);
  const runs = tid(page, "rate-runs").locator("a");
  const href = ctx.ratePlan ? `/mfg/rate/runs/${ctx.ratePlan}` : null;
  if (href) await go(page, href);
  else if (await runs.count()) await glide(page, runs.first(), { click: true });
  await tid(page, "rate-run-page").waitFor({ timeout: 60_000 });
  await settle(page, 800);
  await glide(page, tid(page, "rate-tab-gantt"), { click: true });
  await tid(page, "rate-gantt").waitFor();
  await settle(page, 800);
  await say(page, "p5b");
  await caption(page, "The campaign Gantt: long runs of one size, with each changeover and cleaning block shown explicitly.");
  await spot(page, tid(page, "rate-gantt"), "Campaigns and changeovers");
  await hold(page, 5500);
  await unspot(page);
  await result(page, "Fewer, planned changeovers, and their cost visible before the plan is published.");
}

async function painSterile(page) {
  await go(page, "/mfg/sterilisation");
  await painCard(page, 6, "Sterilisation is the bottleneck nobody schedules.",
    "Finished product waits for an EtO chamber and then for release, and the delay surfaces only at shipping.", tid(page, "ster-timeline"));
  await tid(page, "ster-timeline").waitFor({ timeout: 30_000 });
  await say(page, "p6a");
  await caption(page, "EtO loads per chamber: cycle, aeration and QA release, on one timeline with the lots inside each load.");
  await spot(page, tid(page, "ster-timeline"), "Chamber timeline");
  await glide(page, tid(page, "ster-timeline"));
  await hold(page, 4500);
  await unspot(page);
  const rel = tid(page, "ster-release").first();
  if (await rel.count()) {
    await say(page, "p6b");
    await caption(page, "Releasing a load is an electronic signature with its meaning; the lots come off hold at once.");
    await glide(page, rel, { click: true });
    const early = tid(page, "ster-early-reason");
    await tid(page, "esig-dialog").waitFor();
    if (await early.waitFor({ timeout: 4000 }).then(() => true, () => false)) {
      await early.click();
      await page.keyboard.type("Parametric release data reviewed; customer order due", { delay: 12 });
    }
    await sign(page, "Biological indicators negative; cycle parameters within limits");
  }
  await result(page, "Sterilisation capacity and release are planned, so finished goods do not wait unseen.");
}

async function painNetwork(page) {
  await goWs(page, ctx.net, "/mfg/network");
  await painCard(page, 7, "Several plants, one customer, and tariffs that change overnight.",
    "Sourcing decisions are made per plant, and duty exposure is discovered after the goods have shipped.");
  await tid(page, "net-diagram").waitFor({ timeout: 30_000 }).catch(() => undefined);
  await say(page, "p7a");
  await caption(page, "The network view: two plants and a distribution centre, the lanes between them and their sourcing rules.");
  await spot(page, tid(page, "net-diagram"), "Plant network");
  await hold(page, 4500);
  await unspot(page);
  if (ctx.cycle) {
    await go(page, `/mfg/sop/cycles/${ctx.cycle}/compare`);
    await tid(page, "sop-compare").waitFor({ timeout: 30_000 }).catch(() => undefined);
    await settle(page, 800);
    await say(page, "p7b");
    await caption(page, "In the monthly S&OP cycle, scenarios such as a new line or dual sourcing are compared side by side.");
    await spot(page, tid(page, "sop-compare"), "Scenario comparison");
    await glide(page, tid(page, "sop-compare"), { optional: true });
    await hold(page, 5000);
    await unspot(page);
  }
  if (ctx.report) {
    await go(page, `/mfg/trade/reports/${ctx.report}`);
    await tid(page, "trade-report").waitFor({ timeout: 30_000 }).catch(() => undefined);
    await settle(page, 800);
    await say(page, "p7c");
    await caption(page, "Domestic-content tracking per family: lots that miss a sourcing milestone are flagged with the reason.");
    const below = page.getByText(/Lots below the minimum/).locator("xpath=..");
    await spot(page, below, "Below the milestone");
    await glide(page, page.getByText(/Lots below the minimum/), { optional: true });
    await hold(page, 5000);
  } else {
    await go(page, "/mfg/trade/tariffs");
    await say(page, "p7c");
    await caption(page, "Tariff layers, exchange rates and country risk are kept per item and lane, ready for scenarios.");
    await hold(page, 4500);
  }
  await result(page, "Sourcing, capacity and duty exposure are weighed across the network before deciding.");
}

async function painBatchRecord(page) {
  await goWs(page, ctx.qc, "/mfg/dhr");
  await painCard(page, 8, "Paper batch records hold up lot release.",
    "QA reads every page of every record to find the few lines that matter, and finished lots wait in quarantine.", tid(page, "dhr-queue-summary"));
  await tid(page, "dhr-queue-page").waitFor({ timeout: 30_000 });
  await tid(page, "dhr-queue-summary").waitFor({ timeout: 30_000 }).catch(() => undefined);
  await settle(page, 600);
  await say(page, "p8a");
  await caption(page, "Device history records are assembled automatically from the shop-floor data of each lot.");
  await spot(page, tid(page, "dhr-queue-summary"), "Review queue");
  await hold(page, 3500);
  await unspot(page);
  if (ctx.dhr) {
    await go(page, `/mfg/dhr/${ctx.dhr}`);
    await tid(page, "dhr-record-page").waitFor({ timeout: 30_000 });
    await settle(page, 800);
    await say(page, "p8b");
    await caption(page, "Review by exception: the reviewer sees only deviations, such as an operation over its time limit.");
    await spot(page, tid(page, "dhr-exceptions"), "Exceptions only");
    await glide(page, tid(page, "dhr-exceptions"), { optional: true });
    await hold(page, 4500);
    await unspot(page);
    const start = tid(page, "dhr-start-review");
    if (await start.count()) {
      await glide(page, start, { click: true });
      await settle(page, 1000);
      if (await page.getByRole("dialog").count()) {
        await page.keyboard.type("Routine review", { delay: 12 });
        await glide(page, page.getByRole("dialog").getByRole("button").last(), { click: true });
        if (await tid(page, "esig-dialog").count()) await sign(page, "");
        await settle(page, 1000);
      }
    }
    const disp = tid(page, "dhr-exc-disp");
    for (let i = 0; i < 1 && (await tid(page, "dhr-disp-form").count()); i++) {
      await glide(page, disp.first(), { click: true, optional: true });
      await tid(page, "dhr-disp-form").first().waitFor({ timeout: 5000 });
      if (i === 0) await caption(page, "Each exception gets a disposition and a comment; the rest of the record needs no reading.");
      const sel = tid(page, "dhr-disp-select").first();
      const opts = await sel.locator("option").evaluateAll((o) => o.map((x) => x.value).filter(Boolean));
      if (opts.length) await sel.selectOption(opts[0]);
      await tid(page, "dhr-disp-comment").first().click();
      await page.keyboard.type("Reviewed against the process limits and the deviation record", { delay: 12 });
      await glide(page, tid(page, "dhr-disp-save").first(), { click: true });
      await reasonDialog(page, "Late entry reviewed against the shift log; product unaffected");
      if (await tid(page, "esig-dialog").count()) await sign(page, "");
      await settle(page, 1000);
    }
    const rel = tid(page, "dhr-release");
    if ((await rel.count()) && (await rel.isEnabled())) {
      await say(page, "p8c");
      await caption(page, "Release is two signed steps: the reviewer signs first, then a second person signs the release.");
      await glide(page, rel, { click: true });
      await sign(page, "Record reviewed by exception; all exceptions dispositioned");
      await spot(page, tid(page, "dhr-release-bar"), "Step 1 signed");
      await hold(page, 3000);
    } else {
      await say(page, "p8c");
      await caption(page, "Release is two signed steps: the reviewer signs first, then a second person signs the release.");
      await spot(page, tid(page, "dhr-release-bar"), "Two-step signed release");
      await hold(page, 4000);
    }
  }
  await result(page, "QA reviews the exceptions, not the paperwork, and every release step is signed and traceable.");
}

async function painLabels(page) {
  await go(page, "/mfg/labels/jobs");
  await painCard(page, 9, "Label mix-ups are found by the customer.",
    "A wrong or extra UDI label means a recall risk, and counting labels by hand does not catch it.");
  await say(page, "p9a");
  await caption(page, "Every label print job is tied to its lot, template and UDI, and printed from approved templates only.");
  await hold(page, 3000);
  if (ctx.job) {
    await go(page, `/mfg/labels/jobs/${ctx.job}`);
    await tid(page, "label-job-page").waitFor({ timeout: 30_000 });
    await settle(page, 800);
    await say(page, "p9b");
    await caption(page, "Reconciliation: printed, used, destroyed and returned labels must add up; a difference needs an explanation.");
    await spot(page, tid(page, "job-totals"), "Label reconciliation");
    await glide(page, tid(page, "job-tot-diff"), { optional: true });
    await hold(page, 4500);
    await unspot(page);
    await spot(page, tid(page, "job-reconcile"), "Signed reconciliation");
    await glide(page, tid(page, "job-reconcile"), { optional: true });
    await hold(page, 2500);
  }
  await result(page, "Every printed label is accounted for before the lot ships.");
}

async function sceneEnd(page) {
  await caption(page, "");
  await clearResult(page);
  await card(page, "SuperPlanner", [
    "See what is late and why. Forecast with reasons. Size stock from data.",
    "Plan capacity, campaigns and sterilisation. Weigh the network and tariffs.",
    "Review records by exception and reconcile every label.",
  ], "Demo with fictional data. Features shown as implemented in the current build.", 600);
  await say(page, "end");
  await sayDone(page, 2500);
}

const SCENES = [
  ["title", sceneTitle],
  ["1-late", painLate],
  ["2-forecast", painForecast],
  ["3-stock", painStock],
  ["4-capacity", painCapacity],
  ["5-changeover", painChangeover],
  ["6-sterilisation", painSterile],
  ["7-network", painNetwork],
  ["8-batch-record", painBatchRecord],
  ["9-labels", painLabels],
  ["end", sceneEnd],
];

// ---------------------------------------------------------------- setup

// `manage.py load-org-sample` in this build does not install the ownership hooks before loading (its plants get no
// owner); the wrapper installs them first, as `load-sample` does, then runs the regular command.
const MANAGE = `import sys
import superplanner.manage as m
from superplanner.api.db.ownership import install
_orig = m.cmd_load_org_sample
def _wrapped(db, settings, args, out):
    install(db, single_user=False)
    return _orig(db, settings, args, out)
m.cmd_load_org_sample = _wrapped
sys.exit(m.main(sys.argv[1:]))`;

function cli(db, argv) {
  const venv = path.join(backendDir, ".venv", "bin", "python");
  return execFileSync(fs.existsSync(venv) ? venv : "python3", ["-c", MANAGE, ...argv], {
    cwd: backendDir,
    encoding: "utf8",
    env: {
      ...process.env,
      DATABASE_URL: `postgresql+psycopg://sp_test:sp_test@127.0.0.1:54329/${db}`,
      APP_ENV: "development",
      AUTH_MODE: "accounts",
      SECRETS_KEY: Buffer.from(Array.from({ length: 32 }, (_, i) => (i * 7 + 3) % 256)).toString("base64").replace(/\+/g, "-").replace(/\//g, "_"),
    },
  });
}

const soft = async (label, fn) => {
  try {
    return await fn();
  } catch (e) {
    console.warn(`  setup: ${label} skipped: ${String(e?.message ?? e).slice(0, 300)}`);
    return null;
  }
};

async function poll(url, done, timeoutMs = 120_000) {
  const t = Date.now();
  for (;;) {
    const r = await api("GET", url);
    if (done(r)) return r;
    if (Date.now() - t > timeoutMs) throw new Error(`timeout ${url}`);
    await new Promise((res) => setTimeout(res, 1000));
  }
}

async function setup(db) {
  const me = new Session();
  await me.signUp(PLANNER.email, PASSWORD, PLANNER.name);
  ctx.me = me;
  await me.raw("POST", `${API}/auth/esig/enroll`, { legal_name: PLANNER.name, password: PASSWORD, acknowledgement: true });
  console.log(cli(db, ["create-org", "--name", ORG.name, "--slug", ORG.slug, "--admin-email", PLANNER.email]).trim());
  const orgs = await me.raw("GET", `${API}/orgs`);
  const org = (orgs.items ?? orgs).find((o) => o.slug === ORG.slug);
  console.log(cli(db, ["load-org-sample", "meddev_m10", "--org", ORG.slug, "--email", PLANNER.email, "--replace"]).trim());
  await me.raw("GET", `${API}/health`).catch(() => undefined);        // the idle keep-alive socket closed during the load
  const plants = await me.raw("GET", `${API}/orgs/${org.id}/plants`);
  const list = plants.items ?? plants;
  const by = (code) => list.find((p) => p.code === code);
  ctx.qc = by("QC").plant_owner_id ?? by("QC").owner_id;
  ctx.net = (list.find((p) => p.kind === "network") ?? by("NET"))?.plant_owner_id ?? (list.find((p) => p.kind === "network") ?? by("NET"))?.owner_id;
  console.log(`QC ${ctx.qc}, NET ${ctx.net}`);
  await soft("roles", () => me.raw("POST", `${API}/orgs/${org.id}/plants/QC/roles`, { user_id: me.userId, roles: ["plant_admin", "planner", "supervisor", "qa_engineer", "qa_approver"] }));
  me.workspace = ctx.qc;
  useSession(me);
  const item = async (pn) => (await api("GET", `/items?q=${encodeURIComponent(pn)}&limit=50`)).items.find((i) => i.part_number === pn);
  ctx.syr10 = await item("MDV-SYR-10");
  ctx.syr03 = await item("MDV-SYR-03");
  ctx.groups = (await api("GET", "/groups?limit=200")).items;
  await soft("published schedule", async () => {
    const run = await api("POST", "/aps/runs", { label: "Overnight schedule" });
    const done = await waitRun("aps", run.id);
    await api("POST", `/aps/runs/${run.id}/publish`, {}, { "If-Match": `"${done.row_version}"` });
  });
  await soft("replan run", async () => {
    const run = await api("POST", "/aps/runs", { label: "Replan after press outage" });
    await waitRun("aps", run.id);
    ctx.apsRun = run.id;
  });
  await soft("forecast draft", async () => {
    const run = await api("POST", "/forecast/runs", {});
    await waitRun("forecast", run.id);
  });
  await soft("rate plan", async () => {
    const runs = (await api("GET", "/rate/runs?limit=20")).items;
    ctx.ratePlan = (runs.find((r) => r.published) ?? runs[0])?.id;
  });
  const reason = { "X-SP-Change-Reason": encodeURIComponent("Demo: assemble record for review") };
  const lots = (await soft("lots", async () => (await api("GET", `/lots?item_id=${ctx.syr03.id}&limit=50`)).items)) ?? [];
  const wos = (await soft("work orders", async () => (await api("GET", "/work-orders?limit=200")).items)) ?? [];
  console.log(`  work orders by status: ${JSON.stringify(wos.reduce((m, w) => ({ ...m, [w.status]: (m[w.status] ?? 0) + 1 }), {}))}`);
  for (const wo of wos.filter((w) => ["completed", "closed"].includes(w.status)).slice(0, 4)) {
    const d = await soft(`dhr ${wo.number}`, () => api("POST", "/dhr", { wo_id: wo.id, reason: "Demo: assemble record for review" }, reason));
    if (d && (!ctx.dhr || (d.counts?.major ?? 0) + (d.counts?.minor ?? 0) > ctx.dhrExc)) {
      ctx.dhr = d.id;
      ctx.dhrExc = (d.counts?.major ?? 0) + (d.counts?.minor ?? 0);
    }
  }
  await soft("udi approve", async () => {
    const devs = (await api("GET", "/udi/devices")).items.filter((d) => d.status !== "approved");
    for (const d of devs) {
      const pv = await api("GET", `/esig/preview?record_type=udi_device&record_id=${d.id}&action=approve`);
      const meaning = pv.next_step?.meaning ?? pv.policy?.steps?.[0]?.meaning ?? "approved";
      await api("POST", `/udi/devices/${d.id}/approve`, { signature: { meaning, content_hash: pv.content_hash, username: PLANNER.email, password: PASSWORD, comment: "Demo data" } });
    }
  });
  await soft("label assignments", () => api("PUT", "/labels/assignments", { rows: [
    { item_id: ctx.syr03.id, level: "each", template_code: "SYR-EACH" },
    { item_id: ctx.syr03.id, level: "case", template_code: "SYR-CASE" },
  ] }, reason));
  await soft("label job", async () => {
    const lot = lots[0];
    const job = await api("POST", "/labels/jobs", { item_id: ctx.syr03.id, level: "each", lot_id: lot.id, qty: 500, output: "pdf", target: "download" }, reason);
    ctx.job = job.id;
    for (const [kind, qty] of [["printed", 500], ["used", 497], ["destroyed", 2]]) {
      await api("POST", `/labels/jobs/${job.id}/events`, { kind, qty, client_event_id: randomUUID() }, reason);
    }
  });
  me.workspace = ctx.net;
  await soft("s&op cycle", async () => {
    const cycles = (await api("GET", "/sop/cycles?limit=20")).items;
    ctx.cycle = (cycles.find((c) => c.status !== "published") ?? cycles[0])?.id;
  });
  await soft("trade report", async () => {
    const ms = (await api("GET", "/trade/milestones")).items;
    const today = new Date();
    const iso = (d) => d.toISOString().slice(0, 10);
    const r = await api("POST", "/trade/reports", { milestone_ids: [ms[0].id], from: iso(new Date(today.getTime() - 300 * 864e5)), to: iso(today) });
    await poll(`/trade/reports/${r.id}`, (x) => !/queued|running/.test(x.status ?? ""));
    ctx.report = r.id;
  });
  me.workspace = ctx.qc;
  console.log(JSON.stringify({ ...ctx, me: undefined, groups: ctx.groups?.length, syr10: ctx.syr10?.id, syr03: ctx.syr03?.id }));
}

// ---------------------------------------------------------------- main

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const rawDir = path.join(OUT, ".raw-painpoints");
  fs.rmSync(rawDir, { recursive: true, force: true });
  synthesise(path.join(OUT, ".voice-painpoints"));   // before the servers: no idle keep-alive sockets meanwhile
  const servers = await startServers({ log: Boolean(process.env.DEMO_LOG), accounts: true });
  try {
    await setup(servers.db);
    const browser = await chromium.launch(launchOptions());
    const login = await browser.newContext({ viewport: VIEW });
    const lp = await login.newPage();
    await lp.goto(`${BASE}/sign-in`);
    await lp.getByTestId("signin-email").fill(PLANNER.email);
    await lp.getByTestId("signin-password").fill(PASSWORD);
    await lp.getByTestId("signin-submit").click();
    await lp.getByTestId("account-menu").waitFor({ timeout: 30_000 });
    const state = await login.storageState();
    await login.close();
    ctx.videoStart = Date.now();
    const context = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 1, storageState: state, recordVideo: { dir: rawDir, size: VIEW } });
    await context.addInitScript(CAPTION_INIT);
    await context.addInitScript(EXTRA_INIT);
    await context.addInitScript((ws) => {
      try {
        if (!sessionStorage.getItem("sp.mfg.workspace")) sessionStorage.setItem("sp.mfg.workspace", ws);
      } catch {
        /* ignore */
      }
    }, ctx.qc);
    const page = await context.newPage();
    const marks = [];
    const t0 = Date.now();
    for (const [name, fn] of SCENES) {
      if (ONLY && !ONLY.has(name) && !ONLY.has(name.split("-")[0])) continue;
      marks.push({ scene: name, at_s: (Date.now() - t0) / 1000 });
      console.log(`scene ${name} at ${((Date.now() - t0) / 1000).toFixed(1)} s`);
      try {
        await fn(page);
      } catch (e) {
        // keep recording: note the failure, close any dialog and go on with the next scene
        console.warn(`  scene ${name} failed: ${String(e?.message ?? e).split("\n")[0]}`);
        await page.screenshot({ path: path.join(OUT, `failed-${name}.png`) }).catch(() => undefined);
        await page.keyboard.press("Escape").catch(() => undefined);
        await captionAtTop(page, false).catch(() => undefined);
        await uncard(page).catch(() => undefined);
      }
    }
    marks.push({ scene: "end-of-video", at_s: (Date.now() - t0) / 1000 });
    const video = page.video();
    await context.close();
    await browser.close();
    const webm = path.join(OUT, "superplanner-painpoints.webm");
    fs.copyFileSync(await video.path(), webm);
    const trim = Math.max(0, (ctx.trimStart ?? 0) - 0.2);
    // scene marks relative to the trimmed video
    const shift = trim - (t0 - ctx.videoStart) / 1000;
    fs.writeFileSync(path.join(OUT, "painpoints-scenes.json"), JSON.stringify(marks.map((m) => ({ ...m, at_s: Math.max(0, +(m.at_s - shift).toFixed(1)) })), null, 2));
    fs.rmSync(rawDir, { recursive: true, force: true });
    toMp4(webm, trim);
    writeNarration(path.join(OUT, "painpoints-narration.md"));
  } finally {
    if (!args.includes("--keep-servers")) servers.stop();
  }
}

function writeNarration(file) {
  const lines = ["# SuperPlanner pain-point video: narration", "",
    "Voice-over of `superplanner-painpoints.mp4`, generated by `frontend/demo/record-painpoints.mjs` (one beat per line, in order).",
    "Fictional sample data; no customer names; no compliance or validation claims.", ""];
  for (const [id, text] of Object.entries(NARRATION)) lines.push(`- **${id}**: ${text}`);
  fs.writeFileSync(file, lines.join("\n") + "\n");
}

/** The bundled Chromium of this Playwright version, else the newest preinstalled one (no download). */
function launchOptions() {
  if (fs.existsSync(chromium.executablePath())) return {};
  const root = process.env.PLAYWRIGHT_BROWSERS_PATH ?? "/opt/pw-browsers";
  const dirs = fs.existsSync(root) ? fs.readdirSync(root).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split("-")[1]) - Number(a.split("-")[1])) : [];
  for (const d of dirs) {
    for (const sub of ["chrome-linux64", "chrome-linux"]) {
      const exe = path.join(root, d, sub, "chrome");
      if (fs.existsSync(exe)) return { executablePath: exe };
    }
  }
  return {};
}

function toMp4(webm, trim = 0) {
  const mp4 = webm.replace(/\.webm$/, ".mp4");
  const vf = `fps=30,scale=${OUT_SIZE.replace("x", ":")}:flags=lanczos`;
  const beats = (ctx.voice ?? []).filter((b) => ctx.voiceDir && fs.existsSync(path.join(ctx.voiceDir, `${b.id}.wav`)));
  const a = ["-y", "-loglevel", "error", "-ss", trim.toFixed(2), "-i", webm];
  if (beats.length) {
    // each beat at its recorded start (relative to the trimmed video), mixed, then loudness-normalised to -16 LUFS
    for (const b of beats) a.push("-i", path.join(ctx.voiceDir, `${b.id}.wav`));
    const parts = beats.map((b, i) => `[${i + 1}:a]aresample=48000,adelay=${Math.max(0, Math.round((b.t - trim) * 1000))}:all=1[a${i}]`);
    const mix = `${beats.map((_, i) => `[a${i}]`).join("")}amix=inputs=${beats.length}:normalize=0:dropout_transition=0,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]`;
    a.push("-filter_complex", `[0:v]${vf}[vout];${parts.join(";")};${mix}`, "-map", "[vout]", "-map", "[aout]", "-c:a", "aac", "-b:a", "160k", "-shortest");
  } else {
    a.push("-vf", vf);
  }
  a.push("-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", mp4);
  execFileSync("ffmpeg", a);
  fs.rmSync(webm, { force: true });
  console.log(`video: ${mp4}`);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
