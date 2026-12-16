# Contributing to the E2B provider

## Set up a checkout

Use Rust 1.100 with rustfmt and Clippy, Python 3.13, and uv 0.13.10. Cargo downloads [magicmtn-sdk](https://crates.io/crates/magicmtn-sdk) and [magicmtn-provider-framework](https://crates.io/crates/magicmtn-provider-framework) from crates.io. Run these commands from the repository root.

```sh
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python --require-hashes -r requirements.lock
. .venv/bin/activate
cargo build --locked
```

## Change the provider

- `src/main.rs` declares the credential and setup options and dispatches sandbox and inference requests. Discovery must work without credentials, Python, or network access.
- `src/lib.rs` validates requests, implements the SDK traits, and starts a bounded subprocess for each bridge call. Library users can disable default features and pass the interpreter path and broker credential to `E2bProvider::new`.
- `src/e2b_bridge.py` translates requests to E2B SDK calls. Rust embeds it at compile time. Rebuild after editing it. The bridge receives credentials on stdin. Keep secrets, command text, prompts, and raw upstream errors out of diagnostics.
- Setup checks team access with a read-only metrics request. The canonical team UUID identifies the account across key rotations. Keep only nonsecret connection settings in the setup response.

Keep template mappings stable. A request uses `image:<pinned OCI reference>|<session UUID>`. Creation checks the template, session metadata, private ingress, workspace, agent, and Python. Requests with an explicit computer allocation also verify CPU, memory, and disk. Check identity again before operating on a saved sandbox. Require an explicit egress policy and reject any policy E2B cannot enforce.

The default library lifetime is 300 seconds. Requested lifetimes range from 1 to 86,400 seconds, subject to E2B account limits. Execution passes literal arguments in `/workspace` and caps each output stream at 16 KiB and execution at 30 seconds. The bridge deadline is 75 seconds and the response limit is 1 MiB. If a request times out, inspect remote state before retrying. Creation uses the session UUID as its idempotency key.

Chat uses a separate model sandbox. Preserve message and tool handling, usage counts, and finish reasons when changing the response mapping.

## Run checks

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo check --locked --lib --no-default-features
.venv/bin/python -m unittest discover -s tests
```

The RPC tests use a substitute bridge and the Python tests mock E2B. Add coverage for new request mappings, rejected inputs, and failure paths. For live validation, use a development team and the [README walkthrough](README.md#run-a-command). Check status, argument quoting, timeouts, and cleanup. Test chat independently with a tagged model sandbox.

## Update dependencies

To upgrade the MagicMtn crates, adjust the version requirements in `Cargo.toml` as needed and run `cargo update -p magicmtn-sdk -p magicmtn-provider-framework`. Review the changes to `Cargo.lock` and run the checks above.

Pin direct Python dependencies in `requirements.txt`. Regenerate the hash lock with the command below, review the changes, and update the runtime import check in `scripts/build-runtime.py` when the E2B Python SDK version changes.

```sh
uv pip compile --universal --generate-hashes --python-version 3.13 requirements.txt -o requirements.lock
```

## Build and test a package

```sh
./package.sh
cargo test --locked --test rpc native_archive -- --ignored
```

The native archive in `dist/` contains the executable, Apache license, manifest, and a private Python runtime with the E2B SDK and CA certificates. The SDK host test installs it in a temporary directory and checks discovery. Build on Apple Silicon macOS, x86-64 Linux, or ARM64 Linux. Use the same new package version for all three targets and preserve previously published versions.
