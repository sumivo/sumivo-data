// sumivo-cron: Cloudflare Worker (free plan) that keeps the sumivo-data pipelines running without any PC.
//
// 1. Scheduler (cron every 30 min): GitHub delays or drops scheduled workflow runs, so this starts a run itself when
//    the last one is too old (same rules the old Windows task scripts/kick-workflows.ps1 used):
//      jobs     last run older than 3 h 10 min
//      mandi    last run older than 3 h 10 min, and 15:45-21:00 UTC when no run since 15:30 UTC (evening digest)
//      market   weekdays 13:00-16:45 UTC, last run older than 80 min
//      data     after 03:15 UTC, no run since 02:30 UTC today
//      pincode  last run older than 7 days 2 h
//    Any of them whose latest run failed is also started again once (not after two failures in a row).
//    Secret GITHUB_TOKEN: fine-grained token, repository sumivo/sumivo-data only, "Actions: read and write".
//
// 2. Relay for api.data.gov.in, which refuses GitHub's servers: GET /datagov/resource/<id>?... is fetched by a
//    Durable Object placed in Asia-Pacific, retried on Cloudflare 52x errors. Only the datasets in RESOURCES pass,
//    and each request carries its own data.gov.in API key (the workflow's secret); the Worker stores none. Optional
//    secret RELAY_TOKEN: when set, requests must also send it in header X-Relay-Token.
//
// Deploy: cd cloudflare && npx wrangler deploy. Logs: Cloudflare dashboard > Workers > sumivo-cron > Logs.
import { DurableObject } from "cloudflare:workers";

const REPO = "sumivo/sumivo-data";
const UPSTREAM = "https://api.data.gov.in";
const PATH = /^\/datagov\/resource\/([0-9a-f-]{36})$/;
const RESOURCES = new Set([
  "9ef84268-d588-465a-a308-a864a43d0070", // mandi: current daily prices
  "35985678-0d79-46b4-9ed6-6f13308a1d24", // mandi: variety-wise daily prices (history)
  "5c2f62fe-5afa-4119-a499-fec9d604d5bd", // pincode: post office directory
]);

export class Relay extends DurableObject {
  async fetch(request) {
    const u = new URL(request.url);
    const target = UPSTREAM + u.pathname.replace(/^\/datagov/, "") + u.search;
    let last = "";
    for (let attempt = 0; attempt < 4; attempt++) {
      try {
        const r = await fetch(target, { headers: { "user-agent": "sumivo-data/1.0", accept: "application/json" } });
        if (r.status < 520 || r.status > 530) {
          return new Response(r.body, {
            status: r.status,
            headers: { "content-type": r.headers.get("content-type") || "application/json" },
          });
        }
        last = `upstream ${r.status}`;
        await r.body?.cancel();
      } catch (e) {
        last = String(e && e.message ? e.message : e).slice(0, 120);
      }
      await new Promise((ok) => setTimeout(ok, 3000 * (attempt + 1)));
    }
    return Response.json({ error: `relay: ${last}` }, { status: 502 });
  }
}

async function sameText(a, b) {
  const enc = new TextEncoder();
  const [x, y] = await Promise.all([a, b].map((s) => crypto.subtle.digest("SHA-256", enc.encode(s))));
  return crypto.subtle.timingSafeEqual(x, y);
}

async function relay(request, env) {
  const u = new URL(request.url);
  const m = u.pathname.match(PATH);
  if (request.method !== "GET" || !m || !RESOURCES.has(m[1])) return new Response("not found", { status: 404 });
  if (!u.searchParams.get("api-key")) return new Response("forbidden", { status: 403 });
  const want = (env.RELAY_TOKEN || "").trim();   // a secret piped in from PowerShell ends with a newline
  if (want && !(await sameText((request.headers.get("x-relay-token") || "").trim(), want))) {
    return new Response("forbidden", { status: 403 });
  }
  const stub = env.RELAY.get(env.RELAY.idFromName("apac-1"), { locationHint: "apac" });
  return stub.fetch(request);
}

async function gh(env, path, init = {}) {
  const r = await fetch(`https://api.github.com/repos/${REPO}${path}`, {
    ...init,
    headers: {
      authorization: `Bearer ${(env.GITHUB_TOKEN || "").trim()}`,
      accept: "application/vnd.github+json",
      "x-github-api-version": "2022-11-28",
      "user-agent": "sumivo-cron",
      ...(init.body ? { "content-type": "application/json" } : {}),
    },
  });
  if (!r.ok) throw new Error(`GitHub ${init.method || "GET"} ${path}: ${r.status} ${(await r.text()).slice(0, 200)}`);
  return r.status === 204 ? null : r.json();
}

