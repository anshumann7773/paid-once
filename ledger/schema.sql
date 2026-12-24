-- The ledger. All rules about money live here, so no program can break them.
-- Amounts are whole cents. Every change goes through ledger.run().

create schema ledger;

-- Guarded accounts belong to customers. They have a stored balance and can't go below zero.
-- Open accounts stand for the world outside (a bank, our fees). They have no limit, so nothing has to
-- be checked or locked, and their balance is added up when somebody asks.
create table ledger.accounts (
    id         text primary key check (id ~ '^[a-z0-9][a-z0-9:_-]{0,63}$'),
    currency   text not null check (currency ~ '^[A-Z]{3}$'),
    guarded    boolean not null,
    balance    bigint,
    held       bigint,
    opened_at  timestamptz not null default clock_timestamp(),
    check (guarded = (balance is not null) and guarded = (held is not null)),
    check (held >= 0 and balance >= held)
);

create table ledger.transfers (
    id         bigint generated always as identity primary key,
    kind       text not null check (kind in ('transfer', 'refund', 'capture')),
    source     text not null references ledger.accounts,
    target     text not null references ledger.accounts,
    amount     bigint not null check (amount > 0),
    fee        bigint not null default 0 check (fee >= 0 and fee < amount),
    currency   text not null,
    reference  text,
    refund_of  bigint references ledger.transfers,
    created_at timestamptz not null default clock_timestamp(),
    check (source <> target),
    check ((kind = 'refund') = (refund_of is not null))
);
create index on ledger.transfers (refund_of) where refund_of is not null;

-- Two or three lines for each transfer. Together they are always zero.
create table ledger.entries (
    transfer_id   bigint not null references ledger.transfers,
    account_id    text not null references ledger.accounts,
    amount        bigint not null check (amount <> 0),
    balance_after bigint,                              -- guarded accounts only
    primary key (transfer_id, account_id)
);
create index on ledger.entries (account_id, transfer_id) include (amount);

-- Money that is promised but not moved yet, like a hotel's deposit on a card.
create table ledger.holds (
    id          bigint generated always as identity primary key,
    source      text not null references ledger.accounts,
    target      text not null references ledger.accounts,
    amount      bigint not null check (amount > 0),
    status      text not null default 'open' check (status in ('open', 'captured', 'released', 'expired')),
    transfer_id bigint references ledger.transfers,
    expires_at  timestamptz not null,
    created_at  timestamptz not null default clock_timestamp(),
    check ((status = 'captured') = (transfer_id is not null))
);
create index on ledger.holds (expires_at) where status = 'open';

-- One row for each request ever answered. A repeated request gets the first answer again.
create table ledger.requests (
    key        text primary key check (length(key) between 8 and 200),
    action     text not null,
    body       jsonb not null,
    answer     jsonb,
    created_at timestamptz not null default clock_timestamp()
);


-- History can't be changed. Mistakes are corrected with a new transfer.
create function ledger.forbid() returns trigger language plpgsql as $$
begin
    raise exception 'rows of % are never changed or deleted', tg_table_name;
end $$;

create trigger history before update or delete on ledger.transfers for each row execute function ledger.forbid();
create trigger history before update or delete on ledger.entries for each row execute function ledger.forbid();
create trigger all_history before truncate on ledger.transfers execute function ledger.forbid();
create trigger all_history before truncate on ledger.entries execute function ledger.forbid();

-- Checked at the end of every transaction, whoever wrote the lines.
create function ledger.must_be_even() returns trigger language plpgsql as $$
begin
    if (select sum(amount) from ledger.entries where transfer_id = new.id) is distinct from 0 then
        raise exception 'the lines of transfer % are not zero together', new.id;
    end if;
    return null;
end $$;

create constraint trigger even after insert on ledger.transfers
    deferrable initially deferred for each row execute function ledger.must_be_even();

create function ledger.must_belong() returns trigger language plpgsql as $$
begin
    if (select sum(amount) from ledger.entries where transfer_id = new.transfer_id) is distinct from 0 then
        raise exception 'the lines of transfer % are not zero together', new.transfer_id;
    end if;
    return null;
