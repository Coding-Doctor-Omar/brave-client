"""Internal constants for the Brave endpoints and default values.

Nothing in this module is part of the public API.
"""

from __future__ import annotations

from typing import Final, Literal

BASE_URL_DEFAULT: Final[str] = "https://search.brave.com"
PREMIUM_COOKIE_NAME_DEFAULT: Final[str] = "__Secure-sku#brave-search-premium"
SOURCE_DEFAULT: Final[str] = "home"

GEOLOC_DEFAULT: Final[str] = "0x0"
COUNTRY_DEFAULT: Final[str] = "us"
LANGUAGE_DEFAULT: Final[str] = "en"
UI_LANG_DEFAULT: Final[str] = "en-us"
SAFESEARCH_DEFAULT: Final[Literal["off", "moderate", "strict"]] = "moderate"
UNITS_DEFAULT: Final[Literal["metric", "imperial"]] = "metric"

PATH_PRIME: Final[str] = "/ask"
PATH_DATA_JSON: Final[str] = "/ask/__data.json"
PATH_NEW: Final[str] = "/api/tap/v1/new"
PATH_STREAM: Final[str] = "/api/tap/v1/stream"
PATH_STREAM_MULTIMODAL: Final[str] = "/api/tap/v1/stream_multimodal"
PATH_RUN_TOOL: Final[str] = "/api/tap/v1/run_tool"
PATH_SEARCH: Final[str] = "/search"
PATH_IMAGES: Final[str] = "/images"
PATH_NEWS: Final[str] = "/news"
PATH_VIDEOS: Final[str] = "/videos"
PATH_GOGGLES: Final[str] = "/goggles"
PATH_SUGGEST: Final[str] = "/api/suggest"

DATA_QUERY_PARAM_NAME: Final[str] = "x-sveltekit-invalidated"
DATA_QUERY_PARAM_VALUE: Final[str] = "01"

STREAM_DONE_MARKER: Final[str] = "[DONE]"

AES_KEY_BYTES: Final[int] = 32
AES_KEY_BASE64_LENGTH: Final[int] = 43

DEFAULT_REQUEST_TIMEOUT_SECONDS: Final[float] = 120.0
DEFAULT_MAX_RETRIES: Final[int] = 3
DEFAULT_RETRY_BACKOFF_SECONDS: Final[float] = 1.5
DEFAULT_MAX_CONCURRENT: Final[int] = 5
HEADLESS_DEFAULT: Final[bool] = True

# Browser session (ShardX). The platform labels are the ones ShardX uses for
# its bundled fingerprint library.
PLATFORM_WINDOWS: Final[str] = "Windows"
PLATFORM_MACOS: Final[str] = "macOS"
PLATFORM_LINUX: Final[str] = "Linux"
SMOKE_TEST_URL: Final[str] = "https://httpbin.org/headers"

# A 4xx response makes the transport start a fresh browser session (new
# profile, next proxy). The range is inclusive.
CLIENT_ERROR_MIN: Final[int] = 400
CLIENT_ERROR_MAX: Final[int] = 499

IMAGE_MAX_DIMENSION: Final[int] = 1000
IMAGE_QUALITY: Final[int] = 92
THUMBNAIL_MAX_DIMENSION: Final[int] = 256
THUMBNAIL_QUALITY: Final[int] = 85

__all__ = [
    "AES_KEY_BASE64_LENGTH",
    "AES_KEY_BYTES",
    "BASE_URL_DEFAULT",
    "CLIENT_ERROR_MAX",
    "CLIENT_ERROR_MIN",
    "COUNTRY_DEFAULT",
    "DATA_QUERY_PARAM_NAME",
    "DATA_QUERY_PARAM_VALUE",
    "DEFAULT_MAX_CONCURRENT",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "DEFAULT_RETRY_BACKOFF_SECONDS",
    "GEOLOC_DEFAULT",
    "HEADLESS_DEFAULT",
    "IMAGE_MAX_DIMENSION",
    "IMAGE_QUALITY",
    "LANGUAGE_DEFAULT",
    "PATH_DATA_JSON",
    "PATH_NEW",
    "PATH_PRIME",
    "PATH_RUN_TOOL",
    "PATH_SEARCH",
    "PATH_IMAGES",
    "PATH_NEWS",
    "PATH_VIDEOS",
    "PATH_GOGGLES",
    "PATH_STREAM",
    "PATH_STREAM_MULTIMODAL",
    "PATH_SUGGEST",
    "PLATFORM_LINUX",
    "PLATFORM_MACOS",
    "PLATFORM_WINDOWS",
    "PREMIUM_COOKIE_NAME_DEFAULT",
    "SAFESEARCH_DEFAULT",
    "SMOKE_TEST_URL",
    "SOURCE_DEFAULT",
    "STREAM_DONE_MARKER",
    "THUMBNAIL_MAX_DIMENSION",
    "THUMBNAIL_QUALITY",
    "UI_LANG_DEFAULT",
    "UNITS_DEFAULT",
]
