begin;

create table if not exists public.paper_kr_auto_accounts (
 user_id uuid primary key references auth.users(id) on delete cascade,
 cash_krw numeric(20,4) not null default 10000000 check (cash_krw >= 0),
 enabled boolean not null default false,
 target numeric not null default 2 check (target in (1.5, 2, 3, 3.5)),
 changed_at timestamptz not null default now()
);

create table if not exists public.paper_kr_auto_lots (
 id uuid primary key, user_id uuid not null references public.paper_kr_auto_accounts on delete cascade,
 symbol text not null check (symbol ~ '^[0-9][0-9A-Z]{5}$'), name text not null,
 strategy text not null check (strategy in ('상단 돌파', '하단 반등')),
 qty bigint not null check (qty > 0), entry numeric not null check (entry > 0),
 lo numeric not null, hi numeric not null, target numeric not null,
 bought date not null, half_r boolean not null default false,
 extended boolean not null default false, extended_day date, closed uuid,
 check (lo > 0 and hi > lo)
);
create unique index if not exists paper_kr_auto_open_symbol
 on public.paper_kr_auto_lots(user_id, symbol) where closed is null;

create table if not exists public.paper_kr_auto_fills (
 id uuid primary key, user_id uuid not null references public.paper_kr_auto_accounts on delete cascade,
 lot_id uuid not null references public.paper_kr_auto_lots on delete cascade,
 symbol text not null, code text not null, side text not null check (side in ('buy','sell')),
 quantity bigint not null check (quantity > 0), price numeric not null check (price > 0),
 placed_at timestamptz not null default clock_timestamp(), observed_at timestamptz not null,
 realized_pnl numeric, strategy text not null, message text not null
);
create index if not exists paper_kr_auto_fills_owner_time
 on public.paper_kr_auto_fills(user_id, placed_at, id);

create table if not exists public.paper_kr_auto_status (
 id integer primary key check (id=1), checked_at timestamptz not null,
 market_open boolean not null, requested integer not null, fresh integer not null,
 analyzed integer not null, elapsed numeric not null, ready boolean not null,
 candidates jsonb not null, marks jsonb not null
);

alter table public.paper_kr_auto_accounts enable row level security;
alter table public.paper_kr_auto_lots enable row level security;
alter table public.paper_kr_auto_fills enable row level security;
alter table public.paper_kr_auto_status enable row level security;
drop policy if exists kr_auto_own_account on public.paper_kr_auto_accounts;
create policy kr_auto_own_account on public.paper_kr_auto_accounts for select to authenticated using (user_id=auth.uid());
drop policy if exists kr_auto_own_lots on public.paper_kr_auto_lots;
create policy kr_auto_own_lots on public.paper_kr_auto_lots for select to authenticated using (user_id=auth.uid());
drop policy if exists kr_auto_own_fills on public.paper_kr_auto_fills;
create policy kr_auto_own_fills on public.paper_kr_auto_fills for select to authenticated using (user_id=auth.uid());
drop policy if exists kr_auto_status_read on public.paper_kr_auto_status;
create policy kr_auto_status_read on public.paper_kr_auto_status for select to authenticated using (true);
revoke all on public.paper_kr_auto_accounts, public.paper_kr_auto_lots,
 public.paper_kr_auto_fills, public.paper_kr_auto_status from public, anon, authenticated;
grant select on public.paper_kr_auto_accounts, public.paper_kr_auto_lots,
 public.paper_kr_auto_fills, public.paper_kr_auto_status to authenticated;
grant all on public.paper_kr_auto_accounts, public.paper_kr_auto_lots,
 public.paper_kr_auto_fills, public.paper_kr_auto_status to service_role;

create or replace function public.paper_kr_auto_settings(p_enabled boolean, p_target numeric)
returns jsonb language plpgsql security definer set search_path='' as $$
declare
 uid uuid := auth.uid();
 account public.paper_kr_auto_accounts;
