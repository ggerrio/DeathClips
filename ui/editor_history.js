/**
 * Command-based Undo/Redo History Engine for DEATH Clips Editor Studio (Workstream 7E).
 * UMD-compatible: loads via <script src="editor_history.js"> in Electron and via require() in Node tests.
 */
(function initEditorHistory(root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.EditorHistory = factory().EditorHistory;
  }
}(typeof globalThis !== 'undefined' ? globalThis : this, () => {
  function cloneState(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function stateKey(obj) {
    return JSON.stringify(obj);
  }

  class EditorHistory {
    constructor(limit = 50) {
      this.limit = Math.max(5, Number(limit) || 50);
      this._stack = [];
      this._index = -1;
      this._savedKey = null;
    }

    reset(initialSnapshot) {
      const snap = cloneState(initialSnapshot);
      this._stack = [{ label: 'Awal', snapshot: snap, key: stateKey(snap) }];
      this._index = 0;
      this._savedKey = this._stack[0].key;
    }

    clear() {
      this._stack = [];
      this._index = -1;
      this._savedKey = null;
    }

    push(label, snapshot) {
      const snap = cloneState(snapshot);
      const key = stateKey(snap);
      if (this._index >= 0 && this._stack[this._index].key === key) {
        return false; // ignore no-op
      }
      if (this._index < this._stack.length - 1) {
        this._stack = this._stack.slice(0, this._index + 1);
      }
      this._stack.push({ label: String(label || 'Edit'), snapshot: snap, key });
      if (this._stack.length > this.limit) {
        const drop = this._stack.length - this.limit;
        this._stack.splice(0, drop);
      }
      this._index = this._stack.length - 1;
      return true;
    }

    canUndo() {
      return this._index > 0;
    }

    canRedo() {
      return this._index >= 0 && this._index < this._stack.length - 1;
    }

    undoLabel() {
      return this.canUndo() ? this._stack[this._index].label : '';
    }

    redoLabel() {
      return this.canRedo() ? this._stack[this._index + 1].label : '';
    }

    undo() {
      if (!this.canUndo()) return null;
      const undoneLabel = this._stack[this._index].label;
      this._index -= 1;
      return { label: undoneLabel, snapshot: cloneState(this._stack[this._index].snapshot) };
    }

    redo() {
      if (!this.canRedo()) return null;
      this._index += 1;
      return { label: this._stack[this._index].label, snapshot: cloneState(this._stack[this._index].snapshot) };
    }

    markSaved() {
      if (this._index >= 0) {
        this._savedKey = this._stack[this._index].key;
      }
    }

    isDirty() {
      if (this._index < 0 || this._savedKey === null) return false;
      return this._stack[this._index].key !== this._savedKey;
    }

    size() {
      return this._stack.length;
    }
  }

  return { EditorHistory };
}));
