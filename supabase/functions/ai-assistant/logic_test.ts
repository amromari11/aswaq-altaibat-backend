// Run: node --test supabase/functions/ai-assistant/   (Node 23+ runs TypeScript directly)
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  bundleJson,
  candidateTable,
  detectIntent,
  greedyBundle,
  ilikePattern,
  jodWords,
  localReply,
  matchScore,
  normalizeArabic,
  parseBudget,
  parseGeminiAnswer,
  type Product,
  rankCandidates,
  recipeOfTheDay,
  SNACK_GROUPS,
  storeFacts,
  totalFils,
  unitFils,
  validateBundle,
} from "./logic.ts";

let n = 0;
function product(name_ar: string, price: number, extra: Partial<Product> = {}): Product {
  n += 1;
  return {
    id: `id-${n}`,
    category_id: "cat",
    name: name_ar,
    name_ar,
    price,
    discount_price: null,
    image_url: null,
    unit: null,
    stock_quantity: 20,
    stock_status: "in_stock",
    ...extra,
  };
}

test("normalizes the spellings people mix", () => {
  assert.equal(normalizeArabic("أرزّ الشعلان"), "ارز الشعلان");
  assert.equal(normalizeArabic("شوكولاتة"), "شوكولاته");
  assert.equal(normalizeArabic("١٥ دينار"), "15 دينار");
  assert.equal(ilikePattern("تونة"), "*تون_*");
  assert.equal(ilikePattern("أرز"), "*_رز*");
});

test("reads budgets in digits, Arabic digits and words", () => {
  assert.equal(parseBudget("بدي سلة أشياء زاكية بـ 10 دنانير"), 10);
  assert.equal(parseBudget("سلة مونة بـ ١٥ دينار"), 15);
  assert.equal(parseBudget("بعشرة دنانير"), 10);
  assert.equal(parseBudget("بخمسة عشر دينار"), 15);
  assert.equal(parseBudget("بدينارين"), 2);
  assert.equal(parseBudget("دينارين بس"), 2);
  assert.equal(parseBudget("ميزانية 7.5"), 7.5);
  assert.equal(parseBudget("مكونات معكرونة بالبشاميل"), null);
  assert.equal(parseBudget("سلة لـ 4 أشخاص"), null);
  assert.equal(parseBudget("بـ 5000 دينار"), 300);
});

test("works out what the customer wants", () => {
  assert.equal(detectIntent("بدي سلة أشياء زاكية بـ 10 دنانير").kind, "snacks");
  const pantry = detectIntent("🛒 سلة مونة أساسية بـ 15 دينار");
  assert.deepEqual([pantry.kind, pantry.budget], ["pantry", 15]);
  const bechamel = detectIntent("مكونات معكرونة بالبشاميل");
  assert.deepEqual([bechamel.kind, bechamel.recipe], ["recipe", "معكرونة بالبشاميل"]);
  const today = detectIntent("🍝 مكونات طبخة اليوم", null, new Date("2026-12-01T10:00:00Z"));
  assert.equal(today.kind, "recipe");
  assert.equal(today.recipe, recipeOfTheDay(new Date("2026-12-01T10:00:00Z")));
  assert.equal(detectIntent("🔥 شو أقوى العروض؟").kind, "offers");
  assert.equal(detectIntent("متى بتسكروا؟ وكم رسوم التوصيل").kind, "store_info");
  assert.equal(detectIntent("مرحبا").kind, "greeting");
  const search = detectIntent("عندكم نسكافيه؟");
  assert.equal(search.kind, "search");
  assert.deepEqual(search.groups.map((x) => x.label), ["نسكافيه"]);
});

test("a bare budget continues the previous request", () => {
  const follow = detectIntent("خليها بـ 15 دينار", "سلة مونة بـ 10 دنانير");
  assert.deepEqual([follow.kind, follow.budget], ["pantry", 15]);
});

test("matches whole words, not letters inside other words", () => {
  const rice = { label: "أرز", terms: ["ارز", "رز"] };
  assert.equal(matchScore("أرز الشعلان 1 كغ", rice), 4);
  assert.equal(matchScore("الأرز البسمتي", rice), 4);
  assert.equal(matchScore("شوكولاتة باللوز", { label: "لوز", terms: ["لوز"] }), 2);
  assert.equal(matchScore("لوز ني", { label: "لوز", terms: ["لوز"] }), 4);
  assert.equal(matchScore("خرزة زينة", rice), 0);
  assert.equal(matchScore("شوكولاتة جالكسي", SNACK_GROUPS[0]), 4);
  assert.equal(matchScore("شيبسات مشكلة", SNACK_GROUPS[1]), 3);
});

test("ranking keeps sellable matches only, offers and cheaper first", () => {
  const group = { label: "شيبس", terms: ["شيبس"] };
  const rows = [
    product("شيبس ليز كبير", 1.0),
    product("شيبس دوريتوس", 0.5, { discount_price: 0.35 }),
    product("شيبس منتهي", 0.3, { stock_quantity: 0 }),
    product("بيبسي", 0.4),
  ];
  const ranked = rankCandidates(rows, group);
  assert.deepEqual(ranked.map((c) => c.name_ar), ["شيبس دوريتوس", "شيبس ليز كبير"]);
  assert.equal(ranked[0].group, "شيبس");
});

