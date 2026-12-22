"""Opt-in, environment-driven fault injection at run lifecycle boundaries.

Why this exists
---------------
The custom voxelwise run, the pTFCE adapter and the XCP-D submission all write
several files in sequence.  Every individual write is already atomic, but a
**sequence** of atomic writes is not atomic, and the interesting failures are
the ones that happen *between* two of them:

* the process is killed outright (``SIGKILL`` / power loss) so no in-process
  handler can record anything;
* an exception is raised and an annotation write is attempted on the way out;
* a write itself fails.

Those three shapes cannot be exercised from inside a single pytest process, so
the boundaries that matter are named here and can be armed from the
environment.

Arming requires **two independent opt-ins**
-------------------------------------------
A fault fires only when **both** hold:

1. ``NEUCONN_TXN_RUN_FAULT`` is set and names this point; **and**
2. the process is running inside an active pytest session
   (``PYTEST_CURRENT_TEST`` is present and non-empty).

The second condition is what makes this instrument impossible to trigger from
the shipped application: the fault variable alone is not sufficient, and a
process that is not a pytest session — a Streamlit app, a CLI run, a SLURM job,
a cron job — can never arm a point no matter what its environment contains.
:func:`test_context_active` is the single place that decides, and
:func:`armed_points` returns an empty mapping when it is false, so an armed
variable in a non-test process is inert rather than dangerous.

With neither condition satisfied :func:`fault_point` returns immediately.

Arming syntax
-------------
``NEUCONN_TXN_RUN_FAULT`` holds a comma separated list of ``<point>=<mode>``
entries; the mode defaults to ``raise`` when it is omitted.  The modes are:

``raise``
    raise :class:`InjectedFaultError` -- an in-process exception path.
``kill``
    ``SIGKILL`` this process.  No handler runs, no ``finally`` block runs, no
    buffer is flushed.  This is the hard-kill case.
``exit``
    ``os._exit(70)`` -- an abrupt exit without running ``finally`` blocks.

An unknown point name is simply never reached; an unknown mode raises, so a
typo in a test cannot silently disable a fault.

Scope and honesty
-----------------
This module makes a failure **happen at a chosen boundary**; it does not make
anything atomic, it does not verify a recovery and it makes no claim that the
injected faults are exhaustive.  It is a test instrument.
"""

from __future__ import annotations

import os
import signal
from typing import Dict, Optional

__all__ = [
    "ENV_VAR",
    "PYTEST_ENV_VAR",
    "MODE_EXIT",
    "MODE_KILL",
    "MODE_RAISE",
    "CRASH_EXIT_CODE",
    "InjectedFaultError",
    "armed_points",
    "fault_point",
    "is_armed",
    "test_context_active",
]

#: The first opt-in: the variable that names the armed points.
ENV_VAR = "NEUCONN_TXN_RUN_FAULT"

#: The second opt-in: pytest sets this for every test it runs, and a child
#: process spawned by a test inherits it.  Its absence means "this is not a
#: test session" and no point can be armed.
PYTEST_ENV_VAR = "PYTEST_CURRENT_TEST"

MODE_RAISE = "raise"
MODE_KILL = "kill"
MODE_EXIT = "exit"

#: Exit status of the ``exit`` mode, chosen to match the TXN-CORE crash driver.
CRASH_EXIT_CODE = 70

_KNOWN_MODES = frozenset({MODE_RAISE, MODE_KILL, MODE_EXIT})


class InjectedFaultError(RuntimeError):
    """Raised by the ``raise`` mode at an armed boundary."""


def test_context_active() -> bool:
    """True only inside an active pytest session.

    This is the strict test-only guard: a fault cannot be armed in a process
    that is not a pytest session, whatever its environment contains.
    """
    return bool((os.environ.get(PYTEST_ENV_VAR) or "").strip())


def armed_points() -> Dict[str, str]:
    """The ``point -> mode`` mapping currently armed.

    Returns an empty mapping unless **both** opt-ins hold: the fault variable
    is set **and** :func:`test_context_active` is true.  An unknown mode still
    raises, so a typo in a test cannot silently disable a fault — but only
    inside a test session.
    """
    if not test_context_active():
        return {}
    raw = os.environ.get(ENV_VAR) or ""
    armed: Dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        name, separator, mode = item.partition("=")
        name = name.strip()
        if not name:
            continue
        mode = mode.strip() if separator else MODE_RAISE
        if mode not in _KNOWN_MODES:
            raise ValueError(
                f"{ENV_VAR}: unknown fault mode {mode!r} for point {name!r}; "
                f"known modes are {sorted(_KNOWN_MODES)}"
            )
        armed[name] = mode
    return armed


def is_armed(name: str) -> bool:
    """True when ``name`` is armed (read-only; never fires)."""
    return name in armed_points()


def fault_point(name: str) -> None:
    """Fire the fault armed at ``name``, if any.

    Returns immediately when nothing is armed, which is the only state the
    shipped application ever runs in.
    """
    mode: Optional[str] = armed_points().get(name)
    if mode is None:
        return
    if mode == MODE_KILL:
        # SIGKILL cannot be caught, blocked or ignored: no handler, no
        # ``finally``, no flush.  ``os._exit`` is the belt-and-braces fallback
        # for a platform where the signal is somehow not delivered.
        os.kill(os.getpid(), signal.SIGKILL)
        os._exit(137)
    if mode == MODE_EXIT:
        os._exit(CRASH_EXIT_CODE)
    raise InjectedFaultError(f"injected fault at {name!r} (mode {mode!r})")
