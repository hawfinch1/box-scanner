begin;
create table public.paper_auto_status (
 id integer primary key check(id=1), updated timestamptz not null,
 scan_at timestamptz, universe integer, fresh integer, candidates integer, elapsed numeric,
 candidate_rows jsonb not null default '[]'::jsonb
);
alter table public.paper_auto_status enable row level security;
revoke all on public.paper_auto_status from public,anon,authenticated;
grant select on public.paper_auto_status to authenticated;
grant all on public.paper_auto_status to service_role;
create policy worker_status on public.paper_auto_status for select to authenticated using(true);
create table public.paper_auto_config (
 user_id uuid primary key references public.paper_accounts,
 enabled boolean not null default false,
 target numeric not null default 3 check(target in (3,3.5)),
 changed_at timestamptz not null default now()
);
create table public.paper_auto_lots (
 id uuid primary key references public.paper_orders,
 user_id uuid not null references public.paper_accounts,
 symbol text not null, strategy text not null,
 lo numeric not null, hi numeric not null, entry numeric not null, qty bigint not null,
 bought date not null, target numeric not null, extended boolean not null default false,
 extended_day date, closed uuid references public.paper_orders
);
create unique index auto_open_lot on public.paper_auto_lots(user_id,symbol,strategy) where closed is null;
alter table public.paper_auto_config enable row level security;
alter table public.paper_auto_lots enable row level security;
revoke all on public.paper_auto_config,public.paper_auto_lots from anon,authenticated;
grant select on public.paper_auto_config, public.paper_auto_lots to authenticated;
grant all on public.paper_auto_config, public.paper_auto_lots to service_role;
create policy own_config on public.paper_auto_config for select to authenticated using(user_id=auth.uid());
create policy own_lots on public.paper_auto_lots for select to authenticated using(user_id=auth.uid());
create function public.paper_auto_enable(p_enabled boolean,p_target numeric) returns void
language plpgsql security definer set search_path='' as $$
begin
 perform public.paper_ensure_account();
 insert into public.paper_auto_config values(auth.uid(),p_enabled,p_target,clock_timestamp())
 on conflict(user_id) do update set enabled=excluded.enabled,target=excluded.target,changed_at=excluded.changed_at;
end $$;
revoke all on function public.paper_auto_enable(boolean,numeric) from public,anon;
grant execute on function public.paper_auto_enable(boolean,numeric) to authenticated;
alter table public.paper_orders drop constraint paper_orders_order_kind_check;
alter table public.paper_orders add constraint paper_orders_order_kind_check
 check(order_kind in ('next_open','limit','market','session_close'));
create or replace function public.paper_fill_order(
 p_id uuid,p_price numeric,p_fx numeric,p_fx_date date,p_trade_date date,p_quote_at timestamptz)
