# Prompt hooks can choose reasoning effort for a turn

Conocidex can apply an effort chosen by a trusted `UserPromptSubmit` command hook before it sends the turn to the model.

For an opening user prompt, the hook input includes `supported_reasoning_efforts` when the selected model advertises eligible levels. Steers, automated turns, subagent turns, and persistent reasoning sessions omit the field. Hooks can use its presence to detect support and skip judging an ineligible prompt.

A synchronous hook can choose one of the advertised levels in its JSON output.

```json
{
  "hookSpecificOutput": {
    "hookEventName": "UserPromptSubmit",
    "reasoningEffort": "low"
  }
}
```

The first valid choice in hook declaration order applies to the accepted turn on the selected model. Conocidex checks model support again before sampling and uses its normal request path, including cache-preserving updates where supported. Missing, unsupported, or unsuccessful results leave the configured effort in effect. A blocked prompt has no effort choice. Later turns begin with their own configured effort.
