# Fresh-account deployment and authorized rule changes

Treat this as a deployment checklist, not a turnkey installer or permission to send requests. The Skill contains no trading runtime, token or cloud resource. Never execute the desktop script inside cloud roles: their Bash permission remains denied.

## Fresh owner: establish an explicit mapping first

1. Obtain human authorization for the intended paper account and deployment scope. Do not substitute another account or business layer after a denial.
2. Have the human provide QODER_PAT through their local .env/environment and complete Moomoo OAuth in a human-controlled Forward Vault. Never read/echo/copy PAT or OAuth tokens into chat, prompts, command arguments, package, logs or Git. Vault IDs are references, not secrets; metadata status unknown does not prove OAuth success. trade:write is not established as paper-only; consent stays human-controlled.
3. Under separate authorization, use the actual qca identity ensure helper with a human-chosen external ID to create/reuse an enabled normal business Identity. Obtain actual IDs from returned resources, not invented strings or a previous owner's account. Vault list is discovery only.
4. Create three new standalone Forward templates with the approved role systems, complete YAML appendix, accessible Environment and exact role permissions. No Coordinator is required. Read every saved field back; retain request/readback evidence without secrets.
5. Have the human remap run_cycle.IDENTITY and TEMPLATES; qca.CHILDREN/COORDINATOR/ENVIRONMENT and attachment restrictions; YAML account ID/name/calendar/pinned trend and applicable values; approved Vault references; and any scheduler/plist paths/IDs. This package does not authorize or perform those edits. Do not reuse the original owner's IDs.
6. Bind Vault only to the three active templates after remapping, preserving other bindings. qca attach-vault without --template currently defaults to all four known templates, including the historical Coordinator: do not use that default. A new arbitrary --template is rejected until the human-approved mapping changes.
7. Check saved systems byte-for-byte/hash, unchanged explicit allowlists and deny defaults, ownership/bindings, then effective Session config with separately authorized read-only smoke tests. Saved config alone does not prove runtime denial, account guards or cancellation safety.
8. Run an authorized no-execute cycle during an ordinary current session, inspect raw detail/recomputed exposure/targets and ensure no Executor exists. Only a subsequent explicit execution/scheduling authorization can enable trading. Do not create schedules or call run-now as a “read-only” test.

Original identifiers for provenance, not copyable defaults:

| Mapping | Original source value |
|---|---|
| run_cycle.IDENTITY | idn_967d26fac17269791757a810 |
| Researcher | tmpl_8f7fcb9f8a5dcb66f5ed39f4 |
| Auditor | tmpl_2926c2a70e0c237f830318f2 |
| Executor | tmpl_e2a6d7cd572743c35a9df9d3 |
| Historical qca Coordinator | tmpl_2fa348ebeaf9167fd2e125c4 |
| Historical qca Environment | env_00vzie5x85jwh479vzqw |

## CLI capability gap — do not invent commands

Inspect tools/qca.py make_parser/validate_arguments and docs/RUNBOOK.md. For deployment it supports identity ensure, vault list, template attach-vault and session run. It additionally exposes whoami (a template-list authentication probe, not user identity), schedule create/list/pause/unpause/run-now, runs get and legacy ledger pull. **It has no template-create, template-system-update or session-cancel CLI subcommand.** Ledger import functions in source are not necessarily exposed CLI commands.

qca --dry-run is offline preview with no HTTP/local file writes. run_cycle --no-execute is different: remote research/account reads and local persistence still occur. Existing qca/run_cycle changes are not to be edited without explicit human authorization.

## Locally verified Forward API/tool shape

Local source: the installed Qoder Cloud Agents 1.3.0 references/forward-tool-catalog.md and forward-workflows.md, plus project handoff/reports/005-documentation.json, 006-templates.json, 007-templates.json, 014-templates.json. These were read locally; no online API/schema retrieval was made for this package. At future execution time inspect the current authorized tool schema before sending anything.