begin
 if uid is null then raise exception 'sign in required'; end if;
 insert into public.paper_kr_auto_accounts(user_id) values (uid) on conflict do nothing;
 if p_enabled is not null then
  update public.paper_kr_auto_accounts
  set enabled=p_enabled,target=p_target,
      changed_at=case when enabled<>p_enabled then clock_timestamp() else changed_at end
  where user_id=uid;
 end if;
 select * into strict account from public.paper_kr_auto_accounts where user_id=uid;
 return to_jsonb(account);
end $$;
revoke all on function public.paper_kr_auto_settings(boolean,numeric) from public, anon, authenticated;
grant execute on function public.paper_kr_auto_settings(boolean,numeric) to authenticated;

create or replace function public.paper_kr_auto_trade(p jsonb)
returns boolean language plpgsql security definer set search_path='' as $$
declare
 uid uuid := (p->>'user')::uuid;
 oid uuid := (p->>'order')::uuid;
 sym text := p->>'symbol';
 direction text := p->>'side';
 px numeric := (p->>'price')::numeric;
 observed timestamptz := (p->>'at')::timestamptz;
 day date := (observed at time zone 'Asia/Seoul')::date;
 account public.paper_kr_auto_accounts;
 lot public.paper_kr_auto_lots;
 quantity bigint;
 holding record;
 available numeric;
 mark numeric;
 pnl numeric;
begin
 if auth.role() is distinct from 'service_role' then raise exception 'server only'; end if;
 if direction is null or direction not in ('buy', 'sell') or px is null or px <= 0 or
    px::text in ('NaN','Infinity','-Infinity') or observed is null or
    observed not between clock_timestamp()-interval '180 seconds' and clock_timestamp() then
  raise exception 'invalid trade quote';
 end if;
 select * into strict account from public.paper_kr_auto_accounts where user_id=uid for update;
 if exists(select 1 from public.paper_kr_auto_fills f where f.id=oid) then return true; end if;
 if direction='buy' then
  if not account.enabled or observed <= account.changed_at or exists(
   select 1 from public.paper_kr_auto_lots l where l.user_id=uid and l.symbol=sym and l.closed is null
  ) then return false; end if;
  available := account.cash_krw * 0.85;
  for holding in select l.symbol,l.qty from public.paper_kr_auto_lots l where l.user_id=uid and l.closed is null loop
   mark := (p->'marks'->>holding.symbol)::numeric;
   if mark is null or mark <= 0 or mark::text in ('NaN','Infinity','-Infinity') then return false; end if;
   available := available - 0.15 * mark * holding.qty;
  end loop;
  quantity := floor(least(500000,available)/px);
  if quantity < 1 then return false; end if;
  insert into public.paper_kr_auto_lots(id,user_id,symbol,name,strategy,qty,entry,lo,hi,target,bought)
   values(oid,uid,sym,p->>'name',p->>'strategy',quantity,px,(p->>'lo')::numeric,
          (p->>'hi')::numeric,account.target,day) returning * into lot;
  update public.paper_kr_auto_accounts set cash_krw=cash_krw-quantity*px where user_id=uid;
 else
  select * into lot from public.paper_kr_auto_lots l
  where l.id=(p->>'lot')::uuid and l.user_id=uid and l.symbol=sym and l.closed is null;
  if not found then return false; end if;
  quantity := lot.qty;
  pnl := (px-lot.entry)*quantity;
  update public.paper_kr_auto_lots set closed=oid where id=lot.id;
  update public.paper_kr_auto_accounts set cash_krw=cash_krw+quantity*px where user_id=uid;
 end if;
 insert into public.paper_kr_auto_fills(id,user_id,lot_id,symbol,code,side,quantity,price,observed_at,
                                       realized_pnl,strategy,message)
 values(oid,uid,lot.id,sym,sym,direction,quantity,px,observed,pnl,lot.strategy,p->>'reason');
 return true;
end $$;
revoke all on function public.paper_kr_auto_trade(jsonb) from public, anon, authenticated;
grant execute on function public.paper_kr_auto_trade(jsonb) to service_role;

commit;
