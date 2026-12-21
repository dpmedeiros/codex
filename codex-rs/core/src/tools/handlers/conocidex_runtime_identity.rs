use super::multi_agents_common::function_arguments;
use super::parse_arguments;
use crate::tools::context::ToolInvocation;
use crate::tools::context::boxed_tool_output;
use crate::tools::registry::CoreToolRuntime;
use crate::tools::registry::ToolExecutor;
use codex_tools::JsonSchema;
use codex_tools::JsonToolOutput;
use codex_tools::ResponsesApiTool;
use codex_tools::ToolName;
use codex_tools::ToolSpec;
use serde::Deserialize;
use serde_json::json;
use std::collections::BTreeMap;

pub(crate) const TOOL_NAME: &str = "conocidex_runtime_identity";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {}

pub(crate) struct ConocidexRuntimeIdentity;

impl ToolExecutor<ToolInvocation> for ConocidexRuntimeIdentity {
    fn tool_name(&self) -> ToolName {
        ToolName::plain(TOOL_NAME)
    }

    fn supports_parallel_tool_calls(&self) -> bool {
        true
    }

    fn spec(&self) -> ToolSpec {
        ToolSpec::Function(ResponsesApiTool {
            name: TOOL_NAME.to_owned(),
            description: "Report the Conocidex build hosting this session.".to_owned(),
            strict: true,
            defer_loading: None,
            parameters: JsonSchema::object(BTreeMap::new(), None, Some(false.into())),
            output_schema: None,
        })
    }

    fn handle(&self, invocation: ToolInvocation) -> codex_tools::ToolExecutorFuture<'_> {
        Box::pin(async move {
            let _: Arguments = parse_arguments(&function_arguments(invocation.payload)?)?;
            Ok(boxed_tool_output(JsonToolOutput::new(json!({
                "kind": "conocidex",
                "version": env!("CARGO_PKG_VERSION"),
                "revision": option_env!("CODEX_BUILD_COMMIT").filter(|value| !value.is_empty()),
            }))))
        })
    }
}

impl CoreToolRuntime for ConocidexRuntimeIdentity {}
