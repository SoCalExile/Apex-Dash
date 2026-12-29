# Apex QRF Relay (Cloudflare Worker)

This tiny relay sits between Apex Dash and your Discord **#qrf** channel. Members press **CONNECT DISCORD** in Dash once; after that, every QRF alert checks with Discord that they are *still* in the server (and still have the org member role). If someone leaves or is kicked, their panic button stops working right away, and nobody else has to change anything.

- Free: Cloudflare Workers free tier allows 100,000 requests per day.
- The real #qrf webhook stays on Cloudflare. It is never on members' PCs.
- No servers to host, nothing to install for members.

## What you need
- A Discord account that can manage the Apex server (Manage Server + create webhooks).
- A free Cloudflare account: https://dash.cloudflare.com/sign-up
- Node.js on your PC (only for the `npx wrangler` commands): https://nodejs.org

## Step 1 - Create the Discord app (2 min)
1. Open https://discord.com/developers/applications and click **New Application**. Name it e.g. `Apex QRF`.
2. On **General Information**, copy the **Application ID** (= `DISCORD_CLIENT_ID`).
3. Open **OAuth2**, click **Reset Secret**, and copy the **Client Secret** (= `DISCORD_CLIENT_SECRET`). Keep it private.
4. Still under **OAuth2 > Redirects**, click **Add Another** and enter
   `https://apex-qrf-relay.<your-subdomain>.workers.dev/callback`
   (You will know the exact address after Step 3; you can come back and fix it then.) Click **Save Changes**.

## Step 2 - Add the bot to your server (1 min)
1. In the same app, open **Bot** and click **Reset Token**. Copy the **Bot Token** (= `DISCORD_BOT_TOKEN`). Keep it private.
2. Open **OAuth2 > URL Generator**, tick **bot**, leave **all permissions unticked** (the bot only needs to *see* the member list), copy the generated URL, open it, and add the bot to the Apex server.
3. In Discord, turn on **User Settings > Advanced > Developer Mode**. Then right-click the server icon > **Copy Server ID** (= `DISCORD_GUILD_ID`).
4. Optional: right-click the org member role > **Copy Role ID** (= `REQUIRED_ROLE_ID`). If set, members must have this role.
5. Optional: copy the @QRF role ID (= `QRF_ROLE_ID`, e.g. `1501585865837908159`) so real alerts ping the QRF squad.

## Step 3 - Create the #qrf webhook and deploy (2 min)
1. In Discord: **#qrf > Edit Channel > Integrations > Webhooks > New Webhook > Copy Webhook URL** (= `DISCORD_WEBHOOK_URL`).
2. In a terminal, go into this `qrf-worker` folder and run:
   ```
   npx wrangler login
   npx wrangler deploy
   ```
   (Optional: edit `wrangler.toml`, uncomment `[vars]` and fill in the non-secret IDs first.)
3. Wrangler prints your public address, e.g. `https://apex-qrf-relay.yourname.workers.dev`. Make sure Step 1.4 uses exactly that address + `/callback`.

## Step 4 - Add the secrets
Run each line and paste the value when asked (nothing is shown while typing):
```
npx wrangler secret put DISCORD_CLIENT_SECRET
npx wrangler secret put DISCORD_BOT_TOKEN
npx wrangler secret put DISCORD_WEBHOOK_URL
npx wrangler secret put TOKEN_SECRET
```
For `TOKEN_SECRET`, paste a long random string (32+ characters), e.g. from `openssl rand -hex 32`. Changing it later signs everyone out, and they just press CONNECT DISCORD again.

If you did not use `[vars]`, add the IDs in the Cloudflare dashboard: **Workers & Pages > apex-qrf-relay > Settings > Variables and Secrets** - `DISCORD_CLIENT_ID`, `DISCORD_GUILD_ID`, and optionally `REQUIRED_ROLE_ID`, `QRF_ROLE_ID`, `ORG_NAME`.

Check it: open `https://apex-qrf-relay.yourname.workers.dev/health` in a browser. You should see `{"ok":true,"org":"Apex Dynamics"}`.

## Step 5 - Share with the org
Post the public address in your private org Discord:
> Apex Dash QRF: open **CONFIG > ADD-ONS > DISCORD QRF**, paste `https://apex-qrf-relay.yourname.workers.dev` as the **Org Relay URL**, tap **SAVE**, then **CONNECT DISCORD** and **Authorize**.

The address contains no secrets, so it is safe to share inside the org.

## Removing someone's access
- Kick or remove them from the Discord server (or remove the required role). Their next QRF press is refused.
- If the signing secret ever leaks, set a new `TOKEN_SECRET`; everyone reconnects with CONNECT DISCORD.

## Endpoints (for reference)
| Endpoint | Purpose |
|---|---|
| `GET /health` | `{ok, org}` |
| `GET /login?port=8765&state=<nonce>` | Starts Discord sign-in (called by Dash) |
| `GET /callback` | Discord returns here; checks membership; sends Dash a signed personal token |
| `POST /alert` | `Authorization: Bearer <token>`, body `{test, embed}`; re-checks membership, then posts to #qrf |

## Wave 2 - Org relay (beacons, interdiction alerts, party fleet health, op rosters)

The same Worker now also serves the shared org features behind the Dash **ORG** button. Members use the
**same Org Relay URL and the same CONNECT DISCORD sign-in** as QRF - there is no second login.

To update an existing relay, redeploy from this folder:

    npx wrangler deploy

`wrangler.toml` now binds one SQLite-backed Durable Object (`ORG_RELAY`) that stores the shared
beacons, alerts, parties and ops. No new secrets are needed. If the binding is missing, `/org/*` still
answers but keeps its data only in memory.

Every `/org/*` request needs `Authorization: Bearer <personal token>` from the Discord sign-in. Guild
membership is re-checked at most every 5 minutes per member, writes are limited to 120 per minute per
member, and expired entries are pruned on every request.

| Endpoint | Purpose |
|---|---|
| `GET /org/health` | `{ok, org_relay: 1}` |
| `GET /org/beacons` / `POST /org/beacons` | List visible beacons / broadcast `{type, visibility, location, ship, note, friends}` |
| `POST /org/beacons/<id>/apply` | Respond: `{callsign, ship, location}` |
| `POST /org/beacons/<id>/accept` | Requester accepts `{applicant_uid}` and opens the live session |
| `POST /org/beacons/<id>/telemetry` | Session member shares `{location, ship}` |
| `POST /org/beacons/<id>/close` | Close (optionally `{stars, tag}` to rate the other pilot) |
| `GET /org/interdictions` / `POST /org/interdictions` | List / flag `{from, to, threat, note, ttl_min}` (same corridor is merged) |
| `POST /org/interdictions/<id>/clear` | Clear an alert you flagged |
| `POST /org/party/create`, `join`, `push`, `leave` | Party room code, e.g. `APEX-42`; push a wingman snapshot |
| `GET /org/party?code=APEX-42` | Wingman health cards (members silent for 30 s are dropped) |
| `GET /org/ops` / `POST /org/ops` | List ops / create `{title, time, rally, leader, role, ship}` |
| `POST /org/ops/<id>/join`, `ready`, `leave`, `delete` | Claim or change a role, toggle ready, leave, leader removes the op |
