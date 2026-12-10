"""Replay a Night file (e.g. problem_set/Night_Watch_Night_0.json) and diff against expected answers.

Usage:
  python -m tests.replay problem_set/Night_Watch_Night_0.json            # in-process
  python -m tests.replay problem_set/Night_Watch_Night_0.json https://your-url   # live service
"""
import asyncio
import json
import sys
import time
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def compare(exp_status, exp_body, status, body):
    diffs = []
    if status != exp_status:
        diffs.append("status %s != %s" % (status, exp_status))
    if "error" in exp_body or "error" in body:
        if exp_body.get("error") != body.get("error"):
            diffs.append("error %r != %r" % (body.get("error"), exp_body.get("error")))
        return diffs
    for k in GRADED:
        if exp_body.get(k) != body.get(k):
            diffs.append("%s: got %r want %r" % (k, body.get(k), exp_body.get(k)))
    for k, v in (exp_body.get("facts") or {}).items():
        got = (body.get("facts") or {}).get(k, "<absent>")
        if got != v or type(got) is not type(v):
            diffs.append("facts[%s]: got %r want %r" % (k, got, v))
    return diffs


async def run_night(client, night, fresh_session=True):
    sid_map = {}
    deliveries = night["deliveries"]
    waves = night.get("waves", [])
    ok = total = 0

    def ev_of(d):
        ev = dict(d["event"])
        if fresh_session:
            sid_map.setdefault(ev["session_id"], ev["session_id"] + "-" + uuid.uuid4().hex[:6])
            ev["session_id"] = sid_map[ev["session_id"]]
        return ev

    async def send(d, delay=0.0):
        if delay:
            await asyncio.sleep(delay)
        t0 = time.monotonic()
        r = await client.post("/decide", content=json.dumps(ev_of(d)).encode())
        return d, r.status_code, r.json(), time.monotonic() - t0

    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        if d.get("wave") == "seq":
            results = [await send(d)]
            i += 1
        else:
            block = d.get("block", 0)
            group = []
            while i < len(deliveries) and deliveries[i].get("wave") == d["wave"] and deliveries[i].get("block") == block:
                group.append(deliveries[i])
                i += 1
            order = waves[block]["order"] if block < len(waves) else [g["event"]["seq"] for g in group]
            by_seq = {g["event"]["seq"]: g for g in group}
            tasks = [send(by_seq[sq], k * 0.05) for k, sq in enumerate(order) if sq in by_seq]
            results = await asyncio.gather(*tasks)
        for dd, st, body, dt in results:
            total += 1
            diffs = compare(dd["status"], dd["body"], st, body)
            tag = "OK " if not diffs else "BAD"
            ok += not diffs
            print("%s seq=%-3s %-16s %.2fs %s" % (tag, dd["event"]["seq"], dd["event"]["type"], dt,
                                                  "; ".join(diffs)))
    print("night %s: %d/%d deliveries fully correct" % (night.get("night"), ok, total))
    return ok, total


async def main():
    path = sys.argv[1]
    url = sys.argv[2] if len(sys.argv) > 2 else None
    night = json.load(open(path, encoding="utf-8"))
    if url:
        client = httpx.AsyncClient(base_url=url, timeout=10)
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=10)
    async with client:
        print((await client.get("/health")).json())
        await run_night(client, night)


if __name__ == "__main__":
    asyncio.run(main())
