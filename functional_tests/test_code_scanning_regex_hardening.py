#!/usr/bin/env python3
# test_code_scanning_regex_hardening.py
"""
Functional test for the code scanning fixes: slow regular expressions and unescaped markup.
Version: 1.0.236
Implemented in: 1.0.92

This test ensures that each rewritten regular expression is the one the application uses,
matches ordinary text exactly as the pattern it replaced did, and finishes quickly on the
inputs that made the old pattern backtrack. It also checks the front-end fixes: a global
action's name is set as text, conversation IDs are escaped in button attributes, and markdown
table cells escape backslashes before pipes.
"""

import ast
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.append(str(Path(__file__).resolve().parent))

# Each case: source file, the pattern the code used before, the pattern it uses now, how the
# code reads the match, ordinary inputs that must give the same result, and an input that made
# the old pattern backtrack.
HEADING_OLD = r"^#{1,6}\s+(.+?)\s*$"
HEADING_NEW = r"^#{1,6}\s+(\S(?:.*\S)?)\s*$"
LINK_OLD = r"\[([^\]]+)\]\(([^)]+)\)"
LINK_NEW = r"\[([^\[\]]+)\]\(([^()]+(?:\([^()]*\)[^()]*)*)\)"

ORDINARY_LINES = [
    "# Title", "## Two  words ", "###### deep", "#no space", "####### seven", "#  padded title  ",
    "- item", "* item  two", "+ plus", "-no space", "1. first", "12) twelfth", "3.no space",
    "slide 3: Intro", "Page 12 - Results", "slide 4", "slide 5 – Dash", "slides 6: no",
    "Title: Quarterly review", "speaker notes :  say hello ", "bullet points:", "chart:",
    "| --- | :---: |", "|---|---|", "--- | ---", " | :--- | ---: | ", "| -- | --- |", "plain text",
    "```python", "~~~", "   ```  js ", "````", "    ```", "```\tinfo", "``", "", "   ",
]
ORDINARY_TEXT = [
    "See [the docs](https://example.test/docs) and [more](https://en.wikipedia.org/wiki/Foo_(bar)).",
    "[a [b]](c) [x](y)z) [empty]() [](none) [n](a(b)c(d)e)",
    "Math \\[ x^2 \\] then \\[ y \\] and \\[ unclosed",
    "Rows \\[ a \\\\ b \\\\[2pt] c \\] and \\[\n x \\\\\n \\] and \\[\\]",
    "Cites [#1] and [#a-b] but not [#] or [#x\ny].",
    'Text <img src="a.png" alt="Chart"> <IMG ALT="Upper"> <img src=x> <b>bold</b>',
    "One. Two! Three? four; five ;six; seven",
]


def _old_vs_new(cases, ordinary):
    for name, old, new, read in cases:
        old_re, new_re = re.compile(old, re.IGNORECASE), re.compile(new, re.IGNORECASE)
        for value in ordinary:
            assert read(old_re, value) == read(new_re, value), f"{name}: results differ for {value!r}"


def _group(index, strip=False):
    def read(pattern, value):
        match = pattern.match(value)
        if not match:
            return None
        group = match.group(index)
        return group.strip() if strip and group is not None else group
    return read


def _fast(pattern, value, flags=0, limit=1.0):
    started = time.perf_counter()
    for operation in ("match", "search", "findall", "sub"):
        compiled = re.compile(pattern, flags)
        if operation == "sub":
            compiled.sub("", value)
        else:
            getattr(compiled, operation)(value)
    elapsed = time.perf_counter() - started
    assert elapsed < limit, f"{pattern!r} took {elapsed:.2f}s on a hostile input"


def _source(name):
    return (APP / name).read_text(encoding="utf-8")


