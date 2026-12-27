"""Secret Vault tools — LLM-callable functions for encrypted secret management.

These tools are auto-registered by ``NativeSkillLoader`` when the
``secret-vault`` native skill is loaded.  They wrap the ``SecretVault``
singleton (``kazma_core.security.vault``).

Security model:
  - ``vault_store``, ``vault_retrieve``, ``vault_delete`` ask every time
    (``safety.hitl.ALWAYS_HITL_TOOLS``): no YOLO window, grant or task
    approval skips their card.
  - ``vault_list`` — read tier (names + categories only, no values).
  - Kazma's own rows (``security.vault.is_kazma_owned_secret``: settings
    secrets ``cfg:...``, mail and calendar sign-ins) are not the agent's:
    every tool refuses those names before it touches the vault, and the list
    leaves them out. They belong to Settings.

The vault is disabled if ``KAZMA_VAULT_KEY`` is not set; each tool reports an error.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

# The module, not the function: a name bound at import keeps whatever
# ``get_vault`` was when this file was first imported, so a replacement
# (tests, a reset vault) never reaches these tools.
from kazma_core.db.pg_helpers import store_errors
from kazma_core.security import vault as _vault
from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect, effect_unknown
from kazma_core.spaces.connected_accounts import connecting
from kazma_core.spaces.scope import NoSpaceBound


def _refuse_kazma_owned(name: str) -> None:
    """Refuse a name that is one of Kazma's own vault rows, before any effect."""
    if _vault.is_kazma_owned_secret(name):
        raise RefusedBeforeEffect(
            f"Error: '{str(name).strip()}' is one of Kazma's own secrets (a setting, "
            "or a mail or calendar sign-in). It belongs to Settings; the vault "
            "tools cannot read, change or delete it."
        )


async def _open_vault() -> _vault.SecretVault | None:
    try:
        return await asyncio.to_thread(_vault.get_vault)
    except store_errors() as exc:
        raise RefusedBeforeEffect(f"Error: Opening the vault failed ({type(exc).__name__}).") from None


async def vault_store(
    name: str,
    value: str,
    category: str = "general",
    metadata: str = "{}",
) -> str:
    """Store an encrypted secret in the vault.

    Args:
        name: A unique identifier (e.g. "openai_key", "database_password").
        value: The secret value to encrypt and store.
        category: Grouping tag — "llm", "database", "payment", "personal", etc.
        metadata: Optional JSON metadata (non-sensitive, e.g. {"url": "https://api.openai.com"}).

    Returns:
        Success confirmation or error message.
    """
    _refuse_kazma_owned(name)
    vault = await _open_vault()
    if vault is None:
        raise RefusedBeforeEffect("Error: Secret vault is disabled. Set KAZMA_VAULT_KEY to enable.")
    try:
        meta = json.loads(metadata) if isinstance(metadata, str) else metadata
    except (json.JSONDecodeError, TypeError):
        meta = {}
    try:
        # The vault is SQLite: every call off the loop (audit 2026-10-26 AUD-111).
        # The person gives the value now: recorded as theirs (Spaces S4-06).
        with connecting():
            sid = await asyncio.to_thread(vault.store, name, value, category=category, metadata=meta)
        return f"Secret '{name}' stored securely (id={sid}, category={category})."
    except _vault.VaultKeyMismatch:
        raise KnownEffectError("Error: The vault key does not match the stored secrets.") from None
    except RefusedBeforeEffect:
        raise
    except (PermissionError, NoSpaceBound, ValueError, TypeError) as exc:
        raise RefusedBeforeEffect(f"Error: Vault write refused ({type(exc).__name__}).") from None
    except sqlite3.Error as exc:
        raise KnownEffectError(f"Error: storing secret failed ({type(exc).__name__}).") from None
    except Exception as exc:
        # The kind only: the exception's own text can carry the value.
        return effect_unknown(f"Error: Could not confirm storage ({type(exc).__name__}).")


async def vault_retrieve(name: str) -> str:
    """Retrieve a secret from the vault by name.

    This action requires HITL approval — the user will be asked to approve
    before the secret is released.

    **Security note:** The retrieved value enters the conversation context
    (tool result). It will appear in the chat history and any enabled
    tracing. Only retrieve when necessary, and prefer passing the secret
    name to tools that accept ``vault_secret_name`` parameters.

    Args:
        name: The name of the secret to retrieve (e.g. "openai_key").

    Returns:
        The decrypted secret value, or an error/not-found message.
    """
    _refuse_kazma_owned(name)
    vault = await _open_vault()
    if vault is None:
        raise RefusedBeforeEffect("Error: Secret vault is disabled. Set KAZMA_VAULT_KEY to enable.")
    from cryptography.exceptions import InvalidTag

    try:
        value = await asyncio.to_thread(_vault.retrieve_scoped, name, vault, strict=True)
    except (InvalidTag, _vault.SpaceKeyMissing, _vault.VaultKeyMismatch):
        raise RefusedBeforeEffect("Error: The secret exists but cannot be opened with the present key. "
                                  "Do not store it again.") from None
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        raise RefusedBeforeEffect(f"Error: Reading the secret failed ({type(exc).__name__}).") from None
    except Exception:
        raise RefusedBeforeEffect("Error: Could not read the secret.") from None
    if value is None:
        return f"No secret found with name '{name}'."
    # Return the value with a warning that it's sensitive. The HITL gate
    # ensures the user approved this retrieval. The value is needed by the
    # LLM to make authenticated API calls.
    return f"[SECRET — handle with care]\n{value}"


async def vault_list() -> str:
    """List all stored secrets (names and categories, NOT values).

    Returns:
        JSON array of secret metadata, or an error message.
    """
    vault = await _open_vault()
    if vault is None:
        return "Error: Secret vault is disabled. Set KAZMA_VAULT_KEY to enable."
    try:
        rows = await asyncio.to_thread(vault.list_secrets)
    except (sqlite3.Error, OSError, RuntimeError, _vault.VaultKeyMismatch) as exc:
        return f"Error: Listing secrets failed ({type(exc).__name__})."
    # Kazma's own rows are Settings', never the agent's: not listed.
    items = [row for row in rows if not _vault.is_kazma_owned_secret(row.get("name", ""))]
    if not items:
        return "The vault holds none of your secrets."
    return json.dumps(items, ensure_ascii=False, indent=2)


async def vault_delete(name: str) -> str:
    """Delete a secret from the vault by name.

    This action requires HITL approval.

    Args:
        name: The name of the secret to delete.

    Returns:
        Success or error message.
    """
    _refuse_kazma_owned(name)
    vault = await _open_vault()
    if vault is None:
        raise RefusedBeforeEffect("Error: Secret vault is disabled. Set KAZMA_VAULT_KEY to enable.")
    try:
        deleted = await asyncio.to_thread(vault.delete, name)
    except RefusedBeforeEffect:
        raise
    except (PermissionError, NoSpaceBound, ValueError, TypeError) as exc:
        raise RefusedBeforeEffect(f"Error: Vault write refused ({type(exc).__name__}).") from None
    except sqlite3.Error as exc:
        # The SQLite vault deletes with one statement.
        raise KnownEffectError(f"Error: Deleting the secret failed ({type(exc).__name__}).") from None
    except store_errors() as exc:
        return effect_unknown(f"Error: Could not confirm deletion ({type(exc).__name__}).")
    if deleted:
        return f"Secret '{name}' deleted."
    return f"No secret found with name '{name}'."
