---
id: oidc-setup
title: OIDC IdP Setup
sidebar_label: OIDC IdP Setup
description: OIDC IdP Setup — production ops
---

# OIDC / IdP setup (Okta, Auth0, Entra, Keycloak)

> This page is published at [kazma.ai/docs/ops/oidc-setup/](https://kazma.ai/docs/ops/oidc-setup/) ([Arabic](https://kazma.ai/ar/docs/ops/oidc-setup/)).

Kazma uses standard OpenID Connect (authorization code + PKCE).

**Fail-closed:** the callback **verifies** the `id_token` (JWKS for RS/ES/PS,
client secret for HS*). A JWKS miss, `alg: none`, wrong audience, or bad
signature is a 400 — Kazma never mints a session from an unverified JWT.
UserInfo is used only when the IdP omitted `id_token`.

## Kazma env

```bash
KAZMA_PUBLIC_URL=https://kazma.example.com
KAZMA_OIDC_ISSUER=https://YOUR_TENANT.okta.com   # or Auth0/Entra issuer
KAZMA_OIDC_CLIENT_ID=...
KAZMA_OIDC_CLIENT_SECRET=...
# optional overrides
KAZMA_OIDC_REDIRECT_URI=https://kazma.example.com/api/auth/oidc/callback
KAZMA_OIDC_SCOPES="openid profile email"
KAZMA_OIDC_ROLE_CLAIM=role          # or groups / custom claim
KAZMA_OIDC_DEFAULT_ROLE=operator    # viewer | operator | admin
KAZMA_OIDC_TENANT_CLAIM=org         # optional: claim naming the user's Kazma tenant
KAZMA_OIDC_ENDPOINT_HOSTS=          # optional: other hosts your provider uses; see below
# who may sign in (set at least one; see below)
KAZMA_OIDC_ALLOWED_EMAILS=owner@example.com
KAZMA_OIDC_ALLOWED_DOMAINS=example.com
KAZMA_OIDC_ALLOWED_GROUPS=kazma-users
```

## Who may sign in

Without an allowlist, **every account the issuer authenticates** may sign in
and gets the role its claims map to ([Role mapping](#role-mapping)), or
`KAZMA_OIDC_DEFAULT_ROLE` when none maps. Kazma warns about this in its log at
the first SSO sign-in after each start.
That is right only for an issuer whose accounts are all yours. For a public
issuer (Google, a shared Auth0 tenant) name who may:

- `KAZMA_OIDC_ALLOWED_EMAILS`: exact addresses, comma-separated.
- `KAZMA_OIDC_ALLOWED_DOMAINS`: email domains, comma-separated.
- `KAZMA_OIDC_ALLOWED_GROUPS`: group or role names found in the token's
  `groups`, `roles` or `KAZMA_OIDC_ROLE_CLAIM`.

With any of them set, an account none of them names is refused. An email the
IdP marks `email_verified: false` is refused if an email or domain list is set or
when it would be the user's name or id (no `sub`, or no
`preferred_username`). An IdP that sends no `email_verified` is taken at its
word. In that case, use a provider that only people in your organization can
sign in to and allow exact addresses (`KAZMA_OIDC_ALLOWED_EMAILS`) or groups
(`KAZMA_OIDC_ALLOWED_GROUPS`).

Every sign-in also sends a `nonce`, and the `id_token` must carry it back.
`/api/auth/oidc/start` is rate-limited per client address (bucket
`oidc_start`, 10 a minute; `api.rate_limit.oidc_start_per_minute` changes it).

With Spaces on, SSO lets nobody in: Kazma answers "This sign-in is not an
account of this Kazma", and each person needs an account of their own there.

With Spaces off, `KAZMA_OIDC_TENANT_CLAIM` is off by default, and then every OIDC user shares the
`default` tenant. When set, the named claim (up to 64 letters, digits, `.`, `_`,
`-`, beginning with a letter or digit; a one-element list is accepted) is stored in the user's session and every
request runs under that tenant: its secrets, memory, sessions and threads. A
malformed value is ignored and logged; an empty list, or one with several
values, is ignored without a log line. Local users get the same binding from
`tenant_id` on `POST /api/saas/users`.

## Where the provider's addresses may be

The provider's own document names its sign-in, token, userinfo and key-set
addresses. Kazma sends the sign-in code and the client secret there, so it
uses an address only when it is:

- on the issuer's own host and port (Okta, Auth0, Keycloak, Authentik and most others);
- on a host Google or Microsoft is known to use, when your issuer is theirs; or
- on a host you name in `KAZMA_OIDC_ENDPOINT_HOSTS` (Amazon Cognito, for one,
  signs in on a host that is not its issuer's).

Every address must be `https` on the public internet. The one exception is a
provider on your own computer or network, at the issuer's host or one you
named: it may use a private address, and `http` when the issuer itself does.
Redirects are not followed, and a proxy from `HTTPS_PROXY` is not used: Kazma
must be able to reach the provider itself. When sign-in is refused for this,
the log names the host and the setting.

## IdP app registration

| Setting | Value |
|---------|--------|
| Application type | Web / Confidential |
| Grant | Authorization Code |
| Sign-in redirect URI | `KAZMA_OIDC_REDIRECT_URI` if set, otherwise `{KAZMA_PUBLIC_URL}/api/auth/oidc/callback` |
| Sign-out (optional) | `{KAZMA_PUBLIC_URL}/login` |
| PKCE | Enabled (S256) |

### Okta

1. Applications → Create App Integration → OIDC → Web Application  
2. Sign-in redirect: `https://your.host/api/auth/oidc/callback`  
3. Assign users/groups  
4. Optional: add claim `role` = `admin` / `operator` / `viewer` in Authorization Server

### Auth0

1. Applications → Regular Web Application  
2. Allowed Callback URLs: `https://your.host/api/auth/oidc/callback`  
3. Issuer: `https://YOUR_DOMAIN.auth0.com/`  
4. Optional Actions: add `role` to ID token

### Azure Entra ID

1. App registration → Web redirect URI  
2. Issuer: `https://login.microsoftonline.com/{tenant}/v2.0`  
3. Expose roles or use App roles mapped into token

## Kazma login UX

- `/login` shows **Continue with SSO (OIDC)** when OIDC is configured (`/api/auth/status` → `oidc: true`)
- After callback, Kazma mints an **opaque** `kazma-session` with username + role. Don't set `KAZMA_OPAQUE_SESSIONS=0`: SSO then fails with "Opaque sessions required for OIDC" (unless multi-user mode is on, which keeps them on)
- Branding (logo, colors) is configured on the IdP login page — Kazma shows a neutral SSO button

## Role mapping

| IdP claim value | Kazma role |
|-----------------|------------|
| admin, owner, superadmin, administrator | admin |
| operator, user, member, write | operator |
| viewer, read, readonly, guest | viewer |
| (missing, or no value maps) | `KAZMA_OIDC_DEFAULT_ROLE` (`operator` if unset or invalid) |

Kazma takes the first nonempty claim from `KAZMA_OIDC_ROLE_CLAIM` (default `role`), `roles`, then `groups`. A list claim (`groups: ["staff", "admin"]`) is read whole: the highest role any
of its values maps to wins.

## Test

1. Open `/login` → **Continue with SSO (OIDC)**
2. Complete IdP login  
3. Land on `/` with cookie set  
4. `GET /api/auth/me` returns `username` + `role`

