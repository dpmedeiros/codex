//! Local guide evidence for one complete HTTP sampling request.

use std::collections::HashSet;
use std::path::Path;

use codex_protocol::hooks::GuideRequirement;
use codex_protocol::models::ContentItem;
use codex_protocol::models::ResponseItem;
use serde::Serialize;
use serde_json::Value;
use sha2::Digest;
use sha2::Sha256;
use tokio::io::AsyncReadExt;

const MAX_REQUIREMENTS: usize = 16;
const MAX_REQUEST_REQUIREMENTS: usize = 64;
const MAX_GUIDE_BYTES: usize = 64 * 1024;

pub(crate) fn valid_requirements(requirements: &[GuideRequirement]) -> bool {
    let mut ids = HashSet::new();
    requirements.len() <= MAX_REQUIREMENTS
        && requirements.iter().all(|requirement| {
            valid_label(&requirement.id)
                && valid_label(&requirement.revision)
                && ids.insert(&requirement.id)
                && requirement.path.is_absolute()
                && requirement.sha256.len() == 64
                && requirement
                    .sha256
                    .bytes()
                    .all(|byte| byte.is_ascii_hexdigit())
        })
}

fn valid_label(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

/// Approved requirements frozen before sending the request. The source bytes are
/// used only to compute status within the explicitly configured developer span.
pub struct GuideInputCheck {
    expected_developer_span: String,
    requirements: Vec<(GuideRequirement, PreparedGuide)>,
    caller: String,
    request_id: String,
    attempt: u32,
}

impl GuideInputCheck {
    pub async fn prepare(
        requirements: impl IntoIterator<Item = GuideRequirement>,
        codex_home: &Path,
        developer_span: &str,
        caller: String,
        request_id: String,
        attempt: u32,
    ) -> Option<Self> {
        let mut seen = HashSet::new();
        let mut requirements = requirements
            .into_iter()
            .filter(|requirement| seen.insert(requirement.clone()))
            .take(MAX_REQUEST_REQUIREMENTS)
            .peekable();
        requirements.peek()?;
        if developer_span.is_empty() {
            return None;
        }
        let guide_root = tokio::fs::canonicalize(codex_home.join("guides"))
            .await
            .ok()?;
        let mut statuses = Vec::new();
        for requirement in requirements {
            let prepared = match read_pinned_guide(&guide_root, &requirement).await {
                Some(text) if contains_complete_guide(developer_span, &text) => {
                    PreparedGuide::InDeveloperInstructions
                }
                Some(text) => match serde_json::to_string(&text) {
                    Ok(encoded) => {
                        PreparedGuide::VerifyAbsence(encoded[1..encoded.len() - 1].to_owned())
                    }
                    Err(_) => PreparedGuide::Unknown,
                },
                None => PreparedGuide::Unknown,
            };
            statuses.push((requirement, prepared));
        }
        Some(Self {
            expected_developer_span: developer_span.to_owned(),
            requirements: statuses,
            caller,
            request_id,
            attempt,
        })
    }

    /// A proof of absence needs a complete, visible input. An opaque item may
    /// contain the guide even if the configured developer span doesn't.
    pub fn classify_http_input(&self, input: &[ResponseItem]) -> Option<bool> {
        let saw_developer_span = input.iter().any(|item| match item {
            ResponseItem::Message { role, content, .. } if role == "developer" => {
                content.iter().any(|part| match part {
                    ContentItem::InputText { text } => text == &self.expected_developer_span,
                    _ => false,
                })
            }
            _ => false,
        });
        saw_developer_span.then(|| input.iter().all(plaintext_item))
    }

    /// Bind evidence to the bytes encoded by the HTTP adapter immediately
    /// before transport. Unknown covers substitutions and unexamined context.
    pub fn observe_http_request(
        &self,
        complete_plaintext_input: bool,
        wire: &[u8],
        send_id: String,
    ) -> Option<GuideInputProof> {
        let wire = std::str::from_utf8(wire).ok()?;
        let encoded_span = serde_json::to_string(&self.expected_developer_span).ok()?;
        if !wire.contains(&encoded_span) {
            return None;
        }
        let requirements = self
            .requirements
            .iter()
            .map(|(requirement, prepared)| {
                let status = match prepared {
                    PreparedGuide::InDeveloperInstructions => GuideStatus::Confirmed,
                    PreparedGuide::VerifyAbsence(encoded)
                        if complete_plaintext_input && !wire.contains(encoded) =>
                    {
                        GuideStatus::Absent
                    }
                    PreparedGuide::VerifyAbsence(_) | PreparedGuide::Unknown => {
                        GuideStatus::Unknown
                    }
                };
                (requirement.clone(), status)
            })
            .collect();
        Some(GuideInputProof {
            requirements,
            caller: self.caller.clone(),
            request_id: self.request_id.clone(),
            attempt: self.attempt,
            send_id,
        })
    }
}

enum PreparedGuide {
    InDeveloperInstructions,
    VerifyAbsence(String),
    Unknown,
}

fn plaintext_item(item: &ResponseItem) -> bool {
    match item {
        ResponseItem::Message {
            content,
            encrypted_content: None,
            ..
        } => content
            .iter()
            .all(|part| matches!(part, ContentItem::InputText { .. })),
        ResponseItem::AdditionalTools { .. } => true,
        _ => false,
    }
}

fn contains_complete_guide(span: &str, guide: &str) -> bool {
    span.match_indices(guide).any(|(index, _)| {
        let end = index + guide.len();
        (index == 0 || span[..index].ends_with('\n'))
            && (end == span.len() || guide.ends_with('\n') || span[end..].starts_with('\n'))
    })
}

async fn read_pinned_guide(root: &Path, requirement: &GuideRequirement) -> Option<String> {
    let file_name = requirement.path.file_name()?;
    let path = tokio::fs::canonicalize(&requirement.path).await.ok()?;
    // Guide approvals and file authority both belong to the local user.
    // A declaration cannot name files outside the dedicated guide directory.
    if path != root.join(file_name) || !tokio::fs::metadata(&path).await.ok()?.is_file() {
        return None;
    }
    let mut input = tokio::fs::File::open(path)
        .await
        .ok()?
        .take(MAX_GUIDE_BYTES as u64 + 1);
    let mut contents = Vec::new();
    input.read_to_end(&mut contents).await.ok()?;
    if contents.is_empty()
        || contents.len() > MAX_GUIDE_BYTES
        || !requirement
            .sha256
            .eq_ignore_ascii_case(&format!("{:x}", Sha256::digest(&contents)))
    {
        return None;
    }
    String::from_utf8(contents).ok()
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum GuideStatus {
    Confirmed,
    Absent,
    Unknown,
}

/// No guide text is carried with the response or made available to a hook.
pub struct GuideInputProof {
    requirements: Vec<(GuideRequirement, GuideStatus)>,
    caller: String,
    request_id: String,
    attempt: u32,
    send_id: String,
}

pub(crate) fn command_input(
    mut input: Value,
    requirements: &[GuideRequirement],
    proof: Option<&GuideInputProof>,
    paths: &Value,
) -> Value {
    input["transcript_path"] = Value::Null;
    input["tool_input"] = Value::Null;
    input["paths"] = paths.clone();
    input["guides"] = Value::Array(
        requirements
            .iter()
            .map(|requirement| {
                let status = proof
                    .and_then(|proof| {
                        proof
                            .requirements
                            .iter()
                            .find(|(registered, _)| registered == requirement)
                    })
                    .map_or(GuideStatus::Unknown, |(_, status)| *status);
                serde_json::json!({
                    "id": requirement.id,
                    "revision": requirement.revision,
                    "delivery": status,
                })
            })
            .collect(),
    );
    if let Some(proof) = proof {
        input["caller"] = serde_json::json!({ "agent_id": proof.caller, "kind": "root" });
        input["input_ref"] = serde_json::json!({
            "request_id": proof.request_id,
            "attempt": proof.attempt,
            "send_id": proof.send_id,
        });
    }
    input
}
