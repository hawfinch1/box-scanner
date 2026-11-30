-- Supabase SQL Editor에서 실행. 모든 가상 현금 변경은 트랜잭션 함수로 처리한다.
begin;

create table if not exists public.paper_accounts (
    user_id uuid primary key references auth.users(id),
    cash_krw numeric(20,4) not null default 10000000 check(cash_krw >= 0),
    net_capital_krw numeric(20,4) not null default 10000000,
    initial_capital numeric(20,4) not null default 10000000 check(initial_capital = 10000000),
    created_at timestamptz not null default now()
);
create table if not exists public.paper_admins (
    user_id uuid primary key references auth.users(id)
);
create table if not exists public.paper_orders (
    id uuid primary key,
    user_id uuid not null references public.paper_accounts(user_id),
    region text not null check(region in ('kr','us')),
    symbol text not null check(
        (region='kr' and symbol ~ '^[0-9]{6}$') or
        (region='us' and symbol ~ '^[A-Z0-9][A-Z0-9.-]{0,31}$')),
    code text not null check(length(code) between 1 and 32),
    name text not null check(length(name) between 1 and 150),
    side text not null check(side in ('buy','sell')),
    quantity bigint not null check(quantity between 1 and 1000000),
    status text not null default 'pending' check(status in ('pending','filled','cancelled','rejected')),
    placed_at timestamptz not null default now(),
    fill_date date,
    price numeric(20,6),
    fx_rate numeric(20,6),
    fx_date date,
    fee_krw numeric(20,4) not null default 0,
    realized_pnl numeric(20,4),
    quote_fetched_at timestamptz,
    message text
);
create index if not exists paper_pending_idx on public.paper_orders(status, placed_at);
create table if not exists public.paper_positions (
    user_id uuid not null references public.paper_accounts(user_id),
    region text not null check(region in ('kr','us')),
    symbol text not null,
    code text not null,
    name text not null,
    quantity bigint not null check(quantity > 0),
    total_cost_krw numeric(20,4) not null check(total_cost_krw >= 0),
    primary key(user_id, region, symbol)
);
create table if not exists public.paper_cash_events (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.paper_accounts(user_id),
    amount_krw numeric(20,4) not null,
    kind text not null check(kind in ('initial','buy','sell','admin')),
    order_id uuid unique references public.paper_orders(id),
    actor_id uuid references auth.users(id),
    reason text not null,
    created_at timestamptz not null default now()
);
create table if not exists public.paper_preferences (
    user_id uuid primary key references public.paper_accounts(user_id),
    settings jsonb not null default '{}'::jsonb check(octet_length(settings::text) <= 16384)
);
create table if not exists public.paper_watchlist (
    user_id uuid not null references public.paper_accounts(user_id),
    region text not null check(region in ('kr','us')),
    symbol text not null check(
        (region='kr' and symbol ~ '^[0-9]{6}$') or
        (region='us' and symbol ~ '^[A-Z0-9][A-Z0-9.-]{0,31}$')),
    code text not null check(length(code) between 1 and 32),
    name text not null check(length(name) between 1 and 150),
    primary key(user_id, region, symbol)
);

alter table public.paper_accounts enable row level security;
alter table public.paper_admins enable row level security;
alter table public.paper_orders enable row level security;
alter table public.paper_positions enable row level security;
alter table public.paper_cash_events enable row level security;
alter table public.paper_preferences enable row level security;
alter table public.paper_watchlist enable row level security;

revoke all on public.paper_accounts, public.paper_admins, public.paper_orders, public.paper_positions,
 public.paper_cash_events, public.paper_preferences, public.paper_watchlist from anon, authenticated;
grant select on public.paper_accounts, public.paper_orders, public.paper_positions,
 public.paper_cash_events, public.paper_preferences, public.paper_watchlist to authenticated;
grant insert,update on public.paper_preferences to authenticated;
grant insert,delete on public.paper_watchlist to authenticated;
grant all on public.paper_accounts, public.paper_admins, public.paper_orders, public.paper_positions,
 public.paper_cash_events, public.paper_preferences, public.paper_watchlist to service_role;

drop policy if exists paper_own_account on public.paper_accounts;
create policy paper_own_account on public.paper_accounts for select to authenticated using(user_id=auth.uid());
drop policy if exists paper_own_orders on public.paper_orders;
create policy paper_own_orders on public.paper_orders for select to authenticated using(user_id=auth.uid());
drop policy if exists paper_own_positions on public.paper_positions;
create policy paper_own_positions on public.paper_positions for select to authenticated using(user_id=auth.uid());
drop policy if exists paper_own_events on public.paper_cash_events;
create policy paper_own_events on public.paper_cash_events for select to authenticated using(user_id=auth.uid());
drop policy if exists paper_own_preferences on public.paper_preferences;
create policy paper_own_preferences on public.paper_preferences to authenticated
 using(user_id=auth.uid()) with check(user_id=auth.uid());
