/* Theme Park Clock: anonymous usage counts (POST /usage/count) and the private dashboard that shows them (/usage).
   What is stored is one number per day, kind and name, such as "2026-12-23, park, alton-towers|park, 14". IP addresses, browser
   details and anything else that could point to a person are never stored or logged. Days and hours are UK time. */
import { DurableObject } from "cloudflare:workers";
import FEATURES from "../../assets/usage_features.json";
import DASH from "./dashboard.html";
import LOGIN from "./login.html";

const SITE = "https://themeparkclock.co.uk", DAYS_SIGNED_IN = 90, CAP = 400;
const slug = "[a-z0-9-]{1,60}", words = "[\\p{L} &'’-]{3,30}", types = "home|park|ride|day|today|past|ahead|avail|forecast|other|notfound";
const KINDS = Object.fromEntries(Object.entries({
  visit: "all", von: "all", src: "[a-z0-9.-]{1,60}", dev: "phone|tablet|computer", page: types, on: types,
  park: `${slug}\\|(park|ride|day|days|avail|forecast)`, feat: FEATURES.map((f) => f[0]).join("|"),
  miss: words, missride: `${slug}\\|${words}`, nodata: slug, lost: "[\\w./-]{1,60}", err: `(${types})\\|[\\w .,:'()/-]{1,80}`,
}).map(([k, v]) => [k, new RegExp(`^(?:${v})$`, "u")]));

const ukNow = () => {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23" })
    .formatToParts(new Date()).map((x) => [x.type, x.value]));
  return { day: `${p.year}-${p.month}-${p.day}`, hour: p.hour };
};
const enc = new TextEncoder(), hex = (b) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");

export class Counts extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS counts(day TEXT, kind TEXT, name TEXT, n INTEGER NOT NULL, PRIMARY KEY(day, kind, name)) WITHOUT ROWID");
    this.sql.exec("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID");
  }
  add(day, items) {
    for (let [kind, name] of items) {
      const up = () => this.sql.exec("UPDATE counts SET n = n + 1 WHERE day = ? AND kind = ? AND name = ? RETURNING n", day, kind, name).toArray().length;
      if (up()) continue;
      // no more than CAP different names a day of each kind, so junk can't fill the database
      if (this.sql.exec("SELECT COUNT(*) c FROM counts WHERE day = ? AND kind = ?", day, kind).one().c >= CAP) continue;
      this.sql.exec("INSERT INTO counts VALUES(?, ?, ?, 1)", day, kind, name);
    }
  }
  report(from, to, pfrom, pto) {
    const since = this.sql.exec("SELECT MIN(day) d FROM counts").one().d, now = {}, before = {}, days = {};
    for (const r of this.sql.exec("SELECT kind, name, SUM(n) n FROM counts WHERE day BETWEEN ? AND ? GROUP BY kind, name", from, to)) (now[r.kind] ||= {})[r.name] = r.n;
    if (since && since <= pfrom) for (const r of this.sql.exec("SELECT kind, SUM(n) n FROM counts WHERE day BETWEEN ? AND ? AND kind IN ('visit','von','page','park') GROUP BY kind", pfrom, pto)) before[r.kind] = r.n;
    for (const r of this.sql.exec("SELECT day, kind, SUM(n) n FROM counts WHERE day BETWEEN ? AND ? AND kind IN ('visit','page') GROUP BY day, kind", from, to)) (days[r.day] ||= {})[r.kind] = r.n;
    return { since, now, days, before: since && since <= pfrom ? before : null };
  }
  meta(k) { return this.sql.exec("SELECT v FROM meta WHERE k = ?", k).toArray()[0]?.v; }
  put(k, v) { this.sql.exec("INSERT INTO meta VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", k, v); }
  signingKey() {
    let k = this.meta("key");
    if (!k) this.put("key", (k = hex(crypto.getRandomValues(new Uint8Array(32)))));
    return k;
  }
  // ten wrong passwords in 15 minutes stops sign-ins (not anyone already signed in) until the 15 minutes are up
  mayTry() {
    const f = JSON.parse(this.meta("fails") || "[0,0]"), fresh = Date.now() - f[0] > 9e5;
    if (!fresh && f[1] >= 10) return false;
    this.put("fails", JSON.stringify(fresh ? [Date.now(), 1] : [f[0], f[1] + 1]));
    return true;
  }
  signedIn() { this.put("fails", "[0,0]"); }
}

const hmac = async (key, text) => hex(await crypto.subtle.sign("HMAC", await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]), enc.encode(text)));
const same = (a, b) => { let d = a.length ^ b.length; for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i % (b.length || 1)); return d === 0; };

