export function readBeacon(record: { ageMs: number; value: string }) {
  if (record.ageMs > 4500) return "stale";
  return record.value;
}
