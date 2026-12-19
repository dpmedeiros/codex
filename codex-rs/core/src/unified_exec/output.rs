//! Text retained for one unified exec output stream and the bytes omitted by its collection cap.

use codex_protocol::hooks::BashExecutionFailure;
use codex_protocol::hooks::BashExecutionOutcome;
use codex_protocol::hooks::BashExecutionState;
use codex_utils_head_tail_buffer::HeadTailBuffer;
use codex_utils_head_tail_buffer::format_output_omission_marker;
use codex_utils_output_truncation::TruncationPolicy;
use codex_utils_output_truncation::approx_token_count;
use codex_utils_output_truncation::formatted_truncate_text;
use codex_utils_output_truncation::truncate_text;

#[derive(Clone, Debug, Default, PartialEq)]
pub(crate) struct CapturedStream {
    pub(crate) text: String,
    pub(crate) omitted_bytes: usize,
    pub(crate) lossy_utf8: bool,
}

impl From<&str> for CapturedStream {
    fn from(text: &str) -> Self {
        Self {
            text: text.to_string(),
            omitted_bytes: 0,
            lossy_utf8: false,
        }
    }
}

impl<const N: usize> From<&HeadTailBuffer<N>> for CapturedStream {
    fn from(buffer: &HeadTailBuffer<N>) -> Self {
        let bytes = buffer.to_bytes_with_omission_marker();
        let text = String::from_utf8_lossy(&bytes);
        let lossy_utf8 = matches!(text, std::borrow::Cow::Owned(_));
        Self {
            text: text.into_owned(),
            omitted_bytes: buffer.omitted_bytes(),
            lossy_utf8,
        }
    }
}

impl CapturedStream {
    pub(super) fn execution_outcome(
        &self,
        exit_code: Option<i32>,
        timed_out: bool,
        output_drained: bool,
        earlier_output: bool,
    ) -> BashExecutionOutcome {
        let (state, failure) = match (timed_out, exit_code) {
            (true, _) => (
                BashExecutionState::Failed,
                Some(BashExecutionFailure::Timeout),
            ),
            (false, None) => (BashExecutionState::Unknown, None),
            (false, Some(0)) => (BashExecutionState::Exited, None),
            (false, Some(_)) => (
                BashExecutionState::Exited,
                Some(BashExecutionFailure::NonzeroExit),
            ),
        };
        let collection_truncated = self.omitted_bytes != 0;
        let complete = if collection_truncated || earlier_output || self.lossy_utf8 || timed_out {
            Some(false)
        } else {
            output_drained.then_some(true)
        };
        BashExecutionOutcome {
            state,
            exit_code,
            failure,
            collection_truncated: Some(collection_truncated),
            response_truncated: None,
            earlier_output: Some(earlier_output),
            complete,
        }
    }

    pub(crate) fn render(
        &self,
        policy: Option<TruncationPolicy>,
        original_tokens: Option<usize>,
    ) -> String {
        let truncated = match policy {
            Some(policy) if self.omitted_bytes == 0 => {
                return formatted_truncate_text(&self.text, policy);
            }
            Some(policy) => truncate_text(&self.text, policy),
            None if self.omitted_bytes == 0 => return self.text.clone(),
            None => self.text.clone(),
        };
        let marker = format_output_omission_marker(self.omitted_bytes);
        let notice = if truncated.contains(&marker) {
            String::new()
        } else {
            format!("{marker}\n")
        };
        if policy.is_none_or(|policy| self.text.len() <= policy.byte_budget()) {
            if notice.is_empty() {
                return truncated;
            }
            return format!("{notice}{truncated}");
        }
        let tokens = original_tokens.unwrap_or_else(|| approx_token_count(&self.text));
        format!("Warning: truncated output (original token count: {tokens})\n{notice}\n{truncated}")
    }
}
