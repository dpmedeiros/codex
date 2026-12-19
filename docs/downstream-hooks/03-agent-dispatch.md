# Codex downstream hook proposal

Stock baseline is Codex CLI 0.179.0 at `def35dcf1e9d26e96d542cbe87d9db15d088cb6b`. The linked upstream report is the acceptance reference. This branch is intended for draft review in the downstream fork.

## Expose caller and resolved target before agent dispatch

Primary discussion [openai/codex#33314](https://github.com/openai/codex/issues/33314#issuecomment-7871493430).

## Contract

Publish a trusted caller identity and the resolved target profile separately. Run the parent policy after profile preparation and before child creation. Include a runtime-issued dispatch ID on parent and child observations. Keep missing caller or unresolved target identity unknown. Keep engineering role classification in the plugin.

An immediate refusal releases the serial tool dispatch lock. A later retry is a new call. The plan tests concurrent requests even when the runtime serializes their admission.

## Acceptance

- Submit a reviewer and implementer concurrently with the same model. Refuse only the implementer and verify that the reviewer starts.
- Reverse ordering and repeat with nested callers, custom/default profiles, an unknown profile and multiple simultaneous sessions.
- Match supported V1 and V2/V3 native spawn routes and configured namespaces. Preserve legacy matcher behavior. Exercise host-created children separately.
- Verify that a refused call creates no child and that a successful child's start joins the correct parent. Procedure delivery is a separate test under capability 5.
