begin;

alter table public.paper_auto_config drop constraint paper_auto_config_target_check;
alter table public.paper_auto_config add constraint paper_auto_config_target_check
 check(target in (1.5,2,3,3.5));

alter table public.paper_auto_status add column rules_version text;

create index paper_auto_lots_user_closed_idx
 on public.paper_auto_lots(user_id,closed) where closed is not null;

-- One snapshot, with one row per actual fill even when a liquidation closes several lots.
create function public.paper_auto_history() returns jsonb
language sql stable security invoker set search_path='' as $$
 with related as (
  select id as order_id, strategy, qty from public.paper_auto_lots where user_id=auth.uid()
  union all
  select closed, strategy, qty from public.paper_auto_lots where user_id=auth.uid() and closed is not null
 ), links as (
  select order_id, array_agg(distinct strategy order by strategy) strategies, sum(qty) auto_quantity
  from related group by order_id
 )
 select coalesce(jsonb_agg(jsonb_build_object(
   'id', o.id, 'symbol', o.symbol, 'code', o.code, 'name', o.name, 'side', o.side,
   'quantity', o.quantity, 'auto_quantity', links.auto_quantity, 'strategies', links.strategies,
   'fill_date', o.fill_date, 'price', o.price, 'fx_rate', o.fx_rate, 'fx_date', o.fx_date,
   'observed_at', o.quote_fetched_at, 'placed_at', o.placed_at,
   'realized_pnl', o.realized_pnl, 'reason', o.message
  ) order by o.placed_at desc, o.id desc), '[]'::jsonb)
 from links join public.paper_orders o on o.id=links.order_id
 where o.user_id=auth.uid() and o.status='filled';
$$;
revoke all on function public.paper_auto_history() from public,anon;
grant execute on function public.paper_auto_history() to authenticated;

commit;
