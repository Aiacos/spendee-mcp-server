"""Small JSON state files for credentials that must outlive the process.

Everything else in this server takes its secrets from the environment and keeps
them in memory, which is the right default — but two things genuinely cannot
survive a restart that way, and both look to the operator like "authentication
expired":

* the **Firebase refresh token**, which Google may rotate on any refresh. The
  rotated value only exists in this process; a restart falls back to whatever
  ``SPENDEE_REFRESH_TOKEN`` was captured by hand, however old that is;
* the **OAuth 2.1 state of this server's own HTTP endpoint** (registered
  clients and issued tokens). ``InMemoryOAuthProvider`` keeps it in dicts, so
  every restart forces the connected client through the login page again.

Writing those to disk is a deliberate, opt-in exception to the "env vars only"
rule: it happens exactly when ``SPENDEE_STATE_DIR`` is set. Files are created
``0600`` inside a ``0700`` directory and written atomically (temp file +
``os.replace``) so a crash mid-write cannot leave a half-parsed credential.

A store that cannot be written is never fatal: persistence is an optimisation
over re-authenticating, so failures are logged once and the server carries on
in memory.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..logging_config import get_logger

logger = get_logger(__name__)

_FILE_MODE = 0o600
_DIR_MODE = 0o700


class StateStore:
    """A single JSON file holding one component's persistent state.

    Constructed with ``path=None`` it is a working no-op, which is what keeps
    persistence optional without sprinkling ``if store is not None`` everywhere.
    """

    def __init__(self, path: Path | None, *, label: str) -> None:
        self._path = path
        self._label = label
        #: Flipped off after the first write failure so a read-only volume
        #: produces one warning, not one per token refresh.
        self._writable = path is not None

    @property
    def enabled(self) -> bool:
        return self._path is not None

    @property
    def path(self) -> Path | None:
        return self._path

    def load(self) -> dict[str, Any]:
        """Return the stored mapping, or ``{}`` for missing/unreadable state."""
        if self._path is None:
            return {}
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            logger.warning("state_read_failed", store=self._label, reason=type(exc).__name__)
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            # A truncated or hand-edited file must not stop the server: the
            # in-memory path still works, it just has to re-authenticate.
            logger.warning("state_corrupt", store=self._label)
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        """Atomically replace the file's contents. Never raises."""
        if self._path is None or not self._writable:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self._path.parent), prefix=f".{self._path.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle)
                os.chmod(tmp_name, _FILE_MODE)
                os.replace(tmp_name, self._path)
            except BaseException:
                # Leave no readable fragment of a credential behind.
                _unlink_quietly(tmp_name)
                raise
        except OSError as exc:
            self._writable = False
            logger.warning(
                "state_write_failed",
                store=self._label,
                reason=type(exc).__name__,
                hint=(
                    "SPENDEE_STATE_DIR is not writable; credentials will not survive a restart. "
                    "Mount a writable volume there."
                ),
            )
            return
        logger.debug("state_saved", store=self._label)


def _unlink_quietly(path: str) -> None:
    """Delete ``path``, ignoring the failure of a cleanup we cannot act on."""
    try:
        os.unlink(path)
    except OSError:  # pragma: no cover - best-effort cleanup
        pass


def build_state_store(directory: str | None, filename: str, *, label: str) -> StateStore:
    """Build a store under ``directory``, or a disabled one when it is unset."""
    if not (directory or "").strip():
        return StateStore(None, label=label)
    return StateStore(Path(directory.strip()).expanduser() / filename, label=label)  # type: ignore[union-attr]


__all__ = ["StateStore", "build_state_store"]
