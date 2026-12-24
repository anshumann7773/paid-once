"""The web server. It checks the form of a request; everything about money is decided in schema.sql."""

import asyncio
from contextlib import asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import FastAPI, Header, Path, Query, Response
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import BaseModel, ConfigDict, Field

from ledger import db

NOT_FOUND = {"no_such_account", "no_such_payment", "no_such_hold"}
LARGEST = 10**15                      # cents. Far more than any payment, far less than a bigint can hold.

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200,
                            description="Choose a new one for each payment, and send the same one again if you retry.")]
Name = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9:_-]{0,63}$")]
Cents = Annotated[int, Field(gt=0, le=LARGEST, strict=True)]
Number = Annotated[int, Path(gt=0, lt=2**63)]
Reference = Annotated[str, Field(max_length=200, pattern=r"^[^\x00]*$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewAccount(Body):
    id: Name
    currency: Annotated[str, Field(pattern="^[A-Z]{3}$")]
    guarded: bool = Field(True, description="Guarded accounts can't go below zero. Use false for the world outside.")


class NewTransfer(Body):
    source: Name
    target: Name
    amount: Cents
    fee: Annotated[int, Field(ge=0, le=LARGEST, strict=True)] = 0
    fee_account: Name | None = None
    reference: Reference | None = None


class NewRefund(Body):
    amount: Cents | None = None
    reference: Reference | None = None


class NewHold(Body):
    source: Name
    target: Name
    amount: Cents
    seconds: Annotated[int, Field(gt=0, le=30 * 86400)] = 7 * 86400


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(db.create)
    async with AsyncConnectionPool(db.DATABASE, min_size=2, max_size=20, timeout=10, kwargs={"row_factory": dict_row},
                                   check=AsyncConnectionPool.check_connection) as app.state.pool:
        task = asyncio.create_task(expire_holds(app.state.pool))
        yield
        task.cancel()


app = FastAPI(title="Paid Once", description="A payments ledger. Amounts are whole cents.", lifespan=lifespan)


async def expire_holds(pool: AsyncConnectionPool) -> None:
    while True:
        try:
            async with pool.connection() as connection:
                await connection.execute("select ledger.expire_holds()")
        except (psycopg.Error, PoolTimeout) as error:
            print(f"could not look for expired holds, trying again: {error}", flush=True)
        await asyncio.sleep(5)


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(PoolTimeout)
async def database_is_away(*_):
    # The payment may or may not have happened. The client finds out by sending the same key again.
    return JSONResponse({"error": "try_again", "message": "Send the same request with the same key again."}, 503,
                        headers={"Retry-After": "1"})


async def run(key: str, action: str, body: dict) -> JSONResponse:
    async with app.state.pool.connection() as connection:
        cursor = await connection.execute("select answer, repeated from ledger.run(%s, %s, %s)",
                                          (key, action, Jsonb(body)))
        row = await cursor.fetchone()
    answer, code = row["answer"], row["answer"].get("error")
    status = 201 if code is None else 404 if code in NOT_FOUND else 409 if code == "key_reused" else 422
    return JSONResponse(answer, status, headers={"Idempotent-Replay": "true"} if row["repeated"] else None)


async def rows(query: str, *values) -> list[dict]:
    async with app.state.pool.connection() as connection:
        return await (await connection.execute(query, values)).fetchall()


@app.post("/accounts", status_code=201)
async def open_account(body: NewAccount, key: Key):
    return await run(key, "open_account", body.model_dump())


@app.post("/transfers", status_code=201)
async def transfer(body: NewTransfer, key: Key):
    return await run(key, "transfer", body.model_dump(exclude_none=True))


@app.post("/transfers/{transfer_id}/refunds", status_code=201)
async def refund(transfer_id: Number, body: NewRefund, key: Key):
    return await run(key, "refund", {"transfer_id": transfer_id, **body.model_dump(exclude_none=True)})


@app.post("/holds", status_code=201)
async def hold(body: NewHold, key: Key):
    return await run(key, "hold", body.model_dump())


@app.post("/holds/{hold_id}/capture", status_code=201)
async def capture(hold_id: Number, body: NewRefund, key: Key):
    return await run(key, "capture", {"hold_id": hold_id, **body.model_dump(exclude_none=True)})


@app.post("/holds/{hold_id}/release", status_code=201)
async def release(hold_id: Number, key: Key):
    return await run(key, "release", {"hold_id": hold_id})


@app.get("/accounts/{account_id}")
async def account(account_id: str, response: Response):
    found = await rows("select id, currency, guarded, ledger.balance(id) as balance, held,"
                       " balance - held as available from ledger.accounts where id = %s", account_id)
    if not found:
        return JSONResponse({"error": "no_such_account", "message": f"there is no account {account_id}"}, 404)
    return {name: value for name, value in found[0].items() if value is not None}


@app.get("/accounts/{account_id}/entries")
async def entries(account_id: str, before: int = Query(2**62, gt=0, lt=2**63), limit: int = Query(50, gt=0, le=500)):
    """The lines of an account, newest first. For the next page, send the last transfer_id as before."""
    return await rows("select e.transfer_id, t.kind, e.amount, e.balance_after, t.reference, t.created_at"
                      " from ledger.entries e join ledger.transfers t on t.id = e.transfer_id"
                      " where e.account_id = %s and e.transfer_id < %s order by e.transfer_id desc limit %s",
                      account_id, before, limit)


@app.get("/proof")
async def proof():
    """Adds up the whole ledger again. An empty list of problems means that the books are right."""
    async with app.state.pool.connection() as connection:
        # Both numbers come from the same moment, although payments go on.
        await connection.execute("set transaction isolation level repeatable read read only")
        problems = await (await connection.execute("select * from ledger.problems()")).fetchall()
        count = await (await connection.execute("select count(*) as transfers from ledger.transfers")).fetchone()
    return {"right": not problems, **count, "problems": problems}


@app.get("/health")
async def health():
    await rows("select 1")
    return {"ok": True}
