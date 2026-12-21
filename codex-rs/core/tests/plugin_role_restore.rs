//! Reopen a real worker rollout after replacing its installed plugin package.
use std::fs;
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use anyhow::{Context, Result, ensure};
use codex_config::{ConfigLayerEntry, ConfigLayerSource, ConfigLayerStack};
use codex_features::Feature;
use codex_protocol::openai_models::ToolMode;
use codex_protocol::protocol::{EventMsg, MultiAgentVersion};
use core_test_support::responses;
use core_test_support::test_codex::{TestCodexBuilder, test_codex};
use core_test_support::wait_for_event;
use pretty_assertions::assert_eq;
use serde_json::{Value, json};
use tempfile::TempDir;
use wiremock::MockServer;

const ROLE: &str = "sample:implementer";
const ROOT_MODEL: &str = "gpt-5.4";
const WORKER_MODEL: &str = "gpt-5.5";
const UPDATED_MODEL: &str = "gpt-5.3-codex";

fn install(home: &Path, market: &str, instructions: &str) -> Result<()> {
    let package = home.join("plugins/cache").join(market).join("sample/local");
    fs::create_dir_all(package.join("codex/agents"))?;
    fs::write(
        package.join("plugin.json"),
        r#"{"$schema":"https://agent-plugins.org/schemas/1.0.0/plugin.schema.json","name":"sample","extensions":{"com.openai":{"agents":"./codex/agents"}}}"#,
    )?;
    fs::write(
        package.join("codex/agents/implementer.toml"),
        format!(
            "name='implementer'\ndescription='Fixture implementer'\nmodel='{WORKER_MODEL}'\ndeveloper_instructions='{instructions}'\n"
        ),
    )?;
    fs::write(
        home.join("config.toml"),
        format!("[features]\nplugins=true\n[plugins.\"sample@{market}\"]\nenabled=true\n"),
    )?;
    Ok(())
}

fn builder(project_model: Option<&'static str>) -> TestCodexBuilder {
    test_codex()
        .with_model(ROOT_MODEL)
        .with_model_info_override(ROOT_MODEL, |model| {
            model.tool_mode = Some(ToolMode::Direct);
            model.multi_agent_version = Some(MultiAgentVersion::V2);
        })
        .with_config(move |config| {
            if let Some(model) = project_model {
                let project = config.cwd.join(".codex");
                let choices = project.join("plugin-role-models/sample");
                fs::create_dir_all(&choices).expect("project model directory");
                fs::write(
                    choices.join("implementer.toml"),
                    format!("model='{model}'\n"),
                )
                .expect("project model");
                let stack = &config.config_layer_stack;
                let user = stack
                    .get_active_user_layer()
                    .expect("enabled fixture package")
                    .clone();
                let project = ConfigLayerEntry::new(
                    ConfigLayerSource::Project {
                        dot_codex_folder: project,
                    },
                    toml::Table::new().into(),
                );
                config.config_layer_stack = ConfigLayerStack::new(
                    vec![user, project],
                    stack.requirements().clone(),
                    stack.requirements_toml().clone(),
                )
                .expect("fixture project layers");
            }
            config
                .features
                .enable(Feature::Collab)
                .expect("collaboration");
            config
                .features
                .enable(Feature::MultiAgentV2)
                .expect("multi-agent v2");
        })
}

async fn script(
    server: &MockServer,
    id: &'static str,
    tool: &'static str,
    args: Value,
) -> responses::ResponseMock {
    let called = AtomicBool::new(false);
    responses::mount_response_handler(server, move |request| {
        let body = request.body_json();
        let response = if body["model"] == ROOT_MODEL && !called.swap(true, Ordering::SeqCst) {
            responses::sse(vec![
                responses::ev_function_call_with_namespace(
                    id,
                    "collaboration",
                    tool,
                    &args.to_string(),
                ),
                responses::ev_completed(id),
            ])
        } else {
            responses::sse_completed("finished")
        };
        responses::sse_response(response)
    })
    .await
}

