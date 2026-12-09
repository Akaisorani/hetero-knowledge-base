use anyhow::{Result, ensure};
use serde_json::Value;

use super::ModelOutputError;

#[derive(Default)]
pub(super) struct Stream {
    pending: Vec<u8>,
    data: Vec<String>,
    output: String,
    stopped: bool,
    done: bool,
}

impl Stream {
    pub(super) fn feed(&mut self, bytes: &[u8]) -> Result<bool> {
        for line in bytes.split_inclusive(|byte| *byte == b'\n') {
            self.pending.extend_from_slice(line);
            if line.ends_with(b"\n") {
                let line = std::mem::take(&mut self.pending);
                let line = std::str::from_utf8(&line)
                    .map_err(|_| ModelOutputError("invalid UTF-8 in chat stream"))?
                    .trim_end_matches(['\r', '\n']);
                if line.is_empty() {
                    self.event()?;
                    if self.done {
                        return Ok(true);
                    }
                } else if let Some(data) = line.strip_prefix("data:") {
                    self.data
                        .push(data.strip_prefix(' ').unwrap_or(data).to_owned());
                }
            }
        }
        Ok(false)
    }

    fn event(&mut self) -> Result<()> {
        if self.data.is_empty() {
            return Ok(());
        }
        let data = std::mem::take(&mut self.data).join("\n");
        if data == "[DONE]" {
            self.done = true;
            return Ok(());
        }
        let event: Value =
            serde_json::from_str(&data).map_err(|_| ModelOutputError("invalid chat event"))?;
        ensure!(
            event.get("error").is_none(),
            ModelOutputError("model returned a chat stream error")
        );
        if let Some(choices) = event["choices"].as_array() {
            for choice in choices {
                ensure!(
                    choice["index"] == 0,
                    ModelOutputError("unexpected chat stream choice")
                );
                if let Some(content) = choice["delta"]["content"].as_str() {
                    ensure!(
                        !self.stopped,
                        ModelOutputError("chat output continued after completion")
                    );
                    self.output.push_str(content);
                }
                if let Some(reason) = choice["finish_reason"].as_str() {
                    ensure!(
                        reason == "stop",
                        ModelOutputError("chat stream stopped before completing its JSON response")
                    );
                    self.stopped = true;
                }
            }
        }
        Ok(())
    }

    pub(super) fn finish(self) -> Result<String> {
        ensure!(
            self.done && self.stopped && !self.output.trim().is_empty(),
            ModelOutputError("incomplete chat event stream")
        );
        Ok(self.output)
    }
}