returns jsonb language plpgsql security definer set search_path=''
as $$
declare ord public.paper_orders; account public.paper_accounts; holding public.paper_positions;
 amount numeric; allocated_cost numeric; quote_time time;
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
 if ord.order_kind='session_close' then
  if ord.region<>'us' or ord.side<>'sell' or p_quote_at<>ord.placed_at or
     p_trade_date<>(p_quote_at at time zone 'America/New_York')::date or
     (p_quote_at at time zone 'America/New_York')::time not in (time '13:00',time '16:00') or
     p_quote_at not between clock_timestamp()-interval '180 seconds' and clock_timestamp()
     then raise exception '현재 거래일 마감 체결 자료 필요'; end if;
 elsif ord.order_kind='next_open' then
  if p_trade_date <= (ord.placed_at at time zone
      case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date
    or p_trade_date > (p_quote_at at time zone
      case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date then
   raise exception '주문일 이후 확정 거래일 시가만 사용할 수 있습니다';
  end if;
 else
  if p_quote_at < ord.placed_at or p_quote_at < clock_timestamp()-interval '180 seconds'
     or p_quote_at > clock_timestamp()+interval '5 seconds'
     or p_trade_date <> (p_quote_at at time zone
       case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date then
   raise exception '주문 이후의 최신 장중 시세가 필요합니다';
  end if;
  quote_time := (p_quote_at at time zone (case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end))::time;
  if (ord.region='kr' and (quote_time<time '09:00' or quote_time>=time '15:30'))
    or (ord.region='us' and (quote_time<time '09:30' or quote_time>=time '16:00')) then
   raise exception '정규장 시세만 사용할 수 있습니다';
  end if;
  if ord.order_kind='limit' and ((ord.side='buy' and p_price>ord.limit_price)
      or (ord.side='sell' and p_price<ord.limit_price)) then
   return to_jsonb(ord);
  end if;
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
  message=case when order_kind='next_open' then '다음 관측 거래일 시가 · 비용 0 가정' else '네이버 정규장 관측 가격 · 비용 0 · 호가/거래량 미반영' end
  where id=p_id returning * into ord;
 insert into public.paper_cash_events(user_id,amount_krw,kind,order_id,reason)
  values(ord.user_id,case when ord.side='buy' then -amount else amount end,ord.side,p_id,'가상 주문 체결');
 return to_jsonb(ord);
end $$;
-- The worker supplies per-share KRW marks. Re-read balances and pending orders under the account lock.
create function public.paper_auto_trade(p jsonb) returns void language plpgsql security definer set search_path='' as $$
declare
 uid uuid:=(p->>'user')::uuid; oid uuid:=(p->>'order')::uuid;
 sym text:=p->>'symbol'; strat text:=p->>'strategy'; side text:=p->>'side';
 px numeric:=(p->>'price')::numeric; fx numeric:=(p->>'fx')::numeric;
 at_time timestamptz:=(p->>'at')::timestamptz; day date:=(at_time at time zone 'America/New_York')::date;
 cash numeric; equity numeric; reserved numeric:=0; q bigint; mark numeric; rec record;
 lot public.paper_auto_lots; cfg public.paper_auto_config; result jsonb;
begin
 if auth.role() is distinct from 'service_role' then raise exception 'server only'; end if;
 select cash_krw into strict cash from public.paper_accounts where user_id=uid for update;
 if exists(select from public.paper_orders where id=oid) then return; end if;
 select * into strict cfg from public.paper_auto_config where user_id=uid for share;
 if side='buy' then
  if not cfg.enabled or at_time<=cfg.changed_at then return; end if;
  if exists(select from public.paper_auto_lots where user_id=uid and symbol=sym and strategy=strat and closed is null) then return; end if;
  equity:=cash;
  for rec in select * from public.paper_positions where user_id=uid loop
   mark:=(p->'marks'->>(rec.region||':'||rec.symbol))::numeric;
   if mark is null or mark<=0 then return; end if;
   equity:=equity+mark*rec.quantity;
  end loop;
  for rec in select * from public.paper_orders where user_id=uid and status='pending' and paper_orders.side='buy' loop
   if rec.limit_price is null then return; end if;
   reserved:=reserved+rec.limit_price*rec.quantity*(case when rec.region='us' then fx else 1 end);
  end loop;
  q:=floor(least(500000,cash-equity*0.30-reserved)/(px*fx));
  if q<1 then return; end if;
 else
  select * into lot from public.paper_auto_lots where id=(p->>'lot')::uuid and user_id=uid and symbol=sym and closed is null for update;
  if not found then return; end if;
  q:=lot.qty;
 end if;
 insert into public.paper_orders(id,user_id,region,symbol,code,name,side,quantity,order_kind,placed_at)
 values(oid,uid,'us',sym,p->>'code',p->>'name',side,q,case when p->>'closing'='true' then 'session_close' else 'market' end,at_time);
 result:=public.paper_fill_order(oid,px,fx,(p->>'fx_day')::date,day,at_time);
 if result->>'status'='filled' then
  update public.paper_orders set message=p->>'reason' where id=oid;
  if side='buy' then
   insert into public.paper_auto_lots(id,user_id,symbol,strategy,lo,hi,entry,qty,bought,target)
   values(oid,uid,sym,strat,(p->>'lo')::numeric,(p->>'hi')::numeric,px,q,day,cfg.target);
  else
   update public.paper_auto_lots set closed=oid where id=lot.id;
  end if;
 end if;
end $$;
revoke all on function public.paper_auto_trade(jsonb) from public,anon,authenticated;
grant execute on function public.paper_auto_trade(jsonb) to service_role;
-- Reserve strategy-owned units against manual sales, including concurrent fills.
create function public.paper_auto_check_units() returns trigger language plpgsql security definer set search_path='' as $$
begin
 if old.region='us' and coalesce((select quantity from public.paper_positions
    where user_id=old.user_id and region='us' and symbol=old.symbol),0) <
    (select coalesce(sum(qty),0) from public.paper_auto_lots
    where user_id=old.user_id and symbol=old.symbol and closed is null) then
    raise exception '자동전략이 관리 중인 수량입니다';
 end if;
 return null;
end $$;
create constraint trigger paper_auto_reserved after update or delete on public.paper_positions
 deferrable initially deferred for each row execute function public.paper_auto_check_units();
commit;