drop policy if exists paper_own_watchlist on public.paper_watchlist;
create policy paper_own_watchlist on public.paper_watchlist to authenticated
 using(user_id=auth.uid()) with check(user_id=auth.uid());

create or replace function public.paper_is_admin()
returns boolean language sql stable security definer set search_path=''
as $$ select exists(select 1 from public.paper_admins where user_id=auth.uid()) $$;

create or replace function public.paper_ensure_account()
returns jsonb language plpgsql security definer set search_path=''
as $$
declare inserted_id uuid; result jsonb;
begin
 if auth.uid() is null then raise exception '로그인이 필요합니다'; end if;
 insert into public.paper_accounts(user_id) values(auth.uid()) on conflict do nothing returning user_id into inserted_id;
 if inserted_id is not null then
  insert into public.paper_cash_events(user_id, amount_krw,kind,actor_id,reason)
   values(auth.uid(),10000000,'initial',auth.uid(),'최초 가상자금 지급');
 end if;
 select to_jsonb(a) into result from public.paper_accounts a where user_id=auth.uid();
 return result;
end $$;

create or replace function public.paper_place_order(
 p_id uuid,p_region text,p_symbol text,p_code text,p_name text,p_side text,p_quantity bigint)
returns jsonb language plpgsql security definer set search_path=''
as $$
declare result public.paper_orders;
begin
 if auth.uid() is null then raise exception '로그인이 필요합니다'; end if;
 perform public.paper_ensure_account();
 -- 계정 단위로 주문과 체결을 직렬화한다.
 perform 1 from public.paper_accounts where user_id=auth.uid() for update;
 select * into result from public.paper_orders where id=p_id;
 if found then
  if result.user_id<>auth.uid() then raise exception '주문 ID 충돌'; end if;
  if (result.region,result.symbol,result.side,result.quantity) is distinct from
     (p_region,p_symbol,p_side,p_quantity) then raise exception '재시도 주문 내용이 다릅니다'; end if;
  return to_jsonb(result);
 end if;
 if (select count(*) from public.paper_orders where user_id=auth.uid() and status='pending')>=100 then
  raise exception '예약 주문은 100개까지 가능합니다';
 end if;
 insert into public.paper_orders(id,user_id,region,symbol,code,name,side,quantity)
  values(p_id,auth.uid(),p_region,p_symbol,p_code,p_name,p_side,p_quantity) returning * into result;
 return to_jsonb(result);
end $$;

create or replace function public.paper_cancel_order(p_id uuid)
returns jsonb language plpgsql security definer set search_path=''
as $$
declare result public.paper_orders;
begin
 if auth.uid() is null then raise exception '로그인이 필요합니다'; end if;
 perform 1 from public.paper_accounts where user_id=auth.uid() for update;
 select * into result from public.paper_orders where id=p_id and user_id=auth.uid() for update;
 if not found then raise exception '주문을 찾을 수 없습니다'; end if;
 if result.status='pending' then
  update public.paper_orders set status='cancelled',message='사용자 취소' where id=p_id returning * into result;
 end if;
 return to_jsonb(result);
end $$;

-- 시세·환율을 확인한 Streamlit 서버만 실행한다. 사용자 토큰으로는 실행할 수 없다.
create or replace function public.paper_fill_order(
 p_id uuid,p_price numeric,p_fx numeric,p_fx_date date,p_trade_date date,p_quote_at timestamptz)
returns jsonb language plpgsql security definer set search_path=''
as $$
declare ord public.paper_orders; account public.paper_accounts; holding public.paper_positions;
 amount numeric; allocated_cost numeric;
