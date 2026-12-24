import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/figtree";
import "./style.css";
import * as b from "./books";
import { seal } from "./seal";
import measured from "../../results/storm.json";

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
const euros = (cents: number) => new Intl.NumberFormat("en-IE", { style: "currency", currency: "EUR" }).format(cents / 100);
const NAMES: Record<string, string> = { alice: "Alice", ben: "Ben", cafe: "Café" };

function element(tag: string, text = "", className = ""): HTMLElement {
  const made = document.createElement(tag);
  made.textContent = text;
  if (className) made.className = className;
  return made;
}

// What can happen to a payment. Each story returns what each of the two servers did.

interface Story { button: string; play(): Promise<{ ordinary: string[]; ledger: string[] }> }
const NO_MONEY = "Alice has not enough money left, so the payment is refused.";

const STORIES: Story[] = [
  {
    button: "Pay normally",
    async play() {
      const paid = await b.ordinaryPay("alice");
      if (paid) b.ordinaryServed(1);
      const { answer } = await b.ledgerPay("alice", b.newKey());
      return { ordinary: [paid ? "Alice pays. All is well." : NO_MONEY], ledger: [answer.error ? NO_MONEY : "Alice pays. All is well."] };
    },
  },
  {
    button: "Lose the answer",
    async play() {
      const first = await b.ordinaryPay("alice"), second = first && await b.ordinaryPay("alice");
      if (first) b.ordinaryServed(1);
      const key = b.newKey();
      const { answer } = await b.ledgerPay("alice", key);
      await b.ledgerPay("alice", key);
      return {
        ordinary: first ? ["Alice pays, but the answer never reaches her phone.", "The phone sends the payment again.",
          second ? "For the server this is a new payment. It charges her a second time." : "This time her money is not enough."] : [NO_MONEY],
        ledger: answer.error ? [NO_MONEY] : ["Alice pays, but the answer never reaches her phone.", "The phone sends the payment again, with the same key.",
          `The ledger knows ${key} and repeats its first answer. No money moves.`],
      };
    },
  },
  {
    button: "Kill the server halfway",
    async play() {
      const have = await b.read("alice"), enough = have >= b.PRICE;
      let again = false;
      if (enough) {
        await b.write("alice", have - b.PRICE);
        again = await b.ordinaryPay("alice");
        if (again) b.ordinaryServed(1);
      }
      const key = b.newKey();
      await b.ledgerDies("alice", key);
      const { answer } = await b.ledgerPay("alice", key);
      return {
        ordinary: enough ? ["The server takes the money from Alice and dies before the café gets it.",
          again ? "The phone tries again, and she pays a second time." : "The phone tries again, but now her money is not enough."] : [NO_MONEY],
        ledger: answer.error ? [NO_MONEY] : ["The server dies in the middle. Nothing was saved yet, so Postgres takes everything back.",
          "The phone tries again with the same key, and the payment goes through."],
      };
    },
  },
  {
    button: "Two payments at once",
    async play() {
      const alice = await b.read("alice"), ben = await b.read("ben"), enough = alice >= b.PRICE && ben >= b.PRICE;
      if (enough) {
        const [seenByAlice, seenByBen] = [await b.read("cafe"), await b.read("cafe")];
        await b.write("alice", alice - b.PRICE);
        await b.write("ben", ben - b.PRICE);
        await b.write("cafe", seenByAlice + b.PRICE);
        await b.write("cafe", seenByBen + b.PRICE);
        await b.note("alice");
        await b.note("ben");
        b.ordinaryServed(2);
      }
      const answers = [await b.ledgerPay("alice", b.newKey()), await b.ledgerPay("ben", b.newKey())];
      const refused = answers.some(({ answer }) => answer.error);
      return {
        ordinary: enough ? ["Alice and Ben pay in the same moment. Both payments read the café's old balance.",
          "Both write the old balance plus €4.50. The second one overwrites the first."] : ["One of them has not enough money left."],
        ledger: ["Alice and Ben pay in the same moment. The first payment locks the café's account.",
          refused ? "The other one waits. Whoever has not enough money left is refused." : "The second one waits for it, and then sees the new balance."],
      };
    },
  },
  {
    button: "Forge the books",
    async play() {
      await b.write("alice", await b.read("alice") + 1000);
      const refusal = await b.ledgerForge();
      return {
        ordinary: ["Somebody with access to the database gives Alice €10.00.", "It leaves no trace. Only counting all the money shows it."],
        ledger: ["Somebody with access to the database tries to change Alice's old payments by €10.00.", `Postgres refuses: “${refusal}”`],
      };
    },
  },
];