def _display_math_scanner():
    """Load ``_iter_display_math_brackets`` and its constants from the TeX export module."""
    tree = ast.parse(_source("functions_tex_export.py"))
    wanted = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_iter_display_math_brackets":
            wanted.append(node)
        elif isinstance(node, ast.Assign) and any(
            getattr(target, "id", "").startswith("DISPLAY_MATH_BRACKET_") for target in node.targets
        ):
            wanted.append(node)
    namespace = {}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), "functions_tex_export", "exec"), namespace)
    return namespace["_iter_display_math_brackets"]


def test_new_patterns_are_wired_in():
    """The application files use the rewritten patterns and no longer hold the old ones."""
    print("Testing the rewritten patterns are the ones in use...")
    export = _source("route_backend_conversation_export.py")
    operations = _source("functions_simplechat_operations.py")
    docx_markdown = _source("functions_docx_markdown.py")
    audit = _source("functions_native_audit.py")
    revisions = _source("functions_message_block_revisions.py")
    tex = _source("functions_tex_export.py")

    assert export.count(f"r'{HEADING_NEW}'") == 5 and f"r'{HEADING_OLD}'" not in export
    assert r"re.compile(r'^\s*#{1,6}\s+(\S(?:.*\S)?)\s*$')" in export
    assert f"re.sub(r'{LINK_NEW}', r'\\1', text)" in export and LINK_OLD not in export
    assert f're.sub(r"{LINK_NEW}", r"\\1 (\\2)", cleaned_text)' in docx_markdown
    assert LINK_OLD not in docx_markdown and LINK_OLD not in operations
    assert export.count(r"r'^(?:[-*+]|\d+[.)])\s+(\S.*)$'") == 2
    assert r"r'^#{1,6}\s+(\S.*)$'" in export
    assert r"r'(?<=[.!?])\s+|\s?;\s+'" in export
    assert r"re.sub(r'<img[^<>]*>', _describe_powerpoint_inline_image" in export
    assert r"re.sub(r'<[^<>]+>', ' ', sanitized)" in export
    assert r'r"^(#{1,6})\s+(\S.*)$"' in docx_markdown
    assert r'r"^[-*+]\s+(\S.*)$"' in docx_markdown and r'r"^\d+[.)]\s+(\S.*)$"' in docx_markdown
    assert r'r"^\s*(?:\|\s*)?:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+(?:\s*\|)?\s*$"' in audit
    assert audit.count(r"\[#[^\[\]\r\n]+\]") == 2
    assert r"(`{3,}|~{3,})[ \t]*([^ \t\n].*|)$')" in revisions
    assert "DISPLAY_MATH_BRACKET_REGEX" not in tex
    assert tex.count("_iter_display_math_brackets(") == 3
    print("Test passed!")


