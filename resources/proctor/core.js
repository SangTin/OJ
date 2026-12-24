'use strict';

function deltaToOp(delta, index, source = '') {
    const text = delta.lines.join('\n');
    return delta.action === 'insert' ? [index, 0, text, source] : [index, text.length, '', source];
}

function applyOps(text, ops) {
    for (const [, pos, count, value] of ops) {
        const end = pos === 'c' ? Math.max(count, value) : pos + count;
        if (end > text.length || count < 0 || (pos === 'c' ? value < 0 : pos < 0)) throw new RangeError();
        if (pos !== 'c') text = text.slice(0, pos) + value + text.slice(end);
    }
    return text;
}

function cutBatch(pending, limit) {
    const started_at = pending.length ? Math.floor(pending[0][0]) : 0;
    let elapsed = 0;
    const ops = pending.slice(0, limit).map(([at, ...op]) => {
        elapsed = Math.max(elapsed, Math.floor(at - started_at));
        return [elapsed, ...op];
    });
    return {started_at, ops, rest: pending.slice(limit)};
}

class Draft {
    constructor(base = '', version = 0, language = null) {
        this.base = base;
        this.version = version;
        this.language = language;
        this.languageChanged = false;
        this.inflight = null;
        this.pending = [];
        this.rejected = false;
    }

    edit(op, at = Date.now()) {
        this.pending.push([at, ...op]);
    }

    cursor(anchor, cursor, at = Date.now()) {
        this.pending.push([at, 'c', anchor, cursor]);
    }

    select(language) {
        this.language = language;
        this.languageChanged = true;
    }

    get dirty() {
        return !!(this.inflight || this.pending.length || this.languageChanged);
    }

    get unsaved() {
        const ops = (this.inflight ? this.inflight.ops : []).concat(this.pending);
        return this.languageChanged || ops.some(op => op[1] !== 'c');
    }

    get text() {
        return applyOps(this.inflight ? applyOps(this.base, this.inflight.ops) : this.base, this.pending);
    }

    take(limit = 2000, now = Date.now()) {
        if (this.inflight) return this.inflight.ops.length <= limit ? this.inflight : null;
        if (!this.dirty || !limit) return null;
        const {started_at, ops, rest} = cutBatch(this.pending, Math.min(limit, 2000));
        const length = applyOps(this.base, ops).length;
        this.inflight = {version: this.version, language: this.language, length, ops,
            started_at: ops.length ? started_at : now};
        this.pending = rest;
        this.languageChanged = false;
        return this.inflight;
    }

    acknowledge(version) {
        this.base = applyOps(this.base, this.inflight.ops);
        this.version = version;
        this.inflight = null;
        this.rejected = false;
    }

    conflict(base, version, text = this.text) {
        this.base = base;
        this.version = version;
        this.inflight = null;
        this.pending = [];
        this.rejected = false;
        this.languageChanged = true;
        if (text !== base) this.edit([0, base.length, text, 'r']);
    }

    reject(text = this.text) {
        if (this.rejected) return false;
        this.conflict(this.base, this.version, text);
        this.rejected = true;
        return true;
    }

    serialize() {
        return JSON.stringify(this);
    }

    restore(serialized) {
        if (!serialized) return;
        try {
            const saved = JSON.parse(serialized);
            const same = saved.version === this.version && saved.base === this.base;
            const sent = saved.inflight;
            if (!same && !(sent && sent.ops.length && sent.version + 1 === this.version &&
                applyOps(saved.base, sent.ops) === this.base)) return;
            const inflight = same ? sent : null;
            applyOps(inflight ? applyOps(this.base, inflight.ops) : this.base, saved.pending);
            this.inflight = inflight;
            this.pending = saved.pending;
            this.language = saved.language;
            this.languageChanged = saved.languageChanged;
            this.rejected = same && saved.rejected;
        } catch {
            // Invalid local data must never displace the server draft.
        }
    }
}

function classifyReturn(last, now, {tab, page, loadedAt}) {
    if (!last) return null;
    if (loadedAt != null && loadedAt <= last.t + 2000) return last.page === page ? null : 'switch';
    const gap = Math.max(0, now - last.t);
    if (gap >= 2000) return 'leave';
    if (tab !== last.tab) return 'switch';
    return gap < 300 ? null : 'glance';
}

function idleState(now, last, idleMs = 180000, graceMs = 60000) {
    const elapsed = now - last;
    return elapsed >= idleMs + graceMs ? 'idle' : elapsed >= idleMs ? 'asking' : 'active';
}

// The browser may keep part of the height for itself (info bar, camera notch), so only the width must match closely.
function judgeFullscreen(before, after) {
    const area = s => s.vw * s.vh * s.dpr ** 2;
    const fills = (s, height) => [[s.vw, s.vh], [s.outerW, s.outerH]].some(([w, h]) =>
        Math.abs(w / s.screenW - 1) <= 0.02 && h / s.screenH >= height && h / s.screenH <= 1.02);
    const grew = area(after) > area(before) * 1.01;
    if (after.fsElement && grew && fills(after, 0.9)) return 'real';
    if (!before.fsElement && !grew && fills(before, 0.98)) return 'f11';
    return after.fsElement ? 'fake' : 'refused';
}

function sizeChanged(baseline, current) {
    return ['vw', 'vh'].some(key => {
        const size = baseline[key] * baseline.dpr;
        return Math.abs(current[key] * current.dpr - size) > size * 0.02;
    });
}

class FrameWatch {
    missed = 0;
    reported = false;

    frame() {
        this.seen = true;
        this.reported = false;
    }

    tick(now, visible) {
        const late = now - this.last >= 1500;
        this.last = now;
        this.missed = late || this.seen || !visible ? 0 : this.missed + 1;
        this.seen = false;
        if (this.reported || this.missed < 3) return false;
        this.reported = true;
        return true;
    }
}

globalThis.ProctorCore = {deltaToOp, applyOps, cutBatch, Draft, classifyReturn, idleState, judgeFullscreen,
    sizeChanged, FrameWatch};
