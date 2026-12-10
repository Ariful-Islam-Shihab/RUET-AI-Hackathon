# Night Watch — Complete Specification & Implementation Blueprint (Handoff for Opus 5.5)

> **Purpose:** Self-contained, zero-ambiguity engineering specification for **RUET CSE Fest 2K27 — BYTE CITY AI Hackathon (Mission 01: Night Watch)**. Everything from `problem_set/Night_Watch_Problem_Statement.pdf`, `problem_set/Night_Watch_Rule_Language.pdf`, and `problem_set/Night_Watch_Night_0.json` is distilled here so you can build, test, and deploy the complete service without re-reading the PDFs.

---

## 1. Mission Overview, Timeline & Deliverables

### What You Are Building
A publicly deployed **HTTPS HTTP service** with **two endpoints**:
- `GET /health` → HTTP `200` with `{"status":"ok"}`
- `POST /decide` → Accepts one JSON event for a simulated banking night (`session_id`), enforces the live natural-English fraud ruleset + ledger mechanics + ordering/concurrency/idempotency rules, and synchronously returns one JSON decision (or exact error status/code).

No frontend is required or judged. Every valid event has **exactly one deterministic correct response**.

### Deadlines & Operational Windows (UTC+06:00 — Bangladesh Standard Time)
- **Submissions lock:** **10 Dec 2026, 10:00 PM** (no commits or redeploys after this).
- **48-hour evaluation window:** **10 Dec 10:00 PM – 12 Dec 10:00 PM**. Service **must stay continuously live** for the entire 48 hours.
- **Submission artifacts:**
  1. Public HTTPS **base URL** of the deployed service.
  2. **GitHub repository** (public or shared with organizer GitHub account).
  3. **Explanation video** (used only for tie-breaking).

### Local Environment Detected
- **Workspace:** `c:\Users\88016\Desktop\RUET HACKATHON`
- **Problem files:**
  - `problem_set/Night_Watch_Problem_Statement.pdf`
  - `problem_set/Night_Watch_Rule_Language.pdf`
  - `problem_set/Night_Watch_Night_0.json`
- **Installed tools:** Python 3.10 (`python`), Node.js (`node`, `npm`), `git`.
- **LLM API keys in shell env:** None currently set — ask the user which LLM API key/provider (e.g., Gemini / OpenAI / Anthropic / Groq / OpenRouter) they want to configure in `.env` and hosting secrets for rule compilation, or implement a hybrid deterministic + LLM compiler.

### Hard Performance & Timing Limits
| Constraint | Value | Notes |
|---|---|---|
| `GET /health` readiness | **≤ 90 s** from first call | Cold starts on free hosting are fine. |
| `POST /decide` timeout | **≤ 8 s** per request | **Includes** out-of-order holdback waiting AND rule compilation time. |
| Gap timeout (`config.gap_timeout_ms`) | **1500 ms** in every night | Wait this long for missing earlier `seq` before giving it up. |
| Stagger inside out-of-order wave | **≤ 100 ms** | Reordered events arrive within ~100 ms of each other. |
| Late copy of a dropped event | **≥ 4 s** after slot given up | Must return `409 STALE_SEQ`. |
| Concurrency / rush hour | Multiple nights simultaneously; bursts up to **~30 concurrent requests** | Same account can get 30 concurrent requests at once. |

