"""Log formatting for URLs that carry order access tokens."""
import logging
import re

_ORDER_TOKEN = re.compile(r"(/shop/order/[^/\s?#]+/)[^/\s?#]+")


class OrderTokenFormatter(logging.Formatter):
    def format(self, record):
        return _ORDER_TOKEN.sub(r"\1[redacted]", super().format(record))
