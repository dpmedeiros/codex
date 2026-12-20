use std::path::PathBuf;

use codex_protocol::protocol::HookCompletedEvent;
use codex_protocol::protocol::HookEventName;
use codex_protocol::protocol::HookOutputEntry;
use codex_protocol::protocol::HookOutputEntryKind;
use codex_protocol::protocol::HookRunStatus;
use codex_protocol::protocol::HookRunSummary;
use codex_protocol::protocol::SkillScope;
use serde::Deserialize;
use serde::Serialize;

use super::common;
use crate::engine::ClaudeHooksEngine;
use crate::engine::ConfiguredHandler;
use crate::engine::HandlerRunResult;
use crate::engine::dispatcher;

#[derive(Debug, Serialize)]
pub struct SkillActivationIdentity {
    pub id: String,
    pub source_path: String,
    pub scope: SkillScope,
    pub plugin: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct SkillActivationCaller {
    pub agent_id: String,
    pub agent_type: Option<String>,
}

#[derive(Debug)]
pub struct SkillActivationRequest {
    pub session_id: String,
    pub turn_id: String,
    pub invocation_id: String,
    pub cwd: PathBuf,
    pub caller: SkillActivationCaller,
    pub skill: SkillActivationIdentity,
}

#[derive(Debug)]
pub struct PreSkillUseOutcome {
    pub hook_events: Vec<HookCompletedEvent>,
    pub block_reason: Option<String>,
}

#[derive(Clone, Copy)]
pub(crate) enum SkillActivationPhase {
    Preflight,
    Injected,
}

impl SkillActivationPhase {
    fn event(self) -> HookEventName {
        match self {
            Self::Preflight => HookEventName::PreSkillUse,
            Self::Injected => HookEventName::PostSkillUse,
        }
    }
}

pub(crate) fn preview(
    handlers: &[ConfiguredHandler],
    request: &SkillActivationRequest,
    phase: SkillActivationPhase,
) -> Vec<HookRunSummary> {
    dispatcher::select_handlers(handlers, phase.event(), Some(&request.skill.id))
        .into_iter()
        .map(|handler| {
            common::hook_run_for_tool_use(
                dispatcher::running_summary(&handler),
                &request.invocation_id,
            )
        })
        .collect()
}

pub(crate) async fn run(
    engine: &ClaudeHooksEngine,
    request: &SkillActivationRequest,
    phase: SkillActivationPhase,
) -> PreSkillUseOutcome {
    let matched =
        dispatcher::select_handlers(&engine.handlers, phase.event(), Some(&request.skill.id));
    let mut input = serde_json::json!({
        "hook_event_name": dispatcher::hook_event_name_label(phase.event()),
        "session_id": request.session_id,
        "turn_id": request.turn_id,
        "invocation_id": request.invocation_id,
        "cwd": request.cwd.display().to_string(),
        "caller": request.caller,
        "skill": request.skill,
        "origin": "structured"
    });
    let parse = match phase {
        SkillActivationPhase::Preflight => {
            input["selection_stage"] = serde_json::json!("host_preflight");
            parse_preflight
        }
        SkillActivationPhase::Injected => {
            input["status"] = serde_json::json!("injected");
            parse_injected
        }
    };
    let results = dispatcher::execute_handlers(
        engine,
        matched,
        &input,
        &request.cwd,
        Some(request.turn_id.clone()),
        parse,
    )
    .await;
    let block_reason = results.iter().find_map(|result| result.data.clone());
    let hook_events = results
        .into_iter()
        .map(|result| common::hook_completed_for_tool_use(result.completed, &request.invocation_id))
        .collect();
    PreSkillUseOutcome {
        hook_events,
        block_reason,
    }
}

fn parse_injected(
    handler: &ConfiguredHandler,
    result: HandlerRunResult,
    turn_id: Option<String>,
) -> dispatcher::ParsedHandler<Option<String>> {
    let error = match (&result.error, result.exit_code) {
        (Some(error), _) => Some(error.clone()),
        (None, Some(0)) => None,
        (None, Some(code)) => Some(format!("PostSkillUse hook exited with code {code}")),
        (None, None) => Some("PostSkillUse hook exited without a status code".to_string()),
    };
    let status = if error.is_some() {
        HookRunStatus::Failed
    } else {
        HookRunStatus::Completed
    };
    let entries = error
        .into_iter()
        .map(|text| HookOutputEntry {
            kind: HookOutputEntryKind::Error,
            text,
        })
        .collect();
    dispatcher::ParsedHandler {
        completed: HookCompletedEvent {
            turn_id,
            run: dispatcher::completed_summary(handler, &result, status, entries),
        },
        data: None,
        completion_order: 0,
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct HookResponse {
    decision: Option<BlockDecision>,
    reason: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum BlockDecision {
    Block,
}

fn block_decision(result: &HandlerRunResult) -> Result<Option<String>, String> {
    if let Some(error) = &result.error {
        return Err(error.clone());
    }
    match result.exit_code {
        Some(0) if result.stdout.trim().is_empty() => Ok(None),
        Some(0) => {
            let response: HookResponse = serde_json::from_str(&result.stdout)
                .map_err(|error| format!("Invalid PreSkillUse response: {error}"))?;
            match response {
                HookResponse {
                    decision: None,
                    reason: None,
                } => Ok(None),
                HookResponse {
                    decision: Some(BlockDecision::Block),
                    reason,
                } => reason
                    .as_deref()
                    .and_then(common::trimmed_non_empty)
                    .map(Some)
                    .ok_or_else(|| "PreSkillUse block requires a reason".to_string()),
                HookResponse {
                    decision: None,
                    reason: Some(_),
                } => Err("PreSkillUse reason requires a block decision".to_string()),
            }
        }
        Some(2) => common::trimmed_non_empty(&result.stderr)
            .map(Some)
            .ok_or_else(|| "PreSkillUse exited with code 2 without a blocking reason".to_string()),
        Some(code) => Err(format!("PreSkillUse hook exited with code {code}")),
        None => Err("PreSkillUse hook exited without a status code".to_string()),
    }
}

fn parse_preflight(
    handler: &ConfiguredHandler,
    result: HandlerRunResult,
    turn_id: Option<String>,
) -> dispatcher::ParsedHandler<Option<String>> {
    let mut entries = Vec::new();
    let (mut status, mut block_reason) = match block_decision(&result) {
        Ok(Some(reason)) if handler.can_apply_control_effects() => {
            entries.push(HookOutputEntry {
                kind: HookOutputEntryKind::Feedback,
                text: reason.clone(),
            });
            (HookRunStatus::Blocked, Some(reason))
        }
        Ok(_) => (HookRunStatus::Completed, None),
        Err(error) => {
            entries.push(HookOutputEntry {
                kind: HookOutputEntryKind::Error,
                text: error,
            });
            (HookRunStatus::Failed, None)
        }
    };
    if let Some(reason) = common::apply_failure_policy(handler, &mut status, &mut entries) {
        block_reason = Some(reason);
    }
    dispatcher::ParsedHandler {
        completed: HookCompletedEvent {
            turn_id,
            run: dispatcher::completed_summary(handler, &result, status, entries),
        },
        data: block_reason,
        completion_order: 0,
    }
}