async fn cold_restore(market: &str, should_resume: bool, load_before_turn: bool) -> Result<()> {
    let home = Arc::new(TempDir::new()?);
    install(home.path(), "original", "Original package instructions.")?;
    let first_server = responses::start_mock_server().await;
    let first = script(&first_server, "start", "spawn_agent",
        json!({"agent_type":ROLE,"task_name":"worker","message":"Inspect the project.","fork_turns":"none"})).await;
    let initial = Box::pin(
        builder(None)
            .with_home(home.clone())
            .build_with_auto_env(&first_server),
    )
    .await?;
    initial.submit_text_turn("Start the worker.").await?;
    let worker_id = initial
        .thread_manager
        .list_thread_ids()
        .await
        .into_iter()
        .find(|id| *id != initial.session_configured.thread_id)
        .context("worker was not created")?;
    let worker = initial.thread_manager.get_thread(worker_id).await?;
    wait_for_event(&worker, |event| matches!(event, EventMsg::TurnComplete(_))).await;
    ensure!(
        first
            .requests()
            .iter()
            .any(|request| request.body_json()["model"] == WORKER_MODEL)
    );
    worker.ensure_rollout_materialized().await;
    worker.flush_rollout().await?;
    let history = fs::read_to_string(worker.rollout_path().context("worker rollout path")?)?;
    let header: Value =
        serde_json::from_str(history.lines().next().context("worker session header")?)?;
    assert_eq!(header["type"], "session_meta");
    assert_eq!(header["payload"]["id"], worker_id.to_string());
    assert_eq!(header["payload"]["agent_role"], ROLE);
    assert_eq!(
        header["payload"]["scoped_role_origin"],
        json!({"plugin":{"id":"sample@original"}})
    );
    worker.shutdown_and_wait().await?;
    initial.codex.flush_rollout().await?;

    install(home.path(), market, "Updated package instructions.")?;
    let second_server = responses::start_mock_server().await;
    let second = script(
        &second_server,
        "continue",
        "followup_task",
        json!({"target":"worker","message":"Inspect the next project task."}),
    )
    .await;
    let resumed = Box::pin(builder(Some(UPDATED_MODEL)).restart(&second_server, &initial)).await?;
    assert_eq!(
        resumed.thread_manager.list_thread_ids().await,
        vec![initial.session_configured.thread_id]
    );
    if load_before_turn {
        resumed
            .thread_manager
            .ensure_multi_agent_v2_child_loaded(worker_id)
            .await?;
        ensure!(resumed.thread_manager.get_thread(worker_id).await.is_ok());
    }
    resumed
        .submit_text_turn("Continue with the original worker.")
        .await?;
    if should_resume {
        let restored = resumed.thread_manager.get_thread(worker_id).await?;
        wait_for_event(&restored, |event| {
            matches!(event, EventMsg::TurnComplete(_))
        })
        .await;
        let sampling = second
            .requests()
            .into_iter()
            .map(|request| request.body_json())
            .find(|body| body["client_metadata"]["thread_id"] == worker_id.to_string())
            .context("restored worker model request")?;
        assert_eq!(sampling["model"], WORKER_MODEL);
        assert_eq!(
            sampling["client_metadata"]["thread_id"],
            worker_id.to_string()
        );
    } else {
        let reply = second
            .function_call_output_text("continue")
            .context("restore result")?;
        ensure!(
            reply.contains("original owner") || reply.contains("cannot restore"),
            "unexpected result: {reply}"
        );
        assert!(resumed.thread_manager.get_thread(worker_id).await.is_err());
        assert!(!second.requests().iter().any(
            |request| request.body_json()["client_metadata"]["thread_id"] == worker_id.to_string()
        ));
    }
    Ok(())
}

#[tokio::test]
async fn same_marketplace_upgrade_restores_the_workers_launch_model() -> Result<()> {
    Box::pin(cold_restore("original", true, false)).await
}

#[tokio::test]
async fn same_role_from_another_marketplace_cannot_restore_the_original_worker() -> Result<()> {
    Box::pin(cold_restore("replacement", false, false)).await
}

#[tokio::test]
async fn out_of_turn_child_reload_preserves_the_workers_launch_model() -> Result<()> {
    Box::pin(cold_restore("original", true, true)).await
}

#[tokio::test]
async fn new_worker_uses_the_current_projects_model() -> Result<()> {
    let home = Arc::new(TempDir::new()?);
    install(home.path(), "original", "Updated package instructions.")?;
    let server = responses::start_mock_server().await;
    let trace = script(&server, "new", "spawn_agent",
        json!({"agent_type":ROLE,"task_name":"fresh","message":"Inspect the project.","fork_turns":"none"})).await;
    let session = Box::pin(
        builder(Some(UPDATED_MODEL))
            .with_home(home)
            .build_with_auto_env(&server),
    )
    .await?;
    session.submit_text_turn("Start the new worker.").await?;
    let id = session
        .thread_manager
        .list_thread_ids()
        .await
        .into_iter()
        .find(|id| *id != session.session_configured.thread_id)
        .context("missing new worker")?;
    let child = session.thread_manager.get_thread(id).await?;
    wait_for_event(&child, |event| matches!(event, EventMsg::TurnComplete(_))).await;
    let sampling = trace
        .requests()
        .into_iter()
        .map(|request| request.body_json())
        .find(|body| body["client_metadata"]["thread_id"] == id.to_string())
        .context("new worker request")?;
    assert_eq!(sampling["model"], UPDATED_MODEL);
    Ok(())
}
