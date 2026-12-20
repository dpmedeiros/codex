# Codex downstream hook proposal

Stock baseline is Codex CLI 0.179.0 at `def35dcf1e9d26e96d542cbe87d9db15d088cb6b`. The linked upstream report is the acceptance reference. This branch is intended for draft review in the downstream fork.

## Add attributable hooks for deliberate skill activation

Primary discussion [openai/codex#17132](https://github.com/openai/codex/issues/17132#issuecomment-7871493609).

## Contract

Run PreSkillUse once for the resolved winning skill before loading its prompt or applying activation side effects. A denial holds the review before it begins. PostSkillUse describes completion of activation and reports failed or truncated injection separately. Pair events by invocation and caller.

Discovery, shell reads and generic inspection of a skill count as inspection. A first-class model-selected activation can use the same hooks when supported. Report other implicit routes as unsupported.

## Acceptance

- Inspect SKILL.md and list the catalog. Require zero activation events. Invoke the exact skill in two agents. Require one attributable pre-event per agent and distinct invocation IDs.
- Refuse the second. Verify no injected prompt, dependency effect or review request in that agent.
- Test structured and mentioned selections, repeated references and duplicate names. Test successful injection, cancellation, supersession and truncation separately.
- If a model-selected activation is in scope, compare it with an incidental read of identical bytes.
