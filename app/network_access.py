"""Network access policy using the client and scheme supplied by the ASGI server."""

from ipaddress import IPv6Address, ip_address, ip_network
import os


KEY = "access_mode"
HTTPS = "https"
LAN_HTTP = "lan_http"
OPTIONS = [(HTTPS, "HTTPS required"), (LAN_HTTP, "Local network only (HTTP allowed)")]
LAN_RANGES = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


def default_mode():
    return LAN_HTTP if os.environ.get("POS_ACCESS_MODE") == LAN_HTTP else HTTPS


def mode(settings):
    return LAN_HTTP if settings.get(KEY, default_mode()) == LAN_HTTP else HTTPS


def is_local(host):
    try:
        address = ip_address(host)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or any(address in network for network in LAN_RANGES)


def invoice_payment_links_allowed(access_mode, scheme):
    """Check before issuing or accepting an invoice payment link over HTTPS."""
    return access_mode == HTTPS and scheme == "https"
