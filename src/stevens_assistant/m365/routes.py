"""The three routes and their sign-ins, made together once at the core's start, so that the core
imports no route module (Stevens project, `docs/spec/choices.md`, CH-153)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from stevens_assistant.m365.broker import Broker
from stevens_assistant.m365.config import Layer0Config
from stevens_assistant.m365.errors import SignIn
from stevens_assistant.m365.exchange import Exchange
from stevens_assistant.m365.mgraphctl import Mgraphctl
from stevens_assistant.m365.signins import SignIns
from stevens_assistant.m365.softeria import Softeria


class ProgramRenewals:
    """mgraphctl's and softeria's renewals, which `writes.renew` carries out, so that the read goes
    through `writes` as every call on his account does (project R-122; Stevens project,
    `docs/areas/assistant/design/sign-ins.md`, Interface, `renewals`). `SignIns` is made before
    `Writes`, so the core binds `writes.renew` here once it has made `Writes`; a renewal before
    that raises, and never calls a route itself."""

    def __init__(self) -> None:
        self._renew: Callable[[SignIn], None] | None = None
        self._binding = threading.Lock()

    def bind(self, renew: Callable[[SignIn], None]) -> None:
        """Takes `writes.renew`, once."""
        with self._binding:
            if self._renew is not None:
                raise RuntimeError("the programs' renewals are bound already")
            self._renew = renew

    def of(self, sign_in: SignIn) -> Callable[[], None]:
        """The renewal `SignIns` takes for `sign_in`, which runs `renew` on the calling thread."""

        def renewal() -> None:
            with self._binding:
                renew = self._renew
            if renew is None:
                raise RuntimeError(f"the renewal of {sign_in} ran before writes.renew was bound")
            renew(sign_in)

        return renewal


@dataclass(frozen=True)
class Routes:
    """Owned by the core once given to it: it calls `close` as it ends. `program_renewals` is where
    the core binds `writes.renew`; routes made by hand with renewals of their own may leave it as
    it comes."""

    signins: SignIns
    mgraphctl: Mgraphctl
    softeria: Softeria
    exchange: Exchange
    program_renewals: ProgramRenewals = field(default_factory=ProgramRenewals)

    def close(self) -> None:
        self.softeria.close()


def make_routes(config: Layer0Config, broker: Broker, tell_him: Callable[[str], None]) -> Routes:
    """`tell_him` sends him a message that unasked work brought. Each renewal is the cheapest call that
    reaches Microsoft through its sign-in: for the two programs a read that `writes.renew` makes,
    once the core binds it into `program_renewals`; for the broker a silent token request."""
    routes: list[Routes] = []
    programs = ProgramRenewals()

    def renew_broker() -> None:
        routes[0].exchange.renew()

    renewals = {
        SignIn.MGRAPHCTL: programs.of(SignIn.MGRAPHCTL),
        SignIn.SOFTERIA: programs.of(SignIn.SOFTERIA),
        SignIn.BROKER: renew_broker,
    }
    signins = SignIns(renewals, tell_him)
    routes.append(
        Routes(
            signins=signins,
            mgraphctl=Mgraphctl(config.mgraphctl, signins),
            softeria=Softeria(config.softeria, signins),
            exchange=Exchange(config.exchange, broker, signins),
            program_renewals=programs,
        )
    )
    return routes[0]


def broker_account_file(folder: Path) -> Path:
    """Where the broker keeps which account he signed in with, in the core's folder."""
    return folder / "broker" / "account.json"
