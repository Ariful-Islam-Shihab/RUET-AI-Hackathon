# Night Watch — Real-Time Fraud Rule Engine (RUET CSE Fest 2K27 AI Hackathon))
Real-time HTTP rule engine implementing the Byte City Bank **Night Watch** specification (`GET /health`, `POST /decide`).

## Architecture
- **`app/main.py`**: FastAPI single-worker async server (`uvicorn --workers 1`) keeping isolated per-session state in memory.
- **`app/validate.py`**: Strict schema, JSON type (`bool` != `int`), enum, date, and Dhaka timestamp (`+06:00`) validation running before reorder buffering (`400` errors never consume a `seq` turn).
- **`app/session.py`**: Per-session state machine with out-of-order reorder buffer, per-slot `gap_timeout_ms` (1500 ms) deadlines, `409 STALE_SEQ` / `409 PAYLOAD_MISMATCH` handling, idempotent response caching, serialized rush-hour execution, and the 7-step money pipeline (balances, holds, permanent freezes, Dhaka-hour hold capacity, `INTERNAL` transfers, `ANALYST_VERDICT` release/capture + `confirmed_fraud`).
- **`app/features.py`**: Deterministic computation of all 8 built-in facts, 36 `event.*` fields, and 49 windowed/history features (`f.*`).
- **`app/engine.py`**: Type-strict condition AST evaluator (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` with Unicode NFC + lowercase, `is_missing`), priority/id tie-breaking, `stop`, and `facts` echoing.
- **`app/compiler.py`**: Spoken-English → rule AST compiler using Gemini (`gemini-3-flash-preview` with hedged failover to `gemini-3.5-flash-lite` & `gemini-flash-lite-latest`, plus optional secondary provider), deterministic outcome cross-checking, AST validation + self-repair retry, and text-keyed compilation cache.

## Run Locally
```bash
pip install -r requirements.txt
# Set GEMINI_API_KEY in .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Run Tests
```bash
python -m tests.grader_sim                       # full 9-dimension live simulation
python -m tests.adversarial_live                 # 5 adversarial multi-family live nights
python -m tests.replay problem_set/Night_Watch_Night_0.json
python -m tests.scenarios
python -m tests.test_comprehensive
python -m tests.test_compiler_live
# Against a live deployed HTTPS URL:
python -m tests.grader_sim https://your-service-url
```
