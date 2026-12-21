# functions_docx_markdown.py
"""Write Markdown-like text into a Word document as headings, lists and paragraphs."""

import re


def _clean_markdown_like_text(value: str) -> str:
    cleaned_text = str(value or "").strip()
    cleaned_text = re.sub(r"\[([^\[\]]+)\]\(([^()]+(?:\([^()]*\)[^()]*)*)\)", r"\1 (\2)", cleaned_text)
    cleaned_text = cleaned_text.replace("**", "").replace("__", "").replace("`", "")
    cleaned_text = cleaned_text.replace("*_", "").replace("_*", "")
    return cleaned_text.strip()


def _append_markdown_like_content_to_docx(document, markdown_content: str) -> None:
    in_code_block = False
    for raw_line in str(markdown_content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.rstrip()
        stripped_line = line.strip()
        if stripped_line.startswith("```"):
            in_code_block = not in_code_block
            continue
        if not stripped_line:
            document.add_paragraph("")
            continue
        if in_code_block:
            document.add_paragraph(line)
            continue

        heading_match = re.match(r"^(#{1,6})\s+(\S.*)$", stripped_line)
        if heading_match:
            heading_level = min(len(heading_match.group(1)) + 1, 4)
            document.add_heading(_clean_markdown_like_text(heading_match.group(2)), level=heading_level)
            continue

        bullet_match = re.match(r"^[-*+]\s+(\S.*)$", stripped_line)
        if bullet_match:
            document.add_paragraph(_clean_markdown_like_text(bullet_match.group(1)), style="List Bullet")
            continue

        number_match = re.match(r"^\d+[.)]\s+(\S.*)$", stripped_line)
        if number_match:
            document.add_paragraph(_clean_markdown_like_text(number_match.group(1)), style="List Number")
            continue

        document.add_paragraph(_clean_markdown_like_text(stripped_line))
