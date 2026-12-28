'use strict';

class GuardPart {
    constructor(guard) {
        this.guard = guard;
        this.room = guard.room;
        this.presence = guard.presence;
    }

    set(enabled) {
        if (!!this.controller === !!enabled) return;
        if (enabled) {
            this.controller = new AbortController();
            this.on();
        } else {
            this.controller.abort();
            this.controller = null;
            this.off();
        }
    }

    listen(target, type, callback, passive = false) {
        target.addEventListener(type, callback, {capture: true, passive, signal: this.controller.signal});
    }
}

class ExamClipboard extends GuardPart {
    on() {
        this.listen(window, 'copy', e => this.copy(e));
        this.listen(window, 'cut', e => this.copy(e));
        this.listen(window, 'paste', e => this.paste(e));
        if (!this.room) return;
        this.listen(window, 'dragstart', e => e.preventDefault());
        this.listen(window, 'contextmenu', e => e.preventDefault());
    }

    off() {
        this.room?.warn('');
    }

    block(event) {
        event.preventDefault();
        event.stopImmediatePropagation();
    }

    editor(target) {
        return target.closest?.('.ace_editor')?.env?.editor;
    }

    replace(field, text) {
        if (field.readOnly || field.disabled || field.selectionStart == null) return;
        field.setRangeText(text, field.selectionStart, field.selectionEnd, 'end');
        field.dispatchEvent(new Event('input', {bubbles: true}));
    }

    copy(event) {
        const field = event.target;
        if (!event.clipboardData || field.type === 'password') return;
        const editor = this.editor(field);
        const text = editor ? editor.getCopyText() : field.selectionStart != null ?
            field.value.slice(field.selectionStart, field.selectionEnd) :
            this.room?.statements?.selection() || window.getSelection().toString();
        if (!text) {
            // Some browsers do not tell the page what is selected inside a protected problem.
            if (this.room?.statements && field.closest?.('#exam-statements')) this.block(event);
            return;
        }
        const marker = 'OJ-' + proctorId().replaceAll('-', '').slice(0, 12);
        event.clipboardData.setData('text/plain', marker);
        this.block(event);
        this.presence.session.set('clipboard', {marker, text});
        if (event.type === 'copy') editor?.onCopy();
        else if (!editor) this.replace(field, '');
        else if (!editor.getReadOnly()) editor.onCut();
    }

    paste(event) {
        const field = event.target;
        if (field.type === 'password') return;
        const text = event.clipboardData?.getData('text/plain').replace(/\r\n/g, '\n') || '';
        if (/^OJ-[0-9a-f]{12}$/i.test(text)) {
            this.block(event);
            const kept = this.presence.session.get('clipboard');
            if (kept?.marker !== text) return;
            const editor = this.editor(field);
            if (!editor) this.replace(field, kept.text);
            else if (!editor.getReadOnly()) editor.onPaste(kept.text);
            return;
        }
        if (!this.room || (text && text.length <= 8)) return;
        this.block(event);
        this.presence.record('paste_blocked', {data: {length: text.length}, problem: this.presence.problem});
        this.room.warn(this.room.messages.paste);
    }
}

class ExamShortcuts extends GuardPart {
    on() {
        this.listen(window, 'keydown', e => this.key(e));
        this.lock();
    }

    off() {
        this.lock();
    }

    key(event) {
        const key = event.key.toLowerCase();
        const command = event.ctrlKey || event.metaKey;
        if (['f5', 'f12'].includes(key) || (command && ['s', 'o', 'p', 'u', 'r'].includes(key)) ||
            (command && event.shiftKey && ['i', 'j', 'c'].includes(key)) ||
            (event.metaKey && event.altKey && ['KeyI', 'KeyJ', 'KeyC', 'KeyU'].includes(event.code)) ||
            (event.altKey && ['arrowleft', 'arrowright'].includes(key))) event.preventDefault();
    }

