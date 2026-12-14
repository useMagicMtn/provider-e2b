//! E2B sandboxes and optional inference from a model server inside an E2B sandbox.
use anyhow::{Context, Result, bail, ensure};
use magicmtn_sdk::plugin::{Capabilities, CredentialValues, SandboxOperation};
use magicmtn_sdk::{
    BoxFuture, ExecResult, InferenceBackend, InferenceRequest, InferenceResponse, ProviderSandbox,
    SandboxBackend, SandboxState, ScpDirection,
};
use magicmtn_sdk::{
    computer::EgressPolicy,
    provider_setup::{ConfiguredConnection, ProviderSetup},
};
use serde_json::{Value, json};
use std::{path::Path, process::Stdio, sync::Arc, time::Duration};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
};
use uuid::Uuid;

const BRIDGE: &str = include_str!("e2b_bridge.py");
const MAX_BRIDGE_BYTES: u64 = 1024 * 1024;

fn computer_offering() -> magicmtn_sdk::computer::ComputerOffering {
    magicmtn_sdk::computer::ComputerOffering {
        id: "linux-2cpu-1gib-11gib".into(),
        os: magicmtn_sdk::computer::OperatingSystem::Linux,
        ram_mib: 1024,
        vcpu: 2,
        min_disk_gib: 11,
        max_disk_gib: 11,
    }
}

pub fn capabilities() -> Capabilities {
    let mut capabilities = Capabilities::sandbox(vec![
        SandboxOperation::Create,
        SandboxOperation::Status,
        SandboxOperation::Terminate,
        SandboxOperation::Exec,
        SandboxOperation::ExecBounded,
    ])
    .with_egress();
    capabilities.computer_offerings = vec![computer_offering()];
    capabilities.inference_tasks = vec!["chat".into()];
    capabilities
}

#[derive(Clone, Debug)]
pub struct E2bProvider {
    python: String,
    credential: Arc<CredentialValues>,
}

impl E2bProvider {
    pub fn new(python: impl Into<String>, credential: CredentialValues) -> Self {
        Self {
            python: python.into(),
            credential: Arc::new(credential),
        }
    }
    pub fn from_env(credential: CredentialValues) -> Self {
        Self::new(
            std::env::var("MAGICMTN_E2B_PYTHON").unwrap_or_else(|_| "python3".into()),
            credential,
        )
    }

    async fn create_request(
        &self,
        template: &str,
        ttl_seconds: u32,
        check_shape: bool,
        egress: &EgressPolicy,
    ) -> Result<ProviderSandbox> {
        ensure!(
            (1..=86_400).contains(&ttl_seconds),
            "E2B sandbox TTL must be 1 to 86400 seconds"
        );
        let internet = match egress {
            EgressPolicy::Unrestricted => true,
            EgressPolicy::Restricted(destinations) if destinations.is_empty() => false,
            EgressPolicy::Restricted(_) => {
                bail!("E2B cannot enforce exact TLS destination allowlists")
            }
        };
        let (image, session) = image_spec(template)?;
        Ok(serde_json::from_value(self.call(json!({
            "operation":"create", "image":image, "session":session.to_string(), "ttl_seconds":ttl_seconds,
            "check_shape":check_shape,"allow_internet_access":internet
        })).await?)?)
    }

    async fn call(&self, mut request: Value) -> Result<Value> {
        request["credential"] = serde_json::to_value(self.credential.as_ref())?;
        let settings = [
            "PATH",
            "SSL_CERT_FILE",
            "MAGICMTN_E2B_TEAM_ID",
            "MAGICMTN_E2B_TEMPLATES",
            "MAGICMTN_E2B_INFERENCE_SANDBOX",
            "MAGICMTN_E2B_INFERENCE_PORT",
        ];
        let mut child = Command::new(&self.python)
            .args(["-I", "-c", BRIDGE])
            .env_clear()
            .envs(
                settings
                    .into_iter()
                    .filter_map(|key| std::env::var_os(key).map(|v| (key, v))),
            )
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .context("could not start E2B Python runtime")?;
        let mut input = child.stdin.take().context("E2B bridge stdin missing")?;
        let output = child.stdout.take().context("E2B bridge stdout missing")?;
        let value: Value = tokio::time::timeout(Duration::from_secs(75), async {
            input.write_all(&serde_json::to_vec(&request)?).await?;
            drop(input);
            let mut bytes = Vec::new();
            output
                .take(MAX_BRIDGE_BYTES + 1)
                .read_to_end(&mut bytes)
                .await?;
            ensure!(
                bytes.len() as u64 <= MAX_BRIDGE_BYTES,
                "E2B bridge response too large"
            );
            ensure!(child.wait().await?.success(), "E2B bridge failed");
            serde_json::from_slice(&bytes).context("invalid E2B bridge response")
        })
        .await
        .context("E2B operation timed out; remote outcome may be unknown")??;
        if let Some(error) = value.get("error").and_then(Value::as_str) {
            let code = match value.get("code").and_then(Value::as_str) {
                Some("invalid_request") => magicmtn_sdk::plugin::ErrorCode::InvalidRequest,
                Some("unsupported_operation") => {
                    magicmtn_sdk::plugin::ErrorCode::UnsupportedOperation
                }
                _ => magicmtn_sdk::plugin::ErrorCode::UpstreamUnavailable,
            };
            return Err(magicmtn_sdk::plugin::ProviderError {
                code,
                retryable: false,
                message: error.into(),
            }
            .into());
        }
        Ok(value)
    }
}

