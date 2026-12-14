begin;

alter table public.paper_orders drop constraint paper_orders_order_kind_check;
alter table public.paper_orders add constraint paper_orders_order_kind_check
 check(order_kind in ('next_open','limit','market','session_close','previous_close'));

-- Keep the source close timestamp and record the actual liquidation date in the ledger.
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
 if ord.order_kind='previous_close' then
  if ord.side<>'sell' or p_quote_at>=ord.placed_at or
     p_trade_date<>(p_quote_at at time zone
       case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date then
   raise exception '정규장 종가 청산 자료를 확인하세요';
  end if;
 elsif ord.order_kind='session_close' then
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
 update public.paper_orders set status='filled',
  fill_date=case when ord.order_kind='previous_close' then (ord.placed_at at time zone
    case when ord.region='kr' then 'Asia/Seoul' else 'America/New_York' end)::date else p_trade_date end,
  price=p_price,fx_rate=p_fx,
  fx_date=p_fx_date,quote_fetched_at=p_quote_at,
  realized_pnl=case when side='sell' then amount-allocated_cost else null end,
  message=case when order_kind='next_open' then '다음 관측 거래일 시가 · 비용 0 가정' else '네이버 정규장 관측 가격 · 비용 0 · 호가/거래량 미반영' end
  where id=p_id returning * into ord;
 insert into public.paper_cash_events(user_id,amount_krw,kind,order_id,reason)
  values(ord.user_id,case when ord.side='buy' then -amount else amount end,ord.side,p_id,'가상 주문 체결');
 return to_jsonb(ord);
end $$;

create or replace function public.paper_force_trade(p jsonb) returns jsonb
language plpgsql security definer set search_path='' as $$
declare
 uid uuid := (p->>'user')::uuid;
 oid uuid := (p->>'id')::uuid;
 sym text := p->>'symbol';
 market text := p->>'region';
 direction text := p->>'side';
 units bigint := (p->>'quantity')::bigint;
 observed timestamptz := (p->>'quote_at')::timestamptz;
 at_close boolean := coalesce((p->>'at_previous_close')::boolean,false);
 kind text := case when at_close then 'previous_close' else 'market' end;
 submitted_at timestamptz := clock_timestamp();
 ord public.paper_orders;
 held public.paper_positions;
 result jsonb;
begin
 if auth.role() is distinct from 'service_role' then raise exception '서버 체결 권한이 필요합니다'; end if;
 if direction is null or direction not in ('buy','sell') then raise exception '잘못된 주문 방향'; end if;
 if at_close and direction<>'sell' then raise exception '정규장 종가 청산은 매도 전용입니다'; end if;
 perform 1 from public.paper_accounts where user_id=uid for update;
 if not found then raise exception '가상계좌를 찾을 수 없습니다'; end if;
 select * into ord from public.paper_orders where id=oid;
 if found then
  if (ord.user_id,ord.region,ord.symbol,ord.side,ord.quantity,ord.order_kind)
      is distinct from (uid,market,sym,direction,units,kind)
      or coalesce(ord.message,'') not in ('가상 강제매수','가상 강제매도 · 전량 청산','가상 강제매도 · 종가 청산','체결 시 가상 현금 부족') then
   raise exception '같은 요청의 주문 내용이 다릅니다';
  end if;
  return to_jsonb(ord);
 end if;
 if direction='sell' then
  select * into held from public.paper_positions
   where user_id=uid and region=market and symbol=sym for update;
  if not found or held.quantity is distinct from units then
   raise exception '보유 수량이 변경됐습니다. 보유 현황을 갱신한 뒤 다시 확인하세요';
  end if;
 end if;
 if at_close then
  if observed is null or observed>=submitted_at then
   raise exception '최근 확정 거래일 종가를 다시 확인하세요';
  end if;
 elsif observed is null or observed not between clock_timestamp()-interval '180 seconds' and clock_timestamp() then
  raise exception '최신 정규장 시세를 다시 확인하세요';
 end if;
 insert into public.paper_orders(id,user_id,region,symbol,code,name,side,quantity,order_kind,placed_at)
 values(oid,uid,market,sym,p->>'code',p->>'name',direction,units,kind,
        case when at_close then submitted_at else observed end);
 result := public.paper_fill_order(oid,(p->>'price')::numeric,(p->>'fx')::numeric,
    (p->>'fx_date')::date,(p->>'trade_date')::date,observed);
 if result->>'status'='filled' then
  if direction='sell' and market='us' then
   update public.paper_auto_lots set closed=oid
   where user_id=uid and symbol=sym and closed is null;
  end if;
  update public.paper_orders
   set message=case when direction='buy' then '가상 강제매수' when at_close then '가상 강제매도 · 종가 청산' else '가상 강제매도 · 전량 청산' end
   where id=oid returning * into ord;
  return to_jsonb(ord);
 end if;
 return result;
end $$;

commit;
