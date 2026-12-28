---
id: multi-user-saas
title: Multi-user & SaaS
sidebar_label: Multi-user SaaS
description: Platform RBAC, opaque sessions, OIDC, tenants, and Postgres cutover
---

# Multi-user & SaaS foundation

> This page is published at [kazma.ai/docs/multi-user-saas/](https://kazma.ai/docs/multi-user-saas/) ([Arabic](https://kazma.ai/ar/docs/multi-user-saas/)).

Kazma ships a **multi-user foundation** (not a full multi-tenant cloud product): local users, roles, opaque sessions, optional OIDC, and shared Postgres storage. Run one active Kazma server. Both the HA Compose file and the Kubernetes deployment specify one replica.

This page is about several people on one Kazma without [Spaces](../guide/spaces). With Spaces on, everyone has a space of their own, and you add people in **Settings → People**.

## Auth modes (login)

| Mode | Use |
|------|-----|
| Shared secret | Single-operator / automation |
| Local user + password | Multi-user without IdP |
| OIDC PKCE | SSO (not once Spaces is on: an OIDC sign-in is then refused) |

## Roles (platform RBAC)

Typical roles: **viewer** · **operator** · **admin**  
Enforced on SaaS and sensitive APIs (`platform_rbac.py`). Tenant spoofing via headers is ignored in production — JWT/session principal wins.

## Data stores for multi-replica

Kazma checks `KAZMA_DATABASE_URL` first, then `DATABASE_URL` if the first is empty. A `postgres://` or `postgresql://` URL selects Postgres. `KAZMA_DB_BACKEND=sqlite` or `KAZMA_DB_BACKEND=postgres` overrides that choice. The Postgres backend stores the following data.

- ConfigStore / settings / platform users  
- Chat sessions  
- Swarm tasks + metrics  
- LangGraph checkpoints (`AsyncPostgresSaver`)  

SQLite remains default for local single-node. See [Postgres & SaaS](../ops/postgres-and-saas).

## Create an admin (bootstrap)

Put in your own name and password. If that name already exists (`Admin` and `admin` count as the same), the call gives that account the new password and role, and turns it back on if it was disabled.

```python
from kazma_core.security.platform_rbac import create_local_user
create_local_user("admin", "long-password-here", role="admin")
```

## UI

- `/login` — User and Secret tabs. **Continue with SSO (OIDC)** appears when the issuer and client ID are set.
- Settings → Account — users / tenants (admin). With Spaces on, add, reset or delete people in **Settings → People**.  
- Account button (bottom of the side menu) — role badge; **Sign out** is in its menu  

## Env checklist

```bash
KAZMA_DATABASE_URL=postgresql://…
KAZMA_PRODUCTION=1
KAZMA_SECRET=…
KAZMA_VAULT_KEY=…
KAZMA_PUBLIC_URL=https://…
KAZMA_OIDC_ISSUER=…          # optional
KAZMA_OIDC_CLIENT_ID=…
KAZMA_OIDC_CLIENT_SECRET=…
```

## Related

- [OIDC setup](../ops/oidc-setup)  
- [Environment variables](../reference/environment-variables)  
- [Production checklist](../ops/production-checklist)  
