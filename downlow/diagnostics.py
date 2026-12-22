"""Safe diagnostics shared by terminal and desktop clients."""
import re


_HEADER = re.compile(r"\b(authorization|cookie|set-cookie):[^\r\n]*", re.I)
_COOKIE_WARNING = re.compile(
    r"cookie (?:file )?(?:entry|line|row)|invalid netscape|malformed cookie|"
    r"invalid cookie|cookiejar\.loaderror|does not look like a netscape",
    re.I,
)


def redact_cookie_line(line: str) -> str:
    """Discard the whole offending row, including escaped or truncated tab fields."""
    if line.count("\t") >= 4 or line.count(r"\t") >= 4 or _COOKIE_WARNING.search(line):
        prefix = "ERROR: " if line.lstrip().upper().startswith("ERROR:") else ""
        end = "\n" if line.endswith("\n") else ""
        return prefix + "Invalid cookie file entry [redacted]" + end
    return _HEADER.sub(r"\1: [redacted]", line)
