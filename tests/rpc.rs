#[cfg(all(unix, feature = "plugin"))]
#[test]
fn one_process_serves_both_sandbox_and_inference() {
    use std::io::Write;
    use std::os::unix::fs::PermissionsExt;
    use std::process::{Command, Stdio};

    let path = std::env::temp_dir().join(format!("e2b-rpc-{}", uuid::Uuid::new_v4()));
    std::fs::write(
        &path,
        r#"#!/bin/sh
read -r request
test -z "$E2B_API_KEY" || exit 1
case "$request" in
  *'"E2B_API_KEY":"fixture"'*) ;;
  *) exit 1 ;;
esac
case "$request" in
  *'"operation":"infer"'*) printf '%s' '{"model":"served","output":{"message":{"role":"assistant","content":"hello"},"usage":{},"finish_reason":"stop"}}' ;;
  *'"allow_internet_access":false'*) printf '%s' '{"provider_id":"abc123","status":"running","create_time_ms":1,"metadata":{"provider":"e2b","session":"cee98b1a-b843-40f1-97d2-1bfc96c9c676","image":"test","template_id":"tmpl123"}}' ;;
  *) exit 1 ;;
esac
"#,
    )
    .unwrap();
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_magicmtn-provider-e2b"))
        .env("MAGICMTN_E2B_PYTHON", &path)
        .env("E2B_API_KEY", "ambient")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let requests = [
        serde_json::json!({"id":1,"protocol_version":4,"provider":"e2b","credential":{"E2B_API_KEY":"fixture"},"verify_account":false}),
        serde_json::json!({"id":2,"protocol_version":4,"provider":"e2b","operation":{"name":"sandbox_create","arguments":{"template":format!("image:example.com/magic@sha256:{}|cee98b1a-b843-40f1-97d2-1bfc96c9c676", "a".repeat(64)),"ttl_seconds":120,"egress":{"restricted":[]}}}}),
        serde_json::json!({"id":3,"protocol_version":4,"provider":"e2b","operation":{"name":"infer","arguments":{"request":{"model":{"model":"sample","provider":"e2b","version":null,"parameters":{}},"task":"chat","input":{"messages":[{"role":"user","content":"hi"}]}}}}}),
        serde_json::json!({"id":4,"protocol_version":4,"provider":"e2b","operation":{"name":"shutdown"}}),
    ];
    {
        let mut input = child.stdin.take().unwrap();
        for request in requests {
            writeln!(input, "{request}").unwrap();
        }
    }
    let output = child.wait_with_output().unwrap();
    let _ = std::fs::remove_file(path);
    assert!(output.status.success());
    let rows: Vec<serde_json::Value> = output
        .stdout
        .split(|byte| *byte == b'\n')
        .filter(|line| !line.is_empty())
        .map(|line| serde_json::from_slice(line).unwrap())
        .collect();
    assert_eq!(rows.len(), 4);
    assert_eq!(rows[0]["outcome"]["ok"]["kind"], "description");
    assert_eq!(rows[1]["outcome"]["ok"]["kind"], "sandbox");
    assert_eq!(rows[2]["outcome"]["ok"]["kind"], "inference");
    assert_eq!(
        rows[2]["outcome"]["ok"]["value"]["output"]["message"]["content"],
        "hello"
    );
    assert_eq!(rows[3]["outcome"]["ok"]["kind"], "done");
}

#[cfg(feature = "plugin")]
#[tokio::test]
#[ignore = "requires a native archive built by ./package.sh"]
async fn native_archive_installs_offline() {
    use magicmtn_provider_framework::host::Registry;
    let root = tempfile::tempdir().unwrap();
    let archive = format!(
        "dist/e2b-{}-{}-{}.tar.gz",
        env!("CARGO_PKG_VERSION"),
        std::env::consts::OS,
        std::env::consts::ARCH
    );
    let installed = Registry::new(root.path().to_path_buf())
        .unwrap()
        .install(&std::fs::read(archive).unwrap())
        .await
        .unwrap();
    let manifest = installed.manifest;
    assert_eq!(manifest.provider_version, env!("CARGO_PKG_VERSION"));
    assert_eq!(manifest.credential.unwrap().fields, ["E2B_API_KEY"]);
    assert!(manifest.capabilities.supports_creation());
    assert!(
        manifest
            .capabilities
            .setup
            .unwrap()
            .options
            .contains_key("team_id")
    );
}

#[tokio::test]
async fn refuses_destination_allowlists_before_starting_python() {
    use magicmtn_provider_e2b::E2bProvider;
    use magicmtn_sdk::{
        SandboxBackend,
        computer::{Destination, EgressPolicy},
        plugin::CredentialValues,
    };
    let provider = E2bProvider::new("/missing/python", CredentialValues(Default::default()));
    let policy = EgressPolicy::Restricted(vec![Destination::new("example.com", 443).unwrap()]);
    let error = provider.create("unused", &policy).await.unwrap_err();
    assert!(error.to_string().contains("exact TLS"));
}
