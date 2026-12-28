"""Commands the owner may type himself, such as "run ipconfig". A short fixed list that only shows things.

There is no shell: the program is Windows' own copy, its arguments are a list, and each argument must fit its pattern.
So nothing can be joined on ("&& del ..."), redirected or started in another folder. Everything else is refused with the list."""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass

from secretary.pc import look

_HOST = r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"


@dataclass(frozen=True)
class Typed:
    program: str
    extra: tuple[str, ...] = ()       # always added by code
    allowed: tuple[str, ...] = ()     # switches he may add
    host: bool = False                # needs one address; the only kind that sends anything out


COMMANDS: dict[str, Typed] = {
    "ipconfig": Typed("ipconfig.exe", allowed=("/all",)),
    "systeminfo": Typed("systeminfo.exe"),
    "tasklist": Typed("tasklist.exe", allowed=("/v", "/svc")),
    "hostname": Typed("HOSTNAME.EXE"),
    "whoami": Typed("whoami.exe"),
    "getmac": Typed("getmac.exe"),
    "netstat": Typed("NETSTAT.EXE", allowed=("-a", "-n", "-an", "-o", "-ano")),
    "driverquery": Typed("driverquery.exe"),
    "nvidia-smi": Typed("nvidia-smi.exe"),
    "ping": Typed("PING.EXE", extra=("-n", "4"), host=True),
    "nslookup": Typed("nslookup.exe", host=True),
    "tracert": Typed("TRACERT.EXE", extra=("-d", "-h", "15", "-w", "800"), host=True),
}
NAMES = ", ".join(COMMANDS)


class NotAllowed(ValueError):
    """Not on the list, or with something extra on the line."""


def parse(line: str) -> tuple[Typed, list[str]]:
    words = (line or "").split()
    known = COMMANDS.get(re.sub(r"\.exe$", "", words[0].casefold())) if words else None
    if known is None:
        raise NotAllowed("unknown")
    rest = words[1:]
    if known.host:
        if len(rest) != 1 or not re.fullmatch(_HOST, rest[0]):
            raise NotAllowed("address")
        return known, [*known.extra, rest[0]]
    if any(r.casefold() not in known.allowed for r in rest):
        raise NotAllowed("extra")
    return known, [*known.extra, *rest]


def run(line: str) -> str:
    known, args = parse(line)
    program = look.system_tool(known.program)
    if shutil.which(program) is None:
        return ""
    try:
        return look.run_tool([program, *args], seconds=60)
    except subprocess.TimeoutExpired:
        return ""
