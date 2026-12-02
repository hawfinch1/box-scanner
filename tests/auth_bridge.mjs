// Exercise the actual component's seed/restore/clear protocol in-process.
// Mock transport only; no real account, external request, or HTTP fixture server.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFile} from 'node:fs/promises';
const require=createRequire(new URL('../web_auth/package.json',import.meta.url));
const {GoTrueClient}=require('@supabase/auth-js');
const map=new Map(),clients=[],timers=[];
const oldInterval=globalThis.setInterval;
globalThis.setInterval=(...args)=>{const id=oldInterval(...args);timers.push(id);return id;};
globalThis.window={localStorage:{getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,v),removeItem:k=>map.delete(k)},addEventListener(){}};
const user={id:'00000000-0000-0000-0000-000000000001',email:'fixture@example.invalid',aud:'authenticated',created_at:'2026-01-01T00:00:00Z',app_metadata:{},user_metadata:{}};
const enc=x=>Buffer.from(JSON.stringify(x)).toString('base64url');
const token=enc({alg:'HS256',typ:'JWT'})+'.'+enc({sub:user.id,exp:Math.floor(Date.now()/1000)+3600,aud:'authenticated'})+'.'+enc('synthetic');
globalThis.FixtureAuthClient=class extends GoTrueClient {
    constructor(options) {super({...options,autoRefreshToken:false,fetch:async()=>new Response(JSON.stringify(user),{status:200})});clients.push(this);}
};
const storageSource=await readFile(new URL('../ui/auth_storage.js',import.meta.url),'utf8');
const storageUrl='data:text/javascript;base64,'+Buffer.from(storageSource).toString('base64');
const source=(await readFile(new URL('../ui/auth_bridge.js',import.meta.url),'utf8'))
    .replace("import {GoTrueClient} from '@supabase/auth-js';",'const GoTrueClient=globalThis.FixtureAuthClient;')
    .replace("'./auth_storage.js'",JSON.stringify(storageUrl));
let generation=0;
const load=async()=> (await import('data:text/javascript;base64,'+Buffer.from(source+'\n// generation '+(++generation)).toString('base64'))).default;
const base={url:'https://fixture.example.invalid',public_key:'synthetic-public',storage_key:'fixture-bridge',connection_id:'first-connection'};
async function eventFrom(render,data) {
    let cleanup;
    const result=await new Promise((resolve,reject)=>{
        const timeout=setTimeout(()=>reject(Error('Bridge response timeout')),3000);
        cleanup=render({data,setStateValue:(_key,event)=>{
            // Python deliberately ignores stale initial events during a pending command.
            if(data.command && event.command_id!==data.command.id) return;
            clearTimeout(timeout);resolve(event);
        }});
    });
    cleanup();return result;
}
try {
    const first=await load();
    const seeded=await eventFrom(first,{...base,command:{id:'seed-one',action:'seed',remember:true,session:{access_token:token,refresh_token:'synthetic-refresh'}}});
    assert.equal(seeded.status,'signed_in');assert.equal(seeded.command_id,'seed-one');assert.equal(seeded.remembered,true);
    assert.ok(map.has('fixture-bridge'));
    const reconnected=await eventFrom(first,{...base,connection_id:'second-server-session'});
    assert.equal(reconnected.status,'signed_in'); // WebSocket replacement without a page reload.
    const freshPage=await load();
    const restored=await eventFrom(freshPage,base);
    assert.equal(restored.status,'signed_in');assert.equal(restored.session.refresh_token,'synthetic-refresh');
    const cleared=await eventFrom(freshPage,{...base,command:{id:'out-one',action:'logout'}});
    assert.equal(cleared.status,'signed_out');assert.equal(cleared.command_id,'out-one');assert.equal(map.has('fixture-bridge'),false);
    const afterLogout=await eventFrom(await load(),base);
    assert.equal(afterLogout.status,'signed_out');
    const temporary=await eventFrom(await load(),{...base,command:{id:'temporary-one',action:'seed',remember:false,session:{access_token:token,refresh_token:'temporary-refresh'}}});
    assert.equal(temporary.status,'signed_in');assert.equal(temporary.remembered,false);
    assert.equal((await eventFrom(await load(),base)).status,'signed_out');
    console.log('Bridge protocol checks passed: command acknowledgement, new-page restore, logout clear, temporary-session reload.');
} finally {
    for(const client of clients) await client.dispose();
    for(const timer of timers) clearInterval(timer);
    globalThis.setInterval=oldInterval;
    delete globalThis.FixtureAuthClient;delete globalThis.window;
}
