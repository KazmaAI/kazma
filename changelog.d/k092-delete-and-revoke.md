## Delete one project, and only that one (2026-12-25)

**Web UI** · Deleting a workspace with its files now works for a cloned repository on Windows, and is refused when the folder also holds Kazma's install or data, the projects folder or another workspace.

Git marks its own files read-only. Windows refused the first one, so the Workspace page and the `file_delete` tool left part of a clone behind. An API key revoked while another key was being made or revoked could come back; it now stays revoked. Tests cover the delete route and the revoke route from start to end.
