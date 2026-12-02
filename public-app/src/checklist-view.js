export function localToday(now = new Date()) {
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

export function filterEntries(entries, query, status) {
  const term = query.trim().toLocaleLowerCase();
  return entries.filter(entry =>
    (!term || entry.broker.toLocaleLowerCase().includes(term)) &&
    (status === 'all' || entry.status === status));
}

export function nextStep(entries, today = localToday()) {
  if (!entries.length) return {
    title: 'Start with one small step',
    detail: 'Add a broker below, then follow its official opt-out process.',
  };
  const due = entries.filter(entry => entry.status !== 'removed' && entry.follow_up_date && entry.follow_up_date <= today)
    .sort((a, b) => a.follow_up_date.localeCompare(b.follow_up_date))[0];
  if (due) return { title: 'Time to follow up', detail: `Review ${due.broker} and check its official process for the next step.` };
  const attention = entries.find(entry => entry.status === 'reappeared') || entries.find(entry => entry.status === 'not started');
  if (attention) return {
    title: attention.status === 'reappeared' ? 'Take another look' : 'Ready when you are',
    detail: `Review ${attention.broker} and use its official opt-out process.`,
  };
  const submitted = entries.find(entry => entry.status === 'submitted' && !entry.follow_up_date);
  if (submitted) return { title: 'Keep track of your request', detail: `Consider adding a follow-up date for ${submitted.broker}.` };
  if (entries.some(entry => entry.status === 'submitted')) return { title: 'You’re all caught up', detail: 'Your next follow-up is scheduled for a later date.' };
  return { title: 'You’re all caught up', detail: 'You can add another broker whenever you’re ready.' };
}
