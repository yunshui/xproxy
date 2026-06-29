import logging
import os
import threading
from datetime import datetime

_thread_local = threading.local()
_rollover_lock = threading.Lock()


def set_log_context(ip=None, url=None):
    """Store per-request context in thread-local storage."""
    _thread_local.ip = ip
    _thread_local.url = url


def clear_log_context():
    """Reset per-request context after request completes."""
    _thread_local.ip = None
    _thread_local.url = None


class LogbackFormatter(logging.Formatter):
    """Custom formatter supporting Logback-style format directives.

    Supported directives:
        %-5level          — Left-padded log level (5 chars)
        %d{format}         — Date/time in the given strftime format
        ${var}             — Custom variable (appName, ip, url)
        %thread            — Thread name
        %C:%M:%L           — Class (filename):method:line
        %msg               — Log message
        %n                 — Newline
    """

    def __init__(self, fmt=None, app_name="xproxy"):
        # Pass an empty string to bypass base class format validation;
        # we handle all formatting ourselves.
        super().__init__("")
        self._app_name = app_name
        self._fmt_parts = self._parse_format(fmt or "%(message)s")

    def _convert_date_format(self, fmt):
        """Convert Logback/Java date pattern to Python strftime format."""
        replacements = [
            ("yyyy", "%Y"),
            ("yy", "%y"),
            ("MM", "%m"),
            ("dd", "%d"),
            ("HH", "%H"),
            ("hh", "%I"),
            ("mm", "%M"),
            ("ss", "%S"),
            ("SSS", "%f"),
            ("a", "%p"),
            ("zzz", "%Z"),
            ("z", "%z"),
        ]
        result = fmt
        for old, new in replacements:
            result = result.replace(old, new)
        return result

    def _parse_format(self, fmt):
        """Parse the format string into a list of (type, value) tuples."""
        parts = []
        i = 0
        while i < len(fmt):
            if fmt[i] == "%":
                if i + 1 < len(fmt):
                    if fmt[i + 1] == "%":
                        parts.append(("literal", "%"))
                        i += 2
                        continue
                    if fmt[i + 1] == "-":
                        # %-5level — capture directive including width
                        end = i + 2
                        while end < len(fmt) and (fmt[end].isalpha() or fmt[end].isdigit()):
                            end += 1
                        parts.append(("directive", fmt[i:end]))
                        i = end
                        continue
                    if fmt[i + 1] == "d" and i + 2 < len(fmt) and fmt[i + 2] == "{":
                        # %d{format}
                        brace_end = fmt.find("}", i + 3)
                        if brace_end != -1:
                            date_fmt = self._convert_date_format(fmt[i + 3:brace_end])
                            parts.append(("date", date_fmt))
                            i = brace_end + 1
                            continue
                    if fmt[i + 1] == "C":
                        parts.append(("class", None))
                        i += 2
                        continue
                    if fmt[i + 1] == "M":
                        parts.append(("method", None))
                        i += 2
                        continue
                    if fmt[i + 1] == "L":
                        parts.append(("line", None))
                        i += 2
                        continue
                    if fmt[i + 1:].startswith("thread"):
                        parts.append(("thread", None))
                        i += 7
                        continue
                    if fmt[i + 1:].startswith("msg"):
                        parts.append(("msg", None))
                        i += 4
                        continue
                    if fmt[i + 1:].startswith("n"):
                        parts.append(("newline", None))
                        i += 2
                        continue
                    # Skip unknown % directives as literal text
                    parts.append(("literal", fmt[i]))
                    i += 1
                    continue
            elif fmt[i] == "$":
                if i + 2 < len(fmt) and fmt[i + 1] == "{":
                    brace_end = fmt.find("}", i + 2)
                    if brace_end != -1:
                        var_name = fmt[i + 2:brace_end]
                        parts.append(("var", var_name))
                        i = brace_end + 1
                        continue
            # Literal character
            j = i + 1
            while j < len(fmt) and fmt[j] not in ("%", "$"):
                j += 1
            parts.append(("literal", fmt[i:j]))
            i = j

        return parts

    def format(self, record):
        record.message = record.getMessage()

        # Date
        now = datetime.fromtimestamp(record.created)
        fields = {
            "level": record.levelname,
            "thread": record.threadName or "main",
            "class": os.path.splitext(os.path.basename(record.pathname or ""))[0],
            "method": record.funcName or "",
            "line": str(record.lineno or ""),
            "msg": record.message,
        }

        result = []
        for part_type, value in self._fmt_parts:
            if part_type == "literal":
                result.append(value)
            elif part_type == "directive":
                # Handle %-5level — extract width from directive
                width = 5
                if value.startswith("%-"):
                    num = ""
                    for ch in value[2:]:
                        if ch.isdigit():
                            num += ch
                        else:
                            break
                    if num:
                        width = int(num)
                result.append(fields["level"].ljust(width))
            elif part_type == "date":
                # Replace %f with a token before strftime, then substitute
                # milliseconds (3 digits) since strftime %f gives 6-digit microseconds
                if "%f" in value:
                    ms = f"{now.microsecond // 1000:03d}"
                    fmt_str = value.replace("%f", "__ms__")
                    s = now.strftime(fmt_str).replace("__ms__", ms)
                else:
                    s = now.strftime(value)
                result.append(s)
            elif part_type == "var":
                if value == "appName":
                    result.append(self._app_name)
                elif value == "ip":
                    ip = getattr(_thread_local, "ip", None)
                    result.append(ip if ip else "-")
                elif value == "url":
                    url = getattr(_thread_local, "url", None)
                    result.append(url if url else "-")
                else:
                    result.append(f"${{{value}}}")
            elif part_type == "thread":
                result.append(fields["thread"])
            elif part_type == "class":
                result.append(fields["class"])
            elif part_type == "method":
                result.append(fields["method"])
            elif part_type == "line":
                result.append(fields["line"])
            elif part_type == "msg":
                result.append(fields["msg"])
            elif part_type == "newline":
                result.append("\n")

        return "".join(result)


