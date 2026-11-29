# PressPlayAnime Media Studio v0.5.9

## Windows power and browser reload reliability

- Active encoding, packaging, upload, dependency, and managed CLI work now requests `ES_SYSTEM_REQUIRED` on Windows. The monitor is not held on; the user's display timeout remains enabled. The request is released as soon as all tracked work completes and during application shutdown.
- The power request is scoped to active work rather than the idle app, minimizing battery impact. It does not use Away Mode and does not override a user pressing the power button, closing a laptop lid configured to sleep, critical-battery protections, or enforced system policy.
- Browser heartbeat leases now include a per-document `page_id`. A delayed disconnect from the old document cannot remove the refreshed page's lease, preventing the backend from shutting down underneath a page refresh.
- The normal final-tab close cleanup remains in place with a 12-second grace period; a force-closed browser is still detected through heartbeat expiry.

## Verification

- Python and JavaScript syntax checks.
- Browser lease regression tests cover refresh races and stale disconnects.
- Power-state tests verify automatic sleep inhibition is enabled only while tracked work is active and never requests the display to stay on.
- Windows x64 launcher cross-compilation and ZIP integrity checks.

A real Windows sleep/hibernate test is still required. Windows may still sleep when the user explicitly requests it (power button/lid policy), critical battery handling overrides the request, or an administrator enforces a power policy.
