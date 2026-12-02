import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const source=await readFile(new URL('../ui/auth_storage.js',import.meta.url),'utf8');
const {ExpiringStorage,REMEMBER_MS}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
let now=100000;
const values=new Map();
const native={getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
const store=new ExpiringStorage(native,()=>now);
store.setItem('auth','first-refresh');
assert.equal(store.getItem('auth'),'first-refresh');
const deadline=store.deadline('auth');
now+=1000;
store.setItem('auth','rotated-refresh');
assert.equal(store.deadline('auth'),deadline); // Refresh does not silently extend 30-day retention.
assert.equal(new ExpiringStorage(native,()=>now).getItem('auth'),'rotated-refresh'); // Reload.
now=deadline+1;
assert.equal(store.getItem('auth'),null);
assert.equal(values.has('auth'),false);
store.setItem('auth','late-refresh');assert.equal(store.getItem('auth'),null);
store.begin('auth');
store.setItem('auth','new-login');
now+=1000;store.begin('auth');store.setItem('auth','another-login');
assert.equal(store.deadline('auth'),now+REMEMBER_MS);
store.removeItem('auth');assert.equal(store.getItem('auth'),null);
values.set('auth','corrupted');assert.equal(store.getItem('auth'),null);
const blocked=new ExpiringStorage({getItem(){return null;},setItem(){throw Error('blocked');},removeItem(){}},()=>now);
blocked.setItem('auth','temporary');assert.equal(blocked.getItem('auth'),'temporary');assert.equal(blocked.blocked,true);
console.log('Storage checks passed: refresh/reload, fixed 30-day expiry, new login, logout, corruption, blocked persistence.');
