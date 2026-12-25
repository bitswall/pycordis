"""Downloads with a limited size over secure connections."""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

# Computers to which a connection need not be encrypted.
_LOCAL = ("localhost", "127.0.0.1", "::1")
# Largest number of bytes of an answer.
_LIMIT = 32 * 1024 * 1024


def is_secure(url: str) -> bool:
    """Return whether an address uses HTTPS, or belongs to this computer.

    Args:
        url: address of a page.
    """
    # Parts of the address.
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOCAL)


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows redirects to secure addresses only."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        """Return the next request, or raise if its address is not secure.

        Args:
            req: current request.
            fp: current answer.
            code: status of the answer.
            msg: text of the status.
            headers: headers of the answer.
            newurl: address of the redirect.
        """
        if not is_secure(newurl):
            raise urllib.error.URLError(f"refusing a redirect to {newurl}, which does not use https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, timeout: float) -> bytes | None:
    """Return the content of a page, or `None` if it does not exist.

    Args:
        url: address of the page.
        timeout: seconds to wait for the server.
    """
    # Client that respects the proxy settings of the system.
    opener = urllib.request.build_opener(_Redirects)
    try:
        with opener.open(url, timeout=timeout) as response:
            # Content, and one byte more if it is too large.
            content = response.read(_LIMIT + 1)
    except urllib.error.HTTPError as error:
        # The error holds the connection.
        error.close()
        if error.code == 404:
            return None
        raise OSError(f"{url} cannot be reached: {error.code} {error.reason}") from None
    except urllib.error.URLError as error:
        raise OSError(f"{url} cannot be reached: {error.reason}") from None
    except OSError as error:
        raise OSError(f"{url} cannot be reached: {error}") from None
    if len(content) > _LIMIT:
        raise OSError(f"{url} is too large")
    return content
