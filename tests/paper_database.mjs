/* Local PostgreSQL-engine checks. Supabase Auth HTTP is checked separately. */
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { pathToFileURL } from "node:url";

const { PGlite } = await import(pathToFileURL(process.env.PGLITE_MODULE).href);
const db = new PGlite();
const a = "10000000-0000-0000-0000-000000000001";
const b = "10000000-0000-0000-0000-000000000002";
await db.exec(`
 create schema auth;
 create role anon;
 create role authenticated;
 create role service_role bypassrls;
 create table auth.users(id uuid primary key,email text);
 create function auth.uid() returns uuid language sql as
 $$select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid$$;
 create function auth.role() returns text language sql as
 $$select current_setting('request.jwt.claim.role',true)$$;
 grant usage on schema auth to anon,authenticated,service_role;
 insert into auth.users values('${a}','a@example.test'),('${b}','b@example.test');
`);
const sql = await fs.readFile(new URL("../sql/paper_trading.sql", import.meta.url), "utf8");
await db.exec(sql);
await db.exec(sql);
const migration = (await fs.readFile(new URL("../sql/002_intraday_orders.sql", import.meta.url), "utf8"))
    .replaceAll("clock_timestamp()", "'2026-11-30T05:00:00Z'::timestamptz");
await db.exec(migration);
await db.exec(migration);

async function role(name, user = "") {
    await db.exec("reset role");
    await db.query("select set_config('request.jwt.claim.sub',$1,false)", [user]);
    await db.query("select set_config('request.jwt.claim.role',$1,false)", [name]);
    await db.exec("set role " + name);
}
async function rpc(name, args = []) {
    const placeholders = args.map((_, i) => "$" + (i + 1)).join(",");
    return (await db.query(`select public.${name}(${placeholders}) as result`, args)).rows[0].result;
}
const oid = "20000000-0000-0000-0000-000000000001";
const oid2 = "20000000-0000-0000-0000-000000000002";
const oid3 = "20000000-0000-0000-0000-000000000003";
const oid4 = "20000000-0000-0000-0000-000000000004";
await role("authenticated", a);
assert.equal(Number((await rpc("paper_ensure_account")).cash_krw), 10000000);
await rpc("paper_ensure_account");
assert.equal((await db.query("select * from public.paper_cash_events")).rows.length, 1);
assert.equal(await rpc("paper_is_admin"), false);
await assert.rejects(db.query("update public.paper_accounts set cash_krw=999999999"), /permission denied/);
await assert.rejects(db.query("insert into public.paper_admins values($1)", [a]), /permission denied/);
await assert.rejects(rpc("paper_fill_order", [oid, 100, 1, "2030-01-01", "2030-01-02", "2030-01-03"]), /permission denied/);
const order = await rpc("paper_place_order", [oid, "kr", "005930", "005930", "Samsung", "buy", 10]);
await rpc("paper_place_order", [oid, "kr", "005930", "005930", "Samsung", "buy", 10]);
assert.equal((await db.query("select * from public.paper_orders")).rows.length, 1);
await role("authenticated", b);
await rpc("paper_ensure_account");
assert.equal((await db.query("select * from public.paper_orders")).rows.length, 0);
assert.equal((await db.query("select * from public.paper_accounts")).rows.length, 1);
await assert.rejects(rpc("paper_place_order", [oid, "kr", "005930", "005930", "Samsung", "buy", 10]), /충돌/);
await role("service_role");
const placed = new Date(order.placed_at);
placed.setDate(placed.getDate() + 3);
const fillDate = placed.toISOString().slice(0, 10);
placed.setDate(placed.getDate() + 1);
const fetched = placed.toISOString();
const fillArgs = [oid, 1000, 1, fillDate, fillDate, fetched];
await rpc("paper_fill_order", fillArgs);
await rpc("paper_fill_order", fillArgs);
assert.equal(Number((await db.query("select cash_krw from public.paper_accounts where user_id=$1", [a])).rows[0].cash_krw), 9990000);
assert.equal(Number((await db.query("select quantity from public.paper_positions where user_id=$1", [a])).rows[0].quantity), 10);
await role("authenticated", a);
await rpc("paper_place_order", [oid2, "kr", "005930", "005930", "Samsung", "sell", 5]);
await rpc("paper_place_order", [oid3, "kr", "005930", "005930", "Samsung", "buy", 1000000]);
await rpc("paper_place_order", [oid4, "kr", "005930", "005930", "Samsung", "sell", 9999]);
await role("service_role");
assert.equal(Number((await rpc("paper_fill_order", [oid2, 1200, 1, fillDate, fillDate, fetched])).realized_pnl), 1000);
assert.equal((await rpc("paper_fill_order", [oid3, 1000, 1, fillDate, fillDate, fetched])).status, "rejected");
assert.equal((await rpc("paper_fill_order", [oid4, 1000, 1, fillDate, fillDate, fetched])).status, "rejected");
await db.exec("reset role");
await db.query("insert into public.paper_admins values($1)", [a]);
await role("authenticated", a);
assert.equal(await rpc("paper_is_admin"), true);
const adjustment = ["30000000-0000-0000-0000-000000000001", b, 5000, "test adjustment"];
await rpc("paper_admin_adjust", adjustment);
await rpc("paper_admin_adjust", adjustment);
assert.equal((await rpc("paper_admin_accounts")).length, 2);
await role("authenticated", b);
const accountB = await rpc("paper_ensure_account");
assert.equal(Number(accountB.cash_krw), 10005000);
assert.equal(Number(accountB.net_capital_krw), 10005000);
await assert.rejects(rpc("paper_admin_accounts"), /관리자 권한/);
await db.query("insert into public.paper_preferences values($1,$2)", [b, { history_count: 500 }]);
await assert.rejects(db.query("insert into public.paper_watchlist values($1,'kr','005930','005930','Samsung')", [a]), /row-level security/);
const cancelled = "20000000-0000-0000-0000-000000000005";
await rpc("paper_place_order", [cancelled, "kr", "005930", "005930", "Samsung", "buy", 1]);
await rpc("paper_cancel_order", [cancelled]);
await role("service_role");
assert.equal((await rpc("paper_fill_order", [cancelled, 1000, 1, fillDate, fillDate, fetched])).status, "cancelled");

