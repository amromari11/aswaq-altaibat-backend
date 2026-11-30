// مساعد الطيبات الذكي — Supabase Edge Function.
//
// POST { message: string, history?: [{ role: "user" | "assistant", text: string }] }
//  -> { reply_text, bundle: { title, budget, total_price, items: [{ product, quantity, line_total }] } | null,
//       source: "gemini" | "local" }
//
// 1. Reads the message locally (kind of request, budget) and searches ONLY sellable products
//    (is_active and stock_quantity > 0) for the matching words.
// 2. Asks Gemini (GEMINI_API_KEY secret, free tier) to pick from exactly those products, with a JSON
//    schema for the answer. Whatever it returns is re-checked here against the real rows and prices
//    and trimmed to the budget, so it can never add an unknown product or a wrong price.
// 3. No key, quota reached, timeout or a bad answer: the same request is answered locally (greedy
//    bundle within budget + a ready-made reply). The customer always gets an answer.
//
// Deploy:  supabase functions deploy ai-assistant
// Secret:  supabase secrets set GEMINI_API_KEY=...   (optional: GEMINI_MODEL, default gemini-2.5-flash)

import {
  bundleJson,
  bundleTitle,
  type Candidate,
  candidateTable,
  detectIntent,
  GEMINI_SCHEMA,
  greedyBundle,
  ilikePattern,
  type Intent,
  type Line,
  localReply,
  parseGeminiAnswer,
  type Product,
  rankCandidates,
  type StoreInfo,
  SYSTEM_PROMPT,
  userPrompt,
  validateBundle,
} from "./logic.ts";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL") ?? "";
// The public key, like the app itself: the catalog is read under the same rules customers have.
const SUPABASE_KEY = Deno.env.get("SUPABASE_ANON_KEY") ?? "";
const GEMINI_API_KEY = Deno.env.get("GEMINI_API_KEY") ?? "";
const GEMINI_MODEL = Deno.env.get("GEMINI_MODEL") ?? "gemini-2.5-flash";

const MAX_MESSAGE_CHARS = 500;
const PER_GROUP_ROWS = 30;
const GEMINI_TIMEOUT_MS = 15_000;
const PRODUCT_COLUMNS =
  "id,category_id,name,name_ar,price,discount_price,image_url,unit,stock_quantity,stock_status,is_weekly_offer,is_app_exclusive," +
  "categories!products_category_id_fkey(name_ar)";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { ...CORS, "Content-Type": "application/json" } });
}

// A light per-instance limit so one phone can't burn the free AI quota for everyone.
const recent = new Map<string, number[]>();
function tooMany(key: string, perMinute = 15): boolean {
  const now = Date.now();
  const hits = (recent.get(key) ?? []).filter((t) => now - t < 60_000);
  hits.push(now);
  recent.set(key, hits);
  if (recent.size > 5000) recent.clear();
  return hits.length > perMinute;
}

