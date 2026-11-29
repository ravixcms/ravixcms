"""Request budgets for explicitly scoped REST views."""
import hashlib
import logging
from time import monotonic, time

from django.conf import settings
from rest_framework.exceptions import APIException
from rest_framework.permissions import SAFE_METHODS
from rest_framework.throttling import BaseThrottle

from apps.accounts.throttle import increment_counter
from apps.core.clientip import client_ip

logger = logging.getLogger(__name__)
WINDOW_SECONDS = 60
_failure_warnings = {}


class ApiThrottleUnavailable(APIException):
    status_code = 503
    default_detail = "API rate limiting is temporarily unavailable."
    default_code = "api_throttle_unavailable"


def unavailable(reason, reject):
    now = monotonic()
    if now - _failure_warnings.get(reason, float("-inf")) >= WINDOW_SECONDS:
        _failure_warnings[reason] = now
        logger.warning("REST API rate limiting unavailable (%s); policy=%s.",
                       reason, "unavailable" if reject else "available")
    if reject:
        raise ApiThrottleUnavailable()
    return True


class ApiRateThrottle(BaseThrottle):
    def allow_request(self, request, view):
        scope = getattr(view, "ravix_rate_scope", None)
        if scope is None or request.method == "OPTIONS" or request.method not in view.allowed_methods:
            return True
        if request.method not in SAFE_METHODS:
            scope = getattr(view, "ravix_write_rate_scope", scope)

        authenticated = request.user.is_authenticated
        if authenticated and scope == "public":
            scope = "public_authenticated"
        limit = settings.RAVIX_API_RATE_LIMITS.get(scope, 0)
        if not limit:
            return True

        reject = settings.RAVIX_API_CACHE_FAILURE_POLICY == "unavailable"
        identity = request.user.pk if authenticated else client_ip(request)
        if identity is None:
            # An unknown address must not give every visitor a single shared budget.
            return unavailable("unknown client address", reject) if reject else True
        digest = hashlib.sha256(str(identity).encode()).hexdigest()[:32]
        kind = "user" if authenticated else "ip"
        window, elapsed = divmod(int(time()), WINDOW_SECONDS)
        key = f"api-v1:{scope}:{kind}:{digest}:{window}"

        try:
            count = increment_counter(key, WINDOW_SECONDS + 1, primary_only=reject)
        except Exception:
            reason = "Redis primary unavailable or unsupported" if reject else "both cache paths failed"
            return unavailable(reason, reject)

        self.retry_after = WINDOW_SECONDS - elapsed
        return count <= limit

    def wait(self):
        return self.retry_after