// Drawing the two books

function verdict(books: b.Books): [boolean, string] {
  const coffees = `${books.coffees} ${books.coffees === 1 ? "coffee" : "coffees"}`;
  const said: string[] = [];
  if (books.overpaid > 0) said.push(`${euros(books.overpaid)} too much was taken for ${coffees}.`);
  if (books.overpaid < 0) said.push(`${euros(-books.overpaid)} too little was taken for ${coffees}.`);
  if (books.missing > 0) said.push(`${euros(books.missing)} left the customers and never reached the café.`);
  if (books.missing < 0) said.push(`The café has ${euros(-books.missing)} that nobody paid.`);
  return [said.length > 0, said.join(" ") || (books.coffees ? `${coffees}, ${euros(books.coffees * b.PRICE)}. The books are right.` : "The books are right.")];
}

let story = { ordinary: [] as string[], ledger: [] as string[] };

async function draw(): Promise<void> {
  for (const side of ["ordinary", "ledger"] as const) {
    const books = await b.books(side), problems = side === "ledger" ? await b.proof() : [];
    let [wrong, text] = verdict(books);
    if (problems.length) [wrong, text] = [true, "Somebody changed the books by hand, and the proof has found it."];
    const box = $(side);
    box.className = wrong ? "wrong" : "right";
    const head = element("div", "", "head");
    head.innerHTML = seal(wrong, side.length);
    const words = element("div");
    words.append(element("h2", side === "ordinary" ? "An ordinary server" : "Paid Once"), element("p", text, "verdict"));
    head.append(words);

    const table = document.createElement("table");
    table.append(element("caption", "Balances and the latest payments", "hidden"));
    const names = Object.keys(NAMES), top = table.createTHead().insertRow(), body = table.createTBody();
    top.append(element("th", "Payment"), ...names.map((name) => element("th", NAMES[name])));
    const total = body.insertRow();
    total.className = "balance";
    total.append(element("th", "Balance"), ...names.map((name) => element("td", euros(books.balances[name]))));
    for (const line of books.lines) {
      const row = body.insertRow();
      row.append(element("th", `No. ${line.payment}`), ...names.map((name) => {
        const amount = line.amounts[name];
        return element("td", amount ? (amount > 0 ? "+" : "−") + euros(Math.abs(amount)) : "", amount > 0 ? "plus" : "minus");
      }));
    }
    const steps = document.createElement("ol");
    steps.append(...story[side].map((line) => element("li", line)));
    box.replaceChildren(head, steps, table);
  }
}

// The buttons. One thing happens at a time.

let busy = true;
async function alone(work: () => Promise<void>): Promise<void> {
  if (busy) return;
  busy = true;
  try { await work(); } catch (error) { $("status").textContent = `Something went wrong: ${(error as Error).message}`; } finally { busy = false; }
}

function buttons(): void {
  $("actions").append(...STORIES.map(({ button, play }) => {
    const made = element("button", button) as HTMLButtonElement;
    made.disabled = true;
    made.onclick = () => alone(async () => { story = await play(); await draw(); });
    return made;
  }));
  const reset = element("button", "Start again", "quiet") as HTMLButtonElement;
  reset.disabled = true;
  reset.onclick = () => alone(async () => { await b.start(); story = { ordinary: [], ledger: [] }; $("result").replaceChildren(); await draw(); });
  $("actions").append(reset);
}

// The SQL box

