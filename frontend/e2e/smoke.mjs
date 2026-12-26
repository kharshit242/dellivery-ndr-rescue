/**
 * Browser smoke test verifying login gate, simulator tab, /analytics & /brands redirects,
 * strict CSP headers (zero console CSP violations), and 360x800 + 390x844 mobile overflow (AUD-24, AUD-27, AUD-36).
 *
 * Run against a running Next.js server:
 *   BASE_URL=http://127.0.0.1:3000 node frontend/e2e/smoke.mjs
 */
import assert from "node:assert/strict";

const baseUrl = (process.env.BASE_URL || "http://127.0.0.1:3000").replace(/\/$/, "");

let playwright;
try {
  playwright = await import("playwright");
} catch {
  console.error("Playwright is not installed. Run: (cd frontend && npm i -D playwright --legacy-peer-deps && npx playwright install chromium)");
  process.exit(1);
}

const browser = await playwright.chromium.launch({ headless: true });
const consoleErrors = [];
const pageErrors = [];

try {
  const context = await browser.newContext({ viewport: { width: 1366, height: 768 } });
  const page = await context.newPage();
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(String(err)));

  // 1. Home route renders Ops login gate & hardened CSP headers
  const res = await page.goto(`${baseUrl}/`, { waitUntil: "networkidle" });
  assert.ok(res && res.status() === 200, "Home page should return 200");
  const csp = res.headers()["content-security-policy"] || "";
  assert.ok(csp.includes("default-src 'self'"), "CSP default-src should be present");
  assert.ok(csp.includes("object-src 'none'"), "CSP object-src 'none' should be present");
  await page.getByRole("button", { name: /Sign In to Ops Console/i }).waitFor({ timeout: 10000 });

  // 2. Customer Simulator tab works without login
  await page.goto(`${baseUrl}/?tab=chat`, { waitUntil: "networkidle" });
  await page.getByRole("button", { name: /Mint Live NDR/i }).waitFor({ timeout: 10000 });

  // 3. Direct /analytics and /brands routes redirect cleanly
  await page.goto(`${baseUrl}/analytics`, { waitUntil: "networkidle" });
  assert.ok(page.url().includes("tab=analytics"), `Expected tab=analytics, got ${page.url()}`);
  await page.goto(`${baseUrl}/brands`, { waitUntil: "networkidle" });
  assert.ok(page.url().includes("tab=brands"), `Expected tab=brands, got ${page.url()}`);

  // 4. Mobile 360x800 and 390x844 have zero horizontal overflow
  for (const vp of [
    { width: 360, height: 800 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(vp);
    await page.goto(`${baseUrl}/?tab=chat`, { waitUntil: "networkidle" });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    assert.equal(overflow, false, `Mobile ${vp.width}x${vp.height} viewport should not overflow horizontally`);
  }

  assert.equal(pageErrors.length, 0, `Unexpected page errors: ${pageErrors.join("; ")}`);
  const cspViolations = consoleErrors.filter((e) => e.toLowerCase().includes("content security policy"));
  assert.equal(cspViolations.length, 0, `CSP violations: ${cspViolations.join("; ")}`);

  console.log("Browser smoke test passed!");
} finally {
  await browser.close();
}