const headers = (type, extra) => ({
  "Content-Type": type, "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", ...extra,
});
const html = (body, status = 200, extra = {}) => {
  const nonce = hex(crypto.getRandomValues(new Uint8Array(16)));
  return new Response(body.replaceAll("NONCE", nonce), { status, headers: headers("text/html; charset=utf-8", {
    "Content-Security-Policy": `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`, ...extra }) });
};
const login = (msg, status) => html(LOGIN.replace("MESSAGE", msg ? `<p class="msg" role="alert">${msg}</p>` : ""), status);

export default {
  async fetch(req, env) {
    const url = new URL(req.url), path = url.pathname.replace(/\/+$/, ""), db = env.COUNTS.get(env.COUNTS.idFromName("site"));

    if (path === "/usage/count") {
      if (req.method !== "POST" || (req.headers.get("Origin") !== SITE && !env.TEST)) return new Response(null, { status: 404 });
      const text = await req.text();
      let items = [];
      try { if (text.length < 8000) items = JSON.parse(text); } catch {}
      if (!Array.isArray(items)) items = [];
      items = items.slice(0, 40).filter((x) => Array.isArray(x) && typeof x[1] === "string" && Object.hasOwn(KINDS, x[0]) && KINDS[x[0]].test(x[1])).map((x) => [x[0], x[1]]);
      if (items.length) {
        const { day, hour } = ukNow();
        // Cloudflare tells us the country a visit came from; only the running total for that country is kept
        if (items.some((x) => x[0] === "visit")) items.push(["hour", hour], ["country", /^[A-Z]{2}$/.test(req.cf?.country || "") ? req.cf.country : "XX"]);
        await db.add(day, items);
      }
      return new Response(null, { status: 204 });
    }

    if (!["/usage", "/usage/data", "/usage/login", "/usage/logout"].includes(path)) return new Response("Not found", { status: 404 });
    const pass = env.ANALYST_PASSWORD || "";
    if (pass.length < 12) return new Response("Sign-in isn't set up yet.", { status: 503, headers: headers("text/plain") });
    const key = (await db.signingKey()) + pass; // a new password signs every device out
    const cookie = (v, age) => ({ "Set-Cookie": `usage=${v}; Path=/usage; Max-Age=${age}; HttpOnly; Secure; SameSite=Lax`, Location: "/usage" });

    if (path === "/usage/login") {
      if (req.method !== "POST" || (req.headers.get("Origin") !== SITE && !env.TEST)) return new Response(null, { status: 303, headers: { Location: "/usage" } });
      if (!(await db.mayTry())) return login("Too many tries. Please wait 15 minutes and try again.", 429);
      const given = String((await req.formData()).get("password") || "").slice(0, 200);
      if (!same(await hmac(key, given), await hmac(key, pass))) return login("That password isn't right. Please try again.", 401);
      await db.signedIn();
      const until = String(Date.now() + DAYS_SIGNED_IN * 864e5);
      return new Response(null, { status: 303, headers: cookie(`${until}.${await hmac(key, until)}`, DAYS_SIGNED_IN * 86400) });
    }
    if (path === "/usage/logout") return new Response(null, { status: 303, headers: cookie("", 0) });

    const [until, sig] = ((req.headers.get("Cookie") || "").match(/(?:^|;\s*)usage=([\w.]+)/)?.[1] || "").split(".");
    const ok = !!sig && +until > Date.now() && same(sig, await hmac(key, until));
    if (path === "/usage") return ok ? html(DASH.replace("FEATURE_LIST", JSON.stringify(FEATURES.map((f) => f.slice(0, 3))))) : login("", 200);

    if (!ok) return new Response("{}", { status: 401, headers: headers("application/json") });
    const today = ukNow().day, D = /^\d{4}-\d\d-\d\d$/, from = url.searchParams.get("from") || today, to = url.searchParams.get("to") || from;
    const at = (d, n = 0) => new Date(Date.parse(d + "T12:00Z") + n * 864e5).toISOString().slice(0, 10);
    if (!D.test(from) || !D.test(to) || isNaN(Date.parse(from)) || isNaN(Date.parse(to)) || from > to) return new Response("{}", { status: 400, headers: headers("application/json") });
    const len = Math.round((Date.parse(to) - Date.parse(from)) / 864e5) + 1;
    return new Response(JSON.stringify({ today, from, to, ...(await db.report(from, to, at(from, -len), at(from, -1))) }), { headers: headers("application/json") });
  },
};
