# Steps only the owner can do

Qoder can build and deploy everything except the parts that need a person's own login or consent. These are those steps, as I did them on 20 November 2026. They take about ten minutes.

## 1. Connect the cloud agents to moomoo

1. Open <https://qoder.com/cloud> and switch the sidebar to **Forward Mode**.
2. **Vault → Create**, name `moomoo-mcp`.
3. Open the vault, **Add**: credential type **MCP OAuth**, MCP server URL `https://mcp.moomoo.com/mcp`, leave Access Token and OAuth client empty, **Connect**.
4. On moomoo's consent page: sign in with your Moomoo ID, choose the account, keep the default permissions (market data and watchlists), do not grant live-trading or account-order permissions, accept, **Confirm**.
5. Back on the vault page, the credential should show as active.

## 2. Give the desktop tools an API token

6. Open <https://qoder.com/cloud/pat-keys>, **Create token**, and copy it (it is shown once).
7. Save it in the project folder as `.env`, one line: `QODER_PAT=<token>`. The file is git-ignored. Never paste the token into a chat, a prompt or a file under version control.

## 3. Hand back to Qoder

8. Tell Qoder the vault name. It creates the identity, attaches the vault to the agent templates and runs the read-only checks (`docs/RUNBOOK.md`).