// Fixed clock exercises live quote freshness and limit rules reproducibly.
const live = "40000000-0000-0000-0000-000000000001";
await role("authenticated", a);
assert.equal(await rpc("paper_trading_version"), "intraday-v1");
const liveArgs = [live, "kr", "005930", "005930", "Samsung", "buy", 2, "limit", 1000];
await rpc("paper_place_live_order", liveArgs);
await rpc("paper_place_live_order", liveArgs);
await assert.rejects(rpc("paper_place_live_order", [...liveArgs.slice(0,-1),999]), /다릅니다/);
await assert.rejects(rpc("paper_fill_order", [live,1000,1,"2026-11-30","2026-11-30","2026-11-30T05:00:00Z"]),/permission denied/);
await db.exec("reset role");
await db.query("update public.paper_orders set placed_at='2026-11-30T04:59:00Z' where id=$1",[live]);
await role("service_role");
const liveFill=[live,1001,1,"2026-11-30","2026-11-30","2026-11-30T05:00:00Z"];
assert.equal((await rpc("paper_fill_order",liveFill)).status,"pending");
await assert.rejects(rpc("paper_fill_order",[live,999,1,"2026-11-30","2026-11-30","2026-11-30T04:50:00Z"]),/최신/);
await assert.rejects(rpc("paper_fill_order",[live,999,1,"2026-11-30","2026-11-30","2026-11-30T05:01:00Z"]),/최신/);
assert.equal((await rpc("paper_fill_order",[live,999,...liveFill.slice(2)])).status,"filled");
assert.equal(Number((await rpc("paper_fill_order",[live,999,...liveFill.slice(2)])).price),999);
const eventCount=(await db.query("select count(*)::int as n from public.paper_cash_events where order_id=$1",[live])).rows[0].n;
assert.equal(eventCount,1);
const liveSell="40000000-0000-0000-0000-000000000002";
await role("authenticated",a);
await rpc("paper_place_live_order",[liveSell,"kr","005930","005930","Samsung","sell",1,"limit",1200]);
await db.exec("reset role");
await db.query("update public.paper_orders set placed_at='2026-11-30T04:59:00Z' where id=$1",[liveSell]);
await role("service_role");
assert.equal((await rpc("paper_fill_order",[liveSell,1199,...liveFill.slice(2)])).status,"pending");
assert.equal((await rpc("paper_fill_order",[liveSell,1201,...liveFill.slice(2)])).status,"filled");
await db.exec("reset role");
await db.exec(await fs.readFile(new URL("../sql/003_auto_paper.sql", import.meta.url), "utf8"));
const installed = (await db.query("select pg_get_functiondef('public.paper_fill_order(uuid,numeric,numeric,date,date,timestamptz)'::regprocedure) as src")).rows[0].src;
await db.exec(installed.replaceAll("clock_timestamp()", "'2026-11-30T15:00:00Z'::timestamptz"));
await role("authenticated", b);
await rpc("paper_auto_enable",[true,3]);
await db.exec("reset role");
await db.query("update public.paper_auto_config set changed_at='2026-11-29' where user_id=$1",[b]);
await role("service_role");
const auto = {user:b,order:crypto.randomUUID(),symbol:"TEST.O",code:"TEST",name:"Test",strategy:"상단 돌파",
 side:"buy",price:"10",fx:"1000",fx_day:"2026-11-27",at:"2026-11-30T15:00:00Z",lo:8,hi:9,reason:"entry",marks:{}};
