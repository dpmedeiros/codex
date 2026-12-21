use anyhow::Context;
use anyhow::Result;
use codex_protocol::models::PermissionProfile;
use codex_protocol::openai_models::ToolMode;
use core_test_support::responses;
use core_test_support::test_codex::test_codex;
use serde_json::Value;
use std::sync::Arc;
use tempfile::TempDir;

#[tokio::test]
async fn reports_the_native_build_in_a_read_only_session_without_a_paired_install() -> Result<()> {
    const TOOL: &str = "conocidex_runtime_identity";
    const MODEL: &str = "gpt-5.5";
    let server = responses::start_mock_server().await;
    let observed = responses::mount_sse_sequence(
        &server,
        vec![
            responses::sse(vec![
                responses::ev_function_call("runtime", TOOL, "{}"),
                responses::ev_completed("lookup"),
            ]),
            responses::sse_completed("finished"),
        ],
    )
    .await;
    let home = Arc::new(TempDir::new()?);
    let session = test_codex()
        .with_home(home)
        .with_model(MODEL)
        .with_model_info_override(MODEL, |model| model.tool_mode = Some(ToolMode::Direct))
        .with_config(|config| {
            config
                .permissions
                .set_permission_profile(PermissionProfile::read_only())
                .unwrap();
        })
        .build_with_auto_env(&server)
        .await?;
    session
        .submit_text_turn("Identify the runtime hosting this session.")
        .await?;
    let samples = observed.requests();
    let tools = samples[0].body_json()["tools"]
        .as_array()
        .context("native tool definitions")?
        .clone();
    let tool = tools
        .iter()
        .find(|item| item["name"] == TOOL)
        .with_context(|| {
            format!(
                "missing native runtime identity tool; completed turn returned {:?}",
                observed.function_call_output_text("runtime")
            )
        })?;
    assert_eq!(tool["type"], "function");
    assert_eq!(tool["strict"], true);
    assert_eq!(tool["parameters"]["type"], "object");
    assert_eq!(tool["parameters"]["additionalProperties"], false);
    assert!(
        tool["parameters"]
            .get("required")
            .is_none_or(|keys| keys.as_array().is_some_and(Vec::is_empty))
    );
    assert!(
        tool["parameters"]["properties"]
            .as_object()
            .is_some_and(|entries| entries.is_empty())
    );
    let output = observed
        .function_call_output_text("runtime")
        .context("runtime tool response")?;
    let info: Value = serde_json::from_str(&output)
        .with_context(|| format!("native identity result: {output}"))?;
    check_identity(&info)
}

fn check_identity(info: &Value) -> Result<()> {
    assert_eq!(info["kind"], "conocidex");
    assert_eq!(info["version"], env!("CARGO_PKG_VERSION"));
    assert!(
        info["version"]
            .as_str()
            .is_some_and(|version| !version.is_empty())
    );
    let revision = info.get("revision").context("missing revision field")?;
    assert_eq!(
        revision.as_str(),
        option_env!("CODEX_BUILD_COMMIT").filter(|value| !value.is_empty())
    );
    assert!(revision.is_string() || revision.is_null());
    Ok(())
}

#[test_case::test_case(ToolMode::CodeMode ; "code_mode")]
#[test_case::test_case(ToolMode::CodeModeOnly ; "code_mode_only")]
#[tokio::test]
async fn reads_the_native_identity_through_each_code_mode_session(mode: ToolMode) -> Result<()> {
    const TOOL: &str = "conocidex_runtime_identity";
    let server = responses::start_mock_server().await;
    let once = std::sync::atomic::AtomicBool::new(false);
    let trace = responses::mount_response_handler(&server, move |request| {
        let reply = if once.swap(true, std::sync::atomic::Ordering::SeqCst) {
            responses::sse_completed("done")
        } else {
            let direct = request.body_json()["tools"].as_array().is_some_and(|tools| tools.iter().any(|item| item["name"] == TOOL));
            let event = if direct {
                responses::ev_function_call("direct", TOOL, "{}")
            } else {
                responses::ev_custom_tool_call("nested", "exec", "const result = await tools.conocidex_runtime_identity({}); text('BUILD_IDENTITY_RESULT=' + JSON.stringify(result));")
            };
            responses::sse(vec![event, responses::ev_completed("requested")])
        };
        responses::sse_response(reply)
    }).await;
    let session = Box::pin(
        test_codex()
            .with_home(Arc::new(TempDir::new()?))
            .with_model("gpt-5.5")
            .with_model_info_override("gpt-5.5", move |model| model.tool_mode = Some(mode))
            .with_config(|config| {
                config
                    .features
                    .enable(codex_features::Feature::CodeModeHost)
                    .unwrap();
                config
                    .permissions
                    .set_permission_profile(PermissionProfile::read_only())
                    .unwrap();
            })
            .build_with_auto_env(&server),
    )
    .await?;
    session
        .submit_text_turn("Identify the current host.")
        .await?;
    let requests = trace.requests();
    if let Some(output) = trace.function_call_output_text("direct") {
        return check_identity(&serde_json::from_str(&output)?);
    }
    let output = requests
        .last()
        .context("missing nested result")?
        .custom_tool_call_output("nested");
    let items = match &output["output"] {
        Value::String(text) => vec![text.as_str()],
        Value::Array(items) => items
            .iter()
            .filter_map(|item| item["text"].as_str())
            .collect(),
        other => anyhow::bail!("unexpected code cell result: {other}"),
    };
    let text = items
        .into_iter()
        .flat_map(str::lines)
        .find_map(|line| line.strip_prefix("BUILD_IDENTITY_RESULT="))
        .with_context(|| format!("identity result missing in {output}"))?;
    let value: Value = serde_json::from_str(text)?;
    check_identity(&value)
}
