globalThis.ProctorPlayback = (() => {
    'use strict';

    function apply(text, [, pos, count, value]) {
        return pos === 'c' ? text : text.slice(0, pos) + value + text.slice(pos + count);
    }

    function indexAt(times, time) {
        let lo = 0, hi = times.length;
        while (lo < hi) {
            const mid = Math.floor((lo + hi) / 2);
            if (times[mid] <= time) lo = mid + 1;
            else hi = mid;
        }
        return lo;
    }

    function convert(from, to, time) {
        const i = indexAt(from, time);
        if (!i) return to[0];
        if (i === from.length) return to[i - 1];
        const fraction = (time - from[i - 1]) / (from[i] - from[i - 1]);
        return to[i - 1] + fraction * (to[i] - to[i - 1]);
    }

    function build(data, skip = true) {
        const ops = [], times = [], real = [data.start], virtual = [0], snapshots = [''];
        let text = '';
        function advance(at) {
            const gap = Math.max(0, at - real.at(-1));
            real.push(real.at(-1) + gap);
            virtual.push(virtual.at(-1) + (skip && gap > 5000 ? 1000 : gap));
        }
        for (const batch of data.batches) {
            for (const op of batch.ops) {
                advance(batch.at + op[0]);
                times.push(virtual.at(-1));
                ops.push([real.at(-1), ...op.slice(1)]);
                text = apply(text, op);
                if (ops.length % 500 === 0) snapshots.push(text);
            }
        }
        for (const mark of data.marks || []) if (mark.at > real.at(-1)) advance(mark.at);

        function textAt(index) {
            const block = Math.floor(index / 500);
            let value = snapshots[block];
            for (let i = block * 500; i < index; i++) value = apply(value, ops[i]);
            return value;
        }

        function caret(index) {
            if (!index) return [0, 0];
            const [, pos, count, value] = ops[index - 1];
            if (pos === 'c') return [count, value];
            return [pos + value.length, pos + value.length];
        }

        return {
            ops, times, textAt, caret, duration: virtual.at(-1),
            index: time => indexAt(times, time),
            absolute: time => convert(virtual, real, time),
            position: at => convert(real, virtual, at),
        };
    }

    return {build};
})();

if (typeof document !== 'undefined') (() => {
    'use strict';
    const get = id => document.getElementById('typing-' + id);
    const filter = document.getElementById('event-filter');
    filter.onchange = () => {
        for (const row of document.querySelectorAll('#event-log tbody tr')) {
            row.hidden = filter.value && filter.value !== row.dataset.kind;
        }
    };
    if (!get('problem')) return;
    const msg = JSON.parse(get('messages').textContent);
    const editor = ace.edit('typing-editor', {readOnly: true, useWorker: false});
    const doc = editor.session.getDocument();
    doc.setNewLineMode('unix');
    const media = matchMedia('(prefers-color-scheme: dark)');
    const slider = get('slider'), play = get('play');
    let data, track, frame, previous, index, time, controller;

    function theme() {
        if (window.updateAceTheme) return window.updateAceTheme(editor);
        const mode = document.body.dataset.theme;
        const dark = mode === 'dark' || (mode === 'auto' && media.matches);
        const fallback = dark ? msg.theme.dark : msg.theme.light;
        editor.setTheme('ace/theme/' + (msg.theme.ace === 'auto' ? fallback : msg.theme.ace));
    }

    function edit([, pos, count, value]) {
        if (pos === 'c') return;
        const start = doc.indexToPosition(pos);
        if (count) doc.remove(ace.require('ace/range').Range.fromPoints(start, doc.indexToPosition(pos + count)));
        if (value) doc.insert(start, value);
    }

    function show(position, seek) {
        time = Math.min(position, track.duration);
        slider.value = time;
        const seconds = Math.floor((track.absolute(time) - data.start) / 1000);
        const clock = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
            .map(n => String(n).padStart(2, '0')).join(':');
        if (get('clock').textContent !== clock) get('clock').textContent = clock;
        const next = track.index(time);
        if (!seek && next === index && time < track.duration) return;
        if (time === track.duration && data.incomplete) editor.setValue(data.final, -1);
        else if (seek) editor.setValue(track.textAt(next), -1);
        else while (index < next) edit(track.ops[index++]);
        index = next;
        const [anchor, cursor] = track.caret(index);
        const start = doc.indexToPosition(anchor);
        editor.selection.setSelectionAnchor(start.row, start.column);
        editor.selection.selectToPosition(doc.indexToPosition(cursor));
        editor.renderer.scrollCursorIntoView();
    }

    function pause() {
        cancelAnimationFrame(frame);
        frame = null;
        play.textContent = msg.play;
    }

    function tick(now) {
        show(time + Math.max(0, now - previous) * Number(get('speed').value), false);
        previous = now;
        if (time >= track.duration) pause();
        else frame = requestAnimationFrame(tick);
    }

    function markers() {
        const box = get('marks');
        box.replaceChildren();
        const lanes = [];
        const width = box.clientWidth;
        for (const mark of data.marks) {
            const position = track.position(mark.at);
            const fraction = position / (track.duration || 1);
            const x = fraction * width;
            let lane = lanes.findIndex(last => x - last > 32);
            if (lane < 0) lane = lanes.length;
            lanes[lane] = x;
            const button = document.createElement('button');
            button.className = 'button';
            button.textContent = {leave: '↗', paste_blocked: '⊘', submission: '✓'}[mark.kind];
            button.title = mark.label;
            button.setAttribute('aria-label', mark.label);
            button.style.left = fraction * 100 + '%';
            button.style.top = lane * 2.4 + 'em';
            button.onclick = () => show(position, true);
            box.append(button);
        }
        box.style.height = lanes.length * 2.4 + 'em';
    }

    function rebuild() {
        const at = track ? track.absolute(time) : data.start;
        track = ProctorPlayback.build(data, get('skip').checked);
        slider.max = track.duration;
        play.disabled = !track.duration;
        slider.disabled = false;
        markers();
        show(track.position(at), true);
    }

    async function load() {
        pause();
        controller?.abort();
        controller = new AbortController();
        track = null;
        play.disabled = slider.disabled = true;
        editor.setValue('', -1);
        get('marks').replaceChildren();
        get('clock').textContent = get('message').textContent = '';
        try {
            const response = await fetch(get('problem').value, {signal: controller.signal});
            if (!response.ok) throw Error();
            data = await response.json();
            editor.session.setMode('ace/mode/' + (data.language || 'text'));
            if (data.incomplete) get('message').textContent = msg.incomplete;
            rebuild();
        } catch (error) {
            if (error.name !== 'AbortError') get('message').textContent = msg.failed;
        }
    }

    play.onclick = () => {
        if (frame) return pause();
        if (time >= track.duration) show(0, true);
        play.textContent = msg.pause;
        previous = performance.now();
        frame = requestAnimationFrame(tick);
    };
    slider.oninput = () => show(Number(slider.value), true);
    get('skip').onchange = () => { if (track) rebuild(); };
    get('problem').onchange = load;
    window.addEventListener('theme-change', theme);
    media.addEventListener('change', theme);
    theme();
    load();
})();