end $$;

create constraint trigger even after insert on ledger.entries
    deferrable initially deferred for each row execute function ledger.must_belong();


-- A refusal is an answer too, not a crash. It is stored like any other answer.
create function ledger.refuse(code text, message text) returns void language plpgsql as $$
begin
    raise exception using errcode = 'PO001', message = message, detail = code;
end $$;

create function ledger.balance(account text) returns bigint language sql stable as $$
    select case when guarded then balance
                else (select coalesce(sum(amount), 0)::bigint from ledger.entries where account_id = id) end
    from ledger.accounts where id = account
$$;

-- Lock the accounts of a transfer, always in the same order, so two transfers never wait for each other.
-- "no key update" lets other transfers still point at the account while it is locked.
create function ledger.lock_accounts(variadic ids text[]) returns text language plpgsql as $$
declare
    found_ids text[];
    currencies text[];
    missing text;
begin
    perform 1 from ledger.accounts where id = any(ids) and guarded order by id for no key update;
    select array_agg(id), array_agg(distinct currency) into found_ids, currencies
        from ledger.accounts where id = any(ids);
    select i into missing from unnest(ids) i where i is not null and i <> all(coalesce(found_ids, '{}')) limit 1;
    if missing is not null then
        perform ledger.refuse('no_such_account', format('there is no account %s', missing));
    end if;
    if cardinality(currencies) > 1 then
        perform ledger.refuse('different_currencies', format('the accounts use %s', array_to_string(currencies, ' and ')));
    end if;
    return currencies[1];
end $$;

-- Write one transfer and its lines. The accounts are locked already.
create function ledger.post(kind text, source text, target text, amount bigint, currency text,
                            fee bigint default 0, fee_account text default null,
                            reference text default null, refund_of bigint default null)
returns ledger.transfers language plpgsql as $$
declare
    done ledger.transfers;
    line record;
    after bigint;
    free bigint;
begin
    if source = target or fee_account in (source, target) then
        perform ledger.refuse('same_account', 'a transfer needs different accounts');
    end if;
    select a.balance - a.held into free from ledger.accounts a where a.id = source and a.guarded;
    if free < amount then
        perform ledger.refuse('insufficient_funds', format('%s has %s available and needs %s', source, free, amount));
    end if;
    insert into ledger.transfers (kind, source, target, amount, fee, currency, reference, refund_of)
        values (kind, source, target, amount, fee, currency, reference, refund_of) returning * into done;
    for line in select * from (values (source, -amount), (target, amount - fee), (fee_account, fee)) l (account, change)
                where l.change <> 0 loop
        update ledger.accounts a set balance = a.balance + line.change where a.id = line.account and a.guarded
            returning a.balance into after;
        insert into ledger.entries values (done.id, line.account, line.change, after);
    end loop;
    return done;
end $$;

create function ledger.show(t ledger.transfers) returns jsonb language sql stable as $$
    select jsonb_strip_nulls(to_jsonb(t))
$$;


-- The actions. Each gets the body of a request and returns the answer.

create function ledger.open_account(body jsonb) returns jsonb language plpgsql as $$
declare
    made ledger.accounts;
    is_guarded boolean := coalesce((body->>'guarded')::boolean, true);
    zero bigint := case when is_guarded then 0 end;
begin
    insert into ledger.accounts (id, currency, guarded, balance, held)
        values (body->>'id', body->>'currency', is_guarded, zero, zero)
        on conflict do nothing returning * into made;
    if made.id is null then
        perform ledger.refuse('account_exists', format('there is already an account %s', body->>'id'));
    end if;
    return jsonb_build_object('id', made.id, 'currency', made.currency, 'guarded', made.guarded);
end $$;

create function ledger.transfer(body jsonb) returns jsonb language plpgsql as $$
declare
    fee bigint := coalesce((body->>'fee')::bigint, 0);
    fee_account text := case when fee > 0 then body->>'fee_account' end;
    currency text;
