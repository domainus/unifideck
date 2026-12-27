/**
 * New-to-Library recency setting: one boolean, per device.
 *
 * When enabled (default ON), newly synced Unifideck games project their
 * incremental `date_added_unix` into Steam's `AppOverview.rt_purchased_time`
 * so they appear at the top of Recent Games with Steam's native "New to
 * Library" badge until played. Baseline backlog imports stay at 0.
 */
export const NEW_IN_LIBRARY_ENABLED_KEY = "unifideck:newInLibrary.enabled";
export const NEW_IN_LIBRARY_ENABLED_EVENT =
  "unifideck:new-in-library-enabled-change";

export function isNewInLibraryEnabled(): boolean {
  try {
    return window.localStorage.getItem(NEW_IN_LIBRARY_ENABLED_KEY) !== "0";
  } catch {
    return true;
  }
}

export function setNewInLibraryEnabled(on: boolean): void {
  try {
    window.localStorage.setItem(NEW_IN_LIBRARY_ENABLED_KEY, on ? "1" : "0");
  } catch {
    /* localStorage unavailable: toggle still applies for this session */
  }
  try {
    window.dispatchEvent(
      new CustomEvent(NEW_IN_LIBRARY_ENABLED_EVENT, { detail: on }),
    );
  } catch {
    /* CEF can deny CustomEvent in rare half-loaded states */
  }
}
