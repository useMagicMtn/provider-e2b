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

Use MagicMtn CLI 1.6.0 or later and a server with computer egress support on Apple Silicon macOS or x86-64 or ARM64 Linux. The package includes Python and the E2B SDK.

## Configure your team

You’ll need your E2B team UUID and [API key](https://e2b.dev/dashboard). Save the key in a private file named `credentials.json` outside your project.

```json
{"E2B_API_KEY":"YOUR_E2B_API_KEY"}
```

Start the standalone server in one terminal.

```sh
magic server start
```

In a second terminal, open the directory containing `credentials.json` and set your team UUID.

```sh
team_id='12345678-1234-4321-8123-123456789abc'
```

Choose computers, chat, or both. Installing, configuring, and verifying the provider creates no billable sandbox. Verification checks the API key’s access to the team. To rotate the key, update the file and repeat your configuration for the same team.

## Configure computers

Prepare an [E2B template](https://e2b.dev/docs/sandbox-template) from the OCI image you want to run. Use the `sandbox` user, a writable `/workspace`, Python 3, and an executable `/usr/local/bin/magicmtn-sandbox-agent`. For this example, allocate 2 vCPUs, 1 GiB of RAM, and 11 GiB of disk.

Replace the image reference with your pinned image digest and the template ID with the ID E2B returned when you built the template.

```sh
image='registry.example.com/agent@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'
template_id='tmpl123'

magic provider configure e2b --local --secret-file ./credentials.json \
  --option team_id="$team_id" \
  --option "templates={\"$image\":\"$template_id\"}"
magic provider verify e2b --local
```

## Run a command

**E2B bills for running sandboxes.** The first command creates a computer with internet access disabled. Keep its ID so you can terminate it even if the command inside the computer fails.

```sh
id=$(magic computer new --local --provider e2b --image "$image" --vcpu 2 --ram 1 --disk 11 --restricted)
echo "$id"
magic computer exec --local "$id" -- /bin/pwd
magic computer terminate --local "$id" --yes
```

Use `--unrestricted` for general internet access when your workspace permits it. The provider rejects policies that require specific HTTPS destinations, including package registries, before starting a sandbox. Public inbound traffic stays disabled in both modes.

## Connect a chat model

For chat, use a separate running E2B sandbox with Python 3, the metadata tag `magicmtn_inference=e2b`, and an OpenAI-compatible model server listening on `127.0.0.1:8000`. The provider calls `/v1/chat/completions`.

Replace the sandbox ID and adjust the port if needed. For both chat and computers, include the `templates` option from the computer example in the same configuration command.

```sh
model_sandbox='yourmodelsandboxid'

magic provider configure e2b --local --secret-file ./credentials.json \
  --option team_id="$team_id" \
  --option inference_sandbox="$model_sandbox" \
  --option inference_port=8000
magic provider verify e2b --local
```

Select `e2b` and the model name served by your endpoint in your SDK host. Terminating a computer leaves the model sandbox running. Stop that sandbox separately in E2B to end its running charges.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and testing and the [changelog](CHANGELOG.md) for releases. This provider is licensed under [Apache 2.0](LICENSE).
