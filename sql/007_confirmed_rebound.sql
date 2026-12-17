begin;

-- NULL preserves the rules assigned to positions opened before this release.
alter table public.paper_auto_lots add column rebound_half_r boolean;

create or replace function public.paper_auto_trade(p jsonb) returns void language plpgsql security definer set search_path='' as $$
declare
 uid uuid:=(p->>'user')::uuid; oid uuid:=(p->>'order')::uuid;
 sym text:=p->>'symbol'; strat text:=p->>'strategy'; side text:=p->>'side';
 px numeric:=(p->>'price')::numeric; fx numeric:=(p->>'fx')::numeric;
 at_time timestamptz:=(p->>'at')::timestamptz; day date:=(at_time at time zone 'America/New_York')::date;
 previous_close boolean:=coalesce((p->>'previous_close')::boolean,false);
 cash numeric; equity numeric; reserved numeric:=0; q bigint; mark numeric; rec record;
 lot public.paper_auto_lots; cfg public.paper_auto_config; result jsonb;
begin
 if auth.role() is distinct from 'service_role' then raise exception 'server only'; end if;
 if side is null or side not in ('buy','sell') then raise exception 'invalid side'; end if;
 if previous_close and (side<>'sell' or strat is distinct from '하단 반등'
                        or at_time is null or at_time>=clock_timestamp()) then
  raise exception 'invalid previous close liquidation';
 end if;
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
  select * into lot from public.paper_auto_lots where id=(p->>'lot')::uuid and user_id=uid and symbol=sym and strategy=strat and closed is null for update;
  if not found then return; end if;
  q:=lot.qty;
 end if;
 insert into public.paper_orders(id,user_id,region,symbol,code,name,side,quantity,order_kind,placed_at)
 values(oid,uid,'us',sym,p->>'code',p->>'name',side,q,case when previous_close then 'previous_close'
   when p->>'closing'='true' then 'session_close' else 'market' end,
   case when previous_close then clock_timestamp() else at_time end);
 result:=public.paper_fill_order(oid,px,fx,(p->>'fx_day')::date,day,at_time);
 if result->>'status'='filled' then
  update public.paper_orders set message=p->>'reason' where id=oid;
  if side='buy' then
   insert into public.paper_auto_lots(id,user_id,symbol,strategy,lo,hi,entry,qty,bought,target,rebound_half_r)
   values(oid,uid,sym,strat,(p->>'lo')::numeric,(p->>'hi')::numeric,px,q,day,cfg.target,
           case when strat='하단 반등' and p->>'confirmed_rebound'='true' then false end);
  else
   update public.paper_auto_lots set closed=oid where id=lot.id;
  end if;
 end if;
end $$;

commit;
