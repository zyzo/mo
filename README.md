# Persistent personal assistant (self-run, free tier)

A persistent agent built on the open-source [Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview) harness, run in one Docker container without LangSmith Agent Server. It reaches mail and calendar through MCP servers you configure, reads and writes your Obsidian vault, schedules its own future work, and talks to you on Telegram. LangSmith's free tier is used only for sampled traces and evals.

## How it works

| Need | How it is met here |
|---|---|
| Durable state | LangGraph's SQLite checkpointer on `data/assistant.db`. A run paused for approval resumes after a restart. |
| Long-term memory | Plain files in `data/memories/` (`AGENTS.md` is loaded into every run). |
| Notes | A clone of your vault's private git repository in `data/vault`, synced every two minutes. The assistant never reads a vault folder on the host directly. |
| Skills | `workspace/skills/*/SKILL.md`, read-only to the agent. |
| Scheduling | A `schedules` table and a 30-second tick; the agent calls `schedule_task` itself. |
| Mail, calendar, more | Tools from the MCP servers in `data/mcp.json`. Nothing provider-specific is built in. |
| Always-on | Chosen MCP tools are polled in plain code. The model runs only when a poll returns something new, a task is due or you send a message. |
| Approvals | Any MCP tool its server has not marked read-only, and file deletes, wait for Approve / Reject in Telegram. |
| Tracing | `LANGSMITH_TRACING_SAMPLING_RATE` (default 0.5) keeps usage under 5,000 traces a month. |

## Setup

1. Copy the example settings and fill them in:

   ```bash
   cp .env.example .env
   ```

   - `MODEL` and the matching API key.
   - `TELEGRAM_BOT_TOKEN`: create a bot with @BotFather in Telegram.
   - `VAULT_GIT_URL`: SSH URL of the private repository that holds your vault (see "Vault repository" below).
   - `TIMEZONE`: for example `Asia/Ho_Chi_Minh`.
   - `LANGSMITH_API_KEY`: from a free LangSmith account. Leave empty and set `LANGSMITH_TRACING=false` to run without tracing.

2. Mail and calendar (optional): see "MCP servers" below.

3. Start it:

   ```bash
   docker compose up -d --build
   ```

4. Message your bot. The first reply is your chat ID: put it in `TELEGRAM_CHAT_ID` and restart with the same command. From then on the bot answers only that chat.

## Using it

- Chat normally in Telegram. Try "what's on my calendar today?", "find my note about X", "remind me at 3pm to call Minh", "every weekday at 8am send me my daily brief".
- With an inbox watch configured, new mail is triaged in the background; you are messaged only when something needs you. Teach it what matters ("newsletters from X are never important") and it records that in `data/memories/AGENTS.md`.
- Local terminal chat that shares the same state: `uv run assistant chat`.
- Logs: `docker compose logs -f`.

## MCP servers