await rpc("paper_auto_trade",[auto]);
await rpc("paper_auto_trade",[auto]);
assert.equal(Number((await db.query("select qty from public.paper_auto_lots where id=$1",[auto.order])).rows[0].qty),50);
await rpc("paper_auto_trade",[{...auto,lot:auto.order,order:crypto.randomUUID(),side:"sell",reason:"exit"}]);
assert.equal((await db.query("select id from public.paper_auto_lots where closed is null")).rows.length,0);
await db.exec("reset role");
await db.exec(await fs.readFile(new URL("../sql/004_paper_force_trade.sql", import.meta.url), "utf8"));
const forceDefinition = (await db.query("select pg_get_functiondef('public.paper_force_trade(jsonb)'::regprocedure) as src")).rows[0].src;
await db.exec(forceDefinition.replaceAll("clock_timestamp()", "'2026-11-30T15:00:00Z'::timestamptz"));
await db.query("update public.paper_accounts set cash_krw=2000000 where user_id=$1",[b]);
await db.query("insert into public.paper_positions values($1,'us','BASE.O','BASE','Base',8,8000000)",[b]);
await role("service_role");
const underOldMinimum = {...auto, order:crypto.randomUUID(),marks:{"us:BASE.O":"1000000"}};
await rpc("paper_auto_trade",[underOldMinimum]);
assert.equal(Number((await db.query("select qty from public.paper_auto_lots where id=$1",[underOldMinimum.order])).rows[0].qty),50);
const force = {user:b,id:crypto.randomUUID(),region:"us",symbol:"TEST.O",code:"TEST",name:"Test",
 side:"sell",quantity:50,price:12,fx:1000,fx_date:"2026-11-27",trade_date:"2026-11-30",
 quote_at:"2026-11-30T15:00:00Z"};
await assert.rejects(rpc("paper_force_trade",[{...force,quantity:49}]), /보유 수량이 변경/);
await assert.rejects(rpc("paper_force_trade",[{...force,quote_at:"2026-11-30T14:30:00Z"}]), /최신 정규장/);
assert.equal((await rpc("paper_force_trade",[force])).status,"filled");
assert.equal((await rpc("paper_force_trade",[force])).status,"filled");
assert.equal((await db.query("select closed from public.paper_auto_lots where id=$1",[underOldMinimum.order])).rows[0].closed,force.id);
assert.equal((await db.query("select quantity from public.paper_positions where symbol='TEST.O'")).rows.length,0);
const forceBuy = {...force,id:crypto.randomUUID(),side:"buy",quantity:3};
assert.equal((await rpc("paper_force_trade",[forceBuy])).status,"filled");
assert.equal((await rpc("paper_force_trade",[forceBuy])).status,"filled");
assert.equal(Number((await db.query("select quantity from public.paper_positions where symbol='TEST.O'")).rows[0].quantity),3);
await role("authenticated", b);
await assert.rejects(rpc("paper_force_trade",[forceBuy]),/permission denied/);
await db.exec("reset role");
await db.exec(await fs.readFile(new URL("../sql/005_paper_close_liquidation.sql", import.meta.url), "utf8"));
for (const signature of ["paper_force_trade(jsonb)", "paper_fill_order(uuid,numeric,numeric,date,date,timestamptz)"]) {
  const definition = (await db.query("select pg_get_functiondef($1::regprocedure) as src",[signature])).rows[0].src;
  await db.exec(definition.replaceAll("clock_timestamp()", "'2026-12-14T00:20:00Z'::timestamptz"));
}
const closeSell = {...force,id:crypto.randomUUID(),quantity:3,price:14,at_previous_close:true,
  trade_date:"2026-12-11",quote_at:"2026-12-11T21:00:00Z",fx_date:"2026-12-10"};
