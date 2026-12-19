"""Общие помощники HTTP-обработчиков локальных экранов (review_page, workflow_page).

Вынесены из одинаковых копий в обеих страницах (аудит 18.12.2026, A-8): объявленная длина
тела POST, ранний отказ с дочитыванием тела и проверка Host/Origin/секретного префикса.
"""
import time
from urllib.parse import urlparse

MAX_DRAIN_BYTES = 1024 * 1024   # отказанное тело до этого размера дочитывается и отбрасывается перед ответом
DRAIN_TIMEOUT = 2              # секунд на всё такое дочитывание вместе (общий срок, а не на одно чтение)


def remember_token(tokens, key, entry, limit, now):
    """Положить entry под key, удалив просроченные и вытеснив самые старые сверх предела.

    Порядок словаря считается порядком выдачи. Предел ограничивает память, а не срок:
    пока записей меньше предела, действующий токен живёт до своего expires."""
    for old in [k for k, item in tokens.items() if item["expires"] < now]:
        tokens.pop(old, None)
    while len(tokens) >= limit:
        tokens.pop(next(iter(tokens)))
    tokens[key] = entry


class HttpGuard:
    """Примесь к BaseHTTPRequestHandler: общие проверки запроса и ранний отказ на POST.

    Ожидает у обработчика `_send(code, body, ...)` и обычные поля BaseHTTPRequestHandler
    (`headers`, `rfile`, `connection`, `path`, `server`)."""

    def _length(self):
        """Объявленная длина тела POST или None, если заголовок неверен или тело идёт частями."""
        length = self.headers.get("Content-Length", "")
        if len(length) > 12 or not length.isascii() or not length.isdecimal() or self.headers.get("Transfer-Encoding"):
            return None
        return int(length)

    def _refuse(self, code, body):
        """Ранний отказ на POST, пока тело ещё не прочитано. Закрытие соединения с непрочитанным телом в Windows
        даёт клиенту сброс (WinError 10053) вместо ответа: браузер видит обрыв, а не отказ. Поэтому объявленное
        тело до MAX_DRAIN_BYTES дочитывается и отбрасывается, всё вместе не дольше DRAIN_TIMEOUT от начала (общий
        срок: перед каждым куском сокету ставится остаток), потом идёт ответ; больше, без длины или не пришедшее
        в срок — отвечаем сразу, соединение закрывается."""
        n = self._length()
        if n and n <= MAX_DRAIN_BYTES:
            deadline = time.monotonic() + DRAIN_TIMEOUT
            left = n
            try:
                while left > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self.connection.settimeout(remaining)
                    chunk = self.rfile.read1(min(65536, left))
                    if not chunk:
                        break
                    left -= len(chunk)
            except OSError:
                pass
            self.connection.settimeout(DRAIN_TIMEOUT)     # запись ответа — со своим запасом, не с остатком срока
        self._send(code, body, close=True)

    def _path(self, prefix, post=False):
        """Путь запроса без секретного префикса или None после отказа (403).

        POST дополнительно требует Origin этой же страницы; Host проверяется всегда."""
        refuse = self._refuse if post else self._send
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            refuse(403, {"error": "недопустимый адрес"})
            return None
        if post and self.headers.get("Origin") != f"http://{host}":
            refuse(403, {"error": "недопустимый источник"})
            return None
        u = urlparse(self.path)
        if not u.path.startswith(prefix):
            refuse(403, {"error": "недействительная сессия"})
            return None
        return u.path[len(prefix):]