def test_rewritten_patterns_match_like_the_old_ones():
    """On ordinary lines and text, each new pattern gives the result the old one gave."""
    print("Testing old and new patterns agree on ordinary input...")
    stripped = [line.strip() for line in ORDINARY_LINES]
    _old_vs_new([
        ("heading", HEADING_OLD, HEADING_NEW, _group(1, strip=True)),
        ("indented heading", r"^\s*#{1,6}\s+(.+?)\s*$", r"^\s*#{1,6}\s+(\S(?:.*\S)?)\s*$", _group(1, strip=True)),
        ("heading greedy", r"^#{1,6}\s+(.+)$", r"^#{1,6}\s+(\S.*)$", _group(1)),
        ("heading level", r"^(#{1,6})\s+(.+)$", r"^(#{1,6})\s+(\S.*)$", _group(2)),
        ("bullet", r"^[-*+]\s+(.+)$", r"^[-*+]\s+(\S.*)$", _group(1)),
        ("number", r"^\d+[.)]\s+(.+)$", r"^\d+[.)]\s+(\S.*)$", _group(1)),
        ("bullet or number", r"^(?:[-*+]\s+|\d+[.)]\s+)(.+)$", r"^(?:[-*+]|\d+[.)])\s+(\S.*)$", _group(1)),
        ("slide marker", r"^(?:slide|page)\s+(\d{1,3})(?:\s*(?:[:.)-]|–|—)\s*(.+?))?$",
         r"^(?:slide|page)\s+(\d{1,3})(?:\s*(?:[:.)-]|–|—)\s*(\S.*))?$", _group(2, strip=True)),
        ("labelled line", r"^\s*(title|subtitle|bullet\s*points?|speaker\s*notes?|visual|image|chart)\s*:\s*(.*?)\s*$",
         r"^\s*(title|subtitle|bullet\s*points?|speaker\s*notes?|visual|image|chart)\s*:(.*)$", _group(2, strip=True)),
    ], stripped)
    _old_vs_new([
        ("table separator", r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$",
         r"^\s*(?:\|\s*)?:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+(?:\s*\|)?\s*$", lambda p, v: bool(p.match(v))),
        ("fence line", r"^( {0,3})(`{3,}|~{3,})[ \t]*(.*)$", r"^( {0,3})(`{3,}|~{3,})[ \t]*([^ \t\n].*|)$",
         lambda p, v: p.match(v).groups() if p.match(v) else None),
    ], ORDINARY_LINES + [line + "\r" for line in ORDINARY_LINES])
    _old_vs_new([
        ("markdown link", LINK_OLD, LINK_NEW, lambda p, v: p.sub(r"\1 (\2)", v)),
        ("citation marker", r"\[#[^\]\r\n]+\]", r"\[#[^\[\]\r\n]+\]", lambda p, v: sorted(set(p.findall(v)))),
        ("tag", r"<[^>]+>", r"<[^<>]+>", lambda p, v: p.sub(" ", v)),
    ], ORDINARY_TEXT)

    # Two deliberate differences: a citation marker cannot contain "[", and a tag cannot contain "<",
    # so an unclosed bracket or tag no longer swallows the next one.
    assert re.findall(r"\[#[^\[\]\r\n]+\]", "[#a[#2]") == ["[#2]"]
    assert re.sub(r"<[^<>]+>", " ", "a <b <i>c") == "a <b  c"

    # The sentence split runs on whitespace-collapsed text, where \s* and \s? agree.
    for text in ORDINARY_TEXT:
        normalized = re.sub(r"\s+", " ", text).strip()
        assert re.split(r"(?<=[.!?])\s+|\s*;\s+", normalized) == re.split(r"(?<=[.!?])\s+|\s?;\s+", normalized)

    # The display math scanner finds exactly the blocks the old pattern found.
    old_display_math = re.compile(r"\\\[([\s\S]+?)\\\]")
    iterate = _display_math_scanner()
    for text in ORDINARY_TEXT + ["\\[\\]x\\]", "\\[x", "\\[\\[a\\]", "a\\[b\\]c\\[d\\]e", "\\\\[a\\]"]:
        expected = [(match.start(), match.end(), match.group(1)) for match in old_display_math.finditer(text)]
        assert list(iterate(text)) == expected, f"display math differs for {text!r}"

    # The inline image description keeps the alt text exactly as the two old substitutions did.
    tree = ast.parse(_source("route_backend_conversation_export.py"))
    describe = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "_describe_powerpoint_inline_image")
    namespace = {"re": re}
    exec(compile(ast.Module(body=[describe], type_ignores=[]), "describe", "exec"), namespace)
    for text in ORDINARY_TEXT:
        old = re.sub(r'<img[^>]*alt="([^"]*)"[^>]*>',
                     lambda match: f"[Image: {match.group(1).strip() or 'Inline visual'}]", text, flags=re.IGNORECASE)
        old = re.sub(r"<img[^>]*>", "[Image]", old, flags=re.IGNORECASE)
        new = re.sub(r"<img[^<>]*>", namespace["_describe_powerpoint_inline_image"], text, flags=re.IGNORECASE)
        assert old == new, f"inline image: {old!r} != {new!r}"
    print("Test passed!")