class HourlyFileHandler(logging.FileHandler):
    """FileHandler that rotates hourly based on the app name."""

    def __init__(self, log_dir, app_name, level=logging.NOTSET):
        self._log_dir = log_dir
        self._app_name = app_name
        self._current_hour = None
        os.makedirs(log_dir, exist_ok=True)
        filename = self._compute_filename()
        super().__init__(filename, mode="a")
        self.level = level

    def _compute_filename(self):
        now = datetime.now()
        self._current_hour = now.strftime("%Y-%m-%d-%H")
        return os.path.join(self._log_dir, f"{self._app_name}-{self._current_hour}.log")

    def _should_rollover(self):
        now = datetime.now()
        hour = now.strftime("%Y-%m-%d-%H")
        return hour != self._current_hour

    def emit(self, record):
        with _rollover_lock:
            if self._should_rollover():
                self.reopen_file()
        super().emit(record)

    def reopen_file(self):
        self.close()
        new_filename = self._compute_filename()
        self.baseFilename = os.path.abspath(new_filename)
        self.stream = self._open()


def setup_logging(config=None):
    """Configure root logger with structured logging.

    Args:
        config: dict with optional keys:
            - app_name (str): Application name (default "xproxy")
            - level (str): Log level (default "INFO")
            - log_dir (str): Log directory (default "logs")
            - console (bool): Whether to log to console (default True)
    """
    if config is None:
        config = {}

    app_name = config.get("app_name", "xproxy")
    level_name = config.get("level", "INFO")
    log_dir = config.get("log_dir", "logs")
    console = config.get("console", True)

    level = getattr(logging, level_name.upper(), logging.INFO)

    fmt = "%-5level|%d{yyyy-MM-dd HH:mm:ss.SSS}|${appName}|%thread|[%C:%M:%L]|${ip}|${url}| - %msg%n"
    formatter = LogbackFormatter(fmt, app_name=app_name)

    root = logging.getLogger()
    root.setLevel(level)

    # Remove existing handlers
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    # File handler
    file_handler = HourlyFileHandler(log_dir, app_name)
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # Console handler
    if console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)
