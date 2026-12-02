import test from 'node:test';
import assert from 'node:assert/strict';
import { filterEntries, nextStep, localToday } from '../src/checklist-view.js';

const entries = [
  { broker: 'Example One', status: 'submitted', follow_up_date: '2026-03-08' },
  { broker: 'Example Two', status: 'reappeared', follow_up_date: null },
  { broker: 'Example Three', status: 'removed', follow_up_date: '2026-01-01' },
  { broker: 'Other', status: 'not started', follow_up_date: null },
];

test('checklist search and status filters combine without changing entries', () => {
  assert.deepEqual(filterEntries(entries, ' EXAMPLE ', 'reappeared').map(row => row.broker), ['Example Two']);
  assert.equal(filterEntries(entries, 'missing', 'all').length, 0);
  assert.equal(entries.length, 4);
});

test('next step prioritizes overdue non-removed entries, then reappeared and new', () => {
  assert.match(nextStep(entries, '2026-03-08').detail, /Example One/);
  assert.match(nextStep(entries, '2026-03-07').detail, /Example Two/);
  assert.match(nextStep([entries[2], entries[3]], '2026-03-08').detail, /Other/);
  assert.match(nextStep([], '2026-03-08').detail, /Add a broker/);
});

test('scheduled future dates are not treated as overdue', () => {
  assert.match(nextStep([entries[0]], '2026-03-07').detail, /later date/);
  assert.match(nextStep([{ ...entries[0], follow_up_date: null }], '2026-03-07').detail, /adding a follow-up date/);
  assert.equal(localToday(new Date(2026, 2, 8, 23, 30)), '2026-03-08');
});
