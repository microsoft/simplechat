# functions_email_eml.py
"""Opens an ``.eml`` file: an email in the internet message format, as most mail programs save it.

The upload text (``functions_content``) and the knowledge graph (``functions_knowledge_graph_email``)
both read from here, so they agree on what the body is and what an attachment is. Header values are
decoded here instead of by ``email.policy.default``, which raises on some malformed headers that
real messages have. Attached files are named and measured, never opened.
"""

import base64
import binascii
import email.parser
import email.policy
import email.utils
import quopri
import re


# How much of a damaged or hostile file is read before the rest is left out.
MAX_PARTS = 2000
MAX_DEPTH = 20
MAX_HEADER_CHARS = 1_000_000

_USUAL_HEADERS = frozenset({
    "from", "to", "cc", "date", "subject", "message-id", "received", "mime-version", "return-path", "sender",
})
_ENCODED_WORD = re.compile(r"=\?([^?\s]+)\?([bBqQ])\?([^?]*)\?=")
_EMAIL_TYPES = ("message/rfc822", "message/global")
# What the standard library raises on input it does not expect.
_PARSER_ERRORS = (ValueError, LookupError, TypeError, AttributeError, RecursionError)


class EmailFileError(Exception):
    """The file is not a readable email message."""


def _decode(data, charset):
    """Decode text whose stated character set may be missing, unknown or wrong."""
    for encoding, errors in ((charset, "strict"), ("utf-8", "strict"), (charset, "replace")):
        try:
            if encoding:
                return data.decode(encoding, errors)
        except (LookupError, ValueError):
            continue
    return data.decode("cp1252", "replace")


def _decode_words(value):
    """Decode the ``=?charset?B?...?=`` words of a header value."""
    decoded, position, run, run_charset = [], 0, b"", None

    def end_run():
        if run:
            decoded.append(_decode(run, run_charset))

    for match in _ENCODED_WORD.finditer(value):
        charset, encoding, data = match.group(1).split("*")[0].lower(), match.group(2).lower(), match.group(3)
        try:
            data = data.encode("ascii")
            data = (
                quopri.decodestring(data, header=True) if encoding == "q"
                else base64.b64decode(data + b"=" * (-len(data) % 4))
            )
        except (binascii.Error, ValueError):
            continue
        if match.group(3) and not data:
            continue
        between = value[position:match.start()]
        # A long value is split into several words, sometimes in the middle of a character.
        if between.strip() or charset != run_charset:
            end_run()
            run = b""
        if between.strip() or not position:
            decoded.append(between)
        run, run_charset, position = run + data, charset, match.end()
    end_run()
    return "".join([*decoded, value[position:]])


def _raw_headers(message, name):
    for header, value in message.raw_items():
        if header.lower() == name.lower():
            data = str(value).encode("utf-8", "surrogateescape")
            # A long value is folded over several lines.
            yield " ".join(line.strip() for line in _decode(data, None).splitlines()).strip()[:MAX_HEADER_CHARS]


def header_text(message, name):
    """The first header of this name, decoded, or an empty string."""
    return _decode_words(next(_raw_headers(message, name), "")).strip()


def header_addresses(message, name):
    """``[(name shown, address)]`` of every header of this name. Either may be empty, not both."""
    value = ", ".join(_raw_headers(message, name))
    try:
        found = email.utils.getaddresses([value])
        if value and not any(any(pair) for pair in found):
            # One malformed address makes the strict reading give up on all of them.
            found = [pair for pair in email.utils.getaddresses([value], strict=False) if "@" in pair[1]]
    except _PARSER_ERRORS:
        return []
    # A correspondent without an address is given by the name alone.
    pairs = [(shown, address) if "@" in address else (shown or address, "") for shown, address in found]
    return [(_decode_words(shown).strip(), address.strip()) for shown, address in pairs if shown or address]


def open_eml(path):
    """Return the parsed message, or raise ``EmailFileError`` when the file is no email."""
    with open(path, "rb") as stream:
        data = stream.read()
    data = data.removeprefix(b"\xef\xbb\xbf").lstrip(b"\r\n")
    head = re.split(rb"\r?\n\r?\n", data, maxsplit=1)[0]
    try:
        message = email.parser.BytesParser(policy=email.policy.compat32).parsebytes(data)
        usual = _USUAL_HEADERS.intersection(name.lower() for name in message.keys())
    except _PARSER_ERRORS as error:
        raise EmailFileError("The email message is damaged.") from error
    if b"\x00" in head or len(usual) < 2:
        raise EmailFileError("The file is not a readable email message.")
    return message


def _parts(message):
    """``(part, whether it belongs to a multipart/related)`` in order. An attached email is one part."""
    waiting, seen = [(message, 0, False)], 0
    while waiting and seen < MAX_PARTS:
        part, depth, related = waiting.pop()
        seen += 1
        if part.get_content_maintype() == "multipart" and part.is_multipart():
            if depth < MAX_DEPTH:
                inside = part.get_content_subtype() == "related"
                waiting.extend((child, depth + 1, inside) for child in reversed(part.get_payload()))
        else:
            yield part, related


def _file_name(part):
    return _decode_words(part.get_filename() or "").strip()


def _part_text(part):
    return _decode(part.get_payload(decode=True) or b"", part.get_content_charset())


def body_text(message):
    """Return ``(plain text, HTML)`` of the body. The HTML is empty when there is plain text."""
    found = {"text/plain": [], "text/html": []}
    try:
        for part, _related in _parts(message):
            content_type = part.get_content_type()
            if part.get_content_maintype() == "multipart":
                # Its boundary was never found, so what it holds is all in one piece.
                content_type = "text/plain"
            if content_type in found and part.get_content_disposition() != "attachment" and not _file_name(part):
                text = _part_text(part)
                if text.strip():
                    found[content_type].append(text)
    except _PARSER_ERRORS as error:
        raise EmailFileError("The email message is damaged.") from error
    # Some mail programs split one body into several parts around the files shown in it.
    plain = "\n\n".join(found["text/plain"])
    return plain, "" if plain else "\n".join(found["text/html"])


def _attached_email(part):
    """``(name, size)`` of an attached email."""
    inner = part.get_payload(0) if part.is_multipart() else None
    subject = header_text(inner, "Subject") if inner is not None else ""
    try:
        size = len(inner.as_bytes()) if inner is not None else len(part.get_payload(decode=True) or b"")
    except _PARSER_ERRORS:
        size = None
    return _file_name(part) or f"{subject or 'Attached email'}.eml", size


def attachments(message, limit):
    """``[{file_name, mime_type, size, embedded_message}]`` of the files attached to a message."""
    found = []
    try:
        for part, related in _parts(message):
            if len(found) >= limit:
                break
            mime_type, embedded = part.get_content_type(), part.get_content_type() in _EMAIL_TYPES
            if embedded:
                name, size = _attached_email(part)
            else:
                name = _file_name(part)
                # A picture shown inside the body is not a file someone attached.
                shown = related and part.get_content_maintype() == "image" and part.get("Content-ID")
                if not name or (shown and part.get_content_disposition() != "attachment"):
                    continue
                size = len(part.get_payload(decode=True) or b"")
            found.append({"file_name": name, "mime_type": mime_type, "size": size, "embedded_message": embedded})
    except _PARSER_ERRORS as error:
        raise EmailFileError("The email message is damaged.") from error
    return found


__all__ = ["EmailFileError", "attachments", "body_text", "header_addresses", "header_text", "open_eml"]