fn image_spec(template: &str) -> Result<(&str, Uuid)> {
    let (image, session) = template
        .strip_prefix("image:")
        .and_then(|s| s.rsplit_once('|'))
        .context("E2B requires image:<pinned OCI reference>|<session UUID>")?;
    let (_, digest) = image
        .rsplit_once("@sha256:")
        .context("OCI image must be pinned by SHA-256")?;
    ensure!(
        digest.len() == 64
            && digest
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()),
        "invalid OCI digest"
    );
    ensure!(
        image.len() <= 512
            && image
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"/_.:@-".contains(&b)),
        "invalid OCI image"
    );
    let session = Uuid::parse_str(session).context("invalid session UUID")?;
    ensure!(!session.is_nil(), "nil session UUID");
    Ok((image, session))
}

fn validate_sandbox(sandbox: &ProviderSandbox) -> Result<()> {
    ensure!(
        sandbox.provider_id.len() <= 128
            && !sandbox.provider_id.is_empty()
            && sandbox
                .provider_id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit()),
        "invalid E2B sandbox ID"
    );
    let metadata = sandbox
        .metadata
        .as_ref()
        .context("missing E2B sandbox metadata")?;
    ensure!(
        metadata["provider"] == "e2b"
            && metadata["session"]
                .as_str()
                .and_then(|s| Uuid::parse_str(s).ok())
                .is_some()
            && metadata["image"].as_str().is_some()
            && metadata["template_id"].as_str().is_some(),
        "invalid E2B sandbox metadata"
    );
    Ok(())
}

impl ProviderSetup for E2bProvider {
    fn configure<'a>(
        &'a self,
        options: &'a std::collections::BTreeMap<String, String>,
    ) -> BoxFuture<'a, ConfiguredConnection> {
        Box::pin(async move {
            let connection: ConfiguredConnection = serde_json::from_value(
                self.call(json!({"operation":"configure","options":options}))
                    .await?,
            )?;
            connection.validate()?;
            Ok(connection)
        })
    }

    fn verify(&self) -> BoxFuture<'_, String> {
        Box::pin(async move {
            Ok(serde_json::from_value(
                self.call(json!({"operation":"verify_account"})).await?,
            )?)
        })
    }
}

