begin;

create or replace function public.paper_auto_trade(p jsonb) returns void language plpgsql security definer set search_path='' as $$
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
  q:=floor(least(500000,cash-equity*0.15-reserved)/(px*fx));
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

-- Use the same cash ledger and fresh quote validation as other fills.
create function public.paper_force_trade(p jsonb) returns jsonb
language plpgsql security definer set search_path='' as $$
declare
 uid uuid := (p->>'user')::uuid;
 oid uuid := (p->>'id')::uuid;
 sym text := p->>'symbol';
 market text := p->>'region';
 direction text := p->>'side';
 units bigint := (p->>'quantity')::bigint;
 observed timestamptz := (p->>'quote_at')::timestamptz;
 ord public.paper_orders;
 held public.paper_positions;
 result jsonb;
begin
 if auth.role() is distinct from 'service_role' then raise exception '서버 체결 권한이 필요합니다'; end if;
 if direction is null or direction not in ('buy','sell') then raise exception '잘못된 주문 방향'; end if;
 perform 1 from public.paper_accounts where user_id=uid for update;
 if not found then raise exception '가상계좌를 찾을 수 없습니다'; end if;
 select * into ord from public.paper_orders where id=oid;
 if found then
  if (ord.user_id,ord.region,ord.symbol,ord.side,ord.quantity)
      is distinct from (uid,market,sym,direction,units)
      or coalesce(ord.message,'') not in ('가상 강제매수','가상 강제매도 · 전량 청산','체결 시 가상 현금 부족') then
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
 if observed is null or observed not between clock_timestamp()-interval '180 seconds' and clock_timestamp() then
  raise exception '최신 정규장 시세를 다시 확인하세요';
 end if;
 insert into public.paper_orders(id,user_id,region,symbol,code,name,side,quantity,order_kind,placed_at)
 values(oid,uid,market,sym,p->>'code',p->>'name',direction,units,'market',observed);
 result := public.paper_fill_order(oid,(p->>'price')::numeric,(p->>'fx')::numeric,
    (p->>'fx_date')::date,(p->>'trade_date')::date,observed);
 if result->>'status'='filled' then
  if direction='sell' and market='us' then
   update public.paper_auto_lots set closed=oid
   where user_id=uid and symbol=sym and closed is null;
  end if;
  update public.paper_orders
   set message=case when direction='buy' then '가상 강제매수' else '가상 강제매도 · 전량 청산' end
   where id=oid returning * into ord;
  return to_jsonb(ord);
 end if;
 return result;
end $$;
revoke all on function public.paper_force_trade(jsonb) from public,anon,authenticated;
grant execute on function public.paper_force_trade(jsonb) to service_role;

commit;