await role("authenticated", b);
await assert.rejects(rpc("paper_force_trade",[closeSell]),/permission denied/);
await role("service_role");
await assert.rejects(rpc("paper_force_trade",[{...closeSell,side:"buy"}]), /매도 전용/);
await assert.rejects(rpc("paper_force_trade",[{...closeSell,quantity:2}]), /보유 수량이 변경/);
await assert.rejects(rpc("paper_force_trade",[{...closeSell,trade_date:"2026-12-10"}]), /종가 청산 자료/);
await assert.rejects(rpc("paper_force_trade",[{...closeSell,at_previous_close:false}]), /최신 정규장/);
await db.query("update public.paper_auto_lots set closed=null,qty=3 where id=$1",[underOldMinimum.order]);
const closedAtPreviousClose = await rpc("paper_force_trade",[closeSell]);
assert.equal(closedAtPreviousClose.status,"filled");
assert.equal(closedAtPreviousClose.fill_date,"2026-12-13");
assert.equal(closedAtPreviousClose.order_kind,"previous_close");
assert.equal(Number(closedAtPreviousClose.realized_pnl),6000);
assert.equal((await rpc("paper_force_trade",[closeSell])).id,closeSell.id);
assert.equal((await db.query("select id from public.paper_cash_events where order_id=$1",[closeSell.id])).rows.length,1);
assert.equal((await db.query("select closed from public.paper_auto_lots where id=$1",[underOldMinimum.order])).rows[0].closed,closeSell.id);
assert.equal((await db.query("select quantity from public.paper_positions where symbol='TEST.O'")).rows.length,0);
await db.exec("reset role");
await db.exec(await fs.readFile(new URL("../sql/006_paper_auto_analysis.sql", import.meta.url), "utf8"));
await role("authenticated", b);
for (const target of [1.5,2,3,3.5]) {
  await rpc("paper_auto_enable",[true,target]);
  assert.equal(Number((await db.query("select target from public.paper_auto_config")).rows[0].target),target);
}
await assert.rejects(rpc("paper_auto_enable",[true,1]),/check constraint/);
const history = await rpc("paper_auto_history",[]);
assert.equal(history.filter(row=>row.id===closeSell.id).length,1);
assert.equal(history.find(row=>row.id===closeSell.id).auto_quantity,3);
assert.ok(history.every(row=>row.id!==forceBuy.id));
await role("authenticated", a);
assert.deepEqual(await rpc("paper_auto_history",[]),[]);
await role("anon");
await assert.rejects(rpc("paper_auto_history",[]),/permission denied/);
await db.exec("reset role");
await db.exec(await fs.readFile(new URL("../sql/007_confirmed_rebound.sql", import.meta.url), "utf8"));
await db.query("update public.paper_auto_config set enabled=true,changed_at='2026-12-13' where user_id=$1",[b]);
const rebound = {...auto,order:crypto.randomUUID(),strategy:"하단 반등",confirmed_rebound:true,
  at:"2026-12-14T15:00:00Z",fx_day:"2026-12-11",marks:{"us:BASE.O":"1000000"}};
const fillDef = (await db.query("select pg_get_functiondef('public.paper_fill_order(uuid,numeric,numeric,date,date,timestamptz)'::regprocedure) as src")).rows[0].src;
await db.exec(fillDef.replaceAll("'2026-12-14T00:20:00Z'::timestamptz","'2026-12-14T15:00:00Z'::timestamptz"));
await role("service_role");
await rpc("paper_auto_trade",[rebound]);
const reboundLot = (await db.query("select qty,rebound_half_r from public.paper_auto_lots where id=$1",[rebound.order])).rows[0];
assert.equal(reboundLot.rebound_half_r,false);
const priorCloseExit = {...rebound,order:crypto.randomUUID(),side:"sell",lot:rebound.order,
  at:"2026-12-14T21:00:00Z",previous_close:true,reason:"전략 변경 전 보유분 청산"};
await rpc("paper_auto_trade",[priorCloseExit]);
await rpc("paper_auto_trade",[priorCloseExit]);
assert.equal((await db.query("select closed from public.paper_auto_lots where id=$1",[rebound.order])).rows[0].closed,priorCloseExit.order);
assert.equal((await db.query("select id from public.paper_cash_events where order_id=$1",[priorCloseExit.order])).rows.length,1);
await db.close();
console.log("PostgreSQL checks passed, including private automatic-trade history and profit targets.");
