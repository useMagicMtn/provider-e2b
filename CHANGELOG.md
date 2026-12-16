# Changelog

## [0.3.1](https://github.com/useMagicMtn/provider-e2b/releases/tag/v0.3.1) - 2026-12-16

- Build and test the provider with the published MagicMtn SDK and framework from crates.io. A standalone checkout now contains everything Cargo needs to resolve the pinned dependencies.

## [0.3.0](https://github.com/useMagicMtn/provider-e2b/releases/tag/v0.3.0) - 2026-12-16

Run Linux computers from prepared E2B templates or connect a chat model in a separate E2B sandbox. Install with MagicMtn CLI 1.6.0 or later on Apple Silicon macOS, x86-64 Linux, or ARM64 Linux.

```sh
magic provider install e2b
```

- Map pinned OCI images to E2B templates and run commands with time and output limits.
- Choose restricted or unrestricted internet access within your workspace policy.
- Connect an OpenAI-compatible model server for chat inference.
- Verify team access and rotate API keys without creating a sandbox.

See the [Registry guide](https://magicmtn.ai/registry/e2b) for configuration, billing, and cleanup.
