<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/logo-dark.svg">
    <img src=".github/assets/logo-light.svg" alt="MagicMtn logo" width="180" height="180">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/useMagicMtn/provider-e2b" alt="Apache 2.0 license"></a>
  <a href="https://github.com/useMagicMtn/provider-e2b/actions/workflows/ci.yml"><img src="https://github.com/useMagicMtn/provider-e2b/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center"><a href="https://magicmtn.ai/registry/e2b">View in the Provider Registry</a> &nbsp;•&nbsp; <a href="CONTRIBUTING.md">Contributing</a></p>

# E2B provider for MagicMtn

Run Linux computers from [E2B templates](https://e2b.dev/docs/sandbox-template) and chat with a model running in a separate E2B sandbox.

```sh
magic provider install e2b
```

The package includes Python and the E2B SDK. Use a MagicMtn CLI and server with computer egress support on Apple Silicon macOS or x86-64 or ARM64 Linux.

## Configure your team

Save your [E2B API key](https://e2b.dev/dashboard) in a private file named `credentials.json` outside your project.

```json
{"E2B_API_KEY":"YOUR_E2B_API_KEY"}
```

Prepare an E2B template from the same OCI image you plan to run. Use the `sandbox` user with a writable `/workspace`, Python 3, and an executable `/usr/local/bin/magicmtn-sandbox-agent`. For the standard computer size, use 2 vCPUs, 1 GiB of RAM, and 11 GiB of disk.

Start your standalone server with `magic server start`. In another terminal, replace the example team UUID, image digest, and template ID with yours. Use the template ID returned by E2B when you built the template.

```sh
team_id='12345678-1234-4321-8123-123456789abc'
image='registry.example.com/agent@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'
template_id='tmpl123'

magic provider configure e2b --local --secret-file ./credentials.json \
  --option team_id="$team_id" \
  --option "templates={\"$image\":\"$template_id\"}"
magic provider verify e2b --local
```

Verification checks team access without starting a computer. To rotate the key, repeat configuration with a new key for the same team.

## Run a command

The following example starts a computer with internet access disabled, checks its working directory, and terminates it. E2B bills for running sandboxes.

```sh
id=$(magic computer new --local --provider e2b --image "$image" --vcpu 2 --ram 1 --disk 11 --restricted)
magic computer exec --local "$id" -- /bin/pwd
magic computer terminate --local "$id" --yes
```

Use `--unrestricted` when your workload needs general internet access and your workspace permits it. If a policy requires specific HTTPS destinations, including package registries, the provider rejects the request before starting a sandbox. Public inbound traffic stays disabled in both modes.

## Connect a chat model

Run an OpenAI-compatible model server inside a separate E2B sandbox with Python 3 and the metadata tag `magicmtn_inference=e2b`. The provider calls `/v1/chat/completions` on loopback port 8000. Add `--option inference_sandbox=SANDBOX_ID` to the configure command and use `--option inference_port=PORT` for another port. For chat alone, omit the templates option.

Select `e2b` and the model name served by your endpoint in your SDK host. Manage the model sandbox separately. Terminating a computer leaves the model running.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and testing. This provider is licensed under [Apache 2.0](LICENSE).