Mail, calendar and any other service are provided by [MCP](https://modelcontextprotocol.io) servers of your choice. Copy `mcp.example.json` to `data/mcp.json` and edit it. The `mcpServers` section is the standard layout used by other MCP clients, so an entry that works elsewhere can be pasted in.

- **Local servers** (`command`, `args`, `env`) are started inside the container, which has `npx` and `uvx`. They receive only the environment variables you list.
- **Remote servers** (`url`, optional `type` of `http` or `sse`, optional `headers`) are reached over the network. Sign-in is by headers only; servers that need an interactive browser login are not supported.
- **Secrets** stay in `.env`: write `${NAME}` anywhere in `mcp.json` and it is filled from the environment. A missing name stops startup with a message.

Check what you get, and what will wait for approval, before starting:

```bash
docker compose run --rm assistant uv run --no-sync assistant tools
```

**Approvals.** A tool runs freely only if its server marks it read-only (the standard `readOnlyHint`). Every other tool waits for your tap. Adjust with name patterns in `approval`: `allow` lets matching tools run freely (for a read tool the server forgot to mark), `require` forces approval. The read-only mark comes from the server itself, so only add servers you trust.

**Watching.** Each `watch` entry polls one read-only tool every `every` seconds (minimum 30) with fixed `args`, in plain code with no model call. The first poll sets a baseline; after that the agent is woken with your `prompt` only when the output contains items that were not there before (JSON list elements, or lines). In `args`, `{now}`, `{now+15m}`, `{now-1d}` and similar become date-times in your timezone. Pick a tool and arguments whose output is stable between polls, or every poll will look new.

A server that fails to start is logged and skipped; the assistant runs without its tools.

**Expiring tokens.** A remote server may carry an `oauth` block (`client_id`, `client_secret`, `refresh_token`, optional `token_url`, Google's by default) instead of fixed headers. The assistant then fetches access tokens itself and refreshes them before they expire, or after a 401.

### Gmail and Google Calendar

`mcp.example.json` is set up for Google's own Gmail and Calendar MCP servers. Setup, once:

1. **Create an OAuth client.** In Google Cloud, use the personal quick setup (https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=web&isAgent=true) or, by hand: enable `gmail.googleapis.com`, `gmailmcp.googleapis.com`, `calendar-json.googleapis.com` and `calendarmcp.googleapis.com`; configure the consent screen with the Gmail (`gmail.readonly`, `gmail.compose`, `gmail.modify`) and Calendar (`calendar.calendarlist.readonly`, `calendar.events.freebusy`, `calendar.events.readonly`, `calendar.events`) scopes; create a **Web application** client with "Use this client for an AI-powered agent" ticked and `http://localhost:8765/` as an authorized redirect URI.
2. **Put the client in `.env`:** `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`.
3. **Sign in, on your Mac** (it needs a browser):

   ```bash
   uv run assistant google-login
   ```

   Open the printed link, sign in, and allow access. The refresh token is written to `.env` as `GOOGLE_OAUTH_REFRESH_TOKEN`.
4. **Use the config:** `cp mcp.example.json data/mcp.json`, check it with `assistant tools`, and restart.

The refresh token keeps working on a server too; copy `.env` along. If Google revokes it (password change, or the app removed at myaccount.google.com/connections), run `google-login` again.

## Vault repository

Notes always travel through a private git repository, on your Mac and on a server alike. The assistant works on its own clone in `data/vault`: it commits, pulls and pushes every two minutes, and the Obsidian Git plugin does the same on your devices.

1. **Put the vault in a private repository.** In the vault folder run `git init`, add a `.gitignore` containing `.obsidian/workspace*`, commit, and push to a new private repository. Install the Obsidian Git community plugin and turn on automatic commit, pull and push.
2. **Give the assistant access to that repository only.** In the project folder:

   ```bash
   mkdir -p data && ssh-keygen -t ed25519 -N "" -f data/vault_deploy_key
   ```

   Add the contents of `data/vault_deploy_key.pub` to the repository as a deploy key with write access.
3. **Set `VAULT_GIT_URL`** in `.env` to the repository's SSH URL. The assistant will not start without it.

If the same note is edited by the assistant and on a device between syncs, the assistant keeps both versions untouched, stops syncing and tells you once in Telegram. Resolve it in the repository and syncing resumes.

## Running on a server

The same container runs on any Linux host with Docker, with no change to the setup.

1. Copy the project to the server, including `.env`, `data/mcp.json` and `data/vault_deploy_key` (or generate a new key there and add it to the repository).
2. Start it: `docker compose up -d --build`.

Run only one copy at a time. Two containers using the same Telegram bot token take messages from each other, so stop the one on your Mac (`docker compose down`) before starting the server.

To carry over conversations, schedules and memory, copy the whole `data/` folder instead of starting empty.

## Tests and evals

```bash
uv run pytest
```

Unit tests use a scripted model and need no keys.

```bash
uv run pytest evals
```

Evals run the real model against fake mail and calendar, untracked, so they use no LangSmith quota.

```bash
EVAL_TRACKED=1 uv run pytest evals
```

Tracked: recorded in LangSmith as a dataset and experiment. Each example counts as a trace.

## Limits to know

- Traces send the content of sampled runs (mail, calendar, notes) to LangSmith.
- A failed run that was not sampled leaves no trace; check the container logs.
- While an approval is waiting in a thread, new messages in that thread are held until you answer it.
- One user only. The bot ignores every chat except `TELEGRAM_CHAT_ID`.