begin
 if coalesce(auth.role(),'')<>'service_role' then raise exception '서버 체결 권한이 필요합니다'; end if;
 select * into ord from public.paper_orders where id=p_id;
 if not found then raise exception '주문을 찾을 수 없습니다'; end if;
 select * into account from public.paper_accounts where user_id=ord.user_id for update;
 select * into ord from public.paper_orders where id=p_id for update;
 if ord.status<>'pending' then return to_jsonb(ord); end if;
 if p_price is null or p_price not between 0.000001 and 1000000000000
    or p_fx is null or p_fx not between 0.000001 and 1000000
    or p_trade_date is null or p_quote_at is null then raise exception '잘못된 체결 자료'; end if;
 if p_trade_date <= (ord.placed_at at time zone
      case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date
    or p_trade_date > (p_quote_at at time zone
      case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date then
  raise exception '주문일 이후 확정 거래일 시가만 사용할 수 있습니다';
 end if;
 if ord.region='kr' and p_fx<>1 then raise exception '국내 환율은 1이어야 합니다'; end if;
 if ord.region='us' and (p_fx_date is null or p_fx_date>=p_trade_date) then
  raise exception '체결일 전 공시 환율이 필요합니다';
 end if;
 amount=round(p_price*p_fx*ord.quantity,4);
 if amount<=0 then raise exception '체결 금액이 너무 작습니다'; end if;
 select * into holding from public.paper_positions
  where user_id=ord.user_id and region=ord.region and symbol=ord.symbol for update;
 if ord.side='buy' then
  if account.cash_krw<amount then
   update public.paper_orders set status='rejected',message='체결 시 가상 현금 부족' where id=p_id returning * into ord;
   return to_jsonb(ord);
  end if;
  update public.paper_accounts set cash_krw=cash_krw-amount where user_id=ord.user_id;
  insert into public.paper_positions(user_id,region,symbol,code,name,quantity,total_cost_krw)
   values(ord.user_id,ord.region,ord.symbol,ord.code,ord.name,ord.quantity,amount)
   on conflict(user_id,region,symbol) do update
    set quantity=paper_positions.quantity+excluded.quantity,
        total_cost_krw=paper_positions.total_cost_krw+excluded.total_cost_krw;
 else
  if holding.user_id is null or holding.quantity<ord.quantity then
   update public.paper_orders set status='rejected',message='체결 시 보유 수량 부족' where id=p_id returning * into ord;
   return to_jsonb(ord);
  end if;
  allocated_cost=round(holding.total_cost_krw*ord.quantity/holding.quantity,4);
  update public.paper_accounts set cash_krw=cash_krw+amount where user_id=ord.user_id;
  if holding.quantity=ord.quantity then
   delete from public.paper_positions where user_id=ord.user_id and region=ord.region and symbol=ord.symbol;
  else
   update public.paper_positions set quantity=quantity-ord.quantity,total_cost_krw=total_cost_krw-allocated_cost
    where user_id=ord.user_id and region=ord.region and symbol=ord.symbol;
  end if;
 end if;
 update public.paper_orders set status='filled',fill_date=p_trade_date,price=p_price,fx_rate=p_fx,
  fx_date=p_fx_date,quote_fetched_at=p_quote_at,
  realized_pnl=case when side='sell' then amount-allocated_cost else null end,
  message='다음 관측 거래일 시가 · 비용 0 가정'
  where id=p_id returning * into ord;
 insert into public.paper_cash_events(user_id,amount_krw,kind,order_id,reason)
  values(ord.user_id,case when ord.side='buy' then -amount else amount end,ord.side,p_id,'가상 주문 체결');
 return to_jsonb(ord);
end $$;

create or replace function public.paper_admin_accounts()
returns jsonb language plpgsql security definer set search_path=''
as $$
begin
 if not public.paper_is_admin() then raise exception '관리자 권한이 필요합니다'; end if;
 return coalesce((select jsonb_agg(to_jsonb(t)) from
  (select a.*,u.email from public.paper_accounts a join auth.users u on u.id=a.user_id order by a.created_at limit 500) t),'[]'::jsonb);
end $$;

create or replace function public.paper_admin_adjust(p_id uuid,p_user_id uuid,p_amount numeric,p_reason text)
returns jsonb language plpgsql security definer set search_path=''
as $$
declare previous public.paper_cash_events; result public.paper_accounts;
begin
 if not public.paper_is_admin() then raise exception '관리자 권한이 필요합니다'; end if;
 if p_amount is null or p_amount not between -1000000000 and 1000000000
   or p_amount=0 or length(trim(p_reason))<3 or length(p_reason)>500 then
  raise exception '조정 금액과 사유를 확인하세요';
 end if;
 select * into result from public.paper_accounts where user_id=p_user_id for update;
 if not found then raise exception '계좌를 찾을 수 없습니다'; end if;
 select * into previous from public.paper_cash_events where id=p_id;
 if found then
  if previous.actor_id is distinct from auth.uid() or previous.user_id<>p_user_id
     or previous.amount_krw<>p_amount or previous.reason<>p_reason then raise exception '조정 ID 충돌'; end if;
  return to_jsonb(result);
 end if;
 if result.cash_krw+p_amount<0 then raise exception '현금이 0 아래로 내려갑니다'; end if;
 update public.paper_accounts set cash_krw=cash_krw+p_amount,net_capital_krw=net_capital_krw+p_amount where user_id=p_user_id returning * into result;
 insert into public.paper_cash_events(id,user_id,amount_krw,kind,actor_id,reason)
  values(p_id,p_user_id,p_amount,'admin',auth.uid(),p_reason);
 return to_jsonb(result);
end $$;

revoke all on function public.paper_is_admin(),public.paper_ensure_account(),
 public.paper_place_order(uuid,text,text,text,text,text,bigint),public.paper_cancel_order(uuid),
 public.paper_fill_order(uuid,numeric,numeric,date,date,timestamptz),public.paper_admin_accounts(),
 public.paper_admin_adjust(uuid,uuid,numeric,text) from public,anon,authenticated;

grant execute on function public.paper_is_admin(),public.paper_ensure_account(),
 public.paper_place_order(uuid,text,text,text,text,text,bigint),public.paper_cancel_order(uuid),
 public.paper_admin_accounts(),public.paper_admin_adjust(uuid,uuid,numeric,text) to authenticated;
grant execute on function public.paper_fill_order(uuid,numeric,numeric,date,date,timestamptz) to service_role;

commit;
