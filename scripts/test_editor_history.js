const test = require('node:test');
const assert = require('node:assert/strict');
const { EditorHistory } = require('../ui/editor_history.js');

test('EditorHistory push, undo, redo, branching, and dirty tracking', () => {
  const h = new EditorHistory(10);
  h.reset({ start_s: 0, end_s: 30, hook_title: 'Awal', caption_fx: { animation: 'none' } });
  assert.equal(h.canUndo(), false);
  assert.equal(h.canRedo(), false);
  assert.equal(h.isDirty(), false);

  // No-op push is ignored
  assert.equal(h.push('Noop', { start_s: 0, end_s: 30, hook_title: 'Awal', caption_fx: { animation: 'none' } }), false);
  assert.equal(h.size(), 1);

  // Push edit 1 and edit 2
  assert.equal(h.push('Geser awal', { start_s: 2, end_s: 30, hook_title: 'Awal', caption_fx: { animation: 'none' } }), true);
  assert.equal(h.push('Animasi pop', { start_s: 2, end_s: 30, hook_title: 'Awal', caption_fx: { animation: 'pop' } }), true);
  assert.equal(h.canUndo(), true);
  assert.equal(h.isDirty(), true);
  assert.equal(h.undoLabel(), 'Animasi pop');

  // Undo twice
  const u1 = h.undo();
  assert.equal(u1.label, 'Animasi pop');
  assert.equal(u1.snapshot.caption_fx.animation, 'none');
  assert.equal(h.canRedo(), true);
  assert.equal(h.redoLabel(), 'Animasi pop');

  const u2 = h.undo();
  assert.equal(u2.snapshot.start_s, 0);
  assert.equal(h.isDirty(), false);
  assert.equal(h.undo(), null);

  // Redo once, then push new branch -> clears redo
  const r1 = h.redo();
  assert.equal(r1.snapshot.start_s, 2);
  h.push('Ubah judul', { start_s: 2, end_s: 30, hook_title: 'Baru', caption_fx: { animation: 'none' } });
  assert.equal(h.canRedo(), false);
  assert.equal(h.isDirty(), true);

  h.markSaved();
  assert.equal(h.isDirty(), false);

  // Reset on clip switch clears previous clip state cleanly
  h.reset({ start_s: 10, end_s: 40, hook_title: 'Clip 2', caption_fx: { animation: 'fade' } });
  assert.equal(h.canUndo(), false);
  assert.equal(h.canRedo(), false);
  assert.equal(h.isDirty(), false);
});

test('EditorHistory respects bounded stack limit', () => {
  const h = new EditorHistory(5);
  h.reset({ v: 0 });
  for (let i = 1; i <= 12; i += 1) {
    h.push(`Step ${i}`, { v: i });
  }
  assert.equal(h.size(), 5);
  let steps = 0;
  while (h.undo()) steps += 1;
  assert.equal(steps, 4);
});
