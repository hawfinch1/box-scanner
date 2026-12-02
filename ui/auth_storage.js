export const REMEMBER_MS = 30 * 24 * 60 * 60 * 1000;

// The official Supabase client owns the access/refresh token lifecycle.
// This adapter limits this browser's remembered session to 30 days.
export class ExpiringStorage {
    constructor(storage, now = () => Date.now()) {
        this.storage = storage;
        this.now = now;
        this.memory = new Map();
        this.restart = new Set();
        this.expired = new Set();
        this.blocked = false;
    }
    read(key) {
        let raw;
        try { raw = this.storage.getItem(key); }
        catch (_) { this.blocked = true; raw = this.memory.get(key); }
        if (this.blocked) raw = this.memory.get(key) ?? raw;
        if (!raw) return null;
        try {
            const record = JSON.parse(raw);
            if (typeof record.value !== 'string' || !Number.isFinite(record.until)
                || record.until <= this.now() || record.until > this.now() + REMEMBER_MS + 1000) {
                this.expired.add(key);
                this.removeItem(key); return null;
            }
            return record;
        } catch (_) { this.removeItem(key); return null; }
    }
    getItem(key) { return this.read(key)?.value ?? null; }
    setItem(key, value) {
        const previous = this.read(key);
        if (this.expired.has(key) && !this.restart.has(key)) return;
        const until = this.restart.has(key) ? this.now() + REMEMBER_MS
            : previous?.until ?? this.now() + REMEMBER_MS;
        this.restart.delete(key);
        this.expired.delete(key);
        const raw = JSON.stringify({value, until});
        this.memory.set(key, raw);
        try { this.storage.setItem(key, raw); }
        catch (_) { this.blocked = true; }
    }
    removeItem(key) {
        this.memory.delete(key);
        try { this.storage.removeItem(key); }
        catch (_) { this.blocked = true; }
    }
    deadline(key) { return this.read(key)?.until ?? null; }
    begin(key) { this.restart.add(key); this.expired.delete(key); }
}