Typed Forward create_forward_template requires name, model and non-blank environment_id. For this project also explicitly supply system, tools and mcp_servers; use no Coordinator roster (omit multiagent). Optional vault_ids binds existing human-prepared Vaults. Creation saves a template, not a Session. Schematic field shape, NOT an executable request and NOT actual resource IDs:

```json
{
  "name": "human-approved-role-name",
  "model": "human-selected-supported-model",
  "environment_id": "<returned-human-owned-environment-id>",
  "system": "<complete-generated-role-prompt-and-YAML-appendix>"
}
```

This shows the documented minimal field shape, not a deployable safe trading configuration. Supply the complete human-approved policy object arrays as well:

| Field | Verified typed shape and project restriction |
|---|---|
| mcp_servers | Array of objects with type=url, name=moomoo, url=https://mcp.moomoo.com/mcp; no credential headers/authorization_token. |
| tools built-in entry | Object with type=agent_toolset_20260401, enabled_tools=[Read, Glob, Grep], default_config disabled/always_deny, and full named configs array. |
| tools MCP entry | Object with type=mcp_toolset, mcp_server_name=moomoo, permission_policy.type=always_deny, and full role-specific named configs array. |
| configs entries | Objects with name, enabled and permission_policy.type; enabled/always_allow for permitted names and disabled/always_deny for denied names. |
| vault_ids | Array of actual existing human-prepared Vault IDs when explicitly authorized; never token bytes. |

Preserve empty managed capabilities and absent browser/custom tools. Use the exact lists in the permissions reference and existing named-denial policy, never a partial allowlist example as the whole deployment.

Typed update_forward_template requires template_id and supports system-only partial updates. The historical system-only request shape is:

```json
{"template_id":"<returned-human-owned-template-id>","system":"<complete-generated-prompt-text>"}
```

Omit tools/model/environment/Vault/skills/roster fields unless separately authorized to change them. Supplied arrays replace entire fields; do not send empty/null fields copied from a read response. Read back template_id, exact UTF-8 system bytes/hash and all unrelated policy/binding fields. Timestamps created_at/updated_at changed in past saves; do not treat those as permission changes or claim unexposed numeric historical version pins. Saved templates can differ from effective Identity/Session configuration.

The local qca transport confirms Forward HTTP base https://api.qoder.com/api/v1/forward and POST /templates/{template_id} with GET readback for partial Vault-map updates; report 007 also records actual typed system-only updates. Do not conflate HTTP and typed MCP bodies: local documentation notes public HTTP uses MCP server type http and Vault-ID-keyed vaults, whereas typed MCP uses type url and vault_ids. The present qca CLI does not expose template creation/system update. Use a separately authorized available Forward create/update tool/API after schema inspection, not fabricated qca commands or general HTTP to bypass a role's cloud tool policy.

## Change a rule without silent drift

1. Pause future triggers only with human authorization; resolve any active/uncertain Executor separately. Record reason, intended rule change, resource mapping and previous hashes.
2. Have the owner change YAML and bump version. Source prompts require their own explicit authorization; do not add a rule in chat or the Skill. Revalidate pinned trend/calendar for the new window.
3. Under explicit local-build authorization, generate complete deployed prompts using tools/build_prompts.py. It generates all four files, including historical Coordinator; that does not require reactivating/updating the Coordinator cloud resource. Run deterministic local tests without secrets/network.
4. Under explicit template-write authorization, minimally update system on the three active templates. Compare full generated text and readback hashes; verify every unrelated model, tool policy, Environment, Vault/file/Skill binding stayed unchanged. Report any mismatch; do not widen limits or permissions to get a pass.
5. Under explicit remote-read/local-log authorization, run a normal-session run_cycle no-execute cycle and review the complete research/audit chain, code arithmetic and actual absence of Executor. Offline qca dry-run cannot replace this check.
6. Ask the owner to separately approve any production execution/resumption. Keep unresolved approval TTL, risk-check target baseline, fallback, cancellation, concurrency and effective-policy gaps visible.

Do not label the archive tested upload/runtime compatibility. Its one-top-folder SKILL.md/frontmatter/references layout is structurally Cloud Agents-compatible only; the package is a local desktop-orchestrator operations reference.
