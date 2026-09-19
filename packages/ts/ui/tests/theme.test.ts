import { describe, expect, it } from "vitest";

import { gridCrewTheme } from "../src";

describe("GridCrew theme", () => {
  it("uses the approved electric blue primary color", () => {
    expect(gridCrewTheme.token?.colorPrimary).toBe("#1677d2");
  });
});
