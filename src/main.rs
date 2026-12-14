use anyhow::{Result, bail, ensure};
use magicmtn_provider_e2b::E2bProvider;
use magicmtn_sdk::{
    BoxFuture, InferenceBackend, SandboxBackend,
    plugin::{CredentialSpec, Operation, Value},
    provider_setup::{ConfigurationOption, SetupSpec},
};
use std::sync::Arc;

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let capabilities = magicmtn_provider_e2b::capabilities();
    let setup = SetupSpec {
        options: [
            ("team_id", "E2B team UUID"),
            (
                "templates",
                "JSON object mapping pinned OCI images to E2B template IDs",
            ),
            ("inference_sandbox", "E2B sandbox ID for chat inference"),
            ("inference_port", "Model server port (default 8000)"),
        ]
        .into_iter()
        .map(|(key, description)| {
            (
                key.into(),
                ConfigurationOption {
                    description: description.into(),
                    default: None,
                },
            )
        })
        .collect(),
    };
    magicmtn_provider_framework::run_credentialed_with_setup(
        "e2b",
        env!("CARGO_PKG_VERSION"),
        capabilities,
        CredentialSpec {
            fields: vec!["E2B_API_KEY".into()],
        },
        setup,
        |credential| async move {
            let provider = Arc::new(E2bProvider::from_env(credential));
            let backend = provider.clone();
            let dispatch = move |operation| -> BoxFuture<'static, Value> {
                let provider = provider.clone();
                Box::pin(async move {
                    match operation {
                        Operation::SandboxStatus { sandbox } => {
                            provider.status(&sandbox).await.map(Value::SandboxStatus)
                        }
                        Operation::Infer { request } => {
                            provider.infer(&request).await.map(Value::Inference)
                        }
                        Operation::ComputerCreate {
                            egress,
                            template,
                            ttl_seconds,
                            allocation,
                        } => provider
                            .create_computer(&template, ttl_seconds, &allocation, &egress)
                            .await
                            .map(Value::Sandbox),
                        Operation::SandboxCreate {
                            egress,
                            template,
                            ttl_seconds,
                        } => {
                            let sandbox = if let Some(seconds) = ttl_seconds {
                                ensure!(seconds > 0, "sandbox TTL must be positive");
                                provider
                                    .create_with_ttl(&template, seconds, &egress)
                                    .await?
                            } else {
                                SandboxBackend::create(provider.as_ref(), &template, &egress)
                                    .await?
                            };
                            Ok(Value::Sandbox(sandbox))
                        }
                        Operation::SandboxTerminate { sandbox } => {
                            provider.terminate(&sandbox).await?;
                            Ok(Value::Done)
                        }
                        Operation::SandboxExec {
                            sandbox,
                            command,
                            args,
                        } => provider
                            .exec(&sandbox, &command, &args)
                            .await
                            .map(Value::Text),
                        Operation::SandboxExecBounded {
                            sandbox,
                            command,
                            args,
                            timeout_ms,
                            max_output_bytes,
                        } => provider
                            .exec_bounded(&sandbox, &command, &args, timeout_ms, max_output_bytes)
                            .await
                            .map(Value::Exec),
                        _ => bail!("unsupported E2B operation"),
                    }
                })
            };
            Ok((backend, dispatch))
        },
    )
    .await
}
