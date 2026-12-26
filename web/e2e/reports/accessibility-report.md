# Automated Accessibility Audit Report (WCAG 2.1 AA) — Frozen UI

**Date:** 2026-12-26  
**Framework:** Next.js `15.5.29` (Production Build)  
**Engine:** axe-core `4.14.0` via `@axe-core/playwright`  
**Test File:** `web/e2e/accessibility.spec.ts`  
**Machine-Readable Output:** `web/e2e/reports/axe-results.json`  
**Standard:** WCAG 2.1 Level AA (`wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`)  
**Cross-Browser Matrix:** Chromium, Firefox, WebKit, Mobile Chrome (Pixel 5), Mobile Safari (iPhone 12)  
**Target Requirement:** **zero critical or serious violations** on every audited key page & frozen UI surface

---

## 1. Audit Summary Across Key Pages & Frozen UI Surfaces

| Page / Component State Audited | Route | Critical | Serious | Moderate | Minor | Result |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Home View** | `/` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Offline Analysis** | `/analyze` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Live Surveillance** | `/live` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Live Quarantine SOC Panel (`QUARANTINED` state)** | `/live` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Reports Directory** | `/reports` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Forensic Report Detail (Demo Baseline)** | `/reports/clean_baseline` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Sealed Report + Grad-CAM Scrubber** | `/reports/AEG-E2E-SEALED` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Developer Console** | `/developer` | 0 | 0 | 0 | 0 | ✅ PASS |
| **RQ3 Study Kit** | `/study` | 0 | 0 | 0 | 0 | ✅ PASS |
| **Settings & Preferences** | `/settings` | 0 | 0 | 0 | 0 | ✅ PASS |

All **10** primary application views and interactive frozen-UI states achieved **zero critical or serious violations** (`0/0/0/0`) across all **5** desktop and mobile browser engines after fixing the mobile `<pre>` horizontal-scroll keyboard accessibility defect documented in [fixed-issues.md](fixed-issues.md).

---

## 2. Interactive Navigation & Screen-Reader Checks

- **Keyboard Focusability (`/analyze`):** Verified — Tab/focus reaches primary interactive control (`Browse files`).
- **Keyboard Focusability (Grad-CAM Scrubber on `/reports/AEG-E2E-SEALED`):** Verified — `frame-scrubber-input`, `prev-frame-btn`, and `next-frame-btn` all accept keyboard focus cleanly.
- **Horizontal Scroll Region Keyboard Access (`ForensicReportExport`):** Verified — fixed during Month 4 mobile audit (`Mobile Chrome` & `Mobile Safari` flagged `scrollable-region-focusable` on the offline verify `<pre>` command block; remediated with `tabIndex={0}`, `role="region"`, `aria-label="Offline verification command"`, and `focus-visible:ring-2`).
- **Table Semantics (`/reports`):** Verified — `<th scope="col">` column headers correlate cells to headers for screen readers.
- **Lighthouse Accessibility Scores:** `98–100 / 100` across all 8 audited routes (both Desktop and Mobile; see [performance-budget.md](performance-budget.md)).
