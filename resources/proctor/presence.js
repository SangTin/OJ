'use strict';

class ProctorStorage {
    constructor(name, prefix) {
        this.prefix = prefix;
        this.memory = new Map();
        try {
            this.storage = window[name];
        } catch {}
    }

    get(key) {
        try {
            if (this.storage) return JSON.parse(this.storage.getItem(this.prefix + key));
        } catch {}
        return this.memory.get(key) || null;
    }

    set(key, value) {
        if (value == null) this.memory.delete(key);
        else this.memory.set(key, value);
        if (!this.storage) return;
        try {
            if (value == null) this.storage.removeItem(this.prefix + key);
            else this.storage.setItem(this.prefix + key, JSON.stringify(value));
        } catch {
            this.storage = null;
        }
    }

    events() {
        let keys = [...this.memory.keys()];
        try {
            if (this.storage) keys = Object.keys(this.storage).filter(k => k.startsWith(this.prefix))
                .map(k => k.slice(this.prefix.length));
        } catch {}
        return keys.filter(k => k.startsWith('event:')).map(k => this.get(k)).filter(Boolean).slice(0, 100);
    }
}

function proctorId() {
    return crypto.randomUUID?.() || Array.from({length: 32}, () => Math.floor(Math.random() * 16).toString(16)).join('');
}

class ProctorPresence {
    constructor(config) {
        this.started = Date.now();
        this.config = config;
        this.notifications(config);
        this.page = config.page;
        const prefix = 'proctor:' + config.session + ':';
        this.local = new ProctorStorage('localStorage', prefix);
        this.session = new ProctorStorage('sessionStorage', prefix);
        this.tab = this.session.get('tab') || proctorId();
        this.session.set('tab', null);
        this.controller = new AbortController();
        const options = {signal: this.controller.signal};
        document.addEventListener('visibilitychange', () => this.check(), options);
        window.addEventListener('pageshow', event => {
            if (event.persisted) this.session.set('tab', null);
            this.check();
        }, options);
        for (const type of ['focus', 'blur']) window.addEventListener(type, () => this.check(), options);
        window.addEventListener('pagehide', () => this.hide(), options);
        window.addEventListener('online', () => this.send(), options);
        this.poll = setInterval(() => this.check(), 1000);
        this.pulse = setInterval(() => {
            if (this.active && (!this.quiet || this.local.events().length)) this.send('active');
        }, 15000);
        this.check();
    }

    notifications(data) {
        const quiet = data.features?.quiet_notifications;
        try {
            if (quiet) localStorage.setItem('proctor_quiet_until', data.end_time);
            else localStorage.removeItem('proctor_quiet_until');
        } catch {}
        if ('unread' in data) window.notificationConfig?.syncUnread?.(data.unread, quiet);
    }

    get active() {
        return !this.stopped && !document.hidden && document.hasFocus();
    }

    check() {
        const now = Date.now();
        const active = this.active;
        if (!active && this.here) this.depart(now);
        else if (active && (!this.here || this.local.get('last')?.tab !== this.tab)) this.arrive(now);
        else if (active) this.mark(now);
        this.here = active;
    }

    mark(t) {
        this.marked = t;
        this.local.set('last', {t, tab: this.tab, page: this.page});
    }

    hide() {
        this.session.set('tab', this.tab);
        if (this.here && this.local.get('last')?.tab === this.tab) this.mark(Date.now());
        this.here = false;
    }

    depart(at) {
        const last = this.local.get('last');
        if (last && last.tab !== this.tab && last.t >= this.marked) return;
        const via = document.hidden ? 'hidden' : 'blur';
        const record = {t: at, tab: this.tab, page: this.page, via};
        this.local.set('last', record);
        clearTimeout(this.delay);
        this.delay = setTimeout(() => {
            if (this.active || JSON.stringify(this.local.get('last')) !== JSON.stringify(record)) return;
            const id = proctorId();
            this.local.set('last', {...record, id});
            this.queue({id, kind: 'leave', at, from: this.page, data: {via}, problem: this.problem});
            this.send('away', at);
        }, 300);
        this.listener?.left(at);
    }

    arrive(now) {
        clearTimeout(this.delay);
        const last = this.local.get('last');
        const loadedAt = !this.arrived && now - this.started <= 1000 ? performance.timeOrigin : undefined;
        this.arrived = true;
        let kind = ProctorCore.classifyReturn(last, now, {tab: this.tab, page: this.page, loadedAt});
        if (last?.id && !kind) kind = last.tab === this.tab ? 'glance' : 'switch';
        if (kind) {
            this.queue({id: last.id || proctorId(), kind, at: last.t, end: Math.max(now, last.t),
                from: last.page, to: this.page, data: last.via ? {via: last.via} : {}, problem: this.problem});
        }
        this.mark(now);
        this.send('active', now);
        this.listener?.returned(kind, last);
    }

    queue(event) {
        this.local.set('event:' + event.id, event);
    }

    record(kind, {at = Date.now(), end, data = {}, problem, id = proctorId()} = {}) {
        if (this.stopped) return;
        if (JSON.stringify(data).length > 500) data = {};
        this.queue({id, kind, at, end: end == null ? undefined : Math.max(at, end), data, problem});
        this.send();
        return id;
    }

    acknowledge(events) {
        for (const event of events) {
            const key = 'event:' + event.id;
            if (JSON.stringify(this.local.get(key)) === JSON.stringify(event)) this.local.set(key, null);
        }
    }

    async flush() {
        while (this.local.events().length) {
            if (!await this.send()) return false;
        }
        return !this.stopped;
    }

    async send(value, at = Date.now()) {
        if (this.stopped) return;
        const events = this.local.events();
        const page = this.problem ? this.page + ':' + this.problem : this.page;
        const state = value && {value, at, page};
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(this.config.sync_url, {
                method: 'POST', credentials: 'same-origin', redirect: 'manual', keepalive: value === 'away',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': this.config.token},
                signal: controller.signal, body: JSON.stringify({now: Date.now(), events, state}),
            });
            if (response.type === 'opaqueredirect' || response.status === 0) return this.stop('reload');
            if (response.status === 400) this.acknowledge(events);
            if (response.status >= 500) return;
            const data = await response.json();
            this.answer(data, events);
            return data.status === 'ok';
        } catch {
            // The next heartbeat retries unacknowledged events.
        } finally {
            clearTimeout(timeout);
        }
    }

    answer(data, events) {
        if (['ok', 'ended'].includes(data.status) || data.error === 'conflict') this.acknowledge(events);
        if (this.stopped) return;
        if (['off', 'ended'].includes(data.status)) return this.stop(data.status);
        if (data.error === 'session') return this.stop('session');
        if (data.error === 'left') return this.stop(data.disqualified ? 'disqualified' : 'ended');
        if (data.error === 'csrf') return this.stop('reload');
        if (data.features) {
            this.notifications(data);
            this.config.features = data.features;
            this.listener?.apply(data.features);
        }
        if ('leave_count' in data) {
            this.leaveCount = data.leave_count;
            this.listener?.leaves(data.leave_count);
        }
    }

    stop(reason) {
        if (this.stopped || this.stopping) return;
        this.stopping = true;
        if (['off', 'ended', 'disqualified'].includes(reason)) this.notifications({});
        this.listener?.stop(reason);
        this.stopped = reason || true;
        this.controller.abort();
        clearTimeout(this.delay);
        clearInterval(this.poll);
        clearInterval(this.pulse);
    }
}

window.proctorPresence = new ProctorPresence(JSON.parse(document.getElementById('proctor-presence').textContent));
