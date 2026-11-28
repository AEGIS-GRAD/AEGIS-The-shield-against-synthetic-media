# RB-06 LLM provider unreachable

**Drill:** DR-6 (`test_dr6_*`) · **Owner:** AI team (planner/judge), Cyber (on-call)

## What you see
- Prometheus: `AegisPlannerFallingBack` (`aegis_planner_fallbacks_total` rising).
- API: `"fallback": true`, `fallback_reason` such as `LLM call failed: ALL_MODELS_FAILED`;
  judge transcript shows `llm_fallback_used: true`.
- Requests in `llm` planner mode are slower than usual if the provider *hangs* rather than
  refuses (see the latency note below).

## What AEGIS already did
- **Planner:** falls back to the Month 1 rule-based baseline. That plan is deterministic and
  always valid, and its detector set is the same eligibility logic as `rules.py`.
- **Judge:** keeps its deterministic, guard-checked verdict. The LLM only writes the narrative
  and cannot change the verdict (guards G1/G2). With the provider down you get the deterministic
  justification.
- Verdicts and evidence sealing are unaffected. The drill runs a full `/orchestrate` request with
  the provider cut and gets HTTP 200, `fallback: true` and a sealed result.

## Latency note (open hand-off H-8)
- If the provider **refuses** connections, fallback costs 4 connection attempts (local model + 3
  cloud models): near-instant on Linux, measured at 4.9 s on the Windows test host.
- If it **hangs**, the planner waits the full timeout for each of its 3 models (measured: 5.0 s
  with 0.5 s / 1.0 s drill timeouts). With the defaults that is about 2 s + 3 × 10 s in the
  planner, and the judge adds up to 3 × 8 s per request.

Until the AI team caps the total retry time, use the workaround below.

## What you do
1. Check whether the provider is actually down (status page, or `curl -m 5 $OPENROUTER_URL`) or
   whether only our key or quota is the problem (HTTP 401/402/429 in the orchestrator log).
2. If the outage will last, switch modes so requests stop waiting on timeouts:
   ```bash
   # .env
   AEGIS_PLANNER_MODE=rule_based
   AEGIS_JUDGE_MODE=deterministic
   ```
   then `docker compose up -d orchestrator`.
3. If the key is the problem, rotate `OPENROUTER_API_KEY` (never commit it) and restart the orchestrator.
4. When the provider is back, restore `AEGIS_PLANNER_MODE=llm` (and the judge mode, if it was changed).

## How you know it is fixed
- New responses show `"fallback": false` and `planner_mode: "llm"`.
- `aegis_planner_fallbacks_total` stops increasing.

## Evidence note
The fallback is recorded in the flight recorder (`fallback`, `fallback_reason`) and in the
sealed evidence record, so every verdict shows which planner produced it.