begin
    if fee > 0 and fee_account is null then
        perform ledger.refuse('no_fee_account', 'a fee needs a fee_account');
    elsif fee >= (body->>'amount')::bigint then
        perform ledger.refuse('fee_too_large', 'the fee has to be smaller than the amount');
    end if;
    currency := ledger.lock_accounts(body->>'source', body->>'target', fee_account);
    return ledger.show(ledger.post('transfer', body->>'source', body->>'target', (body->>'amount')::bigint, currency,
                                   fee, fee_account, body->>'reference'));
end $$;

-- Pay back all or a part. The fee stays with us.
create function ledger.refund(body jsonb) returns jsonb language plpgsql as $$
declare
    first ledger.transfers;
    rest bigint;
    wanted bigint;
begin
    -- This lock makes refunds of the same payment wait for each other.
    select * into first from ledger.transfers where id = (body->>'transfer_id')::bigint for no key update;
    if first.id is null or first.kind = 'refund' then
        perform ledger.refuse('no_such_payment', format('there is no payment %s', body->>'transfer_id'));
    end if;
    select first.amount - coalesce(sum(amount), 0) into rest from ledger.transfers where refund_of = first.id;
    wanted := coalesce((body->>'amount')::bigint, rest);
    if wanted > rest or rest = 0 then
        perform ledger.refuse('refund_too_large', format('%s of this payment can still be refunded', rest));
    end if;
    perform ledger.lock_accounts(first.source, first.target);
    return ledger.show(ledger.post('refund', first.target, first.source, wanted, first.currency,
                                   reference => body->>'reference', refund_of => first.id));
end $$;

create function ledger.hold(body jsonb) returns jsonb language plpgsql as $$
declare
    wanted bigint := (body->>'amount')::bigint;
    made ledger.holds;
    free bigint;
begin
    if body->>'source' = body->>'target' then
        perform ledger.refuse('same_account', 'a hold needs different accounts');
    end if;
    perform ledger.lock_accounts(body->>'source', body->>'target');
    select balance - held into free from ledger.accounts where id = body->>'source';
    if free is null then
        perform ledger.refuse('not_guarded', 'only guarded accounts can have holds');
    elsif free < wanted then
        perform ledger.refuse('insufficient_funds',
                              format('%s has %s available and needs %s', body->>'source', free, wanted));
    end if;
    update ledger.accounts set held = held + wanted where id = body->>'source';
    insert into ledger.holds (source, target, amount, expires_at)
        values (body->>'source', body->>'target', wanted,
                clock_timestamp() + make_interval(secs => coalesce((body->>'seconds')::int, 7 * 86400)))
        returning * into made;
    return jsonb_strip_nulls(to_jsonb(made));
end $$;

-- End a hold: take the money (all or a part of it), or give it free again.
create function ledger.end_hold(hold_id bigint, new_status text, taken bigint default null, reference text default null)
returns jsonb language plpgsql as $$
declare
    h ledger.holds;
    done ledger.transfers;
begin
    select * into h from ledger.holds where id = hold_id for update;
    if h.id is null then
        perform ledger.refuse('no_such_hold', format('there is no hold %s', hold_id));
    elsif h.status <> 'open' then
        perform ledger.refuse('hold_is_over', format('this hold was %s already', h.status));
    elsif new_status = 'captured' and h.expires_at <= clock_timestamp() then
        perform ledger.refuse('hold_is_over', 'this hold has expired');
    elsif taken > h.amount then
        perform ledger.refuse('capture_too_large', format('only %s is held', h.amount));
    end if;
    perform ledger.lock_accounts(h.source, h.target);
    update ledger.accounts set held = held - h.amount where id = h.source;
    if new_status = 'captured' then
        done := ledger.post('capture', h.source, h.target, coalesce(taken, h.amount),
                            (select currency from ledger.accounts where id = h.source), reference => reference);
    end if;
    update ledger.holds set status = new_status, transfer_id = done.id where id = h.id returning * into h;
    return jsonb_strip_nulls(to_jsonb(h));
