import { test } from 'node:test';
import { deepStrictEqual, strictEqual } from 'node:assert';
import { countStatuses, checklistStats } from '../src/checklist-stats.js';

test('checklist stats reflect the displayed entries and their statuses', () => {
  const entries = [
    { status: 'not started' }, { status: 'reappeared' },
    { status: 'submitted' }, { status: 'removed' }, { status: 'removed' }
  ];
  deepStrictEqual(checklistStats(countStatuses(entries)), {
    total: 5, attention: 2, submitted: 1, removed: 2
  });
  entries[0].status = 'submitted';
  entries.pop();
  deepStrictEqual(checklistStats(countStatuses(entries)), {
    total: 4, attention: 1, submitted: 2, removed: 1
  });
});

test('empty and unavailable checklist states are distinct', () => {
  deepStrictEqual(checklistStats(countStatuses([])), {
    total: 0, attention: 0, submitted: 0, removed: 0
  });
  strictEqual(checklistStats(null), null);
});