test("greedy bundle stays within budget and spreads across groups", () => {
  const candidates = [
    ...rankCandidates([product("شوكولاتة جالكسي", 0.75), product("شوكولاتة كبيرة", 3.5)], SNACK_GROUPS[0]),
    ...rankCandidates([product("شيبس ليز", 0.5)], SNACK_GROUPS[1]),
    ...rankCandidates([product("عصير ربيع", 0.4)], SNACK_GROUPS[4]),
  ];
  const lines = greedyBundle(candidates, SNACK_GROUPS.map((x) => x.label), 10);
  assert.ok(totalFils(lines) <= 10_000);
  assert.deepEqual(new Set(lines.map((l) => l.product.name_ar)).size, lines.length);
  assert.ok(lines.length >= 3, "one of each group first");
  assert.ok(totalFils(lines) >= 5_000, "and tops up quantities while money remains");
  assert.ok(lines.every((l) => l.quantity <= 3));
});

test("greedy bundle without a budget takes one of each group", () => {
  const candidates = rankCandidates([product("شيبس ليز", 0.5), product("شيبس دوريتوس", 0.6)], SNACK_GROUPS[1]);
  const lines = greedyBundle(candidates, ["شيبس"], null);
  assert.equal(lines.length, 1);
  assert.equal(lines[0].quantity, 1);
});

test("a tiny budget gives an empty bundle and an honest reply", () => {
  const candidates = rankCandidates([product("شيبس ليز", 0.5)], SNACK_GROUPS[1]);
  const lines = greedyBundle(candidates, ["شيبس"], 0.2);
  assert.equal(lines.length, 0);
  assert.match(localReply({ kind: "snacks", budget: 0.2, groups: [] }, lines, null), /صغيرة/);
});

test("validation drops unknown products, clamps quantities and enforces the budget", () => {
  const cheap = product("سكر", 0.9, { stock_quantity: 2 });
  const dear = product("زيت", 4.0);
  const refs = new Map<string, Product>([["p1", cheap], ["p2", dear]]);
  const lines = validateBundle(
    [{ ref: "p1", quantity: 5 }, { ref: "p9", quantity: 1 }, { ref: "p2", quantity: 3 }, { ref: "p1", quantity: 1 }],
    refs,
    10,
  );
  const byName = Object.fromEntries(lines.map((l) => [l.product.name_ar, l.quantity]));
  assert.equal(byName["سكر"], 2, "never more than stock");
  assert.equal(byName["زيت"], 2, "most expensive units dropped until it fits");
  assert.ok(totalFils(lines) <= 10_000);
});

test("discount price counts only when it is really lower", () => {
  assert.equal(unitFils(product("x", 1.0, { discount_price: 0.75 })), 750);
  assert.equal(unitFils(product("x", 1.0, { discount_price: 1.5 })), 1000);
  assert.equal(unitFils(product("x", 1.0, { discount_price: 0 })), 1000);
});

test("candidate table gives short refs and real prices", () => {
  const c = rankCandidates([product("شيبس ليز", 0.5, { discount_price: 0.4 })], SNACK_GROUPS[1]);
  const { text, refs } = candidateTable(c);
  assert.match(text, /^p1 \| شيبس ليز \| 0\.400 JOD \| stock 10 \| شيبس \| عرض$/);
  assert.equal(refs.get("p1")?.id, c[0].id);
});

test("reads Gemini's structured answer and rejects junk", () => {
  const ok = parseGeminiAnswer({
    candidates: [{ content: { parts: [{ text: '{"reply_text":"تكرم","items":[{"ref":"p1","quantity":2}]}' }] } }],
  });
  assert.deepEqual(ok, { reply_text: "تكرم", bundle_title: undefined, items: [{ ref: "p1", quantity: 2 }] });
  assert.equal(parseGeminiAnswer({ candidates: [{ content: { parts: [{ text: "not json" }] } }] }), null);
  assert.equal(parseGeminiAnswer({ error: { code: 429 } }), null);
});

test("bundle json carries full product rows and exact totals", () => {
  const p = product("شيبس", 0.35);
  const c = rankCandidates([p], SNACK_GROUPS[1]);
  const out = bundleJson("سلة", [{ product: c[0], quantity: 3 }], 10)!;
  assert.equal(out.total_price, 1.05);
  assert.equal(out.items[0].line_total, 1.05);
  assert.equal(out.items[0].product.id, p.id);
  assert.equal("group" in out.items[0].product, false);
  assert.equal(bundleJson("سلة", [], 10), null);
});

test("store facts come from the settings row", () => {
  const facts = storeFacts({ opens_at: "08:00:00", closes_at: "23:00:00", pickup_enabled: true, points_per_jod: 100 });
  assert.match(facts, /من 8 الصبح لـ 11 بالليل/);
  assert.match(facts, /100 نقطة/);
  assert.match(facts, /مجاني للطلبات فوق 20/);
});

test("bundles skip non-food categories unless the customer searched for the item", () => {
  const group = { label: "زيت", terms: ["زيت"] };
  const rows = [
    product("زيت بيبي جونسون", 1.5, { categories: { name_ar: "منظفات ومستلزمات المنزل" } }),
    product("زيت ذرة", 2.5, { categories: { name_ar: "زيوت وبهارات" } }),
    product("شور جل جونسون اطفال", 1.2, { categories: { name_ar: "سناكس وسكاكر" } }),
  ];
  assert.deepEqual(rankCandidates(rows, group).map((c) => c.name_ar), ["زيت ذرة"]);
  assert.equal(rankCandidates(rows, group, 10, false).length, 2); // the shower gel doesn't mention زيت
});

test("budget wording follows Arabic number agreement", () => {
  assert.equal(jodWords(10), "10 دنانير");
  assert.equal(jodWords(15), "15 دينار");
  assert.equal(jodWords(2), "دينارين");
  assert.match(localReply({ kind: "offers", budget: null, groups: [] }, [], null), /ما في عروض/);
});
