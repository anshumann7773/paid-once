// Two payment servers on one Postgres: an ordinary one, and the ledger from this repository.
import { PGlite } from "@electric-sql/pglite";
import schema from "../../ledger/schema.sql?raw";

export const PRICE = 450;
const START = 5000;
export const PEOPLE = ["alice", "ben"] as const;
export type Person = (typeof PEOPLE)[number];
export interface Line { payment: number; text: string; amounts: Record<string, number> }
export interface Books { balances: Record<string, number>; lines: Line[]; coffees: number; missing: number; overpaid: number }

const ORDINARY = `
  create schema ordinary;
  create table ordinary.accounts (id text primary key, balance bigint not null);
  create table ordinary.payments (id serial primary key, source text, target text, amount bigint);
  insert into ordinary.accounts values ('alice', ${START}), ('ben', ${START}), ('cafe', 0);`;

let db: PGlite;
let served = { ordinary: 0, ledger: 0 };
let keys = 0;

export async function start(): Promise<void> {
  const old = db;
  db = await PGlite.create();
  await old?.close();
  await db.exec(schema);
  await db.exec(ORDINARY);
  served = { ordinary: 0, ledger: 0 };
  await run("open_account", { id: "bank", currency: "EUR", guarded: false });
  await run("open_account", { id: "cafe", currency: "EUR" });
  for (const id of PEOPLE) {
    await run("open_account", { id, currency: "EUR" });
    await run("transfer", { source: "bank", target: id, amount: START });
  }
}

export const newKey = () => `coffee-${String(++keys).padStart(4, "0")}`;
type Answer = { error?: string; message?: string; id?: number };
type Runner = Pick<PGlite, "query">;

async function run(action: string, body: object, key = newKey(), on: Runner = db): Promise<{ answer: Answer; repeated: boolean }> {
  const { rows } = await on.query<{ answer: Answer; repeated: boolean }>("select answer, repeated from ledger.run($1, $2, $3)", [key, action, body]);
  return rows[0];
}

// The ledger

const coffee = (source: Person) => ({ source, target: "cafe", amount: PRICE });

/** Pay with a key. The same key can be sent as often as you like. */
export async function ledgerPay(source: Person, key: string) {
  const result = await run("transfer", coffee(source), key);
  if (!result.repeated && !result.answer.error) served.ledger++;
  return result;
}

/** The server dies before it could finish: the connection is gone, and Postgres takes everything back. */
export async function ledgerDies(source: Person, key: string): Promise<void> {
  await db.transaction(async (half) => {
    await run("transfer", coffee(source), key, half as unknown as Runner);
    await half.rollback();
  });
}

export async function ledgerForge(): Promise<string> {
  try {
    await db.query("update ledger.entries set amount = amount + 1000 where account_id = 'alice'");
    return "";
  } catch (error) {
    return (error as Error).message;
  }
}

export interface Problem { problem: string; subject: string; expected: number; actual: number }
export const proof = async () => (await db.query<Problem>("select * from ledger.problems()")).rows;

// The ordinary server. Each step is one statement.

export async function read(id: string): Promise<number> {
  return Number((await db.query<{ balance: number }>("select balance from ordinary.accounts where id = $1", [id])).rows[0].balance);
}
export const write = (id: string, balance: number) => db.query("update ordinary.accounts set balance = $2 where id = $1", [id, balance]);
export const note = (source: Person) => db.query("insert into ordinary.payments (source, target, amount) values ($1, 'cafe', $2)", [source, PRICE]);

export async function ordinaryPay(source: Person): Promise<boolean> {
  const have = await read(source);
  if (have < PRICE) return false;
  await write(source, have - PRICE);
  await write("cafe", await read("cafe") + PRICE);
  await note(source);
  return true;
}
export const ordinaryServed = (coffees: number) => { served.ordinary += coffees; };

// What the books look like now

export async function books(side: "ordinary" | "ledger"): Promise<Books> {
  const table = side === "ordinary" ? "ordinary.accounts" : "ledger.accounts where guarded";
  const accounts = (await db.query<{ id: string; balance: number }>(`select id, balance from ${table}`)).rows;
  const balances = Object.fromEntries(accounts.map((a) => [a.id, Number(a.balance)]));
  const paid = PEOPLE.length * START - PEOPLE.reduce((sum, name) => sum + balances[name], 0);
  const payments = (await db.query<{ id: number; source: string; target: string; amount: number }>(side === "ordinary"
    ? "select * from ordinary.payments order by id desc limit 6"
    : "select id, source, target, amount from ledger.transfers where source <> 'bank' order by id desc limit 6")).rows;
  return {
    balances, coffees: served[side],
    lines: payments.map((p) => ({ payment: p.id, text: p.source, amounts: { [p.source]: -Number(p.amount), [p.target]: Number(p.amount) } })),
    missing: paid - balances.cafe,
    overpaid: paid - served[side] * PRICE,
  };
}

/** Run what a visitor wrote. The money in the ledger may be wrong afterwards, that is the point. */
export async function query(sql: string): Promise<{ fields: string[]; rows: Record<string, unknown>[]; changed: number }> {
  const results = await db.exec(sql);
  const last = results.at(-1);
  return { fields: last?.fields.map((f) => f.name) ?? [], rows: (last?.rows ?? []) as Record<string, unknown>[], changed: last?.affectedRows ?? 0 };
}
/** A visitor may leave a transaction open. */
export const tidyUp = () => db.exec("rollback");
