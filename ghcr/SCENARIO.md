# Optional Scenario UI deployment

Scenario remains disabled unless explicitly enabled. The native PHP 8.4 roles,
the paired GHCR playbook and the split/site GHCR playbook share the same contract:

- PHP enables the feature and stores the bridge service token in `local.php`.
- One Next.js sidecar per office (and per native FrontOffice client) receives the
  same token and enablement. It does not receive database credentials.
- Apache proxies only `/scenario` and `/scenario/...` to that office's sidecar.
  `/api/...` still reaches PHP. FO and BO use different service names and tokens.
- Secure cookies, the legacy handoff and a fixed `sessionTtl` (480 minutes by
  default) remain in use. These tasks do not enable ZITADEL.
- UI startup waits for backend readiness after the existing sequential database
  initialization/migration tasks. Schema ownership is unchanged.

## Release prerequisites

Use Scenario-capable FO and BO releases with the same core reference. The
deployment preflight checks the enabled backend's bridge service class. Merely
turning the flag on in a release without Scenario code does not add the feature.

The production UI image must be built with **`NEXT_PUBLIC_BASE_PATH=/scenario`**.
This is compiled into Next.js and cannot be fixed by setting a runtime variable.
The playbooks inspect the image's compiled configuration before replacing the
running applications. Use a published `v...` tag or, preferably, an approved digest;
floating `latest`/`stage` and development images are rejected.

Example build from the `scenario-ui` repository (publishing is an operator action):

```sh
docker buildx build --platform linux/amd64,linux/arm64 \
  -f docker/production/Dockerfile \
  --build-arg NEXT_PUBLIC_BASE_PATH=/scenario \
  --tag ghcr.io/monarc-project/scenario-ui:vYOUR_RELEASE --push .
```

Only publish for architectures validated by your release pipeline. No bridge
token or other secret belongs in an image/build argument. `SCENARIO_OFFICE` and
the public origin are supplied per sidecar at runtime.

Each enabled office needs an independent random bridge token of at least 32
characters in Ansible Vault. PHP values use base64 serialization; Compose values
escape dollar signs so the two processes receive identical bytes. Rendered
deployment configuration is private (`0600`) and secret-bearing template tasks
suppress logging and diffs. Docker administrators can still inspect container
environments and must be treated as privileged operators.

## Paired GHCR deployment: separate FO and BO domains

Add to the existing variables file:

```yaml
monarc_ghcr_scenario_fo_enabled: true
monarc_ghcr_scenario_bo_enabled: true
monarc_ghcr_scenario_image: ghcr.io/monarc-project/scenario-ui@sha256:YOUR_APPROVED_DIGEST
monarc_ghcr_scenario_session_ttl: 480
```

Add to the encrypted secrets file:

```yaml
monarc_ghcr_scenario_fo_bridge_token: YOUR_RANDOM_FO_TOKEN
monarc_ghcr_scenario_bo_bridge_token: YOUR_DIFFERENT_RANDOM_BO_TOKEN
```

Run the existing check/deploy commands documented in [README.md](README.md).
The additional services are `scenario-ui-fo` and `scenario-ui-bo`. They have no
published ports and do not join the shared reverse-proxy network. Each office's
Apache proxy can reach its sidecar on the pair's private network. Compose/PHP
configuration, startup/proxy changes and bridge secrets participate in the
deployment fingerprint, so an enabled/disabled change cannot silently reuse the
previous initialization marker.

The UI uses `http://fo` or `http://bo` for ordinary internal API requests. The
current production bridge client requires **HTTPS** for consume/session calls,
so these use `https://FO_DOMAIN/api/scenario/v1/auth/bridge/consume` and the BO
equivalent. Both containers must resolve and reach their public HTTPS endpoints,
and the certificates must be trusted by Node. No insecure TLS override is added.

To roll back, set the relevant enabled flag to `false` and rerun deployment.
PHP denies the feature, the office's Scenario proxy is disabled, and Compose
removes the obsolete sidecar. Assessment data is not deleted. Do not remove an
office's bridge secret independently while leaving the feature enabled.

## Site deployment: FO at `/`, BO at `/bo/`

Per pair, configure:

```yaml
scenario_fo_enabled: true
scenario_image: ghcr.io/monarc-project/scenario-ui@sha256:YOUR_APPROVED_DIGEST
scenario_session_ttl: 480
```

