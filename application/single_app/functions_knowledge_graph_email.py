# functions_knowledge_graph_email.py
"""Reads who wrote an email to whom, in which thread and with which attachments, from the file.

The indexed text of an email is its header lines and body run together, so the model can only
guess at this. The file itself says it exactly. Nothing here reads storage or calls a model:
``read_email_message`` opens a local ``.msg`` or ``.eml`` file and ``build_email_extraction``
turns what it holds into entities and relationships for ``graph_extractions``.

Every reader returns the same message record, so another email format only needs a reader::

    {message_id, subject, topic, sent_at, in_reply_to, references: [], conversation_root,
     sender: {name, address, directory_name} | None,
     recipients: [{name, address, directory_name, kind: "to" | "cc" | "bcc"}],
     attachments: [{file_name, mime_type, size, embedded_message}]}

A person is identified by address. The address is a node of its own (a mailbox) and never an
alias of a person: aliases are shown to everyone who sees a node, and the person may be known
from documents whose readers cannot open this email.
"""

import base64
import binascii
import email.parser
import email.utils
import re
import struct
from datetime import datetime, timedelta, timezone

import olefile

from functions_email_eml import (
    EmailFileError,
    attachments as read_attachments,
    header_addresses,
    header_text,
    open_eml,
)
from functions_knowledge_graph_store import _normalize_name


TYPE_MESSAGE = "Email message"
TYPE_THREAD = "Email thread"
TYPE_MAILBOX = "Mailbox"
TYPE_ATTACHMENT = "Email attachment"

RELATIONSHIP_HAS_MAILBOX = "has_mailbox"
_RECIPIENT_RELATIONSHIPS = {"to": "sent_to", "cc": "copied_to", "bcc": "blind_copied_to"}

# Shown beside the workspace's own types once a graph holds an email read from its file.
EMAIL_ENTITY_TYPES = (
    {"name": TYPE_MESSAGE, "description": "An email, by its subject."},
    {"name": TYPE_THREAD, "description": "A conversation of emails that reply to one another."},
    {"name": TYPE_MAILBOX, "description": "An email address that sent or received an email."},
    {"name": TYPE_ATTACHMENT, "description": "A file attached to an email."},
)
EMAIL_RELATIONSHIP_TYPES = (
    {"name": "sent_by", "description": "The email was sent from this mailbox."},
    {"name": "sent_to", "description": "The email was addressed to this mailbox."},
    {"name": "copied_to", "description": "The email was copied to this mailbox."},
    {"name": "blind_copied_to", "description": "The email was blind copied to this mailbox."},
    {"name": "in_thread", "description": "The email is part of this conversation."},
    {"name": "has_attachment", "description": "The email carries this file."},
    {"name": RELATIONSHIP_HAS_MAILBOX, "description": "The emails name this person or organization at this mailbox."},
)

MAX_NAME_CHARS = 300
NO_SUBJECT = "(no subject)"
# How much of a damaged or hostile file is read before it is given up on.
MAX_RECIPIENTS = 5000
MAX_ATTACHMENTS = 1000
MAX_STRING_BYTES = 1_000_000

# MAPI property types, as the last four hex digits of a stream's name.
_UNICODE, _ANSI, _BINARY = "001F", "001E", "0102"
_PT_LONG, _PT_BOOLEAN, _PT_SYSTIME = 0x0003, 0x000B, 0x0040
_PROPERTIES = "__PROPERTIES_VERSION1.0"
# The fixed-size properties follow a header whose length depends on what holds them.
_MESSAGE_HEADER_BYTES, _PART_HEADER_BYTES = 32, 8
_RECIPIENT_KINDS = {1: "to", 2: "cc", 3: "bcc"}
_ATTACH_METHOD_EMBEDDED_MESSAGE = 5
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
_MESSAGE_ID = re.compile(r"<([^<>\s]+)>")
# What mail programs put before the subject of a reply or a forwarded email, in several languages.
_REPLY_PREFIXES = re.compile(r"^(?:(?:re|fwd?|aw|wg|sv|vs|tr|rv) ?(?:\[\d+\]|\(\d+\))? ?: ?)+", re.IGNORECASE)


class KnowledgeGraphEmailError(Exception):
    """The file could not be read as an email."""


# ---------------------------------------------------------------------------
# Outlook .msg
# ---------------------------------------------------------------------------