async function rest<T>(path: string, params: Record<string, string>): Promise<T> {
  const url = new URL(`${SUPABASE_URL}/rest/v1/${path}`);
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v);
  const res = await fetch(url, { headers: { apikey: SUPABASE_KEY, Authorization: `Bearer ${SUPABASE_KEY}` } });
  if (!res.ok) throw new Error(`${path}: ${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

const sellable = { select: PRODUCT_COLUMNS, is_active: "eq.true", stock_quantity: "gt.0" };

async function findCandidates(intent: Intent): Promise<Candidate[]> {
  if (intent.kind === "offers") {
    const rows = await rest<Product[]>("products", {
      ...sellable,
      or: "(is_weekly_offer.is.true,discount_price.not.is.null)",
      limit: "60",
    });
    return rows
      .filter((p) => p.stock_status !== "out_of_stock")
      .map((p) => ({ ...p, group: "عروض", off: p.discount_price && p.discount_price < p.price ? 1 - p.discount_price / p.price : 0 }))
      .sort((a, b) => b.off - a.off)
      .slice(0, 12)
      // deno-lint-ignore no-unused-vars
      .map(({ off, ...c }) => c);
  }
  const lists = await Promise.all(
    intent.groups.map(async (group) => {
      const or = `(${group.terms.flatMap((t) => [`name_ar.ilike.${ilikePattern(t)}`, `name.ilike.${ilikePattern(t)}`]).join(",")})`;
      try {
        const rows = await rest<Product[]>("products", { ...sellable, or, limit: String(PER_GROUP_ROWS) });
        // A named search ("عندكم شامبو؟") may be anything; bundles stay food.
        return rankCandidates(rows, group, intent.kind === "search" ? 15 : 10, intent.kind !== "search");
      } catch (e) {
        console.error("search failed", group.label, e);
        return [];
      }
    }),
  );
  const seen = new Set<string>();
  return lists.flat().filter((c) => (seen.has(c.id) ? false : (seen.add(c.id), true)));
}

async function storeInfo(): Promise<StoreInfo | null> {
  try {
    const rows = await rest<StoreInfo[]>("store_settings", { select: "*", limit: "1" });
    return rows[0] ?? null;
  } catch {
    return null;
  }
}

type Turn = { role: "user" | "assistant"; text: string };

async function askGemini(message: string, history: Turn[], intent: Intent, candidates: Candidate[], store: StoreInfo | null) {
  if (!GEMINI_API_KEY) return null;
  const { text, refs } = candidateTable(candidates);
  const contents = [
    ...history.map((t) => ({ role: t.role === "assistant" ? "model" : "user", parts: [{ text: t.text }] })),
    { role: "user", parts: [{ text: userPrompt(message, intent, text, store) }] },
  ];
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), GEMINI_TIMEOUT_MS);
  try {
    const res = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${GEMINI_MODEL}:generateContent`, {
      method: "POST",
      signal: ctrl.signal,
      headers: { "Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY },
      body: JSON.stringify({
        systemInstruction: { parts: [{ text: SYSTEM_PROMPT }] },
        contents,
        generationConfig: {
          temperature: 0.5,
          maxOutputTokens: 1024,
          responseMimeType: "application/json",
          responseSchema: GEMINI_SCHEMA,
          thinkingConfig: { thinkingBudget: 0 },
        },
      }),
    });
    if (!res.ok) {
      console.warn("gemini", res.status, (await res.text()).slice(0, 300)); // 429 = free quota used up
      return null;
    }
    const answer = parseGeminiAnswer(await res.json());
    return answer ? { ...answer, refs } : null;
  } catch (e) {
    console.warn("gemini failed", e);
    return null;
  } finally {
    clearTimeout(timer);
  }
}

const SHOPPING = new Set(["snacks", "pantry", "recipe", "offers", "search"]);

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return json({ error: "POST only" }, 405);

  let message = "";
  let history: Turn[] = [];
  try {
    const body = await req.json();
    message = String(body?.message ?? "").trim().slice(0, MAX_MESSAGE_CHARS);
    history = (Array.isArray(body?.history) ? body.history : [])
      .filter((t: Turn) => t && (t.role === "user" || t.role === "assistant") && typeof t.text === "string")
      .slice(-6)
      .map((t: Turn) => ({ role: t.role, text: t.text.slice(0, MAX_MESSAGE_CHARS) }));
  } catch {
    return json({ error: "bad request" }, 400);
  }
  if (!message) return json({ error: "message is required" }, 400);

  const caller = req.headers.get("x-forwarded-for")?.split(",")[0]?.trim() || "anon";
  if (tooMany(caller)) {
    return json({ reply_text: "شوي شوي علينا 😅 استنى دقيقة وارجع اسألني.", bundle: null, source: "local" });
  }

  const previous = [...history].reverse().find((t) => t.role === "user")?.text ?? null;
  const intent = detectIntent(message, previous);
  const [candidates, store] = await Promise.all([
    SHOPPING.has(intent.kind) ? findCandidates(intent).catch((e) => (console.error(e), [] as Candidate[])) : [],
    storeInfo(),
  ]);

  const ai = await askGemini(message, history, intent, candidates, store);
  let lines: Line[] = [];
  let reply: string;
  let title = bundleTitle(intent);
  let source: "gemini" | "local" = "local";

  if (ai) {
    source = "gemini";
    reply = ai.reply_text;
    lines = validateBundle(ai.items, ai.refs, intent.budget);
    if (ai.bundle_title) title = ai.bundle_title;
    // The AI meant to suggest products but none survived the checks: build the bundle ourselves.
    if (!lines.length && ai.items.length && candidates.length) {
      lines = greedyBundle(candidates, intent.groups.map((x) => x.label).concat("عروض"), intent.budget);
    }
  } else {
    lines = SHOPPING.has(intent.kind)
      ? greedyBundle(candidates, intent.kind === "offers" ? ["عروض"] : intent.groups.map((x) => x.label), intent.budget)
      : [];
    if (intent.kind === "offers" && intent.budget == null) {
      // Offers: show up to six of the best ones, one each.
      const seen = new Set<string>();
      lines = candidates.filter((c) => !seen.has(c.id) && seen.add(c.id)).slice(0, 6).map((c) => ({ product: c, quantity: 1 }));
    }
    reply = localReply(intent, lines, store);
  }

  return json({ reply_text: reply, bundle: bundleJson(title, lines, intent.budget), source });
});
