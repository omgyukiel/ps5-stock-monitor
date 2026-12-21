"""Transport-independent inventory evidence and probe outcomes."""

from enum import StrEnum


class ProbeStatus(StrEnum):
    PARSED = "parsed"
    HTTP_ERROR = "http_error"
    REQUEST_FAILED = "request_failed"
    NON_HTML = "non_html"
    NON_JSON = "non_json"
    INVALID_JSON = "invalid_json"
    INVALID_INVENTORY = "invalid_inventory"
    RESPONSE_TOO_LARGE = "response_too_large"
    UNRECOGNIZED_PRODUCT = "unrecognized_product"


class PageSignal(StrEnum):
    POSSIBLE_RESTOCK = "possible_restock"
    UNAVAILABLE_INDICATOR = "unavailable_indicator"
    CONFLICTING = "conflicting"
    UNKNOWN = "unknown"