end $$;

create function ledger.expire_holds() returns integer language plpgsql as $$
declare
    late bigint;
    ended integer := 0;
begin
    for late in select id from ledger.holds where status = 'open' and expires_at <= clock_timestamp()
                order by id limit 100 for update skip locked loop
        perform ledger.end_hold(late, 'expired');
        ended := ended + 1;
    end loop;
    return ended;
end $$;


-- The only door. The key, the money and the answer are saved together or not at all, so a request that is
-- sent again finds either nothing or a finished answer.
create function ledger.run(request_key text, request_action text, request_body jsonb)
returns table (answer jsonb, repeated boolean) language plpgsql as $$
#variable_conflict use_column
declare
    old ledger.requests;
    result jsonb;
    code text;
    message text;
begin
    -- If the same key is being worked on right now, this waits until that is over.
    insert into ledger.requests (key, action, body) values (request_key, request_action, request_body)
        on conflict do nothing;
    if not found then
        select * into old from ledger.requests where key = request_key;
        if (old.action, old.body) is distinct from (request_action, request_body) then
            return query select jsonb_build_object('error', 'key_reused', 'message',
                                                   'this key was used for a different request'), false;
        else
            return query select old.answer, true;
        end if;
        return;
    end if;
    begin
        result := case request_action
            when 'open_account' then ledger.open_account(request_body)
            when 'transfer' then ledger.transfer(request_body)
            when 'refund' then ledger.refund(request_body)
            when 'hold' then ledger.hold(request_body)
            when 'capture' then ledger.end_hold((request_body->>'hold_id')::bigint, 'captured',
                                                (request_body->>'amount')::bigint, request_body->>'reference')
            when 'release' then ledger.end_hold((request_body->>'hold_id')::bigint, 'released')
        end;
        if result is null then
            raise exception 'there is no action %', request_action;
        end if;
    exception when sqlstate 'PO001' then           -- undoes everything since "begin"
        get stacked diagnostics code = pg_exception_detail, message = message_text;
        result := jsonb_build_object('error', code, 'message', message);
    end;
    update ledger.requests set answer = result where key = request_key;
    return query select result, false;
end $$;


-- The proof: every row is something that is wrong. No rows means that the books are right.
create function ledger.problems() returns table (problem text, subject text, expected bigint, actual bigint)
language sql stable as $$
    select 'the lines are not zero together', transfer_id::text, 0::bigint, sum(amount)::bigint
        from ledger.entries group by transfer_id having sum(amount) <> 0
    union all
    select 'a transfer has no lines', t.id::text, t.amount, 0::bigint
        from ledger.transfers t where not exists (select 1 from ledger.entries where transfer_id = t.id)
    union all
    select 'the currency does not add up to zero', currency, 0::bigint, sum(e.amount)::bigint
        from ledger.entries e join ledger.accounts a on a.id = e.account_id group by currency having sum(e.amount) <> 0
    union all
    select 'the balance differs from the lines', id, coalesce(lines, 0), balance
        from ledger.accounts left join (select account_id, sum(amount)::bigint lines from ledger.entries group by 1) e
            on account_id = id
        where guarded and balance <> coalesce(lines, 0)
    union all
    select 'the held money differs from the holds', id, coalesce(open, 0), held
        from ledger.accounts left join (select source, sum(amount)::bigint open from ledger.holds
                                        where status = 'open' group by 1) h on source = id
        where guarded and held <> coalesce(open, 0)
    union all
    select 'a balance after a line is wrong', account_id || ' in transfer ' || transfer_id, running, balance_after
        from (select account_id, transfer_id, balance_after,
                     sum(amount) over (partition by account_id order by transfer_id)::bigint running
              from ledger.entries where balance_after is not null) r
        where running <> balance_after
    union all
    select 'more was refunded than paid', p.id::text, p.amount, sum(r.amount)::bigint
        from ledger.transfers p join ledger.transfers r on r.refund_of = p.id
        group by p.id having sum(r.amount) > p.amount
$$;
