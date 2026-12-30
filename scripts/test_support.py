"""Isolated child processes for replay. Never discover an installed MaaMyGO profile."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def isolated_test():
    with tempfile.TemporaryDirectory(prefix="maamac-test-") as tmp:
        home = Path(tmp).resolve()
        user = home / "user"
        user.mkdir(mode=0o700)
        (home / ".maamac-test").touch(mode=0o600)
        env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
        env.update(MAA_MAC_HOME=str(home), MAA_MAC_TEST="1", HOME=str(user),
                   CFFIXED_USER_HOME=str(user), TMPDIR=str(home))
        yield home, env
