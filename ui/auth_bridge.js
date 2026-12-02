import {GoTrueClient} from '@supabase/auth-js';
import {ExpiringStorage} from './auth_storage.js';

const runtimes = new Map();

function makeRuntime(data) {
    let browserStore;
    try { browserStore = window.localStorage; }
    catch (_) { browserStore = {getItem(){throw Error();},setItem(){throw Error();},removeItem(){throw Error();}}; }
    const store = new ExpiringStorage(browserStore);
    const options = {url: data.url.replace(/\/$/,'') + '/auth/v1', headers: {apikey:data.public_key},
        autoRefreshToken:true, detectSessionInUrl:false};
    const runtime = {store, storageKey:data.storage_key, subscribers:new Set(), last:null,
        client:null, subscription:null, commandId:null, processing:false};
    runtime.publish = (session) => {
        const until = runtime.persistent ? store.deadline(runtime.storageKey) : null;
        const next = {id:crypto.randomUUID(), command_id:runtime.commandId,
            status:session ? 'signed_in' : 'signed_out', remembered:runtime.persistent && !store.blocked,
            until:until, storage_blocked:store.blocked,
            session:session ? {access_token:session.access_token,refresh_token:session.refresh_token,
                expires_at:session.expires_at} : null};
        runtime.last=next;
        if (!runtime.processing) for (const listener of runtime.subscribers) listener(next);
    };
    runtime.switchClient = async (persistent) => {
        if (runtime.client && runtime.persistent===persistent) return;
        runtime.subscription?.unsubscribe();
        if (runtime.client) await runtime.client.dispose();
        runtime.persistent=persistent;
        runtime.client=new GoTrueClient({...options,persistSession:persistent,
            storageKey: persistent ? runtime.storageKey : runtime.storageKey+'-temporary', storage:store});
        runtime.subscription=runtime.client.onAuthStateChange((_event,session)=>runtime.publish(session)).data.subscription;
    };
    runtime.ready=(async()=>{
        await runtime.switchClient(true);
        const {data:sessionData,error}=await runtime.client.getSession();
        if (error) runtime.last={id:crypto.randomUUID(),status:'error',session:null,
            message:'로그인 복원 서버 연결 대기 중입니다. 저장된 로그인 정보는 유지됩니다.'};
        else runtime.publish(sessionData.session);
    })();
    runtime.timer=setInterval(async()=>{
        if (runtime.processing || !runtime.persistent) return;
        if (runtime.last?.status==='error') {
            const {data:result,error}=await runtime.client.getSession();
            if(!error) runtime.publish(result.session);
            return;
        }
        if(!runtime.last?.session) return;
        if (!store.deadline(runtime.storageKey)) {
            // Expire the remembered session even if its access token remains valid.
            await runtime.client.signOut({scope:'local'});
            runtime.publish(null);
        }
    },30000);
    window.addEventListener('storage',async(event)=>{
        if (event.key!==runtime.storageKey || event.newValue!==null || !runtime.persistent || runtime.processing) return;
        await runtime.client.signOut({scope:'local'}); runtime.publish(null);
    });
    return runtime;
}

export default function({data,setStateValue}) {
    if (!data?.url || !data?.public_key) return;
    const identity=data.url+'|'+data.storage_key;
    if (!runtimes.has(identity)) runtimes.set(identity,makeRuntime(data));
    const runtime=runtimes.get(identity);
    const reconnect=runtime.connectionId!==data.connection_id;
    if(reconnect) {runtime.connectionId=data.connection_id;runtime.sentId=null;}
    let disposed=false;
    const send=(event)=>{ if(!disposed && event?.id!==runtime.sentId){runtime.sentId=event?.id;setStateValue('event',event);} };
    runtime.subscribers.add(send);
    const command=data.command;
    (async()=>{
        await runtime.ready;
        if (disposed) return;
        if(reconnect && !command) {
            const {data:result,error}=await runtime.client.getSession();
            if(!error) runtime.publish(result.session);
        }
        if (command && runtime.commandId!==command.id) {
            runtime.processing=true;
            runtime.commandId=command.id;
            try {
                if(command.action==='seed') {
                    // Never send a password or a service/secret key to this component.
                    if(!command.remember) {
                        await runtime.client.signOut({scope:'local'});
                    }
                    await runtime.switchClient(Boolean(command.remember));
                    runtime.store.begin(runtime.storageKey); // Atomic overwrite avoids cross-tab logout races.
                    const {data:result,error}=await runtime.client.setSession(command.session);
                    if(error) throw error;
                    runtime.publish(result.session);
                } else if(command.action==='logout') {
                    try { await runtime.client.signOut({scope:'local'}); }
                    catch(_) { /* Local logout must work even if revocation is temporarily offline. */ }
                    finally { runtime.store.removeItem(runtime.storageKey); runtime.publish(null); }
                }
            } catch(_) {
                // Network/SDK errors must not erase valid remembered credentials.
                runtime.last={id:crypto.randomUUID(),command_id:command.id,status:'error',session:null,
                    message:'로그인 유지 연결을 확인하지 못했습니다. 잠시 후 다시 시도하세요.'};
            } finally { runtime.processing=false; }
        }
        if(!disposed && runtime.last) send(runtime.last);
    })();
    return ()=>{disposed=true;runtime.subscribers.delete(send);};
}