def test_rewritten_patterns_finish_quickly_on_hostile_input():
    """The inputs code scanning reported finish in well under a second."""
    print("Testing the rewritten patterns on hostile input...")
    size = 20000
    _fast(HEADING_NEW, "#" + " " * size + "x\n")
    _fast(r"^\s*#{1,6}\s+(\S(?:.*\S)?)\s*$", "#" + "\t " * size + "\n")
    _fast(r"^(?:[-*+]|\d+[.)])\s+(\S.*)$", "* " + " " * size + "\n")
    _fast(r"^(?:slide|page)\s+(\d{1,3})(?:\s*(?:[:.)-]|–|—)\s*(\S.*))?$", "slide 1:" + " " * size + "\n")
    _fast(r"^\s*(title|subtitle|bullet\s*points?|speaker\s*notes?|visual|image|chart)\s*:(.*)$", "title:" + " " * size + "\n")
    _fast(r"(?<=[.!?])\s+|\s?;\s+", " ;" * size)
    _fast(LINK_NEW, "[\\" * size)
    _fast(LINK_NEW, "[a](" * size)
    _fast(r"<img[^<>]*>", "<img" * size, re.IGNORECASE)
    _fast(r"<[^<>]+>", "<" * size)
    _fast(r"^\s*(?:\|\s*)?:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+(?:\s*\|)?\s*$", "|---" + " " * size + "x")
    _fast(r"\[#[^\[\]\r\n]+\]", "[#" * size)
    _fast(r"^( {0,3})(`{3,}|~{3,})[ \t]*([^ \t\n].*|)$", "```" + "\t" * size + "\n")
    iterate = _display_math_scanner()
    for hostile in ("\\[a" * size, "\\\\[a" * size, "\\[" + "\\\\" * size):
        started = time.perf_counter()
        list(iterate(hostile))
        assert time.perf_counter() - started < 1.0, "display math scan was slow on a hostile input"
    print("Test passed!")


def test_front_end_markup_fixes():
    """Configured names and IDs are not inserted into the page as markup."""
    print("Testing the front-end markup fixes...")
    stepper = (APP / "static" / "js" / "agent_modal_stepper.js").read_text(encoding="utf-8")
    assert "badge.innerHTML = `${actionName}" not in stepper
    assert "badge.textContent = actionName;" in stepper and "globalTag.textContent = 'global';" in stepper

    details = (APP / "static" / "js" / "chat" / "chat-conversation-details.js").read_text(encoding="utf-8")
    assert 'data-conversation-id="${conversationId}"' not in details
    assert details.count('data-conversation-id="${safeConversationId}"') == 7

    message_text = (ROOT / "application" / "v2_ui" / "src" / "lib" / "messageText.ts").read_text(encoding="utf-8")
    body = message_text[message_text.index("function tableCell"):]
    assert body.index(".replace(/\\\\/g, '\\\\\\\\')") < body.index(".replace(/\\|/g, '\\\\|')")

    billing = (ROOT / "application" / "community_customizations" / "actions" / "azure_billing_retriever"
               / "azure_billing_plugin.py").read_text(encoding="utf-8")
    assert 'host = (urlparse(self.endpoint).hostname or "").lower()' in billing
    assert 'if host == "management.usgovcloudapi.net":' in billing
    assert '"management.usgovcloudapi.net" in host' not in billing
    print("Test passed!")


if __name__ == "__main__":
    tests = [
        test_new_patterns_are_wired_in,
        test_rewritten_patterns_match_like_the_old_ones,
        test_rewritten_patterns_finish_quickly_on_hostile_input,
        test_front_end_markup_fixes,
    ]
    failed = 0
    for test in tests:
        try:
            test()
        except Exception as exc:
            failed += 1
            print(f"Test failed: {exc}")
            import traceback
            traceback.print_exc()
    sys.exit(1 if failed else 0)
