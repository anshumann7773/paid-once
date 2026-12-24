"""Two payment servers as many tutorials write them. The storm shows what happens to them.

SIMPLE=steps          every statement is saved by itself
SIMPLE=transaction    all statements of a payment are saved together, the usual advice
"""

import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool, PoolTimeout

SCHEMA = """
create table if not exists accounts (id text primary key, balance bigint not null);
create table if not exists payments (id bigserial primary key, source text, target text, amount bigint, reference text);
"""
TOGETHER = os.environ.get("SIMPLE") == "transaction"


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with AsyncConnectionPool(os.environ["DATABASE_URL"], min_size=2, max_size=20, timeout=10,
                                   kwargs={"autocommit": not TOGETHER},
                                   check=AsyncConnectionPool.check_connection) as app.state.pool:
        yield


app = FastAPI(lifespan=lifespan)


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(PoolTimeout)
async def database_is_away(*_):
    return JSONResponse({"error": "try_again"}, 503)


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/transfers", status_code=201)
async def transfer(body: dict, idempotency_key: str = Header()):
    # The key is only written down, so that the storm can count. Nothing looks at it.
    source, target, amount = body["source"], body["target"], body["amount"]
    async with app.state.pool.connection() as db:
        async def balance(name: str) -> int:
            cursor = await db.execute("select balance from accounts where id = %s", (name,))
            return (await cursor.fetchone())[0]
        have = await balance(source)
        if have < amount:
            return JSONResponse({"error": "insufficient_funds"}, 422)
        await db.execute("update accounts set balance = %s where id = %s", (have - amount, source))
        await db.execute("update accounts set balance = %s where id = %s", (await balance(target) + amount, target))
        await db.execute("insert into payments (source, target, amount, reference) values (%s, %s, %s, %s)",
                         (source, target, amount, idempotency_key))
    return {"ok": True}
