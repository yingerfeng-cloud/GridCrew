import { expect, type Page } from "@playwright/test";

import { record, type BrowserEndpoints, type BrowserProfile } from "./profile.mts";

export async function authenticated(
  page: Page,
  profile: Pick<BrowserProfile, "principal_id" | "tenant_id">,
  endpoints: BrowserEndpoints,
): Promise<void> {
  function currentResponse(method: string, path: string) {
    return page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.origin === endpoints.api &&
        url.pathname === path &&
        response.request().method() === method
      );
    });
  }
  // Extra /me reads rotate the token already held by the real UI.
  const current = currentResponse("GET", "/api/v1/me");
  await page.goto(endpoints.web + "/account");
  const response = await current;
  expect(response.status()).toBe(200);
  let principal = record(await response.json());
  expect(principal.actor_type).toBe("human");
  expect(principal.principal_id).toBe(profile.principal_id);
  if (principal.selected_tenant_id !== profile.tenant_id) {
    if (!Array.isArray(principal.tenants)) throw new Error("m3.browser.tenant_unavailable");
    const tenant = principal.tenants
      .map(record)
      .find((item) => item.tenant_id === profile.tenant_id);
    if (!tenant || typeof tenant.name !== "string")
      throw new Error("m3.browser.tenant_unavailable");
    const selecting = currentResponse("PUT", "/api/v1/me/selected-tenant");
    const control = page.getByRole("combobox", { name: "当前租户", exact: true });
    await expect(control).toBeEnabled();
    await control.click();
    await page
      .locator(".ant-select-dropdown:visible")
      .getByText(tenant.name, { exact: true })
      .click();
    await control.press("Escape");
    const selected = await selecting;
    expect(selected.status()).toBe(200);
    principal = record(await selected.json());
  }
  expect(principal.actor_type).toBe("human");
  expect(principal.principal_id).toBe(profile.principal_id);
  expect(principal.selected_tenant_id).toBe(profile.tenant_id);
}