In that pair's Vault entry add `scenario_fo_bridge_token`. Both site preflight
and deployment pass these settings to the paired role.

**BO Scenario cannot currently run under `/bo/`.** Next.js and the Angular
launcher use origin-root `/scenario` URLs, which would collide with FO Scenario
on the same origin. The playbook rejects `scenario_bo_enabled: true` for this
topology instead of deploying a broken or cross-office route. Use the paired
playbook with separate domains for both Scenario workspaces. Supporting a
path-prefixed BO UI requires a coordinated launcher/UI change, not URL rewriting
alone. BO's existing asset-based interface under `/bo/` is unchanged.

## Native PHP installations

The existing `monarcfo` and `monarcbo` roles now invoke `monarc-scenario`: preflight
before application changes and sidecar deployment after migrations/proxy
generation. The UI runs in the same pinned production image; host PHP 8.4 and
host Node.js package choices are unchanged. Docker with Compose 2.20+ must already
be installed, or explicitly set `monarc_scenario_install_docker: true` to use the
signed Docker repository installation tasks.

Set `monarc_scenario_image` to the approved UI pin. For each enabled entry in the
FrontOffice `clients` dictionary, add:

```yaml
scenario_enabled: true
scenario_ui_port: 18681
scenario_public_origin: https://tenant-a.example.org
scenario_bridge_token: YOUR_VAULT_MANAGED_FO_TOKEN
scenario_session_ttl: 480
```

Choose a unique unused port for every client on that host. Ports bind only to
`127.0.0.1`. The per-client PHP configuration and internal Apache virtual host
receive the matching origin/token. The deployment is isolated under
`/opt/monarc-scenario-fo` with Compose project `monarc-scenario-fo`.

For BackOffice:

```yaml
monarcbo_scenario_enabled: true
monarcbo_scenario_ui_port: 18682
monarcbo_scenario_public_origin: https://backoffice.example.org
monarcbo_scenario_bridge_token: YOUR_DIFFERENT_VAULT_MANAGED_BO_TOKEN
monarcbo_scenario_session_ttl: 480
```

Its deployment uses `/opt/monarc-scenario-bo` and a separate Compose project.
Reserve ports independently if FO and BO share a host. Existing client-only
configuration updates preserve the same Scenario configuration fields; use the
full native deployment to change UI flags, ports or Apache routing.

**Before enabling native Scenario, provide root-domain HTTPS routing.** The
legacy native RPX uses aliases such as `/tenant-a` and `/bo`; these cannot host
the current UI. Configure the external TLS reverse proxy so the selected
dedicated hostname forwards its entire root to the corresponding existing
internal Apache virtual host, preserving `Host`. DNS, TLS and this external
dedicated-host mapping are infrastructure prerequisites; these optional tasks
do not replace the legacy RPX/certificate configuration. Preflight rejects
path-containing public origins. Start using the dedicated origin for the legacy
application too, so handoff stays same-origin. Sidecars must reach these HTTPS
origins for both ordinary API and bridge requests.

Disabling a native client removes its sidecar on the next full deployment. When
all office instances are disabled, only that role's managed Compose project is
stopped; no database or application data is removed.

## Validation

From the repository root, using the Ansible controller's Python environment:

```sh
python -m unittest discover -s tests -p 'test_scenario_deployment.py' -v
python -m unittest discover -s tests -p 'test_ghcr*.py' -v
python -m unittest discover -s tests -p 'test_native_configuration.py' -v
```

Opt into disposable local proxy and credential-delivery containers (not an
application/database deployment):

```sh
MONARC_SCENARIO_RUNTIME_TEST=1 \
MONARC_TEST_SCENARIO_IMAGE=YOUR_LOCAL_SCENARIO_IMAGE \
python -m unittest discover -s tests -p 'test_scenario_deployment.py' -v
```

After deploying the chosen pinned releases on an authorized target, check:

1. `/scenario/ready` returns 200 on each enabled origin.
2. Normal legacy login, launch, browser refresh and logout/revocation work in
   each enabled office. A BO session must never grant FO access or vice versa.
3. FO cross-client/cross-analysis access is denied.
4. Disabling an office removes its sidecar and denies Scenario access, while the
   legacy analysis list/main menu still works.

These operator checks need real configured domains and releases. Rendering and
stub-proxy tests do not substitute for an authenticated deployment smoke test.