async function lastRuns(env, wf) {
  const d = await gh(env, `/actions/workflows/${wf}/runs?per_page=2`);
  return d.workflow_runs || [];
}

// A run that failed on GitHub's side (Pages "try again later", artifact errors, runner loss) is started again once,
// 20 min or more after it began. Two failures in a row are left alone, so a real bug cannot loop.
function retryDue(runs, nowMs) {
  const [a, b] = runs;
  if (!a || a.status !== "completed" || a.conclusion !== "failure") return "";
  if (b && b.conclusion === "failure") return "";
  const age = Math.round((nowMs - Date.parse(a.created_at)) / 60000);
  return age >= 20 && age <= 600 ? `last run failed ${age} min ago, retrying once` : "";
}

async function start(env, wf, why) {
  await gh(env, `/actions/workflows/${wf}/dispatches`, { method: "POST", body: JSON.stringify({ ref: "main" }) });
  console.log(`started ${wf} (${why})`);
}

export async function kick(env, nowMs = Date.now()) {
  const now = new Date(nowMs);
  const minute = now.getUTCHours() * 60 + now.getUTCMinutes();
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const weekday = now.getUTCDay() !== 0 && now.getUTCDay() !== 6;
  const ageMin = (t) => Math.round((nowMs - t) / 60000);
  const errors = [];
  const rule = async (wf, due) => {
    try {
      const runs = await lastRuns(env, wf);
      const t = runs[0] ? Date.parse(runs[0].created_at) : 0;
      const why = due(t) || retryDue(runs, nowMs);
      if (why) await start(env, wf, why);
    } catch (e) {
      errors.push(`${wf}: ${e.message}`);
    }
  };
  await rule("jobs.yml", (t) => ageMin(t) > 190 && `last run ${ageMin(t)} min ago`);
  await rule("mandi.yml", (t) =>
    (ageMin(t) > 190 && `last run ${ageMin(t)} min ago`) ||
    (minute >= 945 && minute <= 1260 && t < today + 930 * 60000 && "no digest run since 15:30 UTC"));
  if (weekday && minute >= 780 && minute <= 1005) {
    await rule("market.yml", (t) => ageMin(t) > 80 && `last run ${ageMin(t)} min ago`);
  }
  if (minute >= 195) await rule("data.yml", (t) => t < today + 150 * 60000 && "no run since 02:30 UTC");
  if (weekday && minute >= 705 && minute <= 960) {
    await rule("bullion.yml", (t) => t < today + 690 * 60000 && "no run since 11:30 UTC (IBJA closing rates)");
  }
  await rule("pincode.yml", (t) => ageMin(t) > 7 * 1440 + 120 && `last run ${ageMin(t)} min ago`);
  if (errors.length) throw new Error(errors.join("; "));
}

// 3. IBJA's public rates page (gold and silver), which does not answer from this side of some networks:
//    GET /ibja returns https://www.ibjarates.com/ as is, cached 15 minutes. Nothing else on that site passes.
async function ibja(request, ctx) {
  if (request.method !== "GET") return new Response("not found", { status: 404 });
  const cache = caches.default;
  const key = new Request("https://sumivo-cron.internal/ibja");
  const hit = await cache.match(key);
  if (hit) return hit;
  const r = await fetch("https://www.ibjarates.com/", { headers: { "user-agent": "Mozilla/5.0 (compatible; sumivo-data/1.0)" } });
  const body = await r.text();
  const res = new Response(body, {
    status: r.status,
    headers: { "content-type": "text/html; charset=utf-8", "cache-control": "max-age=900" },
  });
  if (r.ok) ctx.waitUntil(cache.put(key, res.clone()));
  return res;
}

export default {
  async fetch(request, env, ctx) {
    const u = new URL(request.url);
    if (u.pathname.startsWith("/datagov/")) return relay(request, env);
    if (u.pathname === "/ibja") return ibja(request, ctx);
    if (request.method === "GET" && /^\/ibja\/UploadedFiles\/30DaysPdf\/[\w .%-]+\.pdf$/i.test(u.pathname)) {
      // IBJA's "Previous 30 Days" PDF linked from the page (backfill only).
      const r = await fetch("https://www.ibjarates.com" + u.pathname.slice(5), {
        headers: { "user-agent": "Mozilla/5.0 (compatible; sumivo-data/1.0)" },
      });
      return new Response(r.body, { status: r.status, headers: { "content-type": "application/pdf" } });
    }
    return new Response("sumivo-cron\n", { headers: { "content-type": "text/plain" } });
  },
  async scheduled(event, env, ctx) {
    ctx.waitUntil(kick(env, event.scheduledTime));
  },
};
