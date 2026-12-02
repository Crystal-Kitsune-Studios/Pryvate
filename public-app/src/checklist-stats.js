export function countStatuses(entries) {
  const counts = {};
  for (const entry of entries) counts[entry.status] = (counts[entry.status] || 0) + 1;
  return counts;
}

export function checklistStats(counts) {
  if (counts === null) return null;
  return {
    total: Object.values(counts).reduce((sum, count) => sum + count, 0),
    attention: (counts['not started'] || 0) + (counts.reappeared || 0),
    submitted: counts.submitted || 0,
    removed: counts.removed || 0
  };
}
