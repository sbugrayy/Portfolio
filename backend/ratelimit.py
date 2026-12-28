"""
ratelimit.py — Sohbet uçları için istek sınırı (bellekte, tek süreç).

Ziyaretçi başına dakikalık ve günlük, site genelinde günlük sınır uygular; böylece tek kişi ya da
bot, LLM kotasını tüketemez. Adresler yalnız bellekte tutulur, loglanmaz.
"""

import ipaddress
import threading
import time
from collections import deque

_MINUTE, _DAY = 60, 86_400


def visitor_key(forwarded_for: str | None, peer: str | None) -> str:
    """Ziyaretçi adresi. Öndeki Caddy, X-Forwarded-For'u gerçek adresle yazar (dışarıdan geleni
    siler); bu yüzden son değer güvenilirdir. IPv6'da bir ev/hat /64 aldığı için ağ sayılır."""
    raw = (forwarded_for or "").split(",")[-1].strip() or (peer or "")
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return raw or "bilinmeyen"
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class RateLimiter:
    def __init__(self, per_minute: int, per_day: int, total_per_day: int, clock=time.monotonic):
        self.per_minute, self.per_day, self.total_per_day = per_minute, per_day, total_per_day
        self._clock = clock
        self._lock = threading.Lock()
        self._visitors: dict[str, deque[float]] = {}
        self._total: deque[float] = deque()

    def check(self, visitor: str) -> int:
        """İzin varsa isteği sayar ve 0 döner; yoksa kaç saniye sonra deneneceğini döner."""
        now = self._clock()
        with self._lock:
            self._expire(now)
            hits = self._visitors.get(visitor, deque())
            waits = []
            recent = [t for t in hits if t > now - _MINUTE]
            if len(recent) >= self.per_minute:
                waits.append(recent[0] + _MINUTE - now)
            if len(hits) >= self.per_day:
                waits.append(hits[0] + _DAY - now)
            if len(self._total) >= self.total_per_day:
                waits.append(self._total[0] + _DAY - now)
            if waits:
                return max(1, int(max(waits)) + 1)
            hits.append(now)
            self._visitors[visitor] = hits
            self._total.append(now)
            return 0

    def _expire(self, now: float) -> None:
        while self._total and self._total[0] <= now - _DAY:
            self._total.popleft()
        for key in list(self._visitors):
            hits = self._visitors[key]
            while hits and hits[0] <= now - _DAY:
                hits.popleft()
            if not hits:
                del self._visitors[key]
