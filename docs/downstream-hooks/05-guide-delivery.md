# Codex downstream hook proposal

Stock baseline is Codex CLI 0.179.0 at `def35dcf1e9d26e96d542cbe87d9db15d088cb6b`. The linked upstream report is the acceptance reference. This branch is intended for draft review in the downstream fork.

## Verify guide revisions in the request that produced a tool call

Primary discussion [openai/codex#69445](https://github.com/openai/codex/issues/69445).

## Contract

Register approved guide identities and specific immutable revisions. Confirm their full bytes in attributable input spans after final request formatting. Bind evidence to the caller and responding transport attempt. Expose confirmed, absent or unknown through a restricted metadata projection. Avoid raw prompts, contents and arbitrary membership queries.

Preloaded and inherited instructions qualify when the full revision is provable in the recipient request. A successful command is independent evidence. Delivery describes inclusion in model input. It cannot prove comprehension.

## Acceptance

- A receives coding r1. B receives writing r1 and proposes a patch touching source and documentation. The hook credits only writing for B. Hold the patch. In a fresh B run preload both complete guides and observe both credits.
- Exercise both revisions, another agent's copy, failed and partial reads, truncation at each stage and replacement by a post-hook.
- Check source and destination paths across adds, moves and deletes. Recompute after context changes, retries, compaction, resumption and forks. Treat opaque transport continuity as unknown.
- Check the coordinator's procedure on the parent's producing request before a coding dispatch. Keep a review-only dispatch independent. Inspect the synthetic provider request as the oracle and check for accidental content disclosure.
