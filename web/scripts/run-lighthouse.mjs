#!/usr/bin/env node
/**
 * web/scripts/run-lighthouse.mjs
 * ==============================
 * Runs real Lighthouse audits (Desktop + Mobile presets) against the running
 * Next.js production server (`http://localhost:3000` or `LIGHTHOUSE_BASE_URL`)
 * without adding runtime dependencies to `web/package.json`.
 *
 * Output:
 *   web/e2e/reports/lighthouse-results.json
 *
 * Usage:
 *   npm run start   (in another terminal or automated wrapper)
 *   node scripts/run-lighthouse.mjs
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(__dirname, "..");
const REPORT_DIR = path.join(WEB_DIR, "e2e", "reports");
const OUT_PATH = path.join(REPORT_DIR, "lighthouse-results.json");
const BASE_URL = process.env.LIGHTHOUSE_BASE_URL || "http://localhost:3000";

const ROUTES = [
  { name: "Home", url: "/" },
  { name: "Analyze", url: "/analyze" },
  { name: "Live", url: "/live" },
  { name: "Reports List", url: "/reports" },
  { name: "Report Detail", url: "/reports/clean_baseline" },
  { name: "Developer Dashboard", url: "/developer" },
  { name: "RQ3 Study", url: "/study" },
  { name: "Settings", url: "/settings" },
];

const PROFILES = ["desktop", "mobile"];

function findChromiumPath() {
  const candidates = [];
  if (process.env.CHROME_PATH) candidates.push(process.env.CHROME_PATH);
  if (process.env.LOCALAPPDATA) {
    const pwRoot = path.join(process.env.LOCALAPPDATA, "ms-playwright");
    if (fs.existsSync(pwRoot)) {
      for (const entry of fs.readdirSync(pwRoot)) {
        if (entry.startsWith("chromium-")) {
          candidates.push(path.join(pwRoot, entry, "chrome-win64", "chrome.exe"));
          candidates.push(path.join(pwRoot, entry, "chrome-win", "chrome.exe"));
        }
      }
    }
  }
  if (process.platform === "win32") {
    candidates.push("C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe");
  }
  return candidates.find((p) => fs.existsSync(p)) || null;
}

function runAudit(url, profile, chromePath) {
  const relTmp = path.join("e2e", "reports", `.lh_${profile}_${Date.now()}.json`);
  const tmpFile = path.join(WEB_DIR, relTmp);
  const args = [
    "--yes",
    "lighthouse",
    url,
    "--output=json",
    `--output-path=${relTmp}`,
    "--only-categories=performance,accessibility,best-practices,seo",
    '--chrome-flags="--headless=new --no-sandbox --disable-dev-shm-usage"',
    "--quiet",
  ];
  if (profile === "desktop") {
    args.push("--preset=desktop");
  }
  const env = { ...process.env };
  if (chromePath) env.CHROME_PATH = chromePath;

  const proc = spawnSync(process.platform === "win32" ? "npx.cmd" : "npx", args, {
    cwd: WEB_DIR,
    env,
    encoding: "utf-8",
    timeout: 120000,
    shell: process.platform === "win32",
  });

  if (proc.status !== 0 || !fs.existsSync(tmpFile)) {
    throw new Error(`Lighthouse failed (${profile} ${url}): ${proc.stderr || proc.stdout || proc.status}`);
  }

  const raw = JSON.parse(fs.readFileSync(tmpFile, "utf-8"));
  fs.unlinkSync(tmpFile);

  const cats = raw.categories || {};
  const audits = raw.audits || {};
  return {
    performance: Math.round((cats.performance?.score ?? 0) * 100),
    accessibility: Math.round((cats.accessibility?.score ?? 0) * 100),
    best_practices: Math.round((cats["best-practices"]?.score ?? 0) * 100),
    seo: Math.round((cats.seo?.score ?? 0) * 100),
    fcp_ms: Math.round(audits["first-contentful-paint"]?.numericValue ?? 0),
    lcp_ms: Math.round(audits["largest-contentful-paint"]?.numericValue ?? 0),
    tbt_ms: Math.round(audits["total-blocking-time"]?.numericValue ?? 0),
    cls: Number((audits["cumulative-layout-shift"]?.numericValue ?? 0).toFixed(4)),
    speed_index_ms: Math.round(audits["speed-index"]?.numericValue ?? 0),
  };
}

function main() {
  fs.mkdirSync(REPORT_DIR, { recursive: true });
  const chromePath = findChromiumPath();
  console.log(`Using Chrome/Chromium: ${chromePath || "system default"}`);

  const results = {
    generated_utc: new Date().toISOString(),
    base_url: BASE_URL,
    chrome_path: chromePath || "system-default",
    audits: [],
  };

  for (const route of ROUTES) {
    const fullUrl = `${BASE_URL}${route.url}`;
    for (const profile of PROFILES) {
      console.log(`Auditing [${profile}] ${fullUrl} ...`);
      const metrics = runAudit(fullUrl, profile, chromePath);
      results.audits.push({ name: route.name, url: route.url, profile, ...metrics });
      console.log(
        `  Perf=${metrics.performance} A11y=${metrics.accessibility} BP=${metrics.best_practices} SEO=${metrics.seo} ` +
          `FCP=${metrics.fcp_ms}ms LCP=${metrics.lcp_ms}ms TBT=${metrics.tbt_ms}ms CLS=${metrics.cls}`
      );
    }
  }

  fs.writeFileSync(OUT_PATH, JSON.stringify(results, null, 2), "utf-8");
  console.log(`Saved Lighthouse results to ${OUT_PATH}`);
}

main();

