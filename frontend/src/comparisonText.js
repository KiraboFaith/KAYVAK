// One line saying which parts changed and which were kept but worked on.
export function comparisonText(changed, serviced) {
  const parts = [];
  if (changed.length > 0) parts.push(`Changed: ${changed.join(', ')}.`);
  if (serviced.length > 0) parts.push(`Kept but worked on: ${serviced.join(', ')}.`);
  return parts.length > 0 ? parts.join(' ') : 'No part changed between the two scans.';
}
