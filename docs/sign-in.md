# Sign-in, OIDC, and reverse proxies

Nothing in Heavy Flow is open without sign-in. Every person needs an account, either in Heavy Flow itself, through an OIDC identity provider, or through a trusted reverse proxy in front of Heavy Flow.

## Accounts and roles

Every account has one of two roles:

- **Admin:** sees all traffic pages and can change settings in **Admin**.
- **Viewer:** sees all traffic pages, but cannot open **Admin**.

Local accounts (username and password stored in Heavy Flow) are always enabled, and the last enabled local admin cannot be removed or changed to viewer.

Manage local accounts under **Admin > People and sign-in**:

- User names can use letters, digits, dot, underscore, and hyphen (1 to 64 characters).
- Passwords must be 12 to 512 characters long.
- Changing a user's password or role ends all of their sessions and deletes all of their API tokens.
- Clicking **Lock out** signs the person out at once and pauses their API tokens. Clicking **Let in again** restores sign-in and brings back any tokens that have not expired.

Every signed-in local user can change their own password under **My account**. Changing your password signs you out everywhere else and deletes all of your API tokens.

After 5 wrong password tries, Heavy Flow adds a growing wait between tries (up to 15 minutes). Heavy Flow stores a 90-day device cookie in browsers that signed in before, so a returning browser does not get slowed down by failed tries from another browser.

## Forgotten password or locked out

Password recovery requires terminal access on the machine running Heavy Flow. It never turns sign-in off.

Run this command in your Heavy Flow folder, replacing `nora` with an enabled local admin's user name:

```sh
sudo docker compose exec web python -m app.accounts nora
```

Type the new password twice (12 to 512 characters). This resets the password, signs that account out everywhere, deletes its API tokens, and clears all sign-in wait holds.

If you have not finished first-run setup and the 15-minute setup code expired, run the same command without a user name to print a fresh code:

```sh
sudo docker compose exec web python -m app.accounts
```

## Plain HTTP at home and what that means

By default, Heavy Flow serves plain HTTP on port `8080`. Without `HF_WEB_ORIGIN` set, Heavy Flow allows HTTP only when both of these are true:

- The browser connects from a private LAN or loopback address (`127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `::1`, `fc00::/7`, or `fe80::/10`).
- The address in the browser uses a single-word host name, `.local`, `.lan`, `.home.arpa`, or a private IP address with the port (for example `http://192.168.1.10:8080` or `http://heavy-flow.lan:8080`).

Plain HTTP is fine on a private home network if you understand its limits:

- **Traffic is not encrypted.** Anyone who can capture packets on your network can read your password, cookies, API tokens, and alert URL. Use a password you use nowhere else.
- **Keep port `8080` off the internet.** Do not port-forward it on your router. To listen on one LAN interface only, add `HF_WEB_BIND=192.168.1.10:` to `.env` (keep the trailing colon) and restart.
- **Do not share a host name with an untrusted app.** Browser cookies ignore port numbers, so another HTTP app on the same name could overwrite or read the cookie.
- **OIDC and trusted-proxy sign-in are disabled over HTTP.** Both require HTTPS.

## Turn on HTTPS

Heavy Flow can bring its own [Caddy](https://caddyserver.com) that handles HTTPS. You choose a name. There is no proxy to configure.

1. Pick a name and make it lead to this machine, in your router's DNS or at your domain provider.

   | Name | Certificate |
   | --- | --- |
   | A public name such as `flow.example.com` | From Let's Encrypt, trusted everywhere. Port 80 or 443 of this name must be reachable from the internet. The name appears in public certificate logs. |
   | One word, or a name ending in `.lan`, `.home.arpa`, `.internal` or `.local` | From this install's own authority. Each of your devices has to [trust it once](#trust-the-certificate-of-a-local-name). |
   | A private IPv4 address such as `192.168.1.10` | The same as a local name |

   For a public name that is only reachable at home, [use your own reverse proxy](#use-your-own-reverse-proxy) with a certificate it gets through DNS.

2. Put these two lines in `.env`, next to `compose.yaml`:

   ```sh
   COMPOSE_PROFILES=https
   HF_SITE_NAME=heavy-flow.lan
   ```

3. Apply them. Collection keeps running.

   ```sh
   sudo docker compose up -d --wait
   ```

4. Open `https://heavy-flow.lan` and sign in again. The switch signs everyone out. You can now turn on OIDC.

From now on only ports 80 and 443 answer. Port 80 leads to HTTPS, and port `8080` is closed. `HF_WEB_BIND` applies to 80 and 443 instead, and `HF_WEB_ORIGIN` is ignored.

If something is wrong with the two lines:

- **`COMPOSE_PROFILES-must-contain-https` or `HF_SITE_NAME-is-missing-in-.env`:** one of the two lines is missing or misspelled. Every `docker compose` command stops with this and changes nothing until you correct it.
- **The name is not usable** (with `https://`, a port or capital letters): `up` fails and `sudo docker compose logs prepare` says why. The site stays closed until you correct the name and run `up` again. Collection keeps running.
- **The browser reports an error for a public name:** `sudo docker compose logs caddy` shows what Let's Encrypt answered. Caddy keeps trying.
- **Port 80 or 443 is in use:** another web server runs on this machine. Use [that one](#use-your-own-reverse-proxy) or stop it.

### Turn HTTPS off again

Stop Caddy while both lines are still in `.env`:

```sh
sudo docker compose rm -sf caddy
```

Then remove both lines and apply. The last command removes the two networks that only HTTPS uses. `heavy-flow` is the name of your folder.

```sh
sudo docker compose up -d --wait
sudo docker network rm heavy-flow_edge heavy-flow_front
```

The site is back on `http://SERVER:8080` with your earlier `HF_WEB_BIND` and `HF_WEB_ORIGIN`. Everyone is signed out. OIDC and proxy sign-in stay off without HTTPS, so sign in with a local account. If you save settings in the meantime, turn them on again later.

If you removed the lines first, Caddy keeps ports 80 and 443 and answers with error 502. It cannot reach the site any more. `sudo docker rm -f heavy-flow-caddy-1` removes it.

### Trust the certificate of a local name

Save the certificate of your authority. It is not secret:

```sh
sudo docker compose exec -T caddy cat /https/caddy/pki/authorities/local/root.crt > heavy-flow-root.crt
```

Copy the file to each device by USB stick, file share or AirDrop, then:

- **Windows:** double-click the file, then **Install Certificate > Local Machine > Place all certificates in the following store > Trusted Root Certification Authorities**.
- **macOS:** double-click the file to add it to Keychain Access. Open it there and set **Trust > When using this certificate** to **Always Trust**.
- **iPhone and iPad:** open the file, then **Settings > General > VPN & Device Management** and install the profile. Then turn it on under **Settings > General > About > Certificate Trust Settings**. Both steps are needed.
- **Android:** **Settings > Security and privacy > More security settings > Encryption and credentials > Install a certificate > CA certificate**. The menu names differ between makers. Android then warns that the network may be monitored.
- **Linux (Debian, Ubuntu):** `sudo cp heavy-flow-root.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`. Browsers have their own list: import the file under **Certificates > Authorities** in their settings.

Restart the browser afterwards. If Firefox still warns, import the file in its own certificate settings.

A device that trusts this authority trusts it for **every** website, not just this one. Its private key is in the `https` volume. Anyone who copies that key can imitate any site to your devices. Do not share the volume, and remove the certificate from your devices when you stop using Heavy Flow. It is valid for ten years. Caddy renews the certificate of the site by itself.

Certificates are not part of a backup. See [backup.md](backup.md#https-certificates).

### Details

- Caddy drops every `X-` header a visitor sends, except the two the page needs, and sets the visitor's address and the scheme itself. It keeps no access log. Its error log has no query strings, cookies or tokens.
- Heavy Flow trusts one address, that of Caddy on a private Docker network (`10.231.183.10`). Only Caddy and the site are on it, and it exists only with HTTPS on. Caddy cannot reach the database. If `10.231.183.0/28` is taken by another Docker network, `up` fails with `networks have overlapping IPv4`. If it is part of your own network, those addresses become unreachable from this machine. In both cases set the first three numbers of another range in `.env`, such as `HF_NETWORK=10.77.5`, and run `up` again.
- Heavy Flow sees each visitor's own address over IPv4 and IPv6. The exception is IPv6 link-local addresses (`fe80::`), which Docker replaces with its own. Visitors who use those share one sign-in limit.
- The built-in Caddy does not work with [trusted proxy sign-in](#trusted-proxy-sign-in-authentik-forwardauth-authelia-oauth2-proxy), because it drops identity headers. Use your own proxy for that.

## Use your own reverse proxy

If you already run Caddy, Traefik, nginx, or another reverse proxy, leave `HF_SITE_NAME` unset:

1. Set the exact public origin in `.env` (scheme, host name, and port if not 443, with no trailing slash):

   ```sh
   HF_WEB_ORIGIN=https://flow.example.com
   ```

   `compose.yaml` passes `HF_WEB_ORIGIN` to Heavy Flow as `HEAVY_FLOW_WEB__ORIGIN`.

2. Tell Heavy Flow which reverse proxy IP address is allowed to terminate TLS by setting `HEAVY_FLOW_WEB__TLS_HELPER` on the `web` and `worker` services to the same JSON list of exact IP addresses (for example `["192.168.1.5"]`). Put that in a `compose.override.yaml` file next to `compose.yaml`:

   ```yaml
   services:
     web: &proxy
       environment:
         HEAVY_FLOW_WEB__TLS_HELPER: '["192.168.1.5"]'
     worker: *proxy
   ```

   Never put a Docker bridge default gateway address in `HEAVY_FLOW_WEB__TLS_HELPER`. Heavy Flow ignores default gateways because a gateway can represent every client.

3. Configure your reverse proxy to:
   - Keep the original `Host` header.
   - Replace `X-Forwarded-Proto` with `https`.
   - Append the real client IP address to `X-Forwarded-For`.
   - Remove `X-Authentik-Username` and any other identity header that a client sends.
   - Not log URL query strings.

4. Bind Heavy Flow's own port `8080` so browsers cannot bypass the proxy (for example `HF_WEB_BIND=127.0.0.1:` if the proxy runs on the same host, or restrict port `8080` to the proxy).

5. Restart Heavy Flow:

   ```sh
   sudo docker compose up -d --force-recreate --wait
   ```

Switching from HTTP to HTTPS signs everyone out and marks cookies as `Secure` (`__Host-heavy-flow`).

Note that `HEAVY_FLOW_WEB__TLS_HELPER` only trusts the proxy for HTTPS and client IP forwarding. It does **not** let the proxy sign users in.

## OIDC sign-in (Authentik, Keycloak, and others)

OIDC requires HTTPS. Heavy Flow uses the Authorization Code flow with PKCE (`S256`), `RS256` signed ID tokens, and the scopes `openid profile groups`. All provider endpoints (`authorization_endpoint`, `token_endpoint`, `jwks_uri`) must use HTTPS on the same host and port as the issuer URL.

If your provider's certificate comes from a private authority, save that authority's certificate next to `compose.yaml`, readable for everyone (`chmod 644`), and name it in `.env`:

```sh
HF_CA_FILE=./my-authority.crt
```

Run `sudo docker compose up -d --wait`. Heavy Flow then trusts it for OIDC and alerts, in addition to the public authorities. To list several, put them in one file. Without it, **Test it** only says that the test did not work.

Register this exact callback address in your identity provider:

```text
https://YOUR-SITE/api/session/callback
```

### Fields in Admin > OIDC

| Field | Setting | What to put |
| --- | --- | --- |
| Address | `oidc.issuer` | Exact HTTPS issuer URL from the provider's `/.well-known/openid-configuration` |
| Client ID | `oidc.client_id` | Client ID from your provider |
| Client secret | `oidc.secret` | Client secret (leave empty for a public PKCE client) |
| Groups claim | `oidc.groups_claim` | Name of the ID token claim that lists group names (default `groups`) |
| Group for admins | `oidc.admin_groups` | Group name or names that get Admin (wins over viewer) |
| Group for viewers | `oidc.viewer_groups` | Group name or names that get Viewer |

Anyone who is not in an admin group or a viewer group is refused. If your provider uses another claim name, enter it in **Groups claim** before testing.

### Example: Authentik

1. In Authentik, create an **OAuth2/OpenID Provider** and attach it to an **Application**.
2. Set **Redirect URIs/Origins** to `https://flow.example.com/api/session/callback` (Strict).
3. Under **Advanced protocol settings**, pick an RSA **Signing Key** (`RS256`) and make sure the `openid`, `profile`, and `groups` scopes are included.
4. Copy the **OpenID Configuration Issuer** URL (for example `https://id.example.com/application/o/heavy-flow/`), the **Client ID**, and the **Client Secret** into **Admin > OIDC** in Heavy Flow.
5. Enter your Authentik group names (for example `heavy-flow-admins` and `heavy-flow-viewers`).

### Example: Keycloak

1. In your Keycloak realm, create an **OpenID Connect** client.
2. Set **Valid redirect URIs** to `https://flow.example.com/api/session/callback`.
3. Under **Advanced**, set **Proof Key for Code Exchange Code Challenge Method** to `S256`.
4. Create a client scope named exactly `groups` and add it to the client. Heavy Flow asks for this scope, and Keycloak refuses the sign-in with `invalid_scope` if it is missing. Give it a **Group Membership** mapper with **Token Claim Name** set to `groups`, **Full group path** turned off, and **Add to ID token** turned on.
5. In Heavy Flow **Admin > OIDC**, set **Address** to `https://id.example.com/realms/YOUR-REALM`, paste the **Client ID** and **Client secret**, and enter your Keycloak group names.

### Test and turn on OIDC

1. Fill in the fields in **Admin > OIDC** with **OIDC** still **Off**, and click **Save**.
2. Click **Test it**. Heavy Flow sends your browser to the provider and back, then tells you whether you would enter as an admin or viewer without changing sign-in for anyone else.
3. Once the test passes, switch **OIDC** to **On** and click **Save**.

If you change the provider later, turn OIDC off, save, test again, and turn it back on.

## Trusted proxy sign-in (Authentik ForwardAuth, Authelia, oauth2-proxy)

Trusted proxy sign-in also requires HTTPS. Use it when a reverse proxy in front of Heavy Flow already checks who the user is and sends their user name in a header.

1. Configure your proxy to require sign-in, strip any incoming identity header from the client, and set one dedicated header (such as `X-Authentik-Username`) to the signed-in user name.
2. Open **Admin > People and sign-in**.
3. Switch **A proxy that already checked** to **On**.
4. Fill in:
   - **Address of the proxy** (`proxy.trusted_peer`): exact IP address of the proxy as Heavy Flow sees it. Never enter a shared NAT address or a Docker default gateway (Heavy Flow rejects default gateways).
   - **Header with the name** (`proxy.user_header`): default `X-Authentik-Username`. It must start with `X-` and cannot start with `X-Forwarded-` or `X-CSRF-`.
   - **Who is an admin** (`proxy.admins`): exact user names that get Admin. Every other signed-in user from the proxy gets Viewer.
5. Click **Save**.

Signing out in Heavy Flow ends Heavy Flow's own session cookie; to sign out completely, sign out at the proxy too.

## API tokens

API tokens let scripts and other tools read traffic data from the [API](api.md) without a browser session.

- Only **local accounts** (with a password in Heavy Flow) can create API tokens.
- Open **My account**, click **Make a token**, give it a name (such as `wall-display`), pick how long it lasts (30, 90, 180, or 365 days in the UI; 1 to 365 days in the API), and click **Make it**.
- Copy the token right away. Heavy Flow does not show it again. Each account can hold up to 20 active tokens.
- Tokens are **read-only**. They work on flow `GET` routes (`/api/status`, `/api/overview`, `/api/year`, `/api/hosts/...`, `/api/explore`, `/api/suggest`, `/api/talkers`, `/api/edges`) and cannot change settings or call Admin routes.

Send the token in the `Authorization` header with no cookies:

```sh
read -rs TOKEN   # paste the token, then press Enter
curl -H "Authorization: Bearer $TOKEN" http://192.168.1.10:8080/api/status
```

Never put a token in a URL. Heavy Flow refuses requests that pass `token`, `access_token`, or `api_token` in the query string.

To revoke a token, open **My account** and click **Remove** next to it.
