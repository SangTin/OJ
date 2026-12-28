import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import '../../resources/proctor/playback.js';
const {build} = globalThis.ProctorPlayback;

test('shared UTF-16 fixtures', () => {
    for (const {base, ops, expected} of JSON.parse(readFileSync(new URL('./proctor-ops.json', import.meta.url)))) {
        const track = build({start: 0, batches: [{at: 0, ops: [[0, 0, 0, base], ...ops]}]});
        assert.equal(track.textAt(track.index(track.duration)), expected);
    }
});

test('backwards seeks across checkpoints', () => {
    let seed = 7;
    const random = limit => (seed = seed * 16807 % 2147483647) % limit;
    const ops = [];
    let length = 0;
    for (let i = 0; i < 5000; i++) {
        const pos = random(length + 1);
        const count = Math.min(random(3), length - pos);
        const text = ['abc', 'x', '', '\n'][random(4)];
        ops.push([i, pos, count, text]);
        length += text.length - count;
    }
    const track = build({start: 0, batches: [{at: 0, ops}]});
    for (let i = ops.length; i > 0; i -= 37) {
        const expected = ops.slice(0, i).reduce((s, [, pos, n, v]) => s.slice(0, pos) + v + s.slice(pos + n), '');
        assert.equal(track.textAt(track.index(i - 1)), expected);
    }
});

test('gaps, reversed clocks, marks and carets', () => {
    const data = {start: 10, batches: [
        {at: 10, ops: [[5000, 0, 0, '😀'], [15000, 'c', 2, 0]]},
        {at: 100, ops: [[0, 0, 0, 'x']]},
    ]};
    const track = build(data);
    assert.deepEqual(track.times, [5000, 6000, 6000]);
    assert.equal(track.position(10010), 5500);
    assert.equal(track.absolute(5500), 10010);
    assert.equal(track.index(6000), 3);
    assert.deepEqual(track.caret(1), [2, 2]);
    assert.deepEqual(track.caret(2), [2, 0]);
    assert.equal(build(data, false).duration, 15000);
});

test('empty recording', () => {
    const track = build({start: 100, batches: []});
    assert.equal(track.duration, 0);
    assert.equal(track.textAt(0), '');
    assert.deepEqual(track.caret(0), [0, 0]);
});
