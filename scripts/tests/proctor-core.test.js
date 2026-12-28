import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import '../../resources/proctor/core.js';
const {applyOps, cutBatch, deltaToOp, Draft} = globalThis.ProctorCore;

test('UTF-16 replay agrees with the server', () => {
    for (const {base, ops, expected} of JSON.parse(readFileSync(new URL('proctor-ops.json', import.meta.url)))) {
        assert.equal(applyOps(base, ops), expected);
    }
    for (const op of [[0, 1, 2, ''], [0, -1, 0, ''], [0, 'c', 1, 3], [0, 'c', -1, 0]]) {
        assert.throws(() => applyOps('😀', [op]), RangeError);
    }
});

test('absolute timestamps become monotonic offsets within a batch', () => {
    const pending = [100, 103.7, 98, 111].map(at => [at, 'c', 0, 0]);
    const batch = cutBatch(pending, 3);
    assert.equal(batch.started_at, 100);
    assert.deepEqual(batch.ops.map(op => op[0]), [0, 3, 3]);
    assert.deepEqual(batch.rest, pending.slice(3));
});

test('freeze a bounded batch including language and leave later edits pending', () => {
    const draft = new Draft('', 0, 1);
    draft.edit([0, 0, '😀', 'p']);
    for (let i = 0; i < 1999; i++) draft.cursor(2, 2);
    draft.edit([2, 0, 'b', '']);
    const first = draft.take();
    assert.equal(first.ops.length, 2000);
    assert.equal(first.length, 2);
    draft.select(2);
    assert.equal(draft.take(100), null);
    assert.equal(draft.take(), first);
    assert.equal(first.language, 1);
    draft.acknowledge(1);
    assert.equal(draft.take().length, 3);
    draft.acknowledge(2);
    draft.select(1);
    assert.deepEqual(draft.take().ops, []);
    draft.acknowledge(2);
    assert.equal(draft.dirty, false);
    draft.cursor(1, 1);
    assert.deepEqual([draft.dirty, draft.unsaved], [true, false]);
    draft.edit([0, 0, 'c', '']);
    assert.equal(draft.unsaved, true);
});

test('conflict and rejection preserve the editor and stop after repeated invalid batches', () => {
    const draft = new Draft('old', 4);
    draft.edit([0, 3, 'new', '']);
    draft.take();
    draft.edit([3, 0, '!', '']);
    draft.conflict('😀', 8);
    assert.deepEqual(draft.take().ops, [[0, 0, 2, 'new!', 'r']]);
    assert.ok(draft.reject());
    assert.equal(draft.take().version, 8);
    assert.equal(draft.reject(), false);
    assert.equal(draft.text, 'new!');
});

test('reload recognizes a lost reply, stale storage and impossible replay', () => {
    const draft = new Draft('a', 1);
    draft.edit([1, 0, 'b', '']);
    const batch = draft.take();
    draft.edit([2, 0, 'c', '']);
    const saved = draft.serialize();
    const same = new Draft('a', 1);
    same.restore(saved);
    assert.deepEqual(same.take(), batch);
    const ahead = new Draft('ab', 2);
    ahead.restore(saved);
    assert.equal(ahead.inflight, null);
    assert.equal(ahead.text, 'abc');
    for (const server of [new Draft('other', 2), new Draft('ab', 3)]) {
        server.restore(saved);
        assert.equal(server.dirty, false);
    }
    draft.cursor(9, 9);
    const invalid = new Draft('a', 1);
    invalid.restore(draft.serialize());
    assert.equal(invalid.dirty, false);
});

let seed = 8934;
function random(n) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return Math.floor(seed / 4294967296 * n);
}

class LineDocument {
    lines = [''];

    get text() {
        return this.lines.join('\n');
    }

    index({row, column}) {
        return this.lines.slice(0, row).reduce((sum, line) => sum + line.length + 1, column);
    }

    change(draft, time) {
        const chars = Array.from(this.text);
        const at = random(chars.length + 1);
        const before = chars.slice(0, at).join('').split('\n');
        const start = {row: before.length - 1, column: before.at(-1).length};
        const remove = at < chars.length && (random(2) || chars.length > 100);
        const insert = ['a', '😀', '\n', 'Việt\n', 'x\ny', 'β'][random(6)];
        const value = remove ? chars.splice(at, random(5) + 1).join('') : insert;
        if (!remove) chars.splice(at, 0, value);
        this.lines = chars.join('').split('\n');
        const delta = {action: remove ? 'remove' : 'insert', start, lines: value.split('\n')};
        draft.edit(deltaToOp(delta, this.index(start), ['', 'p', 'u', 't'][random(4)]), time);
    }
}

class Server {
    text = '';
    version = 0;

    receive(batch) {
        if (batch.version + 1 === this.version && this.last === JSON.stringify(batch)) return true;
        if (batch.version !== this.version) return false;
        this.text = applyOps(this.text, batch.ops);
        assert.equal(this.text.length, batch.length);
        this.last = JSON.stringify(batch);
        this.version++;
        return true;
    }
}

