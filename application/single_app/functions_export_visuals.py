# functions_export_visuals.py
"""Turn the inline visual blocks of an export document into rendered, embeddable HTML.

The wrapper markup and the PNG checks that every renderer shares live in
``functions_export_visual_markup``; this module runs the renderers built on them and passes the
markup names on to the exporters.
"""

from typing import Any, Dict, List, Optional

from functions_chart_export import replace_inline_chart_blocks_with_export_html
from functions_export_visual_markup import (
    EXPORT_VISUAL_KIND_CHART,
    EXPORT_VISUAL_KIND_IMAGE,
    EXPORT_VISUAL_KIND_DIAGRAM,
    EXPORT_VISUAL_KIND_MATH,
    EXPORT_VISUAL_WRAPPER_CLASS_BY_KIND,
    EXPORT_VISUAL_CAPTION_CLASS_BY_KIND,
    EXPORT_VISUAL_KIND_BY_WRAPPER_CLASS,
    EXPORT_VISUAL_WRAPPER_CLASSES,
    EXPORT_VISUAL_CAPTION_CLASSES,
    EXPORT_VISUAL_PNG_DATA_URI_PREFIX,
    EXPORT_VISUAL_PNG_MAGIC,
    EXPORT_VISUAL_ASSET_MAX_COUNT,
    EXPORT_VISUAL_ASSET_MAX_BYTES,
    EXPORT_VISUAL_ASSET_MAX_PIXELS,
    EXPORT_VISUAL_ASSET_MAX_SOURCE_LENGTH,
    EXPORT_VISUAL_ASSET_MAX_TEXT_LENGTH,
    EXPORT_VISUAL_ALT_TEXT_BY_KIND,
    build_export_visual_html,
    normalize_visual_source,
    normalize_visual_assets,
    build_visual_asset_map,
    decode_export_visual_png,
    build_export_visual_png_data_uri,
    find_export_visual_wrapper,
    find_export_visual_caption_node,
    get_export_visual_kind,
    is_export_visual_caption_class,
)
from functions_mermaid_export import replace_inline_mermaid_blocks_with_export_html
from functions_tex_export import replace_inline_tex_blocks_with_export_html


__all__ = [
    "EXPORT_VISUAL_ALT_TEXT_BY_KIND",
    "EXPORT_VISUAL_ASSET_MAX_BYTES",
    "EXPORT_VISUAL_ASSET_MAX_COUNT",
    "EXPORT_VISUAL_ASSET_MAX_PIXELS",
    "EXPORT_VISUAL_ASSET_MAX_SOURCE_LENGTH",
    "EXPORT_VISUAL_ASSET_MAX_TEXT_LENGTH",
    "EXPORT_VISUAL_CAPTION_CLASSES",
    "EXPORT_VISUAL_CAPTION_CLASS_BY_KIND",
    "EXPORT_VISUAL_KIND_BY_WRAPPER_CLASS",
    "EXPORT_VISUAL_KIND_CHART",
    "EXPORT_VISUAL_KIND_DIAGRAM",
    "EXPORT_VISUAL_KIND_IMAGE",
    "EXPORT_VISUAL_KIND_MATH",
    "EXPORT_VISUAL_PNG_DATA_URI_PREFIX",
    "EXPORT_VISUAL_PNG_MAGIC",
    "EXPORT_VISUAL_WRAPPER_CLASSES",
    "EXPORT_VISUAL_WRAPPER_CLASS_BY_KIND",
    "build_export_visual_html",
    "build_export_visual_png_data_uri",
    "build_visual_asset_map",
    "decode_export_visual_png",
    "find_export_visual_caption_node",
    "find_export_visual_wrapper",
    "get_export_visual_kind",
    "is_export_visual_caption_class",
    "normalize_visual_assets",
    "normalize_visual_source",
    "replace_inline_visual_blocks_with_export_html",
]


def replace_inline_visual_blocks_with_export_html(
    content: Any,
    visual_assets: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Convert every supported inline visual block into embeddable PNG-backed HTML.

    TeX runs first, while the content still has intact code fences, so display math
    detection can skip fenced blocks and never touch a chart payload or a Mermaid source.
    """
    rendered_content = str(content or '')
    if not rendered_content.strip():
        return rendered_content

    rendered_content = replace_inline_tex_blocks_with_export_html(rendered_content)
    rendered_content = replace_inline_chart_blocks_with_export_html(rendered_content)
    return replace_inline_mermaid_blocks_with_export_html(rendered_content, visual_assets)
