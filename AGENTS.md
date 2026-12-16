# Agent Development Guide

## Coding style

Use the [Google Rust Guide].

## Setup and commands

See [CONTRIBUTING.md](CONTRIBUTING.md) for complete setup and release instructions. Local builds need the sibling `provider-sdk` SDK checkout and an ignored `.cargo/config.toml` copied from `.cargo/config.toml.example`. Python tests need the pinned SDK installed from `requirements.lock` in `.venv`.

- Build: `cargo build --locked`
- Rust tests, including RPC dispatch: `cargo test --locked`
- Targeted Rust test: `cargo test --locked <test_name>`
- Python bridge tests: `.venv/bin/python -m unittest discover -s tests`
- Rust formatting: `cargo fmt --check` (apply with `cargo fmt`)
- Lint: `cargo clippy --locked --all-targets -- -D warnings`
- Library without the RPC executable: `cargo check --locked --lib --no-default-features`
- Package: `./package.sh`

Run checks relevant to the change. For runtime changes, run both Rust and Python tests because the adapter spans both languages. These tests use fakes and allocate no cloud resources; report live validation separately.

## Repository structure

- `src/main.rs`: combined sandbox and inference RPC entry point.
- `src/lib.rs`: provider traits, capabilities, request validation, and bounded Python subprocess execution.
- `src/e2b_bridge.py`: E2B SDK adapter, embedded in the Rust binary with `include_str!`; rebuild the binary after editing it.
- `tests/rpc.rs`: combined RPC dispatch test using a substitute bridge.
- `tests/test_bridge.py`: SDK request mapping and remote command wrapper tests.
- `package.sh`: executable archive and checksum manifest generation.
- `README.md`: short project overview; `CONTRIBUTING.md`: maintainer and operational details.

## Compatibility and runtime changes

- Preserve the advertised sandbox and chat inference contracts. Inference uses a separately managed model-serving sandbox; it is not part of the session sandbox lifecycle.
- Preserve sandbox identity checks against the session, pinned OCI image, and prepared E2B template metadata. Keep existing image mappings stable.
- Keep command arguments literal, output and execution bounded, and SDK errors sanitized. Do not log credentials, prompts, or raw SDK exceptions.
- A host timeout can leave the remote outcome unknown. Do not introduce automatic replay of uncertain operations.
- Keep capability discovery independent of Python and credentials. Keep library builds working with default features disabled.
- Keep `Cargo.lock` and the Python SDK pin stable unless a dependency change is part of the task. Do not commit `.cargo/config.toml`, `.venv/`, `target/`, `dist/`, or Python bytecode caches.

[Google Rust Guide]: https://google.github.io/styleguide/rustguide.html
