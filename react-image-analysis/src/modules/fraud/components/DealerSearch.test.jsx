// @vitest-environment jsdom
import React, { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { DealerSearch } from "./ui.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

afterEach(cleanup);

function Box({ findUsers, startDealer = "" }) {
  const [dealer, setDealer] = useState(startDealer);
  const [user, setUser] = useState("");
  return (
    <>
      <DealerSearch
        value={dealer}
        onChange={setDealer}
        options={[{ dealer_id: "233120077", dealer_name: "Aman Traders" }]}
        findUsers={findUsers}
        user={user}
        userLabel={user ? `name of ${user}` : null}
        onUserChange={setUser}
      />
      <output data-testid="dealer">{dealer}</output>
      <output data-testid="user">{user}</output>
    </>
  );
}

describe("DealerSearch with field executives", () => {
  it("offers IHBs and FEs, and picking an FE filters by the FE and keeps the IHB", async () => {
    const findUsers = vi.fn(async () => [{ emp_id: 4447, name: "Aman Raj" }]);
    render(<Box findUsers={findUsers} startDealer="2331" />);
    const box = screen.getByRole("combobox");
    expect(box.getAttribute("placeholder")).toBe("IHB or FE — number or name");

    fireEvent.focus(box);
    fireEvent.change(box, { target: { value: "aman" } });
    const fe = await screen.findByText("Aman Raj");
    await waitFor(() => expect(findUsers).toHaveBeenCalledWith("aman", expect.anything()));
    expect(screen.getByText("Aman Traders")).toBeTruthy();

    fireEvent.mouseDown(fe);
    expect(screen.getByTestId("user").textContent).toBe("4447");
    // The text typed to find the FE was a search, not an IHB filter.
    expect(screen.getByTestId("dealer").textContent).toBe("2331");
    expect(screen.getByText(/name of 4447/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /clear fe/i }));
    expect(screen.getByTestId("user").textContent).toBe("");
  });

  it("is the plain IHB box when no FE search is given", () => {
    render(<DealerSearch value="" onChange={() => {}} options={[]} />);
    expect(screen.getByRole("combobox").getAttribute("placeholder")).toBe("IHB number or name");
  });
});