    lock() {
        const enabled = !!(this.controller && this.guard.parts.fullscreen.baseline);
        if (enabled === !!this.locked) return;
        this.locked = enabled;
        if (!enabled) return navigator.keyboard?.unlock?.();
        const keys = ['Escape', 'KeyW', 'KeyT', 'KeyN', 'Tab', 'MetaLeft', 'MetaRight', 'F11'];
        navigator.keyboard?.lock?.(keys).catch(() => {});
    }
}

// Browsers resize the page some time after they report the change, so wait until the size is steady and accepted.
function fullscreenTransition(meter, action, accept = () => true) {
    return new Promise(resolve => {
        let frame, previous, count = 0;
        const finish = () => {
            clearTimeout(timer);
            cancelAnimationFrame(frame);
            document.removeEventListener('fullscreenchange', change);
            resolve();
        };
        const check = () => {
            const sample = meter.sample();
            const size = JSON.stringify(sample);
            count = size === previous ? count + 1 : 1;
            previous = size;
            if (count >= 3 && accept(sample)) return finish();
            frame = requestAnimationFrame(check);
        };
        const change = () => {
            frame = requestAnimationFrame(check);
        };
        const timer = setTimeout(finish, 2000);
        meter.cancel = finish;
        document.addEventListener('fullscreenchange', change, {once: true});
        Promise.resolve().then(action).catch(finish);
    });
}

class ExamFullscreen extends GuardPart {
    on() {
        this.button = document.getElementById('exam-enter');
        this.listen(this.button, 'click', () => this.enter());
        this.listen(document, 'fullscreenchange', () => this.change());
        this.gate('required');
    }

    off() {
        this.cancel?.();
        clearTimeout(this.timer);
        this.pending = null;
        this.release();
        this.room.panes(false);
    }

    release() {
        this.baseline = null;
        this.guard.parts.extension_check.signs?.delete('size');
        this.guard.parts.block_shortcuts.lock();
    }

    gate(reason) {
        const messages = this.room.messages;
        this.button.disabled = false;
        this.button.textContent = this.entered ? messages.resume : messages.start;
        document.getElementById('exam-reason').textContent = messages[reason];
        this.room.panes(true);
    }

    sample() {
        const rect = document.getElementById('exam-meter').getBoundingClientRect();
        let cssFullscreen = false;
        try {
            cssFullscreen = document.documentElement.matches(':fullscreen');
        } catch {}
        return {vw: rect.width, vh: rect.height, dpr: devicePixelRatio, outerW: outerWidth, outerH: outerHeight,
            screenW: screen.width, screenH: screen.height, fsElement: !!document.fullscreenElement,
            cssFullscreen};
    }

    async enter() {
        const {signal} = this.controller;
        this.button.disabled = true;
        const exiting = !!document.fullscreenElement;
        if (exiting) {
            const inside = this.sample().vh;
            await fullscreenTransition(this, () => document.exitFullscreen(), size => size.vh < inside);
        }
        if (signal.aborted) return;
        const before = this.sample();
        await fullscreenTransition(this, () => document.documentElement.requestFullscreen(),
            size => ProctorCore.judgeFullscreen(before, size) === 'real');
        if (signal.aborted) return;
        const after = this.sample();
        const verdict = ProctorCore.judgeFullscreen(before, after);
        if (verdict === 'f11') return this.gate('f11');
        if (verdict !== 'real') return this.gate(exiting && verdict === 'refused' ? 'again' : 'blocked');
        this.entered = true;
        this.baseline = after;
        this.guard.parts.block_shortcuts.lock();
        this.room.panes(false);
        if (!this.room.review) this.room.editor.focus();
    }

    change(at = Date.now()) {
        if (document.fullscreenElement || !this.baseline) return;
        this.baseline = null;
        this.guard.parts.block_shortcuts.lock();
        this.gate('required');
        this.pending = at;
        this.timer = setTimeout(() => {
            if (this.presence.active) this.settle(true);
        }, 500);
    }

