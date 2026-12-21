# Codex downstream hook proposal

Stock baseline is Codex CLI 0.179.0 at `def35dcf1e9d26e96d542cbe87d9db15d088cb6b`. The linked upstream report is the acceptance reference. This branch is intended for draft review in the downstream fork.

## Require fresh human approval for hook-selected actions

Primary discussion [openai/codex#28437](https://github.com/openai/codex/issues/28437#issuecomment-7871490260).

## Contract

A trusted synchronous PreToolUse handler can require a one-time human decision on a prepared Bash command or verified patch. Bind the response to the pending call and full action after rewrites. Display the hook reason and final command or diff. Preserve managed denials, the sandbox and independent network checks. Keep ordinary reviews effective. A cached or automated approval cannot satisfy the extra human requirement. Reuse the human command route from stable and bind patch approvals to unique live callbacks.

## Acceptance

- Approve patch one and decline patch two on the same file. The bytes must match patch one exactly. Repeat with two permitted Bash appends to one marker.
- Repeat with an existing path grant or command grant. Exercise rewrites, competing denies, invalid session grants, missing display, stale replies, timeout, cancellation and disconnect.
- A coordinator edit can ask only after its prerequisite policy passes. A staged new script without a test requires the exact hook reason. Check that declining leaves HEAD and the index unchanged. Exercise both ordinary and stricter policy.
- Preserve the existing contract for stock and non-asking handlers. Test local terminal UI and app-server routing.