class _Storage:
    """The properties of the message itself, or of one recipient or attachment in it."""

    def __init__(self, ole, streams, prefix, header_bytes):
        self._ole, self._prefix = ole, prefix
        self._streams = {
            path[len(prefix)]: actual for path, actual in streams.items()
            if len(path) == len(prefix) + 1 and path[:len(prefix)] == prefix
        }
        self.has_properties = any(name.startswith("__SUBSTG1.0_") for name in self._streams)
        self._fixed = {}
        data = self._read(_PROPERTIES, limit=None)
        for offset in range(header_bytes, len(data) - 15, 16):
            property_type, property_id = struct.unpack_from("<HH", data, offset)
            self._fixed[(property_id, property_type)] = data[offset + 8:offset + 16]

    def _read(self, name, limit=MAX_STRING_BYTES):
        actual = self._streams.get(name)
        if actual is None:
            return b""
        data = self._ole.openstream(actual).read()
        return data if limit is None else data[:limit]

    def text(self, *property_ids):
        """The first of these string properties that holds anything."""
        for property_id in property_ids:
            for suffix, encoding in ((_UNICODE, "utf-16-le"), (_ANSI, "cp1252")):
                data = self._read(f"__SUBSTG1.0_{property_id}{suffix}")
                value = data.decode(encoding, errors="ignore").replace("\x00", "").strip()
                if value:
                    return value
        return ""

    def binary(self, property_id):
        return self._read(f"__SUBSTG1.0_{property_id}{_BINARY}")

    def size(self, property_id):
        actual = self._streams.get(f"__SUBSTG1.0_{property_id}{_BINARY}")
        return self._ole.get_size(actual) if actual is not None else None

    def number(self, property_id):
        value = self._fixed.get((property_id, _PT_LONG))
        return struct.unpack_from("<i", value)[0] if value else None

    def flag(self, property_id):
        value = self._fixed.get((property_id, _PT_BOOLEAN))
        return bool(value and struct.unpack_from("<H", value)[0])

    def time(self, property_id):
        value = self._fixed.get((property_id, _PT_SYSTIME))
        ticks = struct.unpack_from("<Q", value)[0] if value else 0
        if not ticks:
            return None
        try:
            return _FILETIME_EPOCH + timedelta(microseconds=ticks // 10)
        except OverflowError:
            return None


def _iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _message_ids(value):
    """The ids in a Message-Id, In-Reply-To or References value, without their brackets."""
    value = str(value or "").strip()
    found = _MESSAGE_ID.findall(value)
    return found or ([value] if value and not re.search(r"\s", value) else [])


def _correspondent(name, address, address_type, smtp_address):
    """One sender or recipient. ``address`` is only an email address when its type says so:
    inside one organization Outlook stores the directory's own name for the mailbox there."""
    address_type = address_type.upper()
    smtp = smtp_address or (address if address_type == "SMTP" else "")
    correspondent = {
        "name": name, "address": smtp.strip().lower(),
        "directory_name": address.strip().lower() if address_type == "EX" else "",
    }
    return correspondent if any(correspondent.values()) else None


def _headers(text):
    """The internet headers Outlook kept, or an empty set of them."""
    lines = (text or "").lstrip().splitlines()
    # Older versions of Outlook put a line of their own above the headers.
    if lines and ":" not in lines[0]:
        lines = lines[1:]
    return email.parser.HeaderParser().parsestr("\n".join(lines), headersonly=True)


def _header_date(headers):
    try:
        moment = email.utils.parsedate_to_datetime(headers.get("Date", ""))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _numbered(streams, marker):
    """The storages named ``<marker>#<number>``, in order."""
    return sorted({path[0] for path in streams if len(path) == 2 and path[0].startswith(marker)})


def read_message_from_ole(ole):
    """Return the message record of an open Outlook file."""
    streams = {tuple(part.upper() for part in path): path for path in ole.listdir(streams=True, storages=False)}
    root = _Storage(ole, streams, (), _MESSAGE_HEADER_BYTES)
    if not root.has_properties:
        raise KnowledgeGraphEmailError("The file holds no Outlook message properties.")
    headers = _headers(root.text("007D"))

    sender = _correspondent(
        root.text("0C1A", "0042"), root.text("0C1F", "0065"), root.text("0C1E", "0064"), root.text("5D01", "5D02"),
    )
    written_from = email.utils.getaddresses(headers.get_all("From") or [])
    if sender and not sender["address"] and len(written_from) == 1 and "@" in written_from[0][1]:
        sender["address"] = written_from[0][1].strip().lower()

    recipients = []
    for name in _numbered(streams, "__RECIP_VERSION1.0_#")[:MAX_RECIPIENTS]:
        part = _Storage(ole, streams, (name,), _PART_HEADER_BYTES)
        recipient = _correspondent(part.text("3001"), part.text("3003"), part.text("3002"), part.text("39FE"))
        kind = _RECIPIENT_KINDS.get(part.number(0x0C15))
        if recipient and kind:
            recipients.append({**recipient, "kind": kind})

    attachments = []
    for name in _numbered(streams, "__ATTACH_VERSION1.0_#")[:MAX_ATTACHMENTS]:
        part = _Storage(ole, streams, (name,), _PART_HEADER_BYTES)
        file_name = part.text("3707", "3704", "3001")
        # Pictures shown inside the body are marked hidden; they are not files someone attached.
        if file_name and not part.flag(0x7FFE):
            size = part.number(0x0E20)
            attachments.append({
                "file_name": file_name, "mime_type": part.text("370E"),
                "size": size if size is not None else part.size("3701"),
                "embedded_message": part.number(0x3705) == _ATTACH_METHOD_EMBEDDED_MESSAGE,
            })

    conversation = root.binary("0071")
    own_ids = _message_ids(root.text("1035") or headers.get("Message-ID"))
    replied_to = _message_ids(root.text("1042") or headers.get("In-Reply-To"))
    subject = root.text("0037")
    return {
        "message_id": own_ids[0] if own_ids else "",
        "subject": subject,
        # Outlook keeps the subject without "RE:" and the like here, the same for a whole thread.
        "topic": root.text("0070") or subject,
        "sent_at": _iso(root.time(0x0039) or _header_date(headers) or root.time(0x0E06)),
        "in_reply_to": replied_to[0] if replied_to else "",
        "references": _message_ids(root.text("1039") or headers.get("References")),
        # The 16 bytes after the header's time name the conversation in every message of it.
        "conversation_root": conversation[6:22].hex() if len(conversation) >= 22 else "",
        "sender": sender, "recipients": recipients, "attachments": attachments,
    }


def read_msg_message(path):
    """Return the message record of an Outlook ``.msg`` file on local disk."""
    if not olefile.isOleFile(path):
        raise KnowledgeGraphEmailError("The file is not an Outlook message.")
    try:
        with olefile.OleFileIO(path) as ole:
            return read_message_from_ole(ole)
    except (OSError, struct.error, ValueError) as error:
        raise KnowledgeGraphEmailError("The Outlook message is damaged.") from error


# ---------------------------------------------------------------------------
# Internet message .eml
# ---------------------------------------------------------------------------

def _sent_at(message):
    try:
        return _iso(_header_date({"Date": header_text(message, "Date")}))
    except OverflowError:
        return None


def _thread_index_root(message):
    """The conversation id Outlook puts in ``Thread-Index``, the same bytes a ``.msg`` file holds."""
    try:
        conversation = base64.b64decode(header_text(message, "Thread-Index"))
    except (binascii.Error, ValueError):
        return ""
    return conversation[6:22].hex() if len(conversation) >= 22 else ""


def read_eml_message(path):
    """Return the message record of an ``.eml`` file on local disk."""
    try:
        message = open_eml(path)
        attached = read_attachments(message, MAX_ATTACHMENTS)
    except EmailFileError as error:
        raise KnowledgeGraphEmailError(str(error)) from error
    written_from = header_addresses(message, "From") or header_addresses(message, "Sender")
    recipients = [
        {"name": name, "address": address.lower(), "directory_name": "", "kind": kind}
        for kind in _RECIPIENT_RELATIONSHIPS for name, address in header_addresses(message, kind)
    ]
    own_ids = _message_ids(header_text(message, "Message-ID"))
    replied_to = _message_ids(header_text(message, "In-Reply-To"))
    subject = header_text(message, "Subject")
    return {
        "message_id": own_ids[0] if own_ids else "",
        "subject": subject,
        "topic": header_text(message, "Thread-Topic") or _REPLY_PREFIXES.sub("", " ".join(subject.split())) or subject,
        "sent_at": _sent_at(message),
        "in_reply_to": replied_to[0] if replied_to else "",
        "references": _message_ids(header_text(message, "References")),
        "conversation_root": _thread_index_root(message),
        "sender": {
            "name": written_from[0][0], "address": written_from[0][1].lower(), "directory_name": "",
        } if written_from else None,
        "recipients": recipients[:MAX_RECIPIENTS], "attachments": attached,
    }


def read_email_message(path):
    """Return the message record of a saved email, by what the file is and not by its name."""
    return read_msg_message(path) if olefile.isOleFile(path) else read_eml_message(path)


# ---------------------------------------------------------------------------
# From a message to entities and relationships
# ---------------------------------------------------------------------------

def thread_identity(message, message_identity):
    """What every message of one thread has in common.

    A reply lists the thread's first message at the head of its references, and that first message
    has only its own id. Outlook's conversation id is used last, for a message that has no id.
    """
    return (
        (message["references"] or [""])[0] or message["in_reply_to"] or message["message_id"]
        or (f"conversation:{message['conversation_root']}" if message["conversation_root"] else message_identity)
    )


class _EmailGraph:
    def __init__(self, source_refs):
        self.entities, self.relationships = {}, {}
        self._refs = source_refs

    def add(self, entity_type, identity, name, description="", aliases=()):
        name = (name or "").strip()[:MAX_NAME_CHARS]
        key = (entity_type, identity or _normalize_name(name))
        entity = self.entities.setdefault(key, {
            "local_id": f"mail-{len(self.entities) + 1}", "name": name, "type": entity_type,
            "description": description, "identity": identity or None, "structural": True, "aliases": [],
            "source_refs": self._refs,
        })
        entity["aliases"].extend(alias for alias in aliases if alias and alias not in entity["aliases"])
        return entity["local_id"]

    def link(self, source, target, relationship_type):
        self.relationships.setdefault((source, target, relationship_type), {
            "source_local_id": source, "target_local_id": target, "type": relationship_type,
            "description": "", "weight": 1, "source_refs": self._refs,
        })


def _mailbox(graph, correspondent):
    """The mailbox of a sender or recipient: by address, else by the directory's name for it, else
    by the name shown. The names it was shown under are its aliases."""
    address, name = correspondent["address"], correspondent["name"]
    return graph.add(
        TYPE_MAILBOX, address or correspondent["directory_name"], address or name,
        aliases=[name] if name and (address or correspondent["directory_name"]) and name.lower() != address else (),
    )


def build_email_extraction(message, document_id, text_units, named_entities=()):
    """Return ``{entities, relationships}`` read from one message's structure.

    ``named_entities`` are the entities the model found in the same email's text. One whose name
    is exactly the name a mailbox is shown under is linked to that mailbox, which is how a
    correspondent joins the person or organization other documents speak of.

    Descriptions and names come from this file alone and say nothing of other files: a node is
    shown to everyone who can read any one of its documents.
    """
    # The header lines are at the start of the indexed text.
    graph = _EmailGraph([
        {"chunk_id": unit["chunk_id"], "page_number": unit.get("page_number")} for unit in text_units[:1]
    ])
    message_identity = message["message_id"] or f"document:{document_id}"
    sent = graph.add(
        TYPE_MESSAGE, message_identity, message["subject"] or NO_SUBJECT,
        f"Email sent {message['sent_at']}" if message["sent_at"] else "Email",
    )
    thread = graph.add(
        TYPE_THREAD, thread_identity(message, message_identity), message["topic"] or NO_SUBJECT, "Email thread",
    )
    graph.link(sent, thread, "in_thread")

    shown_as = {}
    correspondents = [(message["sender"], "sent_by")] if message["sender"] else []
    correspondents += [(recipient, _RECIPIENT_RELATIONSHIPS[recipient["kind"]]) for recipient in message["recipients"]]
    for correspondent, relationship_type in correspondents:
        mailbox = _mailbox(graph, correspondent)
        graph.link(sent, mailbox, relationship_type)
        if correspondent["name"]:
            shown_as.setdefault(_normalize_name(correspondent["name"]), set()).add(mailbox)

    for attachment in message["attachments"]:
        details = [attachment["mime_type"], f"{attachment['size']} bytes" if attachment["size"] is not None else ""]
        kind = "Attached email" if attachment["embedded_message"] else "Attached file"
        attached = graph.add(
            TYPE_ATTACHMENT, f"{message_identity}\n{attachment['file_name'].lower()}", attachment["file_name"],
            ", ".join([kind, *filter(None, details)]),
        )
        graph.link(sent, attached, "has_attachment")

    for entity in named_entities:
        for mailbox in sorted(shown_as.get(_normalize_name(entity["name"]), ())):
            graph.link(entity["local_id"], mailbox, RELATIONSHIP_HAS_MAILBOX)
    return {"entities": list(graph.entities.values()), "relationships": list(graph.relationships.values())}


__all__ = [
    "EMAIL_ENTITY_TYPES", "EMAIL_RELATIONSHIP_TYPES", "KnowledgeGraphEmailError", "RELATIONSHIP_HAS_MAILBOX",
    "TYPE_ATTACHMENT", "TYPE_MAILBOX", "TYPE_MESSAGE", "TYPE_THREAD", "build_email_extraction",
    "read_email_message", "read_eml_message", "read_message_from_ole", "read_msg_message", "thread_identity",
]