    settle(exited) {
        clearTimeout(this.timer);
        if (this.pending && exited) this.presence.record('fullscreen_exit', {at: this.pending});
        this.pending = null;
    }

    // A hidden page only hears about the exit once it is shown again. Opening another page of the site is not an exit.
    returned(last) {
        this.change(last?.t);
        this.settle(last?.tab === this.presence.tab);
    }
}

class ExamIdle extends GuardPart {
    on() {
        this.last = Date.now();
        const input = event => {
            if (event.isTrusted) this.reset(Date.now());
        };
        for (const type of ['keydown', 'pointermove', 'pointerdown', 'wheel', 'touchmove']) {
            this.listen(window, type, input, true);
        }
        this.timer = setInterval(() => this.tick(), 1000);
    }

    tick() {
        if (!this.presence.active || this.id) return;
        const state = ProctorCore.idleState(Date.now(), this.last);
        if (state !== 'active') this.room.question(true);
        if (state === 'idle') this.id = this.presence.record('idle', {at: this.last});
    }

    reset(end) {
        if (this.id) this.presence.record('idle', {id: this.id, at: this.last, end});
        this.id = null;
        this.last = end;
        if (this.room.asking) this.room.question(false);
    }

    off() {
        clearInterval(this.timer);
        this.reset(Date.now());
    }
}

class ExamSignals extends GuardPart {
    tags = new Set();

    on() {
        this.watch = new ProctorCore.FrameWatch();
        this.signs = new Set();
        this.observe();
        this.check();
        this.timer = setInterval(() => this.check(), 15000);
        this.listen(window, 'resize', () => {
            clearTimeout(this.resize);
            this.resize = setTimeout(() => this.size(), 300);
        });
        this.frame();
        this.tick = setInterval(() => {
            if (this.watch.tick(performance.now(), !document.hidden)) this.report('frames');
        }, 1000);
    }

    off() {
        this.observer.disconnect();
        clearInterval(this.timer);
        clearInterval(this.tick);
        clearTimeout(this.resize);
        cancelAnimationFrame(this.animation);
    }

    frame() {
        this.animation = requestAnimationFrame(() => {
            this.watch.frame();
            this.frame();
        });
    }

    report(type, detail) {
        this.presence.record('signal_mismatch', {data: {type, detail}});
    }

    sign(type, value, detail) {
        if (!value) return this.signs.delete(type);
        if (!this.signs.has(type)) this.report(type, detail);
        this.signs.add(type);
    }

    check() {
        const native = fn => typeof fn === 'function' && Function.prototype.toString.call(fn).includes('[native code]');
        const names = ['hidden', 'visibilityState', 'hasFocus'].filter(key => {
            const fn = key === 'hasFocus' ? document.hasFocus : Object.getOwnPropertyDescriptor(Document.prototype, key)?.get;
            return Object.hasOwn(document, key) || !native(fn);
        });
        const request = document.documentElement.requestFullscreen;
        if (request && !native(request)) names.push('requestFullscreen');
        this.sign('override', names.length, names.join(', '));
        this.size();
    }

    size() {
        const fullscreen = this.guard.parts.fullscreen;
        const base = fullscreen.baseline;
        if (!base) return this.sign('size', false);
        if (document.hidden || !document.fullscreenElement) return;
        const now = fullscreen.sample();
        if (base.screenW !== now.screenW || base.screenH !== now.screenH) fullscreen.baseline = now;
        this.sign('size', ProctorCore.sizeChanged(fullscreen.baseline, now));
    }

    observe() {
        this.observer = new MutationObserver(records => {
            for (const record of records) record.addedNodes.forEach(node => this.inspect(node));
        });
        for (const parent of [document.documentElement, document.body]) {
            this.observer.observe(parent, {childList: true});
            for (const node of parent.children) if (node.tagName.includes('-')) this.inspect(node);
        }
    }

