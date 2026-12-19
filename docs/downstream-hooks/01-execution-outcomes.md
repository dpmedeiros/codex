# Codex downstream hook proposal

Stock baseline is Codex CLI 0.179.0 at `def35dcf1e9d26e96d542cbe87d9db15d088cb6b`. The linked upstream report is the acceptance reference. This branch is intended for draft review in the downstream fork.

## Expose structured Bash outcomes to PostToolUse

Primary discussion [openai/codex#34289](https://github.com/openai/codex/issues/34289#issuecomment-7871493246).

## Contract

For an opted-in PostToolUse handler, add a structured outcome beside the existing Bash tool_response. Preserve the original string and original tool_use_id. An exit of zero, an exit of one, and an unavailable status have distinct representations. Keep tool and launcher failures distinguishable. Report collection loss and render loss separately. A final poll can omit earlier chunks even when that poll returns all its own captured bytes.

Emit one terminal observation when the client collects completion. Carry the original invocation identity across the process manager and write_stdin. Keep legacy handler input byte-compatible. Leave the pre-execution permission path unchanged.

## Acceptance

- Run the two cat calls from the primary discussion separately. One opens an empty second file and exits 0. The other cannot open it and exits 1. The hook response string must match in both cases.
- Force collection loss and presentation truncation separately. Include a running command whose early chunk is consumed before final polling.
- Interleave two sessions. Require one terminal event per collected completion under the original call ID. Check failure to launch, unknown status and cancellation independently.
