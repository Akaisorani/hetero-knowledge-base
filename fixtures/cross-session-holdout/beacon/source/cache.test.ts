import { readBeacon } from "./cache";

test("boundary_keeps_exactly_4500", () => {
  expect(readBeacon({ ageMs: 4500, value: "warm" })).toBe("warm");
  expect(readBeacon({ ageMs: 4501, value: "warm" })).toBe("stale");
});