    inspect(node) {
        if (node.nodeType !== 1 || (!node.isConnected && node.style?.display === 'none')) return;
        const tag = node.tagName.toLowerCase().slice(0, 60);
        if (this.tags.has(tag) || /^(script|style|link|meta|noscript)$|^mjx-/.test(tag)) return;
        const site = /^(ace_|select2|mjx|MathJax|MJX|qtip|tipsy|featherlight)/;
        if ([node.id, ...node.classList].some(name => site.test(name))) return;
        this.tags.add(tag);
        this.report('element', tag);
    }
}

// Makes casual screenshots and developer tools harder to use. It cannot stop a phone or a screen recorder.
class ExamShield extends GuardPart {
    on() {
        this.mac = /Mac/.test(navigator.platform);
        for (const type of ['focus', 'blur', 'keydown', 'keyup', 'pointermove']) {
            this.listen(window, type, event => this.update(event), true);
        }
        this.listen(document, 'visibilitychange', () => this.update());
        this.listen(window, 'keyup', event => {
            if (event.key === 'PrintScreen') this.captured();
        });
        this.update();
        this.watch();
    }

    off() {
        this.worker?.terminate();
        clearInterval(this.timer);
        this.tools(false);
        this.blur(false);
    }

    // Screenshot shortcuts start with the Windows key, or with Command and Shift on a Mac.
    update(event) {
        const command = event?.metaKey || (event?.type === 'keydown' && event.key === 'Meta');
        this.blur(!document.hasFocus() || !!(command && (!this.mac || event.shiftKey)));
    }

    blur(value) {
        document.getElementById('exam-statements').classList.toggle('blurred', value);
    }

    captured() {
        navigator.clipboard?.writeText(' ').catch(() => {});
        this.presence.record('signal_mismatch', {data: {type: 'screenshot'}});
    }

    watch() {
        let waiting = 0;
        this.worker = new Worker(this.room.room.devtools_url);
        this.worker.onmessage = () => {
            waiting = 0;
            this.tools(false);
            clearInterval(this.timer);
            this.timer = setInterval(() => {
                if (document.hidden) return;
                if (!waiting) this.worker.postMessage('');
                if (++waiting === 4) this.tools(true);
            }, 1000);
        };
    }

    tools(open) {
        if (open === !!this.opened) return;
        this.opened = open;
        this.room.statements?.hold(open ? this.room.messages.devtools : '');
        if (open) this.presence.record('signal_mismatch', {data: {type: 'devtools'}});
    }
}

class ProctorGuard {
    constructor(presence, room = null) {
        this.presence = presence;
        this.room = room;
        this.parts = {lock_clipboard: new ExamClipboard(this)};
        if (room) Object.assign(this.parts, {
            fullscreen: new ExamFullscreen(this), block_shortcuts: new ExamShortcuts(this),
            idle_check: new ExamIdle(this), extension_check: new ExamSignals(this),
            protect_statement: new ExamShield(this),
        });
        presence.listener = this;
        this.apply(presence.config.features);
    }

    apply(features) {
        if (this.stopped) return;
        for (const [key, part] of Object.entries(this.parts)) part.set(features[key]);
    }

    left(at) {
        if (this.parts.idle_check?.controller) this.parts.idle_check.reset(at);
    }

    returned(kind, last) {
        if (this.parts.fullscreen?.controller) this.parts.fullscreen.returned(last);
        if (this.parts.idle_check?.controller) this.parts.idle_check.reset(Date.now());
    }

    leaves(count) {
        this.room?.leaves(count);
    }

    stop(reason) {
        if (this.stopped) return;
        this.apply({});
        this.stopped = true;
        this.presence.listener = null;
        if (reason) this.room?.recorder.stop(reason);
    }
}

if (window.proctorPresence.page !== 'contest_workspace') new ProctorGuard(window.proctorPresence);
