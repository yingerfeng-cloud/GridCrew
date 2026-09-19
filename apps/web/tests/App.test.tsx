import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";

describe("App", () => {
  it("renders the M0 shell", () => {
    render(<App />);
    expect(screen.getByText("GridCrew M0")).toBeInTheDocument();
  });
});
