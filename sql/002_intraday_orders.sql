-- 기존 계좌·주문을 보존하고 지정가·장중 현재가 주문을 추가함.
begin;
alter table public.paper_orders add column if not exists order_kind text not null default 'next_open'
 check(order_kind in ('next_open','limit','market'));
alter table public.paper_orders add column if not exists limit_price numeric(20,6)
 check(limit_price between 0.000001 and 1000000000000);

create or replace function public.paper_trading_version()
returns text language sql stable set search_path='' as $$select 'intraday-v1'::text$$;
revoke all on function public.paper_trading_version() from public,anon;
grant execute on function public.paper_trading_version() to authenticated,service_role;

create or replace function public.paper_place_live_order(
 p_id uuid,p_region text,p_symbol text,p_code text,p_name text,p_side text,p_quantity bigint,
 p_kind text,p_limit_price numeric)
returns jsonb language plpgsql security definer set search_path=''
as $$
declare result public.paper_orders;
begin
 if auth.uid() is null then raise exception '로그인이 필요합니다'; end if;
 if p_kind is null or p_kind not in ('limit','market')
  or (p_kind='limit' and (p_limit_price is null or p_limit_price not between 0.000001 and 1000000000000))
  or (p_kind='market' and p_limit_price is not null) then raise exception '주문 종류와 지정가를 확인하세요'; end if;
 perform public.paper_ensure_account();
 perform 1 from public.paper_accounts where user_id=auth.uid() for update;
 select * into result from public.paper_orders where id=p_id;
 if found then
  if result.user_id<>auth.uid() then raise exception '주문 ID 충돌'; end if;
  if (result.region,result.symbol,result.side,result.quantity,result.order_kind,result.limit_price)
   is distinct from (p_region,p_symbol,p_side,p_quantity,p_kind,p_limit_price) then
   raise exception '재시도 주문 내용이 다릅니다'; end if;
  return to_jsonb(result);
 end if;
 if (select count(*) from public.paper_orders where user_id=auth.uid() and status='pending')>=100 then
  raise exception '대기 주문은 100개까지 가능합니다'; end if;
 insert into public.paper_orders(id,user_id,region,symbol,code,name,side,quantity,order_kind,limit_price)
 values(p_id,auth.uid(),p_region,p_symbol,p_code,p_name,p_side,p_quantity,p_kind,p_limit_price)
 returning * into result;
 return to_jsonb(result);
end $$;
revoke all on function public.paper_place_live_order(uuid,text,text,text,text,text,bigint,text,numeric) from public,anon;
grant execute on function public.paper_place_live_order(uuid,text,text,text,text,text,bigint,text,numeric) to authenticated;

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
 if ord.order_kind='next_open' then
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


commit;