test('edits converge through dropped requests, lost replies, conflicts and reloads', () => {
    const server = new Server();
    const editor = new LineDocument();
    let draft = new Draft();
    let retry;
    for (let i = 0; i < 5000; i++) {
        editor.change(draft, i);
        if (!random(4)) draft.cursor(0, editor.text.length, i);
        const batch = draft.take(8);
        if (retry) assert.deepEqual(batch, retry);
        retry = JSON.parse(JSON.stringify(batch));
        const action = random(10);
        if (action === 0) continue;
        if (action === 1) {
            server.version++;
            server.text = 'other';
            server.last = null;
        }
        const accepted = server.receive(batch);
        if (!accepted) draft.conflict(server.text, server.version, editor.text);
        else if (action > 3) draft.acknowledge(server.version);
        if (!random(3)) {
            const saved = draft.serialize();
            draft = new Draft(server.text, server.version);
            draft.restore(saved);
        }
        if (!draft.inflight) retry = null;
        assert.equal(draft.text, editor.text);
    }
    while (draft.dirty) {
        assert.ok(server.receive(draft.take()));
        draft.acknowledge(server.version);
    }
    assert.equal(server.text, editor.text);
});

const {classifyReturn, idleState, judgeFullscreen, sizeChanged, FrameWatch} = globalThis.ProctorCore;

test('returns distinguish time away from loading and navigation', () => {
    const last = {t: 10000, tab: 'a', page: 'room'};
    const same = {tab: 'a', page: 'room'};
    const other = {tab: 'b', page: 'problem'};
    assert.equal(classifyReturn(null, 10000, same), null);
    assert.equal(classifyReturn(last, 10250, same), null);
    assert.equal(classifyReturn(last, 11000, same), 'glance');
    assert.equal(classifyReturn(last, 13000, same), 'leave');
    assert.equal(classifyReturn(last, 11000, other), 'switch');
    assert.equal(classifyReturn(last, 15000, {...other, loadedAt: 10100}), 'switch');
    assert.equal(classifyReturn(last, 16000, {...other, loadedAt: 15000}), 'leave');
    assert.equal(classifyReturn(last, 20000, {...same, loadedAt: 19900}), 'leave');
    assert.equal(classifyReturn(last, 15000, other), 'leave');
    assert.equal(classifyReturn(last, 15000, {...same, loadedAt: 10100}), null);
    assert.equal(classifyReturn(last, 15000, {...same, page: 'problem', loadedAt: 10100}), 'switch');
    assert.equal(classifyReturn(last, 9000, same), null);
});

test('idle prompt and grace period boundaries', () => {
    assert.deepEqual([179999, 180000, 239999, 240000].map(ms => idleState(ms + 5, 5)),
        ['active', 'asking', 'asking', 'idle']);
});

test('fullscreen needs growth and screen proportions even for a maximised window', () => {
    const full = {vw: 1920, vh: 1080, dpr: 1, outerW: 1920, outerH: 1080,
        screenW: 1920, screenH: 1080, fsElement: true};
    const before = {...full, vh: 940, outerH: 1040, fsElement: false};
    assert.equal(judgeFullscreen(before, full), 'real');
    assert.equal(judgeFullscreen(before, {...before, fsElement: true}), 'fake');
    assert.equal(judgeFullscreen({...full, fsElement: false}, full), 'f11');
    assert.equal(judgeFullscreen(before, before), 'refused');
    assert.equal(judgeFullscreen(before, {...full, vh: 1024, outerH: 1024}), 'real');
    assert.equal(judgeFullscreen({...before, vw: 960, outerW: 960}, {...full, vw: 1400, outerW: 1400}), 'fake');
    assert.equal(judgeFullscreen({...before, vh: 500, outerH: 600}, {...full, vh: 900, outerH: 900}), 'fake');
    for (const dpr of [1.25, 1.5, 1.75, 2]) {
        const zoom = s => ({...s, dpr, vw: s.vw / dpr, vh: s.vh / dpr});
        assert.equal(judgeFullscreen(zoom(before), zoom(full)), 'real');
        assert.equal(sizeChanged(full, zoom(full)), false);
        assert.equal(sizeChanged(full, zoom({...full, vh: 1000})), true);
        assert.equal(sizeChanged(full, zoom({...full, vw: 1850})), true);
    }
});

test('frame stalls require three timely visible ticks and recover on a frame', () => {
    const watch = new FrameWatch();
    let now = 0;
    const tick = (delay = 1000, visible = true) => watch.tick(now += delay, visible);
    for (let i = 0; i < 5; i++) {
        watch.frame();
        assert.equal(tick(), false);
    }
    assert.deepEqual([tick(), tick(), tick(1500), tick(), tick(), tick(1000, false)], Array(6).fill(false));
    assert.deepEqual([tick(), tick(), tick(), tick(), tick(60000)], [false, false, true, false, false]);
    watch.frame();
    assert.deepEqual([tick(), tick(), tick(), tick()], [false, false, false, true]);
});
