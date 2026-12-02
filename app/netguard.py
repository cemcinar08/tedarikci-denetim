"""Giden isteklerde SSRF koruması: sunucunun kendisine, bulut meta veri servisine (169.254.169.254) veya
yerel ağ dışı özel adreslere istek atılmasını engeller."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse


def ip_forbidden(ip: str, allow_private: bool = True) -> bool:
    """Saf: bu IP'ye istek atmak yasak mı? Loopback, link-local (meta veri), belirsiz, çoklu yayın ve ayrılmış adresler
    her zaman yasak; özel ağ (10.x, 192.168.x …) yalnızca allow_private=False ise yasak (kurum içi Jira/webhook için)."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return True
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    if a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast or a.is_reserved:
        return True
    return not allow_private and not a.is_global


async def resolve(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({i[4][0] for i in infos})


async def assert_safe_url(url: str, allow_private: bool = True) -> None:
    """Adresin çözümlendiği tüm IP'ler güvenliyse sessiz döner, değilse ValueError."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Geçersiz adres")
    try:
        ips = await resolve(u.hostname)
    except OSError:
        raise ValueError(f"{u.hostname} çözümlenemedi")
    bad = [ip for ip in ips if ip_forbidden(ip, allow_private)]
    if bad or not ips:
        raise ValueError(f"Güvenlik: {u.hostname} iç/yerel bir adrese ({', '.join(bad) or '—'}) çıkıyor; bu adrese istek gönderilmez.")
