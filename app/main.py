import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .compiler import provider_summary
from .session import handle

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("night_watch").info("Compiler LLM: %s", provider_summary())

app = FastAPI(title="Night Watch", description="Byte City Bank real-time fraud rule engine")

DECIDE_OPENAPI = {
    "requestBody": {
        "required": True,
        "description": "One Night Watch event JSON object (SESSION_START, TRANSFER, LOGIN, RULES_UPDATE, etc.).",
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "required": ["session_id", "seq", "type", "ts", "received_at"],
                    "properties": {
                        "session_id": {"type": "string", "example": "S-014"},
                        "seq": {"type": "integer", "example": 1},
                        "type": {"type": "string", "example": "SESSION_START"},
                        "ts": {"type": "string", "example": "2026-12-10T22:30:00+06:00"},
                        "received_at": {"type": "string", "example": "2026-12-10T22:30:00+06:00"},
                    },
                    "additionalProperties": True,
                },
                "example": {
                    "session_id": "S-DEMO-1",
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:30:00+06:00",
                    "received_at": "2026-12-10T22:30:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:30:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5,
                        "gap_timeout_ms": 1500,
                        "accounts": [
                            {"account_id": "A-113", "customer_id": "C-113", "balance": 80000}
                        ],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [],
                        },
                    },
                },
            }
        },
    }
}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"status": "ok", "service": "night-watch"}


@app.post("/decide", openapi_extra=DECIDE_OPENAPI)
async def decide(request: Request):
    raw = await request.body()
    status, body = await handle(raw)
    return JSONResponse(status_code=status, content=body)
