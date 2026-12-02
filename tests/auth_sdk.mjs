// Official SDK lifecycle checks with an in-process mock transport. No HTTP server or real credentials.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFile} from 'node:fs/promises';
const require=createRequire(new URL('../web_auth/package.json',import.meta.url));
const {GoTrueClient}=require('@supabase/auth-js');
const storageCode=await readFile(new URL('../ui/auth_storage.js',import.meta.url),'utf8');
const {ExpiringStorage}=await import('data:text/javascript;base64,'+Buffer.from(storageCode).toString('base64'));
const values=new Map();
const storage=new ExpiringStorage({getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)});
const user={id:'00000000-0000-0000-0000-000000000001',email:'fixture@example.invalid',aud:'authenticated',created_at:'2026-01-01T00:00:00Z',app_metadata:{},user_metadata:{}};
const enc=x=>Buffer.from(JSON.stringify(x)).toString('base64url');
const jwt=expired=>enc({alg:'HS256',typ:'JWT'})+'.'+enc({sub:user.id,exp:Math.floor(Date.now()/1000)+(expired?-60:3600),aud:'authenticated'})+'.'+enc('synthetic-signature');
let refreshCalls=0;
const transport=async(url)=>{
    if(String(url).includes('/token')) {
        refreshCalls++;
        return new Response(JSON.stringify({access_token:jwt(false),refresh_token:'rotated-synthetic-token',expires_in:3600,token_type:'bearer',user}),{status:200});
    }
    if(String(url).includes('/logout')) return new Response('{}',{status:200});
    return new Response(JSON.stringify(user),{status:200});
};
const clients=[];
function make(persistent=true) {
    const client=new GoTrueClient({url:'https://fixture.example.invalid/auth/v1',headers:{apikey:'synthetic-public-key'},
        storage,storageKey:'fixture-session',persistSession:persistent,autoRefreshToken:false,
        detectSessionInUrl:false,fetch:transport});
    clients.push(client);return client;
}
const first=make();
assert.equal((await first.setSession({access_token:jwt(false),refresh_token:'first-synthetic-token'})).error,null);
const until=storage.deadline('fixture-session');
assert.ok(storage.getItem('fixture-session'));
const reloaded=make();
assert.equal((await reloaded.getSession()).data.session.refresh_token,'first-synthetic-token');
// Recreate a browser with an expired access token. The refresh token is rotated automatically.
const old=JSON.parse(storage.getItem('fixture-session'));
old.access_token=jwt(true);old.expires_at=Math.floor(Date.now()/1000)-60;
storage.setItem('fixture-session',JSON.stringify(old));
const expiredReload=make();
const restored=await expiredReload.getSession();
assert.equal(restored.error,null);
assert.equal(restored.data.session.refresh_token,'rotated-synthetic-token');
assert.equal(refreshCalls,1);
assert.equal(storage.deadline('fixture-session'),until);
await expiredReload.signOut({scope:'local'});
assert.equal(storage.getItem('fixture-session'),null);
assert.equal((await make().getSession()).data.session,null);
const temporary=make(false);
await temporary.setSession({access_token:jwt(false),refresh_token:'temporary-synthetic-token'});
assert.equal((await make(false).getSession()).data.session,null);
for(const client of clients) await client.dispose();
console.log('Official SDK checks passed: remembered reload, expired-token restore/rotation, fixed retention, logout, temporary login.');