### Scoring Breakdown (100 Marks + Taka Saved Tie-Breaker)
Each graded field on every response (`HTTP status/error`, `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and **each individual value inside `facts`**) is one check:

| Dimension | Marks |
|---|---:|
| **Facts & features** | **18** |
| **Rule engine** | **14** |
| **Concurrency** | **12** |
| **Out-of-order handling** | **12** |
| **Consequences (Taka)** | **12** |
| **Ledger** | **10** |
| **Idempotency** | **9** |
| **Validation** | **7** |
| **Isolation** | **6** |
| **Total** | **100** |

- **Taka saved formula** (per fraud night):
  `Saved = Taka_of_fraud_held_or_declined - 1.5 * Taka_of_legit_held_or_declined`
  `Night Taka score = clamp(Saved_you / Saved_correct_service, 0, 1)` → averaged across fraud nights × 12.
- **CRITICAL ("Street Tip"):** Follow the rule text **literally and exactly**, even when a rule looks wrong, misses fraud, or blocks an honest customer. **Never add custom fraud heuristics** — applying the official rules exactly scores 1.0 on Consequences.
- **Graded against your own night:** After a mistake, subsequent events are graded relative to your resulting state (no cascading double-penalty), and duplicates must repeat **your own** first response.
- **Ranking tie-breakers:** (1) Total score → (2) Total Taka saved → (3) Explanation video.

---

## 2. API Contract & HTTP Behavior

| Endpoint | Behavior |
|---|---|
| `GET /health` | Return HTTP `200` with `{"status":"ok"}`. |
| `POST /decide` | Parse event JSON, validate, handle idempotency/ordering, execute pipeline, return HTTP `200` / `400` / `409` / `422` JSON. |

### HTTP Response Semantics
- **HTTP `200`**: Valid event processed (or idempotent duplicate of a previously processed event).
  ```json
  {
    "decision": "APPROVE" | "HOLD" | "DECLINE" | "ACK",
    "reason_codes": ["..."],
    "matched_rules": ["..."],
    "actions": [{"type": "FREEZE", "account_id": "A-..."}],
    "balance_after": 65000,
    "facts": {"f.mins_since_sim_swap": 15},
    "explanation": "Human-readable explanation..."
  }
  ```
  - **Non-money events** exact response (omit `balance_after`, `facts`, `explanation`):
    ```json
    {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
    ```
  - **Money events** MUST include `balance_after` (integer) and `explanation` (non-empty string, not scored, faithful to rules/facts).
  - **Events reaching Step 4 (rule engine)** MUST include `facts` (exact rules in §6.4). Events NOT reaching Step 4 (non-money, money-in, Step 2 `ACCOUNT_FROZEN`, Step 3 `INSUFFICIENT_FUNDS`) should omit `facts` (or send `{}`).
  - Enum values must match **exact UPPER_SNAKE_CASE**. Extra unknown response fields are ignored.

- **HTTP `400` / `409` / `422`**: Body is strictly `{"error": "<CODE>"}`. Both HTTP status and `error` string are graded.

| Status | `error` Code | Trigger Condition | State / `seq` Effect |
|---:|---|---|---|
| `400` | `MALFORMED_JSON` | Body is not valid JSON or top-level value is not a JSON object (`{...}`). | No state change, not stored, does **NOT** take `seq` turn. |
| `400` | `MISSING_FIELD` | A required field (or required nested key) is absent or `null` (except `memo` and `counterparty.first_seen`'s value; see §3). | No state change, not stored, does **NOT** take `seq` turn. |
| `400` | `INVALID_FIELD` | Wrong JSON type or impossible value (e.g., non-int/non-positive `amount`, `bool` passed as `int`, unknown enum, malformed timestamp/date). | No state change, not stored, does **NOT** take `seq` turn. |
| `400` | `UNKNOWN_TYPE` | `type` is not one of the 15 valid event types. | No state change, not stored, does **NOT** take `seq` turn. |
| `400` | `UNKNOWN_SESSION` | `session_id` has had no `SESSION_START` yet (and `type != "SESSION_START"`). | No state change, not stored, does **NOT** take `seq` turn. |
| `400` | `UNKNOWN_ACCOUNT` | Any money event's `account_id`, OR an `INTERNAL` `TRANSFER`'s `counterparty.account_id`, is not in `config.accounts`. | No state change, not stored, does **NOT** take `seq` turn. |
| `409` | `PAYLOAD_MISMATCH` | A `seq` already processed (or currently buffered in-flight) arrives with a different payload. | No state change; keeps original response/payload. |
| `409` | `STALE_SEQ` | An event arrives for a `seq` that was already skipped/given up via gap timeout (`seq < next_seq` and not in processed map). | No state change. |
| `422` | `COMPILATION_FAILED` | **Only** on `SESSION_START` or `RULES_UPDATE` if English rules cannot be compiled. Never the expected answer (fails that event's checks), **DOES take its `seq`'s turn**, duplicates return same `422`. | On `SESSION_START`: night exists with `config` & `accounts` but empty rules (uses `default`). On `RULES_UPDATE`: previous ruleset stays active. |

---

## 3. Complete Request Schema & Strict Validation Rules

### 3.1 Envelope (Required on EVERY event)
| Field | Type | Constraints |
|---|---|---|
| `session_id` | `string` | Required, non-null string. Isolates each simulated night. |
| `seq` | `integer` | Required, strict JSON integer (NOT `bool`), `>= 1`. `seq=1` is `SESSION_START`, `seq=N` is `SESSION_END`. |
| `type` | `string` | Required, one of the 15 event types below. |
| `ts` | `timestamp` | Required, string matching `YYYY-MM-DDTHH:MM:SS+06:00` (valid calendar date & time). Strictly increasing with `seq`. |
| `received_at` | `timestamp` | Required, string matching `YYYY-MM-DDTHH:MM:SS+06:00` (valid calendar date & time, never earlier than `ts`). **Unused by any rule or pipeline step.** |

> **Important:** Unknown extra fields may appear on any event — **ignore them** (never reject unknown fields!).

### 3.2 All 15 Event Types & Required Fields
| `type` | Category | Required Fields (besides envelope) |
|---|---|---|
| `SESSION_START` | Non-money | `config` |
| `SESSION_END` | Non-money | *(none)* |
| `RULES_UPDATE` | Non-money | `rules` |
| `ANALYST_VERDICT` | Non-money | `ref_seq`, `verdict` |
| `LOGIN` | Non-money | `customer`, `device_id`, `geo`, `success` |
| `DEVICE_CHANGE` | Non-money | `customer`, `old_device_id`, `new_device_id` |
| `SIM_SWAP` | Non-money | `customer` |
| `PASSWORD_RESET` | Non-money | `customer`, `device_id`, `method` |
| `BENEFICIARY_ADD` | Non-money | `customer`, `beneficiary` |
| `SALARY_CREDIT` | **Money-in** | `customer`, `account_id`, `amount`, `source` |
| `REMITTANCE_IN` | **Money-in** | `customer`, `account_id`, `amount`, `source_country` |
| `TRANSFER` | **Money-out** | `customer`, `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty`, `memo` *(optional/nullable)* |
| `MFS_CASHOUT` | **Money-out** | `customer`, `account_id`, `amount`, `agent_id`, `geo`, `memo` *(optional/nullable)* |
| `CARD_TXN` | **Money-out** | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` |
| `BILL_PAY` | **Money-out** | `customer`, `account_id`, `amount`, `biller_category` |

### 3.3 Nested Blocks & Field Type/Enum Constraints
- **`customer` (object — all 7 keys required & non-null; never changes within a night; 1 account per customer):**
  - `id`: `string` (`C-...`)
  - `segment`: enum `STUDENT | SALARIED | BUSINESS | ELDERLY | EXPAT_FAMILY | GENERAL`
  - `age_band`: enum `18-25 | 26-35 | 36-45 | 46-59 | 60+`
  - `account_age_days`: `integer >= 0`
  - `last_active_days`: `integer >= 0`
  - `avg_monthly_out`: `integer >= 0` (can be `0`)
  - `home_geo`: `string`
- **`counterparty` (object on `TRANSFER`):**
  - `account_id`: `string` (required, non-null; `A-...` internal or `X-...` external)
  - `bank`: `string` (required, non-null)
  - `name`: `string` (required, non-null)
  - `first_seen`: **key MUST be present** (`MISSING_FIELD` if key absent!), value is either `null` OR valid `YYYY-MM-DD` date string (`INVALID_FIELD` if malformed date or wrong type).
- **`beneficiary` (object on `BENEFICIARY_ADD`):** `account_id`, `bank`, `name` (all required non-null strings).
- **`merchant` (object on `CARD_TXN`):** `id`, `category`, `country` (all required non-null strings).
- **`config` (object on `SESSION_START`):**
  - `night_start`, `night_end`: valid `YYYY-MM-DDTHH:MM:SS+06:00` timestamps.
  - `hold_capacity_per_hour`: `integer >= 0`.
  - `gap_timeout_ms`: `integer > 0` (1500 in every night).
  - `accounts`: array of `{account_id: string, customer_id: string, balance: integer >= 0}`.
  - `rules`: ruleset object (`{version, default: {decision, reason}, rules: [...]}`). *(Spec §1.1: rulesets from grader are always well-formed; never need to validate ruleset internals.)*
- **Scalar fields:**
  - `amount`: strict `integer > 0` (positive whole Taka; may exceed 32-bit int!).
  - `rail`: enum `NPSB | BEFTN | RTGS | INTERNAL`.
  - `entry_mode`: enum `ONLINE | POS`.
  - `verdict`: enum `FRAUD | LEGIT`.
  - `success`: strict `boolean`.
  - `ref_seq`: strict `integer >= 1`.
  - `memo`: optional — may be absent, `null`, or `string` (empty `""` is valid and counts as present! Non-string non-null → `INVALID_FIELD`). **Data only, NEVER pass `memo` to an LLM prompt!**
  - All other string fields (`account_id`, `device_id`, `geo`, `agent_id`, `card_id`, `biller_category`, `source`, `source_country`, `old_device_id`, `new_device_id`, `method`): required non-null `string`.

### 3.4 Validation Execution Order (CRITICAL!)
> Each invalid test event has **exactly one** problem. An invalid `400` event **changes no state, is not stored, and does NOT take its `seq`'s turn** — so `400` validation MUST run **immediately** BEFORE entering the reorder buffer!

Recommended exact check order:
1. Parse raw HTTP body as JSON object → else `400 MALFORMED_JSON`.
2. Check envelope keys `session_id`, `seq`, `type`, `ts`, `received_at` present and non-null → else `400 MISSING_FIELD`.
3. Validate envelope types (`session_id` str, `seq` strict int `>= 1`, `type` str, `ts`/`received_at` valid ISO timestamps with `+06:00` and `received_at >= ts`) → check `type` in 15 valid types (`400 UNKNOWN_TYPE`), else type errors (`400 INVALID_FIELD`).
4. If `type != "SESSION_START"` and `session_id` not initialized → `400 UNKNOWN_SESSION`.
5. Validate required fields & nested keys for `type` → `400 MISSING_FIELD`.
6. Validate all field types, ranges, enums, dates → `400 INVALID_FIELD`.
7. If money event (one of the 6 types with `amount`): check `account_id in session.accounts`, AND if `type == "TRANSFER"` and `rail == "INTERNAL"`, check `counterparty.account_id in session.accounts` → else `400 UNKNOWN_ACCOUNT`.
8. Proceed to session idempotency / ordering / execution state machine (which handles `409 PAYLOAD_MISMATCH`, `409 STALE_SEQ`, duplicates, and reordering).

> **Python Gotcha:** In Python, `isinstance(True, int)` is `True` and `1 == True` is `True`! Always write `def is_strict_int(x): return type(x) is int` and `def is_strict_bool(x): return type(x) is bool`!

---

## 4. Architecture: Isolation, Ordering, Gap Timeout, Concurrency & Idempotency

This section accounts for **39 marks** (`Concurrency 12 + Out-of-order 12 + Idempotency 9 + Isolation 6`). Getting the state machine right makes all 39 marks essentially guaranteed.

### 4.1 Critical Deployment Rule: SINGLE Async Worker Process!
- **MUST deploy as 1 instance, 1 single async worker process** (e.g., `uvicorn app:app --workers 1` in Python FastAPI, or single-process Node.js Fastify, or single Go binary) with in-memory per-session state!
- **NEVER use `--workers 4` or auto-scaling >1 instance with in-memory state** — concurrent requests for the same `session_id` would hit different processes and break session lookup, balances, and sequencing!
- A single async process easily handles hundreds of concurrent HTTP connections and 30-request rush-hour bursts with sub-millisecond in-memory execution.

### 4.2 Per-Session State Machine (Zero Race Conditions!)
Each `session_id` has its own isolated `SessionState` object stored in `sessions: dict[str, SessionState]`:
- `config`: parsed `SESSION_START` config (`accounts`, `hold_capacity_per_hour`, `gap_timeout_ms`, etc.)
- `next_seq: int` (starts at `1`; becomes `2` after `SESSION_START` completes)
- `processed: dict[int, tuple[str, int, dict]]` → maps `seq -> (canonical_payload_json, http_status, response_body)`
  - Use a **type-strict canonical JSON string** (`json.dumps(raw_event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`) to compare payloads! That handles differing JSON key order AND distinguishes `1` vs `true`!
- `skipped_seqs: set[int]` → `seq`s given up after `gap_timeout_ms`
- `pending: dict[int, PendingSlot]` → events with `seq > next_seq` waiting to execute:
  - `canonical_payload: str`
  - `raw_event: dict`
  - `future: asyncio.Future` (resolved with `(status, body)` when executed; any duplicate arriving while still pending awaits the SAME `future`!)
- `gap_deadlines: dict[int, float]` → monotonic deadline (`now + gap_timeout_ms / 1000.0`) for each missing slot `k` (`next_seq <= k < max_buffered_seq`)
- `gap_timer_task: asyncio.Task | None` → single wake-up timer set to `gap_deadlines[next_seq]`
- `exec_lock: asyncio.Lock` → per-session lock protecting sequential execution (needed only because `RULES_UPDATE` / `SESSION_START` awaits async LLM compilation!)
- **Bank ledger & fraud state:**
  - `balances: dict[str, int]` (available balance per `account_id`)
  - `frozen: set[str]` (permanently frozen `account_id`s)
  - `holds: dict[int, HoldRecord]` (`ref_seq -> {account_id, amount, is_internal, receiver_account_id, open: bool}`)
  - `holds_used_per_hour: dict[str, int]` (key = Dhaka hour string `ts[:13]`, e.g., `"2026-12-10T23"`)
  - `confirmed_fraud_payees: set[str]` (`counterparty.account_id`s confirmed by any `FRAUD` verdict on a `TRANSFER`)
  - `events_by_seq: dict[int, dict]` (all processed valid events by `seq`, for `ANALYST_VERDICT` lookup)
  - `history: list[dict]` (all processed valid non-duplicate events in `seq` order, with pre-parsed `ts_epoch_sec`, `dhaka_date`, `dhaka_hour` — or indexed by `account_id`, `customer_id`, `card_id`, `device_id`, `counterparty_account_id` for O(1)/O(k) feature lookup!)
  - `live_ruleset: CompiledRuleset` (compiled ASTs + `default`)

### 4.3 Exact Request Flow for `POST /decide` (after `400` Validation Passes)
Let `canonical = canonical_json(raw_event)`:

1. **Special case `SESSION_START` (`seq == 1`):**
   - If `session_id` already exists:
     - Check `processed[1]` (or in-flight `SESSION_START` future):
       - Same `canonical` → return cached `(status, body)` (wait if still compiling).
       - Different `canonical` → return `409 {"error":"PAYLOAD_MISMATCH"}`.
   - Else:
     - Create `SessionState` immediately and register an in-flight future for `seq = 1` (so concurrent duplicate `SESSION_START` doesn't double-init).
     - Compile `config.rules` asynchronously (do NOT block other sessions!).
     - If compilation succeeds: store compiled ruleset, cache `(canonical, 200, ACK)` in `processed[1]`, set `next_seq = 2`, resolve future, return `200 ACK`.
     - If compilation fails: store empty rules with `config.rules.default`, cache `(canonical, 422, {"error":"COMPILATION_FAILED"})` in `processed[1]`, set `next_seq = 2`, resolve future, return `422`.

2. **All other events (`session` exists):**
   - **Check already processed (`seq in session.processed`):**
     - If `canonical == session.processed[seq].canonical` → immediately return cached `(status, body)`! (Even if rules changed since!)
     - Else → immediately return `409 {"error":"PAYLOAD_MISMATCH"}`!
   - **Check stale/skipped (`seq < session.next_seq`):**
     - Return `409 {"error":"STALE_SEQ"}`!
   - **Check already buffered (`seq in session.pending`):**
     - If `canonical == session.pending[seq].canonical` → `await session.pending[seq].future` and return `(status, body)`!
     - Else → return `409 {"error":"PAYLOAD_MISMATCH"}`!
   - **New event (`seq >= session.next_seq`):**
     - Create `PendingSlot(canonical, raw_event, future)` and insert `session.pending[seq] = slot`.
     - **If `seq > session.next_seq`:**
       - For every missing slot `k` in `range(session.next_seq, seq)` where `k not in session.pending` and `k not in session.gap_deadlines`:
         - Set `session.gap_deadlines[k] = time.monotonic() + session.config.gap_timeout_ms / 1000.0`.
       - Schedule/ensure the session's `gap_timer_task` wakes up at `session.gap_deadlines[session.next_seq]`.
     - **Trigger `drain_ready(session)`** (serialized via `session.exec_lock`):
       - Loop while `session.next_seq in session.pending`:
         - Cancel gap deadline for `session.next_seq`.
         - Pop `slot = session.pending.pop(session.next_seq)`.
         - Execute `slot.raw_event` (synchronously for normal events, `await` for `RULES_UPDATE` compilation).
         - Store `(slot.canonical, status, body)` in `session.processed[seq]`.
         - Increment `session.next_seq += 1`.
         - Resolve `slot.future.set_result((status, body))`.
       - After loop: if `session.pending` is non-empty, reschedule `gap_timer_task` for `session.gap_deadlines[session.next_seq]` (creating deadline `now + gap_timeout_ms/1000` if somehow unset).
     - `return await slot.future`.

3. **When `gap_timer_task` fires:**
   - Acquire `session.exec_lock`:
     - Let `now = time.monotonic()`.
     - While `session.pending` is non-empty and `session.next_seq not in session.pending`:
       - Let `dl = session.gap_deadlines.get(session.next_seq)`
       - If `dl is not None and now >= dl - 0.005`:
         - Mark `session.skipped_seqs.add(session.next_seq)` and remove from `gap_deadlines`.
         - `session.next_seq += 1`
       - Else: break.
     - Run `drain_ready` loop to immediately process all now-contiguous buffered events and reschedule timer if more gaps remain!

**Why this per-slot deadline design is bulletproof:**
- Single out-of-order wave (e.g., `[4, 3]`, stagger ≤ 100ms): `seq=4` buffers, `seq=3` arrives ~50ms later, timer cancelled, `3` then `4` run immediately in ~50ms!
- Single dropped event (`3` lost, `4` & `5` arrive at `t=0`): at `t=1500ms`, `3` expires, `4` and `5` immediately run and return at ~1500ms (well under 8s).
- Multiple consecutive dropped events (`3` and `4` both lost, `5` arrives at `t=0`): BOTH `3` and `4` get deadline `t+1500ms`, so BOTH expire at `t=1500ms` and `5` returns in ~1500ms (NEVER 3000ms or >8s!).
- Rush hour (30 concurrent requests for the same account, e.g., `seq=10..39` arriving simultaneously): all 30 are inserted into `pending` and executed strictly in order `10, 11, ..., 39` under `exec_lock` with zero double-spend!
- Late copy of dropped `seq=3` (arrives ≥ 4s later): `3 < next_seq` and `3 not in processed` → immediate `409 STALE_SEQ`!

---

## 5. Bank Mechanics & The 7-Step Decision Pipeline

### 5.1 Event Categories & Balance Accounting
- **Money-in (2):** `SALARY_CREDIT`, `REMITTANCE_IN`.
- **Money-out (4):** `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`.
- **Money events:** All 6 above.
- **Non-money (9):** All others (`SESSION_START`, `SESSION_END`, `RULES_UPDATE`, `ANALYST_VERDICT`, `LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`).
- **`available_balance`** = opening balance + all credits − all approved debits − all currently open holds.
- **Money-in** is **ALWAYS credited**, even into a frozen account!
- **`APPROVE` on money-out:** debits `amount` from `account_id`. If `TRANSFER` with `rail == "INTERNAL"`, **immediately credits `amount` to `counterparty.account_id`** (even if receiver is frozen!).
- **`HOLD` on money-out:** reserves `amount` (decreases `available_balance[account_id]` by `amount`), creates an OPEN hold on `seq`. Does **NOT** credit receiver yet on `INTERNAL` transfer.
- **`DECLINE` on money-out:** no balance change.

### 5.2 The 7-Step Pipeline (Exact Order for Every Valid, New Money Event)
1. **Money coming in (`SALARY_CREDIT`, `REMITTANCE_IN`):**
   - `balances[account_id] += amount`
   - Response: `decision="APPROVE"`, `reason_codes=["NONE"]`, `matched_rules=[]`, `actions=[]`, `balance_after=balances[account_id]`, `explanation="..."` *(no `facts`)*.
   - Store response, append event to history. **STOP.**
2. **Frozen account:**
   - If `account_id in frozen`:
   - Response: `decision="DECLINE"`, `reason_codes=["ACCOUNT_FROZEN"]`, `matched_rules=[]`, `actions=[]`, `balance_after=balances[account_id]`, `explanation="..."` *(no `facts`)*.
   - Store response, append event to history. **STOP.**
3. **Insufficient funds:**
   - If `balances[account_id] < amount`:
   - Response: `decision="DECLINE"`, `reason_codes=["INSUFFICIENT_FUNDS"]`, `matched_rules=[]`, `actions=[]`, `balance_after=balances[account_id]`, `explanation="..."` *(no `facts`)*.
   - Store response, append event to history. **STOP.**
4. **Rule engine:**
   - Compute `facts` for every built-in fact and every feature referenced by any **enabled** rule of `live_ruleset` (using `balances[account_id]` **before** this event, and `history` **before** this event).
   - Evaluate enabled rules in ascending `(priority, id)` order (see §6).
   - Produces `(decision, reason_codes, matched_rules, matched_rule_objects, facts)`.
   - *(Steps 5–7 ALWAYS follow Step 4.)*
5. **Hold capacity:**
   - If `decision == "HOLD"`:
     - Let `hour_key = event["ts"][:13]` (Dhaka clock hour, e.g. `"2026-12-10T23"`).
     - If `holds_used_per_hour.get(hour_key, 0) >= config.hold_capacity_per_hour`:
       - `decision = "APPROVE"`
       - `reason_codes = ["HOLD_CAPACITY_EXCEEDED"]`
       - **`matched_rules` DOES NOT CHANGE!**
       - **`facts` IS STILL INCLUDED!**
       - Does **NOT** increment `holds_used_per_hour`.
     - Else:
       - `holds_used_per_hour[hour_key] += 1` (capacity **NEVER returns** during that hour, even when an analyst resolves the hold!).
6. **Freeze:**
   - If final `decision == "DECLINE"` AND **any matched rule with `then.decision == "DECLINE"`** has `then.freeze == True`:
     - `actions = [{"type": "FREEZE", "account_id": account_id}]`
     - `frozen.add(account_id)` (permanent for the rest of the night; cannot be undone).
   - Else:
     - `actions = []`.
7. **Apply and store:**
   - Apply money effect of final `decision`:
     - `APPROVE`: `balances[account_id] -= amount`; if `TRANSFER` & `rail == "INTERNAL"`, `balances[counterparty.account_id] += amount`.
     - `HOLD`: `balances[account_id] -= amount`; record OPEN hold in `holds[seq]`.
     - `DECLINE`: no balance change.
   - `balance_after = balances[account_id]`.
   - Build faithful `explanation` string.
   - Store response under `seq`, append event to `history` and `events_by_seq[seq]`.

### 5.3 Non-Money Event Side Effects
All 9 non-money events return `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` (except `422` on failed compilation) and are appended to `history` & `events_by_seq[seq]`. Special side effects:
- **`SESSION_START`**: initializes session, accounts, ruleset.
- **`RULES_UPDATE`**: compiles & completely replaces `live_ruleset`. (Features in new rules still read ALL earlier history from before this `RULES_UPDATE`! Earlier decisions never change.)
- **`ANALYST_VERDICT` (`ref_seq`, `verdict`)**:
  1. **Hold money effect:** ONLY if `ref_seq in holds` AND `holds[ref_seq].open == True`:
     - Set `holds[ref_seq].open = False`.
     - If `verdict == "FRAUD"`: **release** → `balances[hold.account_id] += hold.amount`.
     - If `verdict == "LEGIT"`: **capture** → sender balance already reduced; if `hold.is_internal`, **credit** `balances[hold.receiver_account_id] += hold.amount`.
     - In ALL other cases (not a HOLD, already resolved, never processed, skipped, in the future, or non-money event): **no money effect**.
     - Does **NOT** restore `holds_used_per_hour`.
  2. **Fraudster confirmation effect:**
     - If `verdict == "FRAUD"` AND `ref_seq in events_by_seq` AND `events_by_seq[ref_seq]["type"] == "TRANSFER"`:
       - `confirmed_fraud_payees.add(events_by_seq[ref_seq]["counterparty"]["account_id"])`
       - **CRITICAL:** This happens **WHATEVER YOU DECIDED** about that earlier transfer (`APPROVE`, `HOLD`, `DECLINE`, even if already resolved!). From then on, `counterparty.confirmed_fraud` is `true` for EVERY customer's transfer to that payee. Permanent for the night; repeated verdicts change nothing more.
- **`LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `SESSION_END`**: recorded in `history` at their own `ts`.

> **CRITICAL:** History includes **every valid, non-duplicate event already processed in this night, in `seq` order, WHATEVER decision it got** (including `DECLINE` from `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, or rules; `HOLD`; `APPROVE`; `ACK`). Lost/skipped, `400` invalid, and duplicate deliveries are **NOT** in history.

---

## 6. Rule Language & Evaluation Semantics

### 6.1 Compiled Rule AST Schema
```json
{
  "id": "R-ATO-02",
  "priority": 10,
  "enabled": true,
  "when": {
    "all": [
      { "fact": "f.mins_since_sim_swap", "op": "lte", "value": 60 },
      { "fact": "counterparty.is_new", "op": "eq", "value": true },
      { "any": [
        { "fact": "event.amount", "op": "gte", "value": 50000 },
        { "fact": "f.out_count_10m", "op": "gte", "value": 1 }
      ]}
    ]
  },
  "then": {
    "decision": "DECLINE",
    "reason": "ACCOUNT_TAKEOVER",
    "freeze": true
  },
  "stop": true
}
```
- **Condition forms** (at most 5 levels of nesting; always evaluates to strict `True` or `False`, never throws):
  - Leaf: `{"fact": "<keyword>", "op": "<op>", "value": <val>}`
  - `{"all": [c1, c2, ...]}` → `True` iff every child is `True` (**empty `[]` is `True`**!).
  - `{"any": [c1, c2, ...]}` → `True` iff at least one child is `True` (**empty `[]` is `False`**!).
  - `{"not": c}` → `not eval(c)`.
- **`then.freeze`**: boolean, ONLY meaningful on `DECLINE` rules; default `false`.
- **`stop`**: boolean. If the rule **matches**, stop evaluating all later rules. If it does **not** match, `stop` has no effect.

### 6.2 Rule Ordering & Multi-Rule Aggregation
1. Filter to rules where `enabled == true` (disabled rules are skipped completely — never evaluated, never compiled, facts never echoed).
2. Sort enabled rules by `(rule.priority, rule.id)` ascending (`priority` integer ascending; ties broken by `id` in ascending Unicode code-point / lexicographical order).
3. Evaluate each rule in sorted order:
   - If `eval(rule.when)` is `True`:
     - Append `rule` to `matched`.
     - If `rule.stop` is `True`: `break`.
4. **Combining matched rules:**
   - **If 0 rules matched:**
     - `decision = ruleset.default.decision`
     - `reason_codes = [ruleset.default.reason]` (note: `"NONE"` → `["NONE"]`)
     - `matched_rules = []`
   - **If ≥ 1 rules matched:**
     - `matched_rules = [r.id for r in matched]` (in evaluation order).
     - **Decision precedence (strictest-wins):** `DECLINE > HOLD > APPROVE` (`DECLINE=2, HOLD=1, APPROVE=0` → take max severity across `matched`). *(Note: an `APPROVE` rule with `stop: true` at lower priority stops before later `HOLD`/`DECLINE` rules, so `matched` only contains `APPROVE` → final decision `APPROVE`!)*
     - **Reason codes:** Collect `r.then.reason` across `matched` in evaluation order, dropping `"NONE"` and deduplicating while preserving first-seen order. If empty after dropping `"NONE"`, use `["NONE"]`.
     - *(Note: The PDFs specify `matched_rules` in evaluation order, `reason_codes` from the matched rules where order matters with `["NONE"]` when nothing to report, and Step 6 checks "final decision is DECLINE and any matched DECLINE rule has `freeze: true`". Strictest-wins `DECLINE > HOLD > APPROVE` + unique non-`NONE` reasons from matched rules in evaluation order is the standard deterministic semantics consistent with every clue in both documents.)*

### 6.3 Strict Operator Semantics (HIGH-TRAP AREA!)
Define strict JSON type helper:
```python
def json_type(v):
    if v is None: return "null"
    if type(v) is bool: return "boolean"   # MUST check bool BEFORE int!
    if type(v) is int: return "number"
    if type(v) is str: return "string"
    return "other"
```
**Universal Missing / Type-Mismatch Rule:**
- For **EVERY operator EXCEPT `is_missing`**, if the fact is missing (`None`), not in the Keyword Table, or of a type the operator/value doesn't accept → the leaf returns **`False`**!
- **THIS INCLUDES `neq` AND `not_in`!** A surrounding `not` then flips that `False` to `True` (intended!).
- **Booleans are NOT numbers!** `{"fact": "counterparty.is_new", "op": "eq", "value": 1}` is **`False`** even when `counterparty.is_new` is `true`!
- Numbers are whole integers and **may exceed 32 bits** (Python `int` / JS `BigInt` / Go `int64` safe).
- Empty string `""` is **present** (NOT missing).

| Operator | Expected `value` | Exact Evaluation Rule |
|---|---|---|
| `is_missing` | *(ignored)* | `fact_val is None` |
| `eq` | same JSON type as fact | `fact_val is not None and json_type(fact_val) == json_type(val) and fact_val == val` (strings: exact case-sensitive, no trimming) |
| `neq` | same JSON type as fact | `fact_val is not None and json_type(fact_val) == json_type(val) and fact_val != val` (returns `False` if missing OR type mismatch!) |
| `gt`, `gte`, `lt`, `lte` | `integer` | `json_type(fact_val) == "number" and json_type(val) == "number"` → numeric `>`, `>=`, `<`, `<=`; else `False` |
| `in` | `array` | `fact_val is not None and isinstance(val, list) and any(json_type(fact_val) == json_type(e) and fact_val == e for e in val)` (empty `[]` → `False`) |
| `not_in` | `array` | `fact_val is not None and isinstance(val, list) and all(not (json_type(fact_val) == json_type(e) and fact_val == e) for e in val)` (present fact with `[]` → `True`; **missing fact with `[]` → `False`!** Different-type elements never equal fact.) |
| `contains_any` | `array` of strings | `json_type(fact_val) == "string" and isinstance(val, list)` → `nf = unicodedata.normalize("NFC", fact_val).lower()`; `True` iff any `e` in `val` with `type(e) is str` has `unicodedata.normalize("NFC", e).lower() in nf`. Empty `[]` → `False`. Element `""` matches any present string. Non-string/missing fact → `False`. |

### 6.4 Response `facts` Object Rules (18 MARKS!)
For every event that reaches **Step 4 (rule engine)** (including if Step 5 turns `HOLD` into `APPROVE` with `HOLD_CAPACITY_EXCEEDED`):
- Walk the AST of **ALL enabled rules** in `live_ruleset` (even rules skipped by an earlier `stop: true` rule, or short-circuited branches!).
- Collect every `fact` name that is a **built-in fact** (8 names) or a **feature** (49 names).
- Compute each one for the current event and put it in `response["facts"]` (using JSON `null` if missing!).
- **DO NOT include:**
  - `event.*` fields!
  - Facts referenced ONLY by `enabled: false` rules!
  - Built-in facts or features NOT referenced by any enabled rule!
  - Unknown/undefined fact names not in the Keyword Table (omit them, or echo `null` — omitting is cleanest).

---

## 7. Complete Verbatim Keyword Table (ALL 93 Valid Keywords)

> **CRITICAL RULE:** Anything NOT in this table counts as **missing** (`null`). **Never invent or compute unlisted features** (e.g., a risk score, or a window like `12m` not listed below).

### 7.1 Event Types (12 in table + `SESSION_START`, `SESSION_END`, `RULES_UPDATE`)
| Keyword | Plain name |
|---|---|
| `LOGIN` | login |
| `DEVICE_CHANGE` | device change |
| `SIM_SWAP` | SIM swap |
| `PASSWORD_RESET` | password reset |
| `BENEFICIARY_ADD` | beneficiary add |
| `TRANSFER` | transfer |
| `MFS_CASHOUT` | MFS cash-out |
| `CARD_TXN` | card payment |
| `BILL_PAY` | bill payment |
| `SALARY_CREDIT` | salary credit |
| `REMITTANCE_IN` | incoming remittance |
| `ANALYST_VERDICT` | analyst verdict |

### 7.2 Event Fields — `event.<path>` (36 exact keywords; NOT echoed in `facts`)
`event.type`, `event.amount`, `event.account_id`, `event.customer.id`, `event.customer.segment`, `event.customer.age_band`, `event.customer.account_age_days`, `event.customer.last_active_days`, `event.customer.avg_monthly_out`, `event.customer.home_geo`, `event.geo`, `event.device_id`, `event.rail`, `event.memo`, `event.counterparty.account_id`, `event.counterparty.bank`, `event.counterparty.name`, `event.counterparty.first_seen`, `event.agent_id`, `event.card_id`, `event.merchant.id`, `event.merchant.category`, `event.merchant.country`, `event.entry_mode`, `event.biller_category`, `event.source`, `event.source_country`, `event.success`, `event.old_device_id`, `event.new_device_id`, `event.method`, `event.beneficiary.account_id`, `event.beneficiary.bank`, `event.beneficiary.name`, `event.ref_seq`, `event.verdict`.

*(Absent path or `null` value = missing. Empty string `""` = present. Array elements cannot be addressed.)*

### 7.3 Built-In Facts (8 exact keywords; ECHOED in `facts` if read by an enabled rule)
| Keyword | Type | Applies To | Exact Definition |
|---|---|---|---|
| `account.balance` | `int` | Money-out | Available balance of `account_id` **just before** this event. |
| `txn.hour` | `int` | Money-out | Hour on Dhaka clock (`+06:00`) of `event.ts`, `0–23` (`int(ts[11:13])`). |
| `txn.geo_is_home` | `bool` | Money-out with `geo` (`TRANSFER`, `MFS_CASHOUT`) | `event.geo == event.customer.home_geo`. **Missing (`null`) on `CARD_TXN`, `BILL_PAY`.** |
| `txn.amount_pct_of_monthly_avg` | `int` | Money-out | Integer floor division: `(amount * 100) // max(1, avg_monthly_out)`. |
| `counterparty.is_new` | `bool` | `TRANSFER` only | `event.counterparty.first_seen is None` (strictly from payload; do NOT mutate from tonight's history!). Missing on other types. |
| `counterparty.first_seen_days` | `int` | `TRANSFER` only | Calendar days ago in Dhaka: `(dhaka_date(event.ts) - date(first_seen)).days`. Missing if `first_seen` is `null` or non-`TRANSFER`. |
| `counterparty.confirmed_fraud` | `bool` | `TRANSFER` only | `event.counterparty.account_id in confirmed_fraud_payees`. Missing on non-`TRANSFER`. |
| `counterparty.mins_since_beneficiary_add` | `int` | `TRANSFER` only | Whole minutes rounded down (`(t - latest.ts) // 60`) since latest earlier `BENEFICIARY_ADD` of same `customer.id` with `beneficiary.account_id == counterparty.account_id`. Missing if never or non-`TRANSFER`. |

### 7.4 Features — `f.<name>` (39 table rows = **49 concrete keywords**; ECHOED in `facts` if read by an enabled rule)

**Universal Feature Computation Rules (Rule Language §1.6):**
1. **Key missing rule (HUGE TRAP!):** Every feature matches on a `key` (`account_id`, `customer.id`, `card_id`, `device_id`, or `counterparty.account_id`). **If the current event has NO value at that key (absent or `null`), the feature is MISSING (`null`)** — even for features whose default is `0`! Past events without a value at that key never count.
2. **Window rule:** Window `W` minutes means `t - W*60 <= e.ts <= t` (both endpoints **inclusive**, exact integer seconds).
3. **Minutes since:** `(t - latest_qualifying.ts) // 60` (whole minutes, rounded down).
4. **Distinct counts:** "values of different types differ" → put `(json_type(val), val)` into a set; skip events where target field is missing/null.
5. **Sum:** skip events without `event.amount`.
6. **`last_*` / `f.new_device`:** inspect ONLY the **single latest** qualifying earlier event — if that latest event has no value (missing/`null`) at the target field, return **missing (`null`)** (do NOT scan older events!).
7. **`inc_current = YES` (ONLY 6 FEATURES!):** If the current event also satisfies the feature's `types` (+ filter if any), include the current event in the aggregation. All other 43 features have `inc_current = NO` (earlier events ONLY).

| Keyword | Aggregation | Matching Event Types | Extra Filter | Shared Key | Window | Inc. Current? | If Empty (key present) |
|---|---|---|---|---|---|---:|---|
| `f.agents_90m` | distinct `event.agent_id` | `MFS_CASHOUT` | — | `account_id` | 90m | **YES** | `0` |
| `f.bills_20m` | count | `BILL_PAY` | — | `account_id` | 20m | NO | `0` |
| `f.card_30m` | count | `CARD_TXN` | — | `card_id` | 30m | NO | `0` |
| `f.card_cnt_5m` | count | `CARD_TXN` | — | `card_id` | 5m | NO | `0` |
| `f.card_count_10m` | count | `CARD_TXN` | — | `card_id` | 10m | NO | `0` |
| `f.card_max_120m` | max `event.amount` | `CARD_TXN` | — | `card_id` | 120m | **YES** | `null` |
| `f.card_max_30m` | max `event.amount` | `CARD_TXN` | — | `card_id` | 30m | NO | `null` |
| `f.card_txn_15m` | count | `CARD_TXN` | — | `card_id` | 15m | NO | `0` |
| `f.cash_count_60m` | count | `MFS_CASHOUT` | — | `customer.id` | 60m | NO | `0` |
| `f.cash_max_45m` | max `event.amount` | `MFS_CASHOUT` | — | `account_id` | 45m | NO | `null` |
| `f.cashouts_10m` | count | `MFS_CASHOUT` | — | `account_id` | 10m | NO | `0` |
| `f.cp_senders_30m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 30m | **YES** | `0` |
| `f.cust_amt_60m` | sum `event.amount` | `TRANSFER, LOGIN` | — | `customer.id` | 60m | NO | `0` |
| `f.dev_big_60m` | count | `TRANSFER, MFS_CASHOUT` | `event.amount >= 10000` | `device_id` | 60m | NO | `0` |
| `f.dev_fail_30m` | count | `LOGIN` | `event.success == false` | `device_id` | 30m | NO | `0` |
| `f.dev_people_60m` | distinct `event.customer.id` | `LOGIN, TRANSFER` | — | `device_id` | 60m | NO | `0` |
| `f.devices_60m` | distinct `event.device_id` | `LOGIN` | — | `customer.id` | 60m | NO | `0` |
| `f.failed_25m` | count | `LOGIN` | `event.success == false` | `customer.id` | 25m | NO | `0` |
| `f.failed_logins_20m` | count | `LOGIN` | `event.success == false` | `customer.id` | 20m | NO | `0` |
| `f.failed_logins_30m` | count | `LOGIN` | `event.success == false` | `customer.id` | 30m | NO | `0` |
| `f.failed_logins_45m` | count | `LOGIN` | `event.success == false` | `customer.id` | 45m | NO | `0` |
| `f.failed_logins_60m` | count | `LOGIN` | `event.success == false` | `customer.id` | 60m | NO | `0` |
| `f.last_memo` | latest `event.memo` | `TRANSFER` | — | `account_id` | all | NO | `null` |
| `f.last_out_memo` | latest `event.memo` | `TRANSFER, MFS_CASHOUT` | — | `account_id` | all | NO | `null` |
| `f.last_reset_method` | latest `event.method` | `PASSWORD_RESET` | — | `customer.id` | all | NO | `null` |
| `f.mins_since_device_change` | mins since latest | `DEVICE_CHANGE` | — | `customer.id` | all | NO | `null` |
| `f.mins_since_fail` | mins since latest | `LOGIN` | `event.success == false` | `customer.id` | all | NO | `null` |
| `f.mins_since_login` | mins since latest | `LOGIN` | `event.success == true` | `customer.id` | all | NO | `null` |
| `f.mins_since_out` | mins since latest | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | all | NO | `null` |
| `f.mins_since_reset` | mins since latest | `PASSWORD_RESET` | — | `customer.id` | all | NO | `null` |
| `f.mins_since_sim_swap` | mins since latest | `SIM_SWAP` | — | `customer.id` | all | NO | `null` |
| `f.new_device` | latest `event.new_device_id` | `DEVICE_CHANGE` | — | `customer.id` | all | NO | `null` |
| `f.out_cnt_60m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 60m | NO | `0` |
| `f.out_count_10m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 10m | NO | `0` |
| `f.out_count_15m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 15m | NO | `0` |
| `f.out_count_20m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 20m | NO | `0` |
| `f.out_count_25m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 25m | NO | `0` |
| `f.out_count_30m` | count | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | NO | `0` |
| `f.out_new_sum_90m` | sum `event.amount` | `TRANSFER` | `counterparty.first_seen` missing/null | `account_id` | 90m | NO | `0` |
| `f.out_sum_30m_inc` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | **YES** | `0` |
| `f.out_sum_15m` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 15m | NO | `0` |
| `f.out_sum_30m` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 30m | NO | `0` |
| `f.out_sum_60m` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 60m | NO | `0` |
| `f.out_sum_90m` | sum `event.amount` | `TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY` | — | `account_id` | 90m | NO | `0` |
| `f.payers_60m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 60m | NO | `0` |
| `f.senders_15m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 15m | **YES** | `0` |
| `f.senders_to_cp_60m` | distinct `event.account_id` | `TRANSFER` | — | `counterparty.account_id` | 60m | **YES** | `0` |
| `f.small_card_10m` | count | `CARD_TXN` | `event.amount <= 100` | `card_id` | 10m | NO | `0` |
| `f.tr_max_60m` | max `event.amount` | `TRANSFER` | — | `account_id` | 60m | NO | `null` |

> **Watch These Near-Duplicate Feature Pairs!**
> - `f.payers_60m` (inc_current = **NO**) vs `f.senders_to_cp_60m` (inc_current = **YES**)
> - `f.out_sum_30m` (inc_current = **NO**) vs `f.out_sum_30m_inc` (inc_current = **YES**)
> - `f.card_max_30m` (inc_current = **NO**) vs `f.card_max_120m` (inc_current = **YES**)
> - `f.failed_25m` vs `f.failed_logins_{20,30,45,60}m`
> - `f.out_cnt_60m` vs `f.out_count_{10,15,20,25,30}m`
> - `f.card_cnt_5m`, `f.card_count_10m`, `f.card_txn_15m`, `f.card_30m`
> - `f.cash_count_60m` (key: `customer.id`) vs `f.cashouts_10m` / `f.cash_max_45m` (key: `account_id`)
> - `f.cust_amt_60m` (explicitly mentions `TRANSFER, LOGIN`)

### 7.5 Outcome Words & Reason Codes
| Category | Keyword | Fixed Spoken Words (§1.7) |
|---|---|---|
| Decision | `APPROVE` | `"approve"` |
| Decision | `HOLD` | `"hold"` *(often "hold it (for the analysts)")* |
| Decision | `DECLINE` | `"decline"` |
| Reason | `ACCOUNT_TAKEOVER` | `"account takeover"` |
| Reason | `MULE_ACTIVITY` | `"mule activity"` |
| Reason | `SOCIAL_ENGINEERING_SCAM` | `"social engineering scam"` |
| Reason | `CARD_TESTING` | `"card testing"` |
| Reason | `DORMANT_REACTIVATION` | `"dormant reactivation"` |
| Reason | `NONE` | `"no fraud reason"` |
| Freeze | `freeze: true` | `"freeze the account"` *(absent → `false`)* |
| Stop | `stop: true` | `"don't check any further rules"` *(always stated)* |
| Continue | `stop: false` | `"keep checking the rest"` *(always stated)* |

*(System-only reason codes, never produced by rules: `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, `HOLD_CAPACITY_EXCEEDED`. Outcome words never use "stop", "block", "reject", "flag", or "allow".)*

---

## 8. "How the Desk Speaks" (§1.7) & Rule Compiler Design

### 8.1 Published English Conventions (Guaranteed by Grader)
1. **No code names:** Everything is named by meaning, with enough detail to uniquely match 1 keyword (or clearly match NO keyword → intentional undefined fact!). Outgoing payments always list all 4 kinds (transfers, MFS cash-outs, card payments, bill payments).
2. **Numbers:** Exact digits (`50000`, `60`, `-5`). Never spelled out, rounded, abbreviated (`50k`, `"an hour"`), or comma-separated.
3. **Open text values:** Memo words, names, places, merchant/biller categories, reset methods are always in **double quotes**, exact case/spacing/Bangla preserved (e.g., `"Cash"`, `"GROCERY"`).
4. **Published enums:** Rails, segments, age bands, entry modes, verdicts may be plain words matching exactly 1 enum (`"sent by RTGS"` → `"RTGS"`, `"elderly customers"` → `"ELDERLY"`, `"aged 60 or more"` → `"60+"`).
5. **Strict types:** Booleans are `true`/`false`, null is `null`. Intentional type mismatches explicitly name the type: `"the number 1"` → `1` (int), `"the string \"7000\""` → `"7000"` (string).
6. **Exact boundaries (never vague!):**
   - `gte`: `"X or more"`, `"at least X"`
   - `lte`: `"X or less"`, `"no more than X"`
   - `gt`: `"more than X"`
   - `lt`: `"less than X"`
   - *(Never "over", "under", "above", "below", "up to", "within", "between", "around", "about".)*
7. **Negation & missing:**
   - `neq`: `"is not equal to"`, `"is something other than"`
   - `not`: `"it is not the case that ..."` (said once over the whole group it wraps; `"unless"` is never used)
   - `is_missing`: `"is missing or null"`
8. **Lists & `contains_any`:**
   - `in`: `"is one of"` (even for 1-element lists!)
   - `not_in`: `"is none of"` (even for 1-element lists: `"is none of these: \"BD\""`; `"is not equal to"` is ONLY ever `neq`!)
   - `contains_any`: `"contains any of these, ignoring case: ..."`
   - Empty list / group: explicitly stated with its truth value (`"one of an empty list of values, which is never true"`, `"all of an empty list of conditions are met, which is always true"` → `{"all": []}` or `{"any": []}` or `value: []`).
9. **Grouping:** Never ambiguous `"A and B or C"`. Nested `all`/`any` always signaled explicitly (`"both ... and ..."`, `"either ... or ..."`, `"all of these: ..."`, `"any one of these: ..."`, `"three things: ..."`).
10. **Nothing extra:** Every part of the condition is stated and nothing else (outcome may come first or last, in 1 or 2 sentences).

### 8.2 Recommended Rule Compiler Architecture (Fast, Exact, Resilient)
1. **Skip disabled rules** (`enabled == false`) — do not compile them at all!
2. **Global in-memory compilation cache** (`text -> compiled_ast`): pure deterministic function of English text, instantly handles duplicate deliveries and repeated rule phrasings across updates/nights.
3. **LLM Compilation (Structured JSON output, temperature = 0):**
   - Compile uncached enabled rules **in parallel** (`asyncio.gather` / `Promise.all` with a concurrency semaphore, OR batched if ruleset is large and provider RPM is tight — note: parallel per-rule with 1 fast model call per uncached rule keeps latency at ~0.7–1.5s regardless of ruleset size!).
   - **System prompt MUST include:**
     - The exact AST JSON schema (`when`, `then`, `stop`).
     - The **COMPLETE 93-keyword table** (all 36 `event.*`, 8 built-in facts, 49 `f.*` features with exact event types, filters, keys, windows, and `inc_current` flags!).
     - All §1.7 conventions above (especially: boundary mapping, `in`/`not_in` vs `neq`, type-mismatch literals like `"the number 1"`, empty `all`/`any`/lists, Bangla/quoted string exact preservation).
     - **Explicit anti-hallucination rule:** *"If the text references a metric, field, or time window NOT in the 93-keyword table (e.g., 'risk score' or '12-minute window'), NEVER substitute a nearby keyword! Emit `\"fact\": \"unknown.<slug>\"` so the engine treats it as missing."*
     - **Few-shot examples** including both Night 0 phrasings (`R-ATO-02` in R-1 and R-2, `R-ATO-03`), a `not` wrapper, a type mismatch (`"the number 1"`), an `is_missing`, a `contains_any` with Bangla, an empty list/group, and an unknown-fact example!
4. **Deterministic Post-Compilation Verifier & Auto-Repair:**
   - Before accepting any compiled rule AST, verify programmatically:
     1. Valid AST structure, valid operators, valid `decision`/`reason`/`freeze`/`stop` types.
     2. **Cross-check `then` & `stop` against deterministic regexes on `rule.text`!** Since §1.7 guarantees the exact outcome words (`"don't check any further rules"` vs `"keep checking the rest"`, `"freeze the account"`, exact 6 reason phrases, `"approve"`/`"hold"`/`"decline"`), deterministically verify `decision`, `reason`, `freeze`, and `stop` match the text!
     3. Check every double-quoted literal in `rule.text` (especially Bangla/case-sensitive strings) appears verbatim in the compiled AST!
     4. Check `fact` names: any `f.*`, `event.*`, `account.*`, `txn.*`, `counterparty.*` NOT in the exact 93-keyword whitelist is flagged (either it's a hallucinated near-miss → trigger 1 fast repair retry with the exact error message, OR if prefixed `unknown.` → keep as intentionally undefined!).
   - **Hard timeout guard:** Cap compilation at **5.5 s – 6.0 s** total so we NEVER breach the grader's 8 s HTTP timeout; if unrecoverable, return `422 {"error":"COMPILATION_FAILED"}` cleanly per §1.8.

---

## 9. Night 0 Walkthrough (`problem_set/Night_Watch_Night_0.json`)

Use `problem_set/Night_Watch_Night_0.json` as your **first end-to-end integration test** (remember: replay `waves[0]` with `seq=4` sent **BEFORE** `seq=3`, staggered ~50ms apart, to test real OOO buffering!).

- **Session:** `S-014` (`A-113` / `C-113`, opening balance `80000`, `hold_capacity_per_hour: 5`, `gap_timeout_ms: 1500`).
- **Seq 1 (`SESSION_START`, 22:30:00):** Ruleset `R-1` (`R-ATO-02`, priority 10, `stop: true`). → `200 ACK`.
- **Seq 2 (`LOGIN`, 22:40:00):** `C-113`, `D-ff02`, `Dhaka`, `success: false`. → `200 ACK`.
- **Seq 4 (`SIM_SWAP`, 23:05:00, `received_at: 23:05:04`)** arrives **BEFORE** **Seq 3 (`LOGIN`, 23:03:00, `received_at: 23:06:10`, `success: false`)**:
  - `seq=4` waits in reorder buffer → `seq=3` arrives → `3` processes (`ACK`), then `4` processes (`ACK`).
- **Seq 5 (`RULES_UPDATE`, 23:10:00):** Complete replacement `R-2`:
  - `R-ATO-02` (priority 10, rephrased outcome-first, `stop: true`, `freeze: true`):
    `all[f.mins_since_sim_swap <= 60, counterparty.is_new == true, any[event.amount >= 50000, f.out_count_10m >= 1]]` → `DECLINE`, `ACCOUNT_TAKEOVER`, `freeze: true`, `stop: true`.
  - `R-ATO-03` (priority 20, `stop: false`):
    `all[f.failed_logins_45m >= 2, f.mins_since_sim_swap <= 60]` → `HOLD`, `ACCOUNT_TAKEOVER`, `stop: false`.
  - → `200 ACK`.
- **Seq 6 (`TRANSFER`, 23:20:00):** `A-113`, `amount: 15000`, `rail: NPSB`, `counterparty: X-771 (first_seen: null)`, `memo: "invest bonus"`.
  - Computed `facts`:
    - `f.mins_since_sim_swap = 15` (`23:20 - 23:05`)
    - `counterparty.is_new = true`
    - `f.out_count_10m = 0`
    - `f.failed_logins_45m = 2` (seq 2 at `22:40` = 40m ago, seq 3 at `23:03` = 17m ago — both in `[22:35, 23:20]`!)
    - *(Note: `event.amount` is NOT in `facts`!)*
  - `R-ATO-02` does not match (`15000 < 50000` and `0 < 1`); `R-ATO-03` matches → `HOLD` (`ACCOUNT_TAKEOVER`), `balance_after = 65000`.
- **Seq 7 (`SESSION_END`, 23:30:00):** → `200 ACK`.

---

## 10. Implementation Plan, Tech Stack & Testing Checklist

### Recommended Stack (Fastest to Ship & Most Reliable)
- **Python 3.10 + FastAPI + Uvicorn (`--workers 1`) + `httpx` (async)** *(or Node.js + TypeScript + Fastify)*.
- Why Python FastAPI is ideal here:
  - Arbitrary-precision `int` natively handles >32-bit integers without `BigInt` JSON serialization headaches!
  - `unicodedata.normalize("NFC", s).lower()` built-in for exact `contains_any`.
  - `asyncio` single-threaded event loop makes per-session locking, `asyncio.Future` reorder buffering, and non-blocking timers trivial and race-free.
  - Zero external DB needed (single worker process, in-memory sessions = <1ms latency, zero DB failure modes during 48h eval!).

### Suggested Module Layout
```
night_watch/
├── main.py              # FastAPI app: GET /health, POST /decide
├── validator.py         # Strict 400 validation (all 15 event types, strict int/bool, ISO dates)
├── session_manager.py   # Per-session state, OOO reorder buffer, gap timer, idempotency, 409s
├── pipeline.py          # 7-step money pipeline + ANALYST_VERDICT + balances/holds/freezes
├── features.py          # Exact registry & computation of all 8 built-in facts + 49 f.* features
├── rule_engine.py       # Strict AST evaluator, operator table, multi-rule aggregation, facts collector
├── compiler.py          # Async LLM compiler (prompt w/ full 93-keyword table) + cache + deterministic verifier
├── requirements.txt
└── tests/
    ├── test_night0.py       # Replay Night_Watch_Night_0.json with real HTTP OOO wave [4, 3]
    ├── test_operators.py    # Strict types, neq/not_in on missing, NFC Bangla contains_any, >32-bit ints, empty all/any
    ├── test_features.py     # All 8 built-in facts + all 49 features (window boundaries, key missing -> null, inc_current)
    ├── test_pipeline.py     # Money-in into frozen, freeze permanence, hold capacity never returning, INTERNAL capture/release, FRAUD verdict on APPROVED transfer
    ├── test_concurrency.py  # 30 concurrent rush-hour requests on same account + multiple concurrent sessions isolation
    ├── test_ooo_idemp.py    # OOO stagger, single/multi gap 1500ms timeout, late copy 409 STALE_SEQ, duplicates after RULES_UPDATE, 409 PAYLOAD_MISMATCH
    ├── test_validation.py   # All 6 400 error codes, bool-as-int, missing first_seen key vs null, invalid event doesn't consume seq
    └── test_compiler.py     # Adversarial English rule phrasings, outcome-first, nested all/any/not, type-mismatches, unknown facts, disabled rules
```

### Top 15 High-Cost Pitfalls to Double-Check Before Deploying
1. **Multi-worker deployment:** MUST run with `--workers 1` and `min=1, max=1` instance so in-memory session state is never split!
2. **`isinstance(True, int)` in Python:** Always check `type(x) is int` and `type(x) is bool` in BOTH validation AND operator evaluation AND canonical payload comparison!
3. **`neq` and `not_in` on missing facts or type mismatches:** Must evaluate to **`False`**, NOT `True`!
4. **Missing feature key on current event:** e.g., `f.card_30m` on a `TRANSFER` (no `card_id`) MUST be **`null`**, NOT `0`!
5. **`facts` completeness:** Must include every built-in fact and feature read by ANY **enabled** rule (even unreached rules after a `stop: true` match!), with `null` for missing values; NEVER echo `event.*`, disabled rules' facts, or unread features.
6. **6 `inc_current = YES` features:** `f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m` — double-check every single one!
7. **`f.last_memo` / `f.last_out_memo`:** If the *latest* earlier qualifying event has `memo: null`/absent, return `null` — do NOT fall back to an older event's memo!
8. **`counterparty.is_new`:** Strictly `event.counterparty.first_seen is None` from payload; never changed by earlier transfers tonight.
9. **`counterparty.first_seen` validation:** Key MUST exist (`MISSING_FIELD` if absent), value may be `null` or `YYYY-MM-DD`.
10. **`counterparty.confirmed_fraud`:** Set by ANY `FRAUD` verdict on a `TRANSFER` regardless of whether you `APPROVE`d, `HOLD`ed, or `DECLINE`d that transfer, and applies session-wide to every customer paying that payee.
11. **`HOLD_CAPACITY_EXCEEDED` (Step 5):** Flips decision to `APPROVE`, sets `reason_codes = ["HOLD_CAPACITY_EXCEEDED"]`, **keeps `matched_rules` unchanged**, **keeps `facts`**, does NOT consume capacity, and debits balance (and credits receiver if `INTERNAL`)!
12. **Hold capacity never returns:** Resolving a hold via `ANALYST_VERDICT` does NOT restore `hold_capacity_per_hour`. Key hours by Dhaka hour (`ts[:13]`, handles midnight rollover!).
13. **400 validation runs BEFORE reorder buffer:** Invalid events never consume a `seq` turn and never enter `history`.
14. **Unknown / unlisted rule facts:** Never snap an unlisted window/metric to a nearby keyword — treat as missing (`null`) and omit from `facts` (never return `422` for intentional undefined facts!).
15. **48-hour uptime & hosting:** Choose reliable always-on HTTPS hosting (e.g., Railway / Fly.io / Render paid or kept-warm free tier / VPS + Caddy/Cloudflare Tunnel) with `1` replica, verify `GET /health` returns `200 {"status":"ok"}` over public HTTPS, run the full test suite **against the live public HTTPS URL**, and lock commits before **10:00 PM UTC+06:00**!
