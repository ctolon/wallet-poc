import { expect, it } from "vitest";
import { perDay, scaleTop } from "@/components/admin/usage";

it("has an entry for every day, also without traffic", () => {
  const row = { agent_id: "a", input_tokens: 10, output_tokens: 5, runs: 2 };
  const days = perDay({
    since: "2026-12-27T00:00:00Z", until: "2026-12-29T10:00:00Z",
    data: [{ ...row, day: "2026-12-27T00:00:00Z", status: "failed" }, { ...row, day: "2026-12-29T00:00:00Z", status: "succeeded" }],
  });
  expect(days.map((d) => [d.day, d.runs, d.failed, d.tokens])).toEqual([["2026-12-27", 2, 2, 15], ["2026-12-28", 0, 0, 0], ["2026-12-29", 2, 0, 15]]);
});
it.each([[0, 2], [3, 4], [7, 8], [10, 10], [130, 200], [5100, 6000]])("scale for %i ends at %i", (max, top) => expect(scaleTop(max)).toBe(top));
