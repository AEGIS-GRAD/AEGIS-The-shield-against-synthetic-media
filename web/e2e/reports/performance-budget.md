# Performance Budget Report — Frozen UI (Next.js 15.5.29)

**Date:** 2026-12-26  
**Environment:** Next.js `15.5.29` (Production Build `npm run build` + `next start`)  
**Tool:** Lighthouse (Desktop & Mobile presets via `web/scripts/run-lighthouse.mjs`) + Next.js Build Trace  
**Machine-Readable Output:** `web/e2e/reports/lighthouse-results.json`  
**Note:** Chromium binary used for Lighthouse: Playwright Chromium (`chromium-1223`).

---

## 1. Real Lighthouse Scores & Core Web Vitals

### 1.1 Desktop Preset

| Page | Route | Performance | Accessibility | Best Practices | SEO | FCP | LCP | TBT | CLS |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Home** | `/` | **100** | **100** | 96 | 100 | 244 ms | 487 ms | 0 ms | 0.0000 |
| **Analyze** | `/analyze` | **100** | 98 | 96 | 100 | 488 ms | 537 ms | 0 ms | 0.0000 |
| **Live** | `/live` | **99** | 98 | 96 | 100 | 349 ms | 715 ms | 10 ms | 0.0000 |
| **Reports List** | `/reports` | **99** | **100** | 96 | 100 | 247 ms | 840 ms | 0 ms | 0.0000 |
| **Report Detail** | `/reports/clean_baseline` | 87 | 98 | 96 | 100 | 262 ms | 836 ms | 21 ms | **0.2371** ⚠️ |
| **Developer Dashboard** | `/developer` | **100** | 98 | 96 | 100 | 249 ms | 628 ms | 16 ms | 0.0000 |
| **RQ3 Study** | `/study` | **100** | **100** | 96 | 100 | 244 ms | 467 ms | 3 ms | 0.0000 |
| **Settings** | `/settings` | **100** | 98 | 96 | 100 | 246 ms | 476 ms | 13 ms | 0.0000 |

### 1.2 Mobile Preset

| Page | Route | Performance | Accessibility | Best Practices | SEO | FCP | LCP | TBT | CLS |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Home** | `/` | **98** | **100** | 96 | 100 | 906 ms | 2109 ms | 144 ms | 0.0000 |
| **Analyze** | `/analyze` | **94** | 98 | 96 | 100 | 909 ms | 2221 ms | 230 ms | 0.0000 |
| **Live** | `/live` | 84 | 98 | 96 | 100 | 924 ms | **3382 ms** ⚠️ | 350 ms | 0.0000 |
| **Reports List** | `/reports` | 89 | **100** | 96 | 100 | 903 ms | **3350 ms** ⚠️ | 187 ms | 0.0000 |
| **Report Detail** | `/reports/clean_baseline` | **62** ⚠️ | 98 | 96 | 100 | 1122 ms | 2477 ms | **515 ms** ⚠️ | **0.6295** ⚠️ |
| **Developer Dashboard** | `/developer` | 89 | 98 | 96 | 100 | 908 ms | **3016 ms** ⚠️ | 273 ms | 0.0000 |
| **RQ3 Study** | `/study` | **96** | **100** | 96 | 100 | 904 ms | 2238 ms | 189 ms | 0.0000 |
| **Settings** | `/settings` | 85 | 98 | 96 | 100 | 1579 ms | 2384 ms | 476 ms | 0.0000 |

---

## 2. First Load JS Bundle Audit (`next build` — Next.js `15.5.29`)

Shared JS baseline across all routes: **`103 kB`** (`chunks/255-d1a5c4d6b601e986.js` `46.3 kB`, `chunks/4bd1b696-409494caf8c83275.js` `54.2 kB`, other `2.05 kB`).

| Route | Page Size | First Load JS | Budget (< 250 kB) |
| :--- | ---: | ---: | :---: |
| `/` | 6.21 kB | 121 kB | ✅ PASS |
| `/analyze` | 9.18 kB | 129 kB | ✅ PASS |
| `/analyze/processing` | 5.58 kB | 126 kB | ✅ PASS |
| `/demo` | 46.4 kB | 149 kB | ✅ PASS |
| `/design-system` | 4.44 kB | 121 kB | ✅ PASS |
| `/developer` | 9.23 kB | 227 kB | ⚠️ PASS (Heavy) |
| `/developer/api` | 4.78 kB | 122 kB | ✅ PASS |
| `/developer/logs` | 6.84 kB | 118 kB | ✅ PASS |
| `/developer/security` | 9.12 kB | 223 kB | ⚠️ PASS (Heavy) |
| `/developer/telemetry` | 5.89 kB | 224 kB | ⚠️ PASS (Heavy) |
| `/developer/webhooks` | 4.23 kB | 121 kB | ✅ PASS |
| `/live` | 18.5 kB | 242 kB | ⚠️ PASS (Heavy) |
| `/reports` | 7.58 kB | 123 kB | ✅ PASS |
| `/reports/[id]` | 26.6 kB | 152 kB | ✅ PASS |
| `/settings` | 4.19 kB | 121 kB | ✅ PASS |
| `/study` | 18.3 kB | 130 kB | ✅ PASS |

---

## 3. Accepted Performance Exceptions (Frozen UI)

| ID | Route / Metric | Measured Value | Target | Rationale & Post-Defense Plan |
| :--- | :--- | :--- | :--- | :--- |
| **`PERF-EXC-01`** | `/reports/clean_baseline` CLS & Mobile Perf | Desktop CLS `0.2371` (Perf `87`), Mobile CLS `0.6295` (Perf `62`, TBT `515 ms`) | CLS `< 0.10`, Mobile Perf `>= 85` | Async client hydration of report evidence cards & demo fixture payload causes layout shift on first paint; zero functional or accessibility defect (Desktop LCP `836 ms`, A11y `98`). Deferred past defense freeze to avoid risking frozen report layout snapshots; post-defense fix: fixed-height skeleton placeholders matching final card geometry. |
| **`PERF-EXC-02`** | `/live` & `/developer*` First Load JS / Mobile LCP | `/live`: `242 kB` (Mobile LCP `3382 ms`, Perf `84`); `/developer`: `227 kB` (Mobile LCP `3016 ms`) | `< 200 kB` soft target / LCP `< 2500 ms` | All routes pass the `250 kB` hard SLA; `recharts` + `LiveQuarantinePanel` account for the extra weight. Post-defense fix: `next/dynamic` (`ssr: false`) lazy-load for charts. |
| **`PERF-EXC-03`** | Raw `<img>` ESLint warnings | 8 warnings across `analyze`, `live`, `reports/[id]`, `LiveQuarantinePanel`, `GradCamScrubber`, `SurveillanceMonitor` | `next/image` preferred | Images are dynamic base64 Grad-CAM overlays, live camera frames, or local blob URLs where Next.js image optimization proxy is not applicable without custom loader config. |
