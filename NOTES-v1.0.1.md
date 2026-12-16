# v1.0.1 — the address shown is the address you used

**Fix.** The dashboard's `ipv4` came from a routing-table guess (a UDP connect to 8.8.8.8),
which picks one interface. On a multi-homed host — Ethernet on one subnet, Wi-Fi on another,
plus a VPN tunnel — that is often not the interface the browser is actually on, so the
header, the uptime card and the service links could show an address that does not answer.

`ipv4` is now the local address of the accepted socket: the page reports the address your
request arrived on, so it matches whichever network you opened it from. The Services tab
builds its links with the same value. `/api/stats` also carries `ipv4_all`, the live list of
every non-loopback IPv4 with its interface name, and the Uptime card and detail view list
them. Nothing is cached from boot: both come from `psutil.net_if_addrs()` on every poll.

Verified on a multi-homed Mac mini: the same server reported loopback to a loopback request
and the matching LAN address to a request on each of its two LAN interfaces, with all live
addresses listed in `ipv4_all`.

Everything else is as in v1.0.0 — see that release for the description, the full dependency
list and the disclaimer. `python3 tests/verify.py` — 13/13.