impl SandboxBackend for E2bProvider {
    fn create<'a>(
        &'a self,
        template: &'a str,
        egress: &'a EgressPolicy,
    ) -> BoxFuture<'a, ProviderSandbox> {
        self.create_with_ttl(template, 300, egress)
    }
    fn create_computer<'a>(
        &'a self,
        template: &'a str,
        ttl_seconds: u32,
        allocation: &'a magicmtn_sdk::computer::ComputerAllocation,
        egress: &'a EgressPolicy,
    ) -> BoxFuture<'a, ProviderSandbox> {
        Box::pin(async move {
            ensure!(
                computer_offering().supports(allocation),
                "unsupported E2B computer allocation"
            );
            self.create_request(template, ttl_seconds, true, egress)
                .await
        })
    }
    fn create_with_ttl<'a>(
        &'a self,
        template: &'a str,
        ttl_seconds: u32,
        egress: &'a EgressPolicy,
    ) -> BoxFuture<'a, ProviderSandbox> {
        Box::pin(self.create_request(template, ttl_seconds, false, egress))
    }
    fn status<'a>(&'a self, sandbox: &'a ProviderSandbox) -> BoxFuture<'a, SandboxState> {
        Box::pin(async move {
            validate_sandbox(sandbox)?;
            Ok(serde_json::from_value(
                self.call(json!({"operation":"status","sandbox":sandbox}))
                    .await?,
            )?)
        })
    }
    fn terminate<'a>(&'a self, sandbox: &'a ProviderSandbox) -> BoxFuture<'a, ()> {
        Box::pin(async move {
            validate_sandbox(sandbox)?;
            self.call(json!({"operation":"terminate","sandbox":sandbox}))
                .await?;
            Ok(())
        })
    }
    fn exec<'a>(
        &'a self,
        sandbox: &'a ProviderSandbox,
        command: &'a str,
        args: &'a [String],
    ) -> BoxFuture<'a, String> {
        Box::pin(async move {
            let result = self
                .exec_bounded(sandbox, command, args, 30_000, 16_384)
                .await?;
            ensure!(
                !result.timed_out,
                "E2B command timed out; do not replay automatically"
            );
            ensure!(
                result.exit_code == Some(0),
                "E2B command exited with {:?}: {}",
                result.exit_code,
                result.stderr
            );
            Ok(result.stdout)
        })
    }
    fn exec_bounded<'a>(
        &'a self,
        sandbox: &'a ProviderSandbox,
        command: &'a str,
        args: &'a [String],
        timeout_ms: u64,
        max_output_bytes: usize,
    ) -> BoxFuture<'a, ExecResult> {
        Box::pin(async move {
            validate_sandbox(sandbox)?;
            ensure!(
                (1..=30_000).contains(&timeout_ms) && (1..=16_384).contains(&max_output_bytes),
                "invalid exec limits"
            );
            ensure!(
                !command.is_empty()
                    && command.len() <= 256
                    && !command.starts_with('-')
                    && !command.contains('\0'),
                "invalid program"
            );
            ensure!(
                args.len() <= 32
                    && args
                        .iter()
                        .all(|arg| arg.len() <= 2048 && !arg.contains('\0')),
                "invalid arguments"
            );
            Ok(serde_json::from_value(
                self.call(json!({
                    "operation":"exec", "sandbox":sandbox, "command":command, "args":args,
                    "timeout_ms":timeout_ms, "max_output_bytes":max_output_bytes
                }))
                .await?,
            )?)
        })
    }
    fn ssh<'a>(&'a self, _sandbox: &'a ProviderSandbox) -> BoxFuture<'a, ()> {
        Box::pin(async { bail!("interactive E2B SSH is unsupported") })
    }
    fn scp<'a>(
        &'a self,
        _sandbox: &'a ProviderSandbox,
        _local: &'a Path,
        _remote: &'a Path,
        _direction: ScpDirection,
    ) -> BoxFuture<'a, ()> {
        Box::pin(async { bail!("E2B file transfer is unsupported") })
    }
}

impl InferenceBackend for E2bProvider {
    fn infer<'a>(&'a self, request: &'a InferenceRequest) -> BoxFuture<'a, InferenceResponse> {
        Box::pin(async move {
            ensure!(request.task == "chat", "unsupported E2B inference task");
            ensure!(
                request.model.provider.as_deref().is_none_or(|p| p == "e2b"),
                "incorrect inference provider"
            );
            ensure!(
                !request.model.model.trim().is_empty() && request.model.version.is_none(),
                "invalid inference model"
            );
            let input = magicmtn_sdk::chat::normalize_input(&request.input)?;
            ensure!(
                input
                    .as_object()
                    .is_some_and(|o| o.keys().all(|k| k == "messages" || k == "tools")),
                "unsupported chat input field"
            );
            let parameters = if request.model.parameters.is_null() {
                json!({})
            } else {
                request.model.parameters.clone()
            };
            ensure!(
                parameters
                    .as_object()
                    .is_some_and(|o| o.keys().all(|k| matches!(
                        k.as_str(),
                        "temperature"
                            | "top_p"
                            | "max_tokens"
                            | "stop"
                            | "seed"
                            | "response_format"
                            | "tool_choice"
                    ))),
                "unsupported inference parameter"
            );
            let raw = self.call(json!({"operation":"infer","model":request.model.model,"input":input,"parameters":parameters})).await?;
            Ok(InferenceResponse {
                model: raw["model"]
                    .as_str()
                    .context("missing served model")?
                    .into(),
                output: raw["output"].clone(),
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn requires_pinned_image_and_session() {
        let good = format!(
            "image:example.com/magic@sha256:{}|cee98b1a-b843-40f1-97d2-1bfc96c9c676",
            "a".repeat(64)
        );
        assert!(image_spec(&good).is_ok());
        assert!(image_spec("image:ubuntu:latest|cee98b1a-b843-40f1-97d2-1bfc96c9c676").is_err());
        assert!(image_spec(&good.replace("cee98b1a-b843-40f1-97d2-1bfc96c9c676", "bad")).is_err());
    }
}
