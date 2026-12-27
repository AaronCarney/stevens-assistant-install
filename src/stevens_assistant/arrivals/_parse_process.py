"""One call run in a process of its own, stopped when it overruns its time (arrivals design, "Hidden
text": the parse budget). A parse in pure Python cannot be stopped from its own thread, so it runs
in a child process, which is killed on time-out.

The child is started by `spawn` on every platform, as Windows must, so that what is tested here is
what runs on his laptop. The function and its argument are pickled to the child, so the function
must be importable by name, and the program's main module must start nothing when imported."""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable
from multiprocessing.connection import Connection
from typing import cast

_SPAWN = multiprocessing.get_context("spawn")


class CallNotCompleted(Exception):
    """The call raised, its process ended without an answer, or it overran its time."""


def _child[A, R](sending: Connection, function: Callable[[A], R], argument: A) -> None:
    """Runs in the child: says it has started, then sends the call's result or what it raised."""
    sending.send(("started", None))
    try:
        result = function(argument)
    except BaseException as error:  # Whatever stops the call, it has not completed.
        sending.send(("raised", f"{type(error).__name__}: {error}"))
    else:
        sending.send(("done", result))
    finally:
        sending.close()


def _receive(receiving: Connection, expected: str, seconds: float) -> object:
    if not receiving.poll(seconds):
        raise CallNotCompleted(f"no answer within {seconds} seconds")
    try:
        kind, value = cast(tuple[str, object], receiving.recv())
    except (EOFError, OSError) as error:
        raise CallNotCompleted("the process ended without an answer") from error
    if kind != expected:
        raise CallNotCompleted(f"the call raised {value}")
    return value


def call_within[A, R](function: Callable[[A], R], argument: A, seconds: float) -> R:
    """`function(argument)`, run in a process of its own. Raises `CallNotCompleted` where the call
    raises, its process ends without an answer, or it gives no answer within `seconds` of starting.
    Starting the process has its own `seconds`, so that a slow start is not taken from the call."""
    receiving, sending = _SPAWN.Pipe(duplex=False)
    process = _SPAWN.Process(target=_child, args=(sending, function, argument), daemon=True)
    try:
        process.start()
        # The child holds its own end; closing this one lets a child that dies be seen as EOF.
        sending.close()
        _receive(receiving, "started", seconds)
        return cast(R, _receive(receiving, "done", seconds))
    finally:
        # Killed whether or not it answered: freeing a large tree can take longer than building it.
        if process.is_alive():
            process.kill()
        if process.pid is not None:
            process.join()
            process.close()
        sending.close()
        receiving.close()