const EXAMPLES: [string, string][] = [
  ["Look at the lines", "select transfer_id, account_id, amount, balance_after\nfrom ledger.entries order by 1 desc limit 10;"],
  ["Create money", "insert into ledger.entries (transfer_id, account_id, amount)\nvalues (1, 'cafe', 100000);"],
  ["Overdraw an account", "update ledger.accounts set balance = -1 where id = 'alice';"],
  ["Use a key twice", "select * from ledger.run('my-own-key', 'transfer',\n  '{\"source\": \"alice\", \"target\": \"ben\", \"amount\": 100}');\nselect * from ledger.run('my-own-key', 'transfer',\n  '{\"source\": \"alice\", \"target\": \"ben\", \"amount\": 100}');"],
  ["Cheat as the owner", "update ledger.accounts set balance = balance + 1000 where id = 'alice';"],
];

function table(fields: string[], rows: Record<string, unknown>[]): HTMLElement {
  const box = element("div", "", "scroll"), made = document.createElement("table"), top = made.createTHead().insertRow(), body = made.createTBody();
  top.append(...fields.map((name) => element("th", name)));
  for (const row of rows.slice(0, 50)) {
    body.insertRow().append(...fields.map((name) => {
      const value = row[name];
      return element("td", value === null ? "" : typeof value === "object" && !(value instanceof Date) ? JSON.stringify(value) : String(value));
    }));
  }
  box.append(made);
  return box;
}

function laboratory(): void {
  const sql = $<HTMLTextAreaElement>("sql");
  sql.value = EXAMPLES[1][1];
  $("examples").append(...EXAMPLES.map(([title, text]) => {
    const made = element("button", title, "quiet");
    made.onclick = () => { sql.value = text; sql.focus(); };
    return made;
  }));
  $("run").onclick = () => alone(async () => {
    const out: HTMLElement[] = [];
    try {
      const { fields, rows, changed } = await b.query(sql.value);
      out.push(fields.length ? table(fields, rows) : element("p", `Postgres did it. ${changed} ${changed === 1 ? "row" : "rows"} changed.`));
    } catch (error) {
      out.push(element("p", `Postgres refuses: ${(error as Error).message}`, "refused"));
    }
    try {
      await b.tidyUp();
      const problems = await b.proof();
      out.push(element("p", problems.length ? "The proof has found this:" : "The proof: the books are right.", problems.length ? "bad" : "good"));
      if (problems.length) out.push(table(["problem", "subject", "expected", "actual"], problems as unknown as Record<string, unknown>[]));
      await draw();
    } catch {
      out.push(element("p", "The ledger itself is damaged now. Press “Start again” for a new one.", "bad"));
    }
    $("result").replaceChildren(...out);
  });
}

// The measurements

function measurements(): void {
  const [first] = measured.runs;
  $("storm-about").textContent = `${measured.clients} clients paid each other for ${first.seconds} seconds. Every second a server was killed, again and again ` +
    "connections to the database were cut, and 2 of 100 answers got lost. Each client asked again until it had an answer.";
  const rows: [string, string][] = [["payments answered", "Payments answered"], ["paid more than once", "Paid more than once"],
    ["refused but paid", "Refused, but paid"], ["cents created or lost", "Money created or lost"]];
  const made = $<HTMLTableElement>("storm"), top = made.createTHead().insertRow(), body = made.createTBody();
  const titles: Record<string, string> = { steps: "Ordinary, step by step", transaction: "Ordinary, with a transaction", ledger: "Paid Once" };
  top.append(element("th"), ...measured.runs.map((run) => element("th", titles[run.system])));
  for (const [name, title] of rows) {
    body.insertRow().append(element("th", title), ...measured.runs.map((run) => {
      const value = (run as unknown as Record<string, number>)[name];
      return element("td", name.startsWith("cents") ? euros(Math.abs(value)) : value.toLocaleString("en"), name === "payments answered" ? "" : value ? "bad" : "good");
    }));
  }
}

buttons();
laboratory();
measurements();
b.start().then(async () => {
  await draw();
  busy = false;
  $("status").hidden = true;
  document.querySelectorAll("button").forEach((button) => { button.disabled = false; });
}).catch((error) => { $("status").textContent = `Postgres could not start in this browser: ${error.message}`; });
