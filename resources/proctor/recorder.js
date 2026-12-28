'use strict';

class Recording {
    constructor(problem, recorder) {
        this.problem = problem;
        this.recorder = recorder;
        this.key = 'proctor:' + recorder.room.session + ':' + problem.code;
        const draft = problem.draft || {text: '', version: 0};
        this.state = new ProctorCore.Draft(draft.text, draft.version, problem.language);
        try {
            this.state.restore(localStorage.getItem(this.key));
        } catch {}
        if (!problem.languages.some(lang => lang.id === this.state.language)) this.state.select(problem.language);
        this.session = ace.createEditSession(this.state.text);
        this.doc = this.session.getDocument();
        this.doc.setNewLineMode('unix');
        this.length = this.doc.getValue().length;
        this.session.on('change', delta => this.change(delta));
        this.session.selection.on('changeCursor', () => this.move());
        this.session.selection.on('changeSelection', () => this.move());
        this.save();
    }

    save() {
        clearTimeout(this.storageTimer);
        try {
            if (this.state.dirty) localStorage.setItem(this.key, this.state.serialize());
            else localStorage.removeItem(this.key);
        } catch {}
    }

    changed() {
        clearTimeout(this.storageTimer);
        this.storageTimer = setTimeout(() => this.save(), 300);
        this.recorder.status();
    }

    change(delta) {
        clearTimeout(this.cursorTimer);
        const index = this.doc.positionToIndex(delta.start);
        const op = ProctorCore.deltaToOp(delta, index, this.source || this.recorder.source);
        this.length += op[2].length - op[1];
        this.caret = index + op[2].length;
        this.state.edit(op);
        this.changed();
    }

    move() {
        clearTimeout(this.cursorTimer);
        this.cursorTimer = setTimeout(() => this.recordCursor(), 200);
    }

    recordCursor() {
        const selection = this.session.selection;
        const anchor = this.doc.positionToIndex(selection.getSelectionAnchor());
        const cursor = this.doc.positionToIndex(selection.getCursor());
        if (anchor === cursor && cursor === this.caret) return;
        this.state.cursor(anchor, cursor);
        this.caret = undefined;
        this.changed();
    }

    replace(text, source) {
        this.source = source;
        this.doc.setValue(text);
        this.source = '';
    }

    get tooLong() {
        return this.length > 65536;
    }

    cleanText() {
        const text = this.doc.getValue();
        const clean = text.replace(/[\uD800-\uDFFF]/gu, '\uFFFD');
        if (clean !== text) this.replace(clean, 'r');
        return clean;
    }

    batch(limit) {
        if (!this.state.dirty || this.tooLong) return null;
        this.cleanText();
        const batch = this.state.take(limit);
        if (!batch) return null;
        this.save();
        return {problem: this.problem.code, ...batch};
    }

    answer(result) {
        if ('text' in result) this.state.conflict(result.text, result.version, this.doc.getValue());
        else this.state.acknowledge(result.version);
        this.save();
    }
}

class ProctorRecorder {
    constructor(room, editor, ui) {
        this.room = room;
        this.ui = ui;
        this.queue = Promise.resolve();
        this.source = '';
        this.tracks = room.problems.filter(p => p.languages.length).map(p => new Recording(p, this));
        for (const track of this.tracks) track.problem.track = track;
        editor.commands.on('exec', event => {
            const name = event.command.name;
            this.source = name === 'paste' ? 'p' : ['undo', 'redo'].includes(name) ? 'u' : '';
        });
        editor.commands.on('afterExec', () => { this.source = ''; });
        window.addEventListener('pagehide', () => this.tracks.forEach(track => track.save()));
        window.addEventListener('online', () => this.sync());
        this.interval = setInterval(() => {
            if (!this.heartbeat) this.heartbeat = this.sync().finally(() => { this.heartbeat = null; });
        }, 10000);
        this.status();
    }

    status() {
        const dirty = this.tracks.some(t => t.state.unsaved);
        const long = this.tracks.some(t => t.tooLong);
        this.ui.status(this.stopped || (long ? 'long' : this.offline ? 'offline' : dirty ? 'saving' : 'saved'));
    }

    stop(reason) {
        if (this.stopped) return;
        this.stopped = reason;
        clearInterval(this.interval);
        this.tracks.forEach(track => track.save());
        this.status();
        this.ui.stop(reason);
    }

    enqueue(task) {
        this.queue = this.queue.then(() => this.stopped ? false : task()).catch(() => {
            this.offline = true;
            this.status();
            return false;
        });
        return this.queue;
    }

    async request(url, options) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(url, {redirect: 'manual', signal: controller.signal, ...options});
            if (response.type === 'opaqueredirect' || response.status === 0) return this.stop('reload');
            if (response.status >= 500) throw new Error();
            const data = await response.json();
            if (data.status === 'off') return this.stop('off');
            if (data.disqualified) return this.stop('disqualified');
            if (data.status === 'ended' || ['ended', 'left'].includes(data.error)) return this.stop('ended');
            if (data.error === 'session') return this.stop('session');
            if (data.error === 'csrf') return this.stop('reload');
            return {status: response.status, data};
        } finally {
            clearTimeout(timeout);
        }
    }

    post(url, body, type) {
        return this.request(url, {method: 'POST', body,
            headers: {'X-CSRFToken': this.room.token, 'Content-Type': type}});
    }

    collect() {
        const batches = [];
        let remaining = 2000;
        for (const track of this.tracks) {
            const batch = track.batch(remaining);
            if (!batch) continue;
            batches.push(batch);
            remaining -= batch.ops.length;
            if (!remaining) break;
        }
        return batches;
    }

    accept(batches, response) {
        const {status, data} = response;
        if (status !== 400 && data.status !== 'ok' && data.error !== 'conflict') return this.stop('reload');
        for (const batch of batches) {
            const track = this.tracks.find(t => t.problem.code === batch.problem);
            if (status !== 400) track.answer(data.drafts[batch.problem]);
            else if (!track.state.reject(track.doc.getValue())) return this.stop('reload');
            else track.save();
        }
        if (status === 400 && !batches.length) return this.stop('reload');
        if (data.now) this.ui.clock(data.now, data.end_time);
        if (data.features) {
            window.proctorPresence?.notifications(data);
            this.ui.features(data.features);
        }
        if ('leave_count' in data) this.ui.leaves(data.leave_count);
        this.offline = false;
        this.status();
    }

    async flush() {
        let batches = this.collect();
        do {
            const body = JSON.stringify({now: Date.now(), batches});
            const response = await this.post(this.room.sync_url, body, 'application/json');
            if (!response || this.stopped) return false;
            this.accept(batches, response);
            if (this.stopped) return false;
            batches = this.collect();
        } while (batches.length);
        return true;
    }

    sync() {
        return this.enqueue(() => this.flush());
    }

    async send(problem) {
        const state = problem.track.state;
        if (!await this.flush() || state.dirty) return false;
        const body = new URLSearchParams({source: state.base, language: state.language});
        try {
            const response = await this.post(problem.submit_url, body, 'application/x-www-form-urlencoded');
            return response && response.data;
        } catch {
            this.offline = true;
            this.status();
            return {unknown: true};
        }
    }

    submit(problem) {
        return this.enqueue(async () => {
            const answer = await this.send(problem);
            if (!answer || answer.code !== 'draft') return answer;
            const track = problem.track;
            const state = track.state;
            state.conflict(state.base, state.version, state.base);
            state.edit([0, state.base.length, track.doc.getValue(), 'r']);
            track.save();
            return this.send(problem);
        });
    }
}

window.ProctorRecorder = ProctorRecorder;
