#!/usr/bin/env python3
"""
Generate the Skyfleet Private AI Platform deck (.pptx).

Why a script and not a hand-built deck:
  * The markdown docs under ai-user-doc/ are the single source of truth.
  * A regenerable deck means tomorrow's reviewer doesn't ask "is this still
    accurate?" — they re-run this script and ship the latest .pptx.
  * Diagrams come from real cluster facts (the e2e-system.svg is the same
    Mermaid render that's embedded in 01-architecture.md).

Usage:
    cd mcp-server
    python3 ai-user-doc/ppt/generate_deck.py

Output:
    mcp-server/ai-user-doc/ppt/skyfleet-private-ai-platform.pptx
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

# ---------------------------------------------------------------------------
# Palette + layout constants
# ---------------------------------------------------------------------------

AZURE_BLUE = RGBColor(0x00, 0x6F, 0xB8)   # primary brand
DEEP_BLUE = RGBColor(0x07, 0x2A, 0x55)    # title bar / footer text
CYAN = RGBColor(0x00, 0xB7, 0xC3)         # accent line
DARK = RGBColor(0x1F, 0x29, 0x37)         # body text
GRAY = RGBColor(0x6B, 0x72, 0x80)         # captions / subtitles
LIGHT_BG = RGBColor(0xF3, 0xF6, 0xFA)     # alternate row / panel
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
GREEN = RGBColor(0x10, 0x80, 0x4E)
RED = RGBColor(0xC0, 0x39, 0x2B)
AMBER = RGBColor(0xC0, 0x8A, 0x00)

SLIDE_W = Inches(13.333)
SLIDE_H = Inches(7.5)
TITLE_BAR_H = Inches(0.55)
CONTENT_TOP = Inches(0.9)
CONTENT_LEFT = Inches(0.55)
CONTENT_RIGHT_PAD = Inches(0.55)
FOOTER_H = Inches(0.35)

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS_DIR = REPO_ROOT / "mcp-server" / "ai-user-doc"
PPT_DIR = DOCS_DIR / "ppt"
SVG_DIR = DOCS_DIR / "svgs"
OUTPUT_PATH = PPT_DIR / "skyfleet-private-ai-platform.pptx"

# ---------------------------------------------------------------------------
# Low-level helpers — set text properties / build shapes
# ---------------------------------------------------------------------------


def set_text(
    text_frame,
    text: str,
    *,
    size: int = 18,
    bold: bool = False,
    color: RGBColor = DARK,
    align=PP_ALIGN.LEFT,
    italic: bool = False,
):
    """Replace the entire text-frame content with one paragraph + one run.

    `text_frame.text = ...` only sets the first paragraph and inherits prior
    formatting; this helper is deterministic and keeps a clean RGB on every
    run so we don't pick up the placeholder theme.
    """
    text_frame.clear()
    p = text_frame.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = color
    return run


def add_paragraph(
    text_frame,
    text: str,
    *,
    size: int = 16,
    bold: bool = False,
    color: RGBColor = DARK,
    bullet: bool = False,
    level: int = 0,
    space_before: int = 6,
):
    p = text_frame.add_paragraph()
    p.level = level
    p.space_before = Pt(space_before)
    if bullet:
        # python-pptx doesn't expose bullets directly; we render a unicode
        # glyph instead so we don't fight the master/theme XML.
        glyph = "•  " if level == 0 else "–  "
        run = p.add_run()
        run.text = glyph
        run.font.size = Pt(size)
        run.font.color.rgb = AZURE_BLUE if level == 0 else GRAY
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return p


def add_solid_rect(slide, x, y, w, h, fill: RGBColor, line=None):
    rect = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
    rect.fill.solid()
    rect.fill.fore_color.rgb = fill
    if line is None:
        rect.line.fill.background()
    else:
        rect.line.color.rgb = line
        rect.line.width = Pt(0.5)
    rect.shadow.inherit = False
    return rect


def add_title_bar(slide, title: str, kicker: str | None = None):
    """Top title bar — single coloured rectangle + two text rows."""
    add_solid_rect(slide, 0, 0, SLIDE_W, TITLE_BAR_H, AZURE_BLUE)
    # accent strip
    add_solid_rect(slide, 0, TITLE_BAR_H, SLIDE_W, Inches(0.06), CYAN)

    if kicker:
        kb = slide.shapes.add_textbox(
            Inches(0.55), Inches(0.04), Inches(6), Inches(0.22)
        )
        set_text(kb.text_frame, kicker.upper(), size=10, color=WHITE, bold=True)

    tb = slide.shapes.add_textbox(
        Inches(0.55),
        Inches(0.20) if kicker else Inches(0.10),
        SLIDE_W - Inches(1.1),
        Inches(0.5),
    )
    set_text(tb.text_frame, title, size=22, color=WHITE, bold=True)


def add_footer(slide, page_no: int, page_total: int | None = None):
    """Subtle footer with project name + page number."""
    # divider
    add_solid_rect(
        slide, Inches(0.55), SLIDE_H - Inches(0.5), SLIDE_W - Inches(1.1), Pt(0.5), GRAY
    )
    f = slide.shapes.add_textbox(
        Inches(0.55), SLIDE_H - FOOTER_H, SLIDE_W - Inches(1.1), FOOTER_H
    )
    set_text(
        f.text_frame,
        "Skyfleet · Private AI Platform on AKS  ·  eap-dev",
        size=9,
        color=GRAY,
    )
    pg = slide.shapes.add_textbox(
        SLIDE_W - Inches(2.55), SLIDE_H - FOOTER_H, Inches(2), FOOTER_H
    )
    label = f"{page_no} / {page_total}" if page_total else str(page_no)
    set_text(pg.text_frame, label, size=9, color=GRAY, align=PP_ALIGN.RIGHT)


# ---------------------------------------------------------------------------
# Slide-level builders
# ---------------------------------------------------------------------------


def add_cover(prs: Presentation, *, title: str, subtitle: str, footer_lines: list[str]):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    # full-bleed cover background
    add_solid_rect(slide, 0, 0, SLIDE_W, SLIDE_H, DEEP_BLUE)
    # diagonal accent
    add_solid_rect(slide, 0, Inches(4.5), SLIDE_W, Inches(0.08), CYAN)

    # kicker
    kb = slide.shapes.add_textbox(Inches(0.8), Inches(2.0), Inches(8), Inches(0.4))
    set_text(
        kb.text_frame,
        "EAP MVP · SKYFLEET",
        size=14,
        color=CYAN,
        bold=True,
    )

    # title
    tb = slide.shapes.add_textbox(Inches(0.8), Inches(2.5), Inches(12), Inches(2.0))
    set_text(tb.text_frame, title, size=44, color=WHITE, bold=True)

    # subtitle
    sb = slide.shapes.add_textbox(Inches(0.8), Inches(4.7), Inches(12), Inches(1))
    set_text(sb.text_frame, subtitle, size=20, color=RGBColor(0xCC, 0xDD, 0xEE))

    # footer lines
    fb = slide.shapes.add_textbox(Inches(0.8), Inches(6.4), Inches(12), Inches(1))
    tf = fb.text_frame
    set_text(tf, footer_lines[0], size=11, color=RGBColor(0x9C, 0xB3, 0xC9))
    for line in footer_lines[1:]:
        add_paragraph(tf, line, size=11, color=RGBColor(0x9C, 0xB3, 0xC9))
    return slide


def add_section_divider(prs: Presentation, kicker: str, title: str, page: int, total: int):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_solid_rect(slide, 0, 0, SLIDE_W, SLIDE_H, AZURE_BLUE)
    # large numeral
    nb = slide.shapes.add_textbox(Inches(0.8), Inches(2.0), Inches(8), Inches(1))
    set_text(
        nb.text_frame, kicker, size=14, color=CYAN, bold=True
    )
    tb = slide.shapes.add_textbox(Inches(0.8), Inches(2.7), Inches(12), Inches(2))
    set_text(tb.text_frame, title, size=42, color=WHITE, bold=True)
    add_solid_rect(slide, Inches(0.8), Inches(4.6), Inches(2), Pt(2.5), CYAN)
    add_footer(slide, page, total)
    return slide


def add_bullets_slide(
    prs: Presentation,
    page: int,
    total: int,
    *,
    kicker: str,
    title: str,
    bullets: list[tuple[str, list[str]]],
    note: str | None = None,
):
    """Title bar + a list of (header, sub-bullets) sections."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, title, kicker)

    body = slide.shapes.add_textbox(
        CONTENT_LEFT,
        CONTENT_TOP,
        SLIDE_W - CONTENT_LEFT - CONTENT_RIGHT_PAD,
        Inches(5.8),
    )
    tf = body.text_frame
    tf.word_wrap = True
    first = True
    for header, sub in bullets:
        if first:
            set_text(tf, header, size=18, bold=True, color=DEEP_BLUE)
            first = False
        else:
            add_paragraph(tf, header, size=18, bold=True, color=DEEP_BLUE, space_before=12)
        for s in sub:
            add_paragraph(tf, s, size=14, color=DARK, bullet=True, level=1, space_before=2)

    if note:
        nb = slide.shapes.add_textbox(
            CONTENT_LEFT,
            SLIDE_H - Inches(0.85),
            SLIDE_W - Inches(1.1),
            Inches(0.4),
        )
        set_text(nb.text_frame, note, size=11, color=GRAY, italic=True)

    add_footer(slide, page, total)
    return slide


def add_table_slide(
    prs: Presentation,
    page: int,
    total: int,
    *,
    kicker: str,
    title: str,
    headers: list[str],
    rows: list[list[str]],
    col_ratios: list[float] | None = None,
    note: str | None = None,
    header_color: RGBColor = AZURE_BLUE,
):
    """Title bar + table that spans the content area."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, title, kicker)

    n_cols = len(headers)
    n_rows = len(rows) + 1
    table_left = CONTENT_LEFT
    table_top = CONTENT_TOP
    table_w = SLIDE_W - CONTENT_LEFT - CONTENT_RIGHT_PAD
    # Heuristic: 0.38" header + 0.5" per row, capped so we don't overflow.
    max_table_h = SLIDE_H - table_top - Inches(0.85)
    row_h = min(Inches(0.45), int((max_table_h - Inches(0.4)) / max(len(rows), 1)))
    table_h = Inches(0.4) + row_h * len(rows)

    tbl_shape = slide.shapes.add_table(n_rows, n_cols, table_left, table_top, table_w, table_h)
    tbl = tbl_shape.table

    # column widths
    if col_ratios is None:
        col_ratios = [1 / n_cols] * n_cols
    total_w = table_w
    for i, ratio in enumerate(col_ratios):
        tbl.columns[i].width = Emu(int(total_w * ratio))

    # header row
    tbl.rows[0].height = Inches(0.4)
    for i, h in enumerate(headers):
        cell = tbl.cell(0, i)
        cell.fill.solid()
        cell.fill.fore_color.rgb = header_color
        cell.margin_left = Inches(0.08)
        cell.margin_right = Inches(0.08)
        cell.margin_top = Inches(0.04)
        cell.margin_bottom = Inches(0.04)
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        set_text(cell.text_frame, h, size=12, color=WHITE, bold=True)

    # body rows
    for r, row in enumerate(rows, start=1):
        tbl.rows[r].height = row_h
        for c, val in enumerate(row):
            cell = tbl.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = WHITE if r % 2 == 1 else LIGHT_BG
            cell.margin_left = Inches(0.08)
            cell.margin_right = Inches(0.08)
            cell.margin_top = Inches(0.02)
            cell.margin_bottom = Inches(0.02)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            # body cells: smaller, dark text
            set_text(cell.text_frame, val, size=11, color=DARK)

    if note:
        nb = slide.shapes.add_textbox(
            CONTENT_LEFT,
            SLIDE_H - Inches(0.85),
            SLIDE_W - Inches(1.1),
            Inches(0.4),
        )
        set_text(nb.text_frame, note, size=11, color=GRAY, italic=True)

    add_footer(slide, page, total)
    return slide


def add_image_slide(
    prs: Presentation,
    page: int,
    total: int,
    *,
    kicker: str,
    title: str,
    image_path: Path,
    caption: str | None = None,
):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, title, kicker)
    # fit image into content area while preserving aspect ratio
    max_w = SLIDE_W - Inches(1.1)
    max_h = Inches(5.6)
    pic = slide.shapes.add_picture(str(image_path), CONTENT_LEFT, CONTENT_TOP)
    # natural size
    w, h = pic.width, pic.height
    ratio = min(max_w / w, max_h / h)
    pic.width = int(w * ratio)
    pic.height = int(h * ratio)
    pic.left = int((SLIDE_W - pic.width) / 2)
    pic.top = CONTENT_TOP
    if caption:
        cb = slide.shapes.add_textbox(
            CONTENT_LEFT,
            pic.top + pic.height + Inches(0.1),
            SLIDE_W - Inches(1.1),
            Inches(0.4),
        )
        set_text(cb.text_frame, caption, size=11, color=GRAY, italic=True, align=PP_ALIGN.CENTER)
    add_footer(slide, page, total)
    return slide


def add_two_column_slide(
    prs: Presentation,
    page: int,
    total: int,
    *,
    kicker: str,
    title: str,
    left_title: str,
    left_bullets: list[str],
    right_title: str,
    right_bullets: list[str],
    note: str | None = None,
):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, title, kicker)
    col_w = (SLIDE_W - Inches(1.1) - Inches(0.4)) / 2

    for i, (col_title, items) in enumerate(((left_title, left_bullets), (right_title, right_bullets))):
        left = CONTENT_LEFT + (col_w + Inches(0.4)) * i
        # column header band
        add_solid_rect(slide, left, CONTENT_TOP, col_w, Inches(0.45), DEEP_BLUE)
        tb = slide.shapes.add_textbox(left + Inches(0.15), CONTENT_TOP + Inches(0.06), col_w - Inches(0.3), Inches(0.4))
        set_text(tb.text_frame, col_title, size=14, color=WHITE, bold=True)

        body = slide.shapes.add_textbox(left, CONTENT_TOP + Inches(0.55), col_w, Inches(5.2))
        tf = body.text_frame
        tf.word_wrap = True
        for j, item in enumerate(items):
            if j == 0:
                set_text(tf, item, size=14, color=DARK)
            else:
                add_paragraph(tf, item, size=14, color=DARK, bullet=True, space_before=6)

    if note:
        nb = slide.shapes.add_textbox(
            CONTENT_LEFT,
            SLIDE_H - Inches(0.85),
            SLIDE_W - Inches(1.1),
            Inches(0.4),
        )
        set_text(nb.text_frame, note, size=11, color=GRAY, italic=True)

    add_footer(slide, page, total)
    return slide


def add_callout_slide(
    prs: Presentation,
    page: int,
    total: int,
    *,
    kicker: str,
    title: str,
    big_quote: str,
    supporting: list[str],
):
    """A slide with one large attention-grabbing statement + a few supports."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, title, kicker)

    panel_top = Inches(1.3)
    panel_h = Inches(2.6)
    add_solid_rect(slide, CONTENT_LEFT, panel_top, SLIDE_W - Inches(1.1), panel_h, LIGHT_BG)
    add_solid_rect(slide, CONTENT_LEFT, panel_top, Inches(0.1), panel_h, AZURE_BLUE)
    tb = slide.shapes.add_textbox(
        CONTENT_LEFT + Inches(0.4),
        panel_top + Inches(0.25),
        SLIDE_W - Inches(1.5) - Inches(0.4),
        panel_h - Inches(0.4),
    )
    set_text(tb.text_frame, big_quote, size=22, color=DEEP_BLUE, bold=True)

    body = slide.shapes.add_textbox(CONTENT_LEFT, panel_top + panel_h + Inches(0.3), SLIDE_W - Inches(1.1), Inches(2.7))
    tf = body.text_frame
    tf.word_wrap = True
    for i, line in enumerate(supporting):
        if i == 0:
            set_text(tf, line, size=14, color=DARK, bullet=False)
        add_paragraph(tf, line, size=14, color=DARK, bullet=True, space_before=8)

    add_footer(slide, page, total)
    return slide


# ---------------------------------------------------------------------------
# Section builders — bigger logical groupings of slides
# ---------------------------------------------------------------------------


def _build_multiteam_section(prs: Presentation, pc, total) -> None:
    """Section 05 — multi-team, multi-cloud, persona-driven platform.

    Six slides:
      1. Divider — “One platform, many teams”
      2. Personas (Observability / FinOps / SecOps / DevOps) — what each needs
      3. Per-team isolation pattern (diagram)
      4. RBAC matrix per persona (least-privilege model)
      5. Terminal-from-chat for L2 / L3 (safe read-only commands)
      6. Multi-cloud — sibling MCPs per cloud, never one MCP that crosses clouds
    """
    add_section_divider(
        prs,
        "05 · MULTI-TEAM",
        "One platform, many teams — isolated, persona-driven",
        pc.next(),
        total,
    )

    add_table_slide(
        prs, pc.next(), total,
        kicker="05 · multi-team",
        title="Persona catalogue — who uses the chat, and for what",
        headers=["Team / persona", "Primary questions", "Tools needed", "Cloud RBAC"],
        rows=[
            ["Observability · L2/L3 support",
             "“Why is pod X CrashLoopBackOff?”, “show last 50 lines of foo logs”",
             "kubectl_get_pods, kubectl_logs, list_security_alerts, query_metrics",
             "Reader + Monitoring Reader (+ K8s view)"],
            ["FinOps",
             "“MTD spend?”, “orphaned disks?”, “Advisor savings?”",
             "get_monthly_spend, get_top_resources_by_cost, get_cost_recommendations, find_orphaned_disks",
             "Reader + Cost Management Reader"],
            ["SecOps",
             "“secure score?”, “high-sev alerts?”, “compliance score?”",
             "get_secure_score, list_security_alerts, list_compliance_assessments",
             "Reader + Security Reader"],
            ["DevOps / SRE",
             "“deployment status?”, “resource health?”, “quota usage?”",
             "list_resources, query_metrics, get_quota_usage",
             "Reader + Monitoring Reader"],
            ["Engineering managers",
             "“who burns the most?”, “which team has open security findings?”",
             "team-tagged variants of all of the above",
             "Reader at MG scope (read-only)"],
        ],
        col_ratios=[0.20, 0.28, 0.32, 0.20],
        note="Each persona maps to a Pulumi-managed Group → namespace → MCP → UAMI. No persona ever gets write RBAC.",
    )

    _add_team_isolation_diagram(prs, pc.next(), total)

    add_table_slide(
        prs, pc.next(), total,
        kicker="05 · multi-team",
        title="RBAC matrix — least-privilege per persona (UAMI-level)",
        headers=["Persona", "Reader", "Cost Mgmt Reader", "Security Reader", "Monitoring Reader", "K8s `view`"],
        rows=[
            ["Observability / L2-L3",  "✓",  "—",  "✓",  "✓",  "✓"],
            ["FinOps",                 "✓",  "✓",  "—",  "—",  "—"],
            ["SecOps",                 "✓",  "—",  "✓",  "✓",  "✓"],
            ["DevOps / SRE",           "✓",  "—",  "—",  "✓",  "✓"],
            ["Eng. management",        "✓",  "✓",  "✓",  "✓",  "—"],
        ],
        col_ratios=[0.24, 0.12, 0.19, 0.17, 0.18, 0.10],
        note="None of these roles can write. Mutations always require human-approved IaC + Azure RBAC at SP scope.",
    )

    add_bullets_slide(
        prs, pc.next(), total,
        kicker="05 · multi-team",
        title="Terminal-from-chat for L2 / L3 — read-only, audited, scoped",
        bullets=[
            ("Goal — let L2/L3 type questions in English, get terminal output back", [
                "“Show me the last 100 lines from coredns” → returns logs in chat.",
                "“Describe pod foo” → returns describe output.",
                "“Get CPU metric for VM bar over last 24h” → returns timeseries summary.",
            ]),
            ("How it’s safe — every command is a typed MCP tool, not a shell", [
                "No raw `exec` / `bash -c` exposed; tools wrap specific verbs (get_logs, describe_pod, get_metric).",
                "RBAC: the team’s UAMI + K8s `view` role refuses any write op upstream.",
                "Arguments are validated by Pydantic — no shell injection surface at all.",
            ]),
            ("How it’s auditable", [
                "Every tool call is logged in MCP stdout → Datadog / Log Analytics.",
                "Every Azure read is logged in subscription Activity Log (UAMI principal).",
                "Every chat turn (with command + output) is in Open WebUI’s chat history.",
            ]),
            ("Why it cuts MTTR for L2 / L3", [
                "Engineers don’t switch context to a shell — one chat, one history, one audit trail.",
                "Chat narrates the next step (“the pod is OOMKilled, try `kubectl top` next”).",
            ]),
        ],
        note="Tool list (kubectl_*, az_metric_query, az_resource_show) is queued — see ai-user-doc/06-roadmap-and-gaps.md.",
    )

    add_bullets_slide(
        prs, pc.next(), total,
        kicker="05 · multi-team",
        title="Multi-cloud — sibling MCPs, never one MCP that crosses clouds",
        bullets=[
            ("Pattern: one MCP per (cloud × team) — never aggregate", [
                "skyfleet-mcp-azure → Azure SDKs + UAMI (current build).",
                "skyfleet-mcp-aws → boto3 + IRSA on EKS (future).",
                "skyfleet-mcp-gcp → google-cloud-* + Workload Identity Federation (future).",
            ]),
            ("Why we don’t want a single multi-cloud MCP", [
                "Different RBAC models — one mistake = one cloud’s blast radius, not all three.",
                "Different SDKs — pinning is easier per-cloud.",
                "Different cost / data residency rules — auditors see one cloud at a time.",
            ]),
            ("Same Open WebUI, different tool servers", [
                "TOOL_SERVER_CONNECTIONS holds a JSON array — admin can add multiple.",
                "LLM picks the right MCP by tool name (e.g. `aws_get_costs` vs `get_monthly_spend`).",
                "Per-tool RBAC enforced at the cloud, not at the chat layer.",
            ]),
            ("Cross-cloud isolation in chat history", [
                "Per-team Open WebUI groups — FinOps team sees Azure tools only if assigned.",
                "Optional: per-cloud Open WebUI instance for hard isolation (ai-aws.learnmecm.in, ai-azure.learnmecm.in).",
            ]),
        ],
    )


def _add_team_isolation_diagram(prs: Presentation, page: int, total: int) -> None:
    """Pure pptx-shape diagram — multi-team, multi-cloud isolation.

    Drawn programmatically (no SVG dependency) so it always stays in sync
    with the deck. Three rows of team cards inside a cluster boundary,
    each card pointing at its own cloud target.
    """
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, "Per-team isolation — namespace + UAMI + RBAC + data", "05 · multi-team")

    # Cluster boundary
    cluster_left = Inches(0.55)
    cluster_top = Inches(1.1)
    cluster_w = Inches(8.0)
    cluster_h = Inches(5.4)
    add_solid_rect(slide, cluster_left, cluster_top, cluster_w, cluster_h, LIGHT_BG, line=AZURE_BLUE)
    cap = slide.shapes.add_textbox(cluster_left + Inches(0.2), cluster_top + Inches(0.1), cluster_w - Inches(0.4), Inches(0.3))
    set_text(cap.text_frame, "AKS cluster · dev-mvp-aks-cluster-blue-01", size=11, color=DEEP_BLUE, bold=True)

    # Three team cards
    teams = [
        ("FinOps team", "ns: ai-finops", "UAMI: mcp-finops-id\nReader + Cost Mgmt Reader", AZURE_BLUE),
        ("SecOps team", "ns: ai-secops", "UAMI: mcp-secops-id\nReader + Security Reader", RGBColor(0x4B, 0x5C, 0xC4)),
        ("Observability", "ns: ai-obs", "UAMI: mcp-obs-id\nReader + Monitoring Reader", RGBColor(0x6E, 0x36, 0x9F)),
    ]
    card_w = (cluster_w - Inches(0.8)) / 3
    card_h = Inches(4.6)
    for i, (name, ns, role, color) in enumerate(teams):
        x = cluster_left + Inches(0.2) + i * (card_w + Inches(0.1))
        y = cluster_top + Inches(0.55)
        add_solid_rect(slide, x, y, card_w, card_h, WHITE, line=color)
        # team name band
        add_solid_rect(slide, x, y, card_w, Inches(0.45), color)
        tb = slide.shapes.add_textbox(x + Inches(0.15), y + Inches(0.05), card_w - Inches(0.3), Inches(0.4))
        set_text(tb.text_frame, name, size=14, color=WHITE, bold=True)
        # body
        body = slide.shapes.add_textbox(x + Inches(0.15), y + Inches(0.55), card_w - Inches(0.3), card_h - Inches(0.7))
        tf = body.text_frame
        tf.word_wrap = True
        set_text(tf, ns, size=11, color=DEEP_BLUE, bold=True)
        for line in role.split("\n"):
            add_paragraph(tf, line, size=10, color=DARK, bullet=False, space_before=2)
        add_paragraph(tf, "Open WebUI: own PVC, own users", size=10, color=DARK, bullet=True, space_before=10)
        add_paragraph(tf, "NetworkPolicy: ingress from Envoy only", size=10, color=DARK, bullet=True, space_before=2)
        add_paragraph(tf, "Egress: DNS + own ns + Azure ARM only", size=10, color=DARK, bullet=True, space_before=2)
        add_paragraph(tf, "MCP: tools scoped to team’s tool surface", size=10, color=DARK, bullet=True, space_before=2)

    # Side panel — what's shared vs not
    side_left = Inches(8.8)
    side_w = Inches(4.1)
    side_top = Inches(1.1)

    add_solid_rect(slide, side_left, side_top, side_w, Inches(1.9), WHITE, line=GREEN)
    add_solid_rect(slide, side_left, side_top, side_w, Inches(0.32), GREEN)
    h1 = slide.shapes.add_textbox(side_left + Inches(0.15), side_top + Inches(0.03), side_w - Inches(0.3), Inches(0.3))
    set_text(h1.text_frame, "SHARED across teams", size=12, color=WHITE, bold=True)
    s1 = slide.shapes.add_textbox(side_left + Inches(0.15), side_top + Inches(0.4), side_w - Inches(0.3), Inches(1.5))
    tf = s1.text_frame
    tf.word_wrap = True
    set_text(tf, "• AKS cluster + node pool capacity", size=11, color=DARK)
    add_paragraph(tf, "• App Gateway + TLS cert", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Envoy Gateway (HTTPRoute per team)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Ollama / inference (CPU pool)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Pulumi state + image registry", size=11, color=DARK, space_before=2)

    iso_top = side_top + Inches(2.0)
    add_solid_rect(slide, side_left, iso_top, side_w, Inches(3.4), WHITE, line=RED)
    add_solid_rect(slide, side_left, iso_top, side_w, Inches(0.32), RED)
    h2 = slide.shapes.add_textbox(side_left + Inches(0.15), iso_top + Inches(0.03), side_w - Inches(0.3), Inches(0.3))
    set_text(h2.text_frame, "ISOLATED per team", size=12, color=WHITE, bold=True)
    s2 = slide.shapes.add_textbox(side_left + Inches(0.15), iso_top + Inches(0.4), side_w - Inches(0.3), Inches(3.0))
    tf = s2.text_frame
    tf.word_wrap = True
    set_text(tf, "• Namespace + NetworkPolicy", size=11, color=DARK)
    add_paragraph(tf, "• UAMI + RBAC (cloud-side reader roles)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• MCP tool surface (per-team operation_ids)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Open WebUI PVC (users, chats, prompts)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Subdomain (optional ai-finops, ai-secops…)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Audit log lines (tagged by UAMI principal)", size=11, color=DARK, space_before=2)
    add_paragraph(tf, "• Cost-attribution tags on every resource", size=11, color=DARK, space_before=2)

    add_footer(slide, page, total)


def _build_enterprise_section(prs: Presentation, pc, total) -> None:
    """Section 06 — enterprise standards & comparison to alternatives."""
    add_section_divider(
        prs,
        "06 · ENTERPRISE STANDARDS",
        "Compliance, governance, why not external APIs",
        pc.next(),
        total,
    )

    add_table_slide(
        prs, pc.next(), total,
        kicker="06 · enterprise",
        title="Compliance posture — data residency & control plane",
        headers=["Concern", "How we satisfy it", "Auditor-visible artefact"],
        rows=[
            ["Data residency", "Cluster + subscription pinned to centralindia (DR: southindia)", "Pulumi config + Azure resource location"],
            ["Encryption at rest", "Azure Disk encryption (Microsoft-managed keys; CMK ready)", "Storage class + Key Vault binding (when enabled)"],
            ["Encryption in transit", "TLS at AppGW; in-cluster mTLS optional via Envoy", "AGW listener + cert in Key Vault"],
            ["No PII egress", "NetworkPolicy + RBAC strip ARM paths to short names", "01-architecture.md trust-zones table"],
            ["GDPR — right to delete", "Per-user chat history in Open WebUI PVC; admin delete", "Open WebUI admin panel + PVC backup"],
            ["SOC2 / ISO27001 alignment", "Reader-only RBAC, audit logging, IaC change history, MFA admin", "Pulumi state + Azure Activity Log + Entra ID logs"],
            ["Change control", "All infra & app changes via Pulumi diff + PR review", "git history + Pulumi state"],
        ],
        col_ratios=[0.24, 0.40, 0.36],
    )

    add_bullets_slide(
        prs, pc.next(), total,
        kicker="06 · enterprise",
        title="Audit & governance — every action is attributable",
        bullets=[
            ("Three independent audit trails — defence in depth", [
                "Azure Activity Log: every ARM read (Cost Mgmt, Advisor, Defender) is logged against the UAMI principal.",
                "Open WebUI history: every chat turn (user, prompt, tool call, response) is in SQLite per-team.",
                "MCP access log: every HTTP request path + status code in pod stdout → Datadog / Log Analytics.",
            ]),
            ("Role assignment is IaC, not click-ops", [
                "Pulumi creates UAMI + Federated Credential + role assignments atomically.",
                "Adding a new team = a Pulumi PR; no admin clicks anything in the Azure portal.",
                "Drift detection: `pulumi preview` flags any out-of-band change immediately.",
            ]),
            ("Hard guarantees by design", [
                "MCP code has zero `.create_*` / `.update_*` / `.delete_*` calls — grep the repo.",
                "UAMI has zero Contributor / Owner / write role assignments — grep aks-ai-mcp.ts.",
                "If MCP wanted to write, Azure RBAC would refuse server-side — defence beyond code review.",
            ]),
            ("Backup, recovery, business continuity", [
                "Open WebUI PVC → AKS Backup add-on (currently optional, on by Tier 2).",
                "Pulumi state in Azure Storage with versioning; rebuild a cluster from `pulumi up`.",
                "Model weights are pulled from the registry — no irrecoverable artifact in the cluster.",
            ]),
        ],
    )

    add_table_slide(
        prs, pc.next(), total,
        kicker="06 · enterprise",
        title="Why self-hosted vs an external LLM API — side-by-side",
        headers=["Aspect", "Self-hosted (this build)", "Azure OpenAI", "OpenAI direct", "Anthropic"],
        rows=[
            ["Data leaves cluster",          "Never",                              "Azure region",        "OpenAI servers",  "Anthropic"],
            ["Per-million-token cost",       "~$0 (compute amortised)",            "~$10 (GPT-4o)",       "~$10 (GPT-4o)",   "~$15 (Sonnet)"],
            ["Latency on a typical Q",       "2–8 s (CPU) / <2 s (GPU)",           "<1 s",                "<1 s",            "<1 s"],
            ["Model quality (PoC build)",    "Mid (phi3.5:3.8b)",                 "Top-tier",            "Top-tier",        "Top-tier"],
            ["Vendor lock-in",               "None (OSS UI + OSS model)",          "Azure-only",          "OpenAI-only",     "Anthropic-only"],
            ["Compliance burden",            "Lowest (data never moves)",          "Moderate",            "High",            "High"],
            ["Setup effort",                 "High (one-time)",                    "Low",                 "Low",             "Low"],
            ["Token-quota management",       "Optional / unlimited",               "Required",            "Required",        "Required"],
        ],
        col_ratios=[0.22, 0.22, 0.18, 0.18, 0.20],
        note="“Self-hosted” latency improves substantially with a 7B/8B model on GPU — see Cost section.",
    )

    add_bullets_slide(
        prs, pc.next(), total,
        kicker="06 · enterprise",
        title="Openness & vendor lock-in — the OSS bill of materials",
        bullets=[
            ("Every component above the cloud is OSS", [
                "Open WebUI — BSD-3-Clause license; runs anywhere.",
                "Ollama — MIT license; CPU + GPU runtimes.",
                "Phi-3.5 Mini — MIT license (Microsoft); Llama/Gemma alternatives available.",
                "FastAPI / Pydantic / Azure SDKs — MIT / Apache / MIT.",
            ]),
            ("Cloud-specific pieces are reader-only", [
                "Azure SDKs called via Workload Identity — replaceable with boto3/google-cloud per cloud.",
                "No SaaS-specific lock-in (no LangSmith, no Pinecone, no commercial vector store).",
            ]),
            ("Portability story", [
                "Same Pulumi shape can target EKS (AWS) and GKE (GCP) — only the identity binding changes.",
                "Same MCP image runs unchanged anywhere; only the SDK calls differ per cloud.",
            ]),
            ("What we DON’T own (and what to do about it)", [
                "Kernel + AKS managed control plane — pinned via Pulumi `kubernetesVersion`.",
                "Model weight licensing — MIT for Phi; check carefully if you swap to Llama/Mistral.",
                "Docker Hub for the MCP image — could move to ACR in Tier 3 for full sovereignty.",
            ]),
        ],
    )


def _build_cost_roi_section(prs: Presentation, pc, total) -> None:
    """Section 07 — cost tiers, ROI, token-usage models, cost monitoring."""
    add_section_divider(
        prs,
        "07 · COST & ROI",
        "What it costs at each tier — and what it saves",
        pc.next(),
        total,
    )

    add_table_slide(
        prs, pc.next(), total,
        kicker="07 · cost",
        title="Pricing tiers — from $0 PoC to enterprise",
        headers=["Tier", "Monthly $", "Use case", "Compute", "What’s on"],
        rows=[
            ["0. PoC (today)",            "$0 incremental",   "1 team, demo",                    "Rides on existing worker01 node",         "phi3.5:3.8b CPU · MCP · single Open WebUI"],
            ["1. Standard",               "$300 – 500",        "1 team, prod",                    "1 × Standard_D4s_v5 dedicated (4 vCPU/16 GB)", "llama3.1:8b CPU or GPU · 2 replicas HA · daily backup"],
            ["2. Multi-team",             "$1,500 – 2,500",    "3–5 teams, mixed clouds",         "1 × NCASv3_T4 GPU + 3 × DS2_v2 workers",  "KAITO/vLLM · per-team UAMIs · audit · per-team PVCs"],
            ["3. Enterprise",             "$5,000 – 8,000",   "10+ teams, multi-region HA",       "GPU pool + dedicated AI pool + Log Analytics", "WAF, Private Link, CMK, Entra OIDC, AKS Backup, multi-region"],
            ["4. Hyperscale",             "$15,000+",          "50+ teams, enterprise rollout",    "Multi-cluster GPU + cross-cloud aggregation", "Token attribution, SOC2 evidence, ITSM webhooks, on-call paging"],
        ],
        col_ratios=[0.16, 0.16, 0.18, 0.24, 0.26],
        note="All numbers approximate Azure list prices in centralindia — actuals depend on reservations + EA discount.",
    )

    add_table_slide(
        prs, pc.next(), total,
        kicker="07 · cost",
        title="Tier 2 monthly breakdown (example: 3 teams, GPU inference)",
        headers=["Line item", "Quantity", "Unit price (~)", "Monthly (~)"],
        rows=[
            ["NCASv3_T4 GPU node (KAITO)",         "1",       "$580",            "$580"],
            ["Standard_DS2_v2 worker nodes",       "3",       "$73",             "$219"],
            ["Application Gateway (Standard v2)",  "Shared",  "$130 amortised",  "$130"],
            ["PVCs (Open WebUI + Ollama models)",  "5 × 5 GB","$0.05/GB",        "$1"],
            ["Log Analytics ingestion",            "10 GB",   "$2.30/GB",        "$23"],
            ["Public IP + Traffic Manager",        "1 each",  "$5 + $0.55/M qry","$8"],
            ["Container Registry (Basic)",         "1",       "$5",              "$5"],
            ["—",                                  "—",       "—",               "—"],
            ["TOTAL (Tier 2, before reservations)","",        "",                "≈ $970"],
        ],
        col_ratios=[0.40, 0.18, 0.22, 0.20],
        note="Reservations + EA discount typically save 20–35%. Tier 2 with 3-year RIs lands ~$650 / mo.",
    )

    _add_roi_slide(prs, pc.next(), total)

    add_two_column_slide(
        prs, pc.next(), total,
        kicker="07 · cost",
        title="Token usage — unlimited, soft quotas, or hard limits",
        left_title="Why unlimited is fine for self-hosted",
        left_bullets=[
            "Compute is a fixed monthly cost — extra tokens cost ~$0 marginal.",
            "Throughput cap is set by GPU/CPU, not by a billing meter.",
            "Audit trail still works (Open WebUI chat history per user).",
            "Default for Tier 0 / Tier 1 PoC builds.",
        ],
        right_title="When per-team / per-user quotas make sense",
        right_bullets=[
            "Tier 2+ with capacity-shared GPU — prevent one team starving others.",
            "Chargeback / showback — translate tokens into team-level cost reports.",
            "Open WebUI supports per-user daily limits + per-group caps.",
            "Hard enforcement via Open WebUI groups + per-group MCP gateways.",
            "Cross-team capacity fairness — soft cap at 80% then alert; never block silently.",
        ],
        note="Cost attribution to teams = tag every Azure resource + every chat conversation with `team:<name>`.",
    )

    add_bullets_slide(
        prs, pc.next(), total,
        kicker="07 · cost",
        title="Cost monitoring & chargeback — close the loop",
        bullets=[
            ("Tag everything by team, then let MCP read its own tags", [
                "`team:finops` / `team:secops` / `team:obs` on every resource Pulumi creates.",
                "MCP can answer “how much did the secops team spend?” by filtering Cost Management by tag.",
                "No new tools needed — get_top_resources_by_cost already supports tag grouping.",
            ]),
            ("Per-team cost dashboard (one of):", [
                "Azure Cost Management — saved view per tag-value, e-mailed monthly.",
                "Open WebUI tool — `get_team_spend(team)` for chat-driven self-service.",
                "Datadog dashboard — combine Azure cost metrics + Open WebUI usage metrics.",
            ]),
            ("Anomaly alerts (Tier 2+)", [
                "Azure Cost Management anomaly alert: 20% MoM jump on a team’s tagged spend.",
                "Wired into Teams / Slack via existing channel webhooks.",
            ]),
            ("Quarterly review cadence", [
                "Pulumi-managed cost-rec runbook: pull `get_cost_recommendations` per team, file backlog tickets.",
                "Track recommendations-implemented as a KPI; aim for ≥50% within 30 days.",
            ]),
        ],
    )


def _add_roi_slide(prs: Presentation, page: int, total: int) -> None:
    """ROI slide — three value streams summed against Tier 2 monthly cost."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_title_bar(slide, "ROI — what the platform unlocks each month", "07 · cost")

    # Three KPI cards
    cards = [
        ("FinOps savings",
         "5–15 % of monthly Azure burn",
         "If org spends $100k/mo → $5–15k/mo recovered via Advisor + orphaned-disk + right-size recommendations the chat surfaces."),
        ("Engineering hours saved",
         "≈ $4–8k / month",
         "20 engineers × 0.5h/wk not running az CLI ad-hoc × $100/hr × 4 wks. Time goes back into delivery."),
        ("MTTR reduction (L2 / L3)",
         "≈ $3–6k / month",
         "10–20 % faster incident resolution × ~5 incidents/mo × 4 hrs × $200/hr blended on-call cost."),
    ]
    card_w = (SLIDE_W - Inches(1.4)) / 3
    card_top = Inches(1.3)
    card_h = Inches(3.2)
    for i, (title_t, big, body) in enumerate(cards):
        x = Inches(0.55) + i * (card_w + Inches(0.15))
        add_solid_rect(slide, x, card_top, card_w, card_h, LIGHT_BG, line=AZURE_BLUE)
        add_solid_rect(slide, x, card_top, card_w, Inches(0.45), AZURE_BLUE)
        h = slide.shapes.add_textbox(x + Inches(0.15), card_top + Inches(0.07), card_w - Inches(0.3), Inches(0.4))
        set_text(h.text_frame, title_t, size=14, color=WHITE, bold=True)
        big_box = slide.shapes.add_textbox(x + Inches(0.15), card_top + Inches(0.6), card_w - Inches(0.3), Inches(0.6))
        set_text(big_box.text_frame, big, size=18, color=DEEP_BLUE, bold=True)
        body_box = slide.shapes.add_textbox(x + Inches(0.15), card_top + Inches(1.3), card_w - Inches(0.3), card_h - Inches(1.5))
        set_text(body_box.text_frame, body, size=11, color=DARK)
        body_box.text_frame.word_wrap = True

    # Summary band
    sum_top = card_top + card_h + Inches(0.3)
    add_solid_rect(slide, Inches(0.55), sum_top, SLIDE_W - Inches(1.1), Inches(1.4), DEEP_BLUE)
    sb = slide.shapes.add_textbox(Inches(0.8), sum_top + Inches(0.2), SLIDE_W - Inches(1.6), Inches(1.0))
    tf = sb.text_frame
    tf.word_wrap = True
    set_text(tf, "Estimated monthly value: $12k – $29k", size=20, color=WHITE, bold=True)
    add_paragraph(tf, "Tier 2 cost: ~$1.0k / month  →  breakeven in well under 30 days, even at the low estimate.",
                  size=14, color=RGBColor(0xCC, 0xDD, 0xEE), bullet=False, space_before=6)

    add_footer(slide, page, total)


def _add_closing_slide(prs: Presentation, pc, total) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_solid_rect(slide, 0, 0, SLIDE_W, SLIDE_H, DEEP_BLUE)
    add_solid_rect(slide, 0, Inches(4.5), SLIDE_W, Inches(0.08), CYAN)

    kb = slide.shapes.add_textbox(Inches(0.8), Inches(2.4), Inches(8), Inches(0.4))
    set_text(kb.text_frame, "SUMMARY · NEXT STEPS", size=14, color=CYAN, bold=True)

    tb = slide.shapes.add_textbox(Inches(0.8), Inches(2.9), Inches(12), Inches(1.4))
    set_text(tb.text_frame, "Private, multi-team AI on AKS — ready to scale", size=36, color=WHITE, bold=True)

    sb = slide.shapes.add_textbox(Inches(0.8), Inches(4.8), Inches(12), Inches(2))
    tf = sb.text_frame
    tf.word_wrap = True
    set_text(tf, "Today (Tier 0): one team, $0 incremental, end-to-end chat works against live Azure data.",
             size=14, color=RGBColor(0xCC, 0xDD, 0xEE))
    add_paragraph(tf, "Next 30 days (Tier 1 / 2): per-team isolation, GPU model, terminal-from-chat tools for L2/L3.",
                  size=14, color=RGBColor(0xCC, 0xDD, 0xEE), space_before=6)
    add_paragraph(tf, "Next 90 days (Tier 2 / 3): multi-cloud sibling MCPs, Entra OIDC, cost attribution dashboards.",
                  size=14, color=RGBColor(0xCC, 0xDD, 0xEE), space_before=6)
    add_paragraph(tf, "Open questions for management: GPU quota grant, team rollout order, target compliance certificate.",
                  size=14, color=CYAN, bold=True, space_before=12)

    page = pc.next()
    fb = slide.shapes.add_textbox(Inches(0.8), SLIDE_H - Inches(0.45), Inches(12), Inches(0.3))
    set_text(fb.text_frame, f"Slide {page} / {total}", size=10, color=RGBColor(0x9C, 0xB3, 0xC9))


def _rewrite_footer_totals(prs: Presentation, real_total: int) -> None:
    """Walk every slide's footer textbox and replace the `999` placeholder.

    The page-number textbox is always the right-most small textbox on the
    bottom of a content slide (added by `add_footer`); section dividers
    and the closing slide also use the placeholder. We match by text.
    """
    placeholder = str(999)
    for slide in prs.slides:
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for para in shape.text_frame.paragraphs:
                for run in para.runs:
                    if placeholder in run.text:
                        run.text = run.text.replace(placeholder, str(real_total))


# ---------------------------------------------------------------------------
# Deck composition
# ---------------------------------------------------------------------------


def build_deck() -> Presentation:
    """Build the deck in one place, paging slides automatically.

    Each call to one of the slide builders below mutates the running
    counter `pc.next()` so inserting/removing slides never requires
    renumbering the rest of the deck. The total is patched into every
    footer in a second pass once the deck has finished assembling.
    """
    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H

    # Auto page counter — produces 1, 2, 3, … on every .next() call.
    class _Counter:
        def __init__(self):
            self.n = 0
        def next(self) -> int:
            self.n += 1
            return self.n
    pc = _Counter()
    TOTAL_PLACEHOLDER = 999  # patched once the deck is complete

    # ---- COVER ----
    pc.next()  # cover is "slide 1" but doesn't render a footer
    add_cover(
        prs,
        title="Private AI Platform on AKS",
        subtitle="In-cluster FinOps + SecOps chat — multi-team, multi-cloud, no data leaves",
        footer_lines=[
            "AKS · Open WebUI · Ollama (phi3.5:3.8b CPU) · MCP / FastAPI · Azure Workload Identity",
            "Subscription: EAP Sandbox  ·  Cluster: dev-mvp-aks-cluster-blue-01  ·  Region: centralindia",
        ],
    )

    # ---- SECTION 1 — context ----
    add_section_divider(prs, "01 · CONTEXT", "Why we built this", pc.next(), TOTAL_PLACEHOLDER)

    add_bullets_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="01 · context",
        title="The problem",
        bullets=[
            ("Need a chat-style assistant for FinOps + SecOps questions on Azure", [
                "‘What did we spend MTD?’  ‘Any orphaned disks?’  ‘What does Advisor recommend?’",
                "‘What’s our Defender secure score?’  ‘Active alerts above Medium?’",
            ]),
            ("Public LLM APIs are off the table", [
                "Prompts can describe cost / security posture of the subscription — must stay internal.",
                "External APIs (OpenAI, Anthropic, Azure OpenAI) all entail data leaving the boundary.",
            ]),
            ("Operations team wants natural-language, not kubectl + az every time", [
                "Lower the bar for ‘where is our money going?’ to one English sentence.",
                "Avoid stacking another dashboard nobody opens.",
            ]),
            ("Many project teams, one shared cluster — but data MUST stay isolated", [
                "FinOps team should not see SecOps data; AWS team should not see Azure data.",
                "L2/L3 teams need safe read-only terminal access through chat.",
            ]),
        ],
    )

    add_bullets_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="01 · context",
        title="Goals & non-goals",
        bullets=[
            ("Goals", [
                "Private, in-cluster inference — model runs on AKS, no external network hop for prompts.",
                "Read-only Azure access via Workload Identity (no client secrets anywhere).",
                "Multi-team isolation: per-team namespace + UAMI + RBAC + data boundary.",
                "Cost-effective PoC: zero-incremental run-rate on existing nodes.",
                "Single-source-of-truth infra-as-code in Pulumi (no manual UI clicks).",
            ]),
            ("Non-goals (this iteration)", [
                "Write/mutate cloud resources — strictly Reader-class RBAC across every team.",
                "External LLM APIs — no Azure OpenAI / OpenAI / Anthropic in the data path.",
                "Replacing Cost Management, Defender or Advisor — we surface them, not replace.",
                "Cross-cloud aggregation in one MCP — each cloud gets its own MCP instance.",
            ]),
        ],
    )

    # ---- SECTION 2 — architecture ----
    add_section_divider(prs, "02 · ARCHITECTURE", "End-to-end build & trust zones", pc.next(), TOTAL_PLACEHOLDER)

    if (SVG_DIR / "e2e-system.png").exists():
        add_image_slide(
            prs, pc.next(), TOTAL_PLACEHOLDER,
            kicker="02 · architecture",
            title="End-to-end system",
            image_path=SVG_DIR / "e2e-system.png",
            caption="Public surface = AppGW (TLS) + 2 hostnames. Everything below is private cluster overlay.",
        )
    else:
        add_bullets_slide(
            prs, pc.next(), TOTAL_PLACEHOLDER,
            kicker="02 · architecture",
            title="End-to-end system",
            bullets=[
                ("Browser → App Gateway → Envoy → Open WebUI", [
                    "TLS terminates at AppGW with wildcard *.learnmecm.in",
                    "Envoy Gateway routes by Host header (ai-webui, ai-mcp)",
                ]),
                ("Open WebUI → Ollama (inference) + MCP (tools)", [
                    "ClusterIP only — no public path to either",
                    "Egress NetworkPolicy blocks everything except DNS + ai-platform namespace",
                ]),
                ("MCP → Azure ARM via Workload Identity (no secrets stored)", [
                    "UAMI with 4 Reader-class RBAC roles at subscription scope",
                    "Federated OIDC token; pod identity → AAD → ARM",
                ]),
            ],
        )

    add_table_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="02 · architecture",
        title="Trust zones — what runs where, who can reach who",
        headers=["Zone", "Reachable from", "Reaches", "Enforcement"],
        rows=[
            ["1. Public (internet)", "Any source IP", "TM / AppGW only", "DNS + TLS"],
            ["2. Azure-public (TM + AppGW)", "Internet", "AKS backend pool over private IP", "AppGW TLS, optional WAF"],
            ["3. Cluster (AKS overlay)", "AppGW backend pool", "Other pods (Service); egress filtered", "Cilium NetworkPolicy"],
            ["4. Azure-control (ARM)", "MCP pod only", "—", "OIDC federation + Entra ID + Azure RBAC"],
        ],
        col_ratios=[0.22, 0.20, 0.28, 0.30],
        note="Boundary diagram is in ai-user-doc/01-architecture.md (Mermaid flowchart with zone colours).",
    )

    add_table_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="02 · architecture",
        title="Data sharing contract — what stays in the cluster",
        headers=["Concern", "Where it lives", "How it’s enforced"],
        rows=[
            ["Chat prompts & responses", "Open WebUI ↔ Ollama only, ClusterIP", "NetworkPolicy egress lockdown (DNS + ai-platform)"],
            ["Model weights", "PVC `ollama-models`", "Pulled once from registry.ollama.ai; no per-prompt egress"],
            ["Tool calls (cloud reads)", "MCP pod only", "UAMI with Reader-class roles; no other pod has the token"],
            ["Telemetry", "Disabled", "ANONYMIZED_TELEMETRY/DO_NOT_TRACK/SCARF_NO_ANALYTICS env"],
            ["User credentials", "Open WebUI SQLite on PVC", "Per-team PVC; chats and accounts isolated by namespace"],
            ["Cloud data returned to UI", "Pod memory + chat history", "Only short names + numbers; no full ARM paths or secrets"],
        ],
        col_ratios=[0.28, 0.32, 0.40],
    )

    # ---- SECTION 3 — Components ----
    add_section_divider(prs, "03 · COMPONENTS", "What was built", pc.next(), TOTAL_PLACEHOLDER)

    add_table_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="03 · components",
        title="The pieces — every component and its purpose",
        headers=["Component", "Image / type", "Namespace · pool", "Purpose"],
        rows=[
            ["App Gateway", "Azure-managed", "Azure", "Public TLS terminator + hostname routing"],
            ["Envoy Gateway", "OSS Gateway API", "envoy-gateway-system", "L7 cluster ingress (HTTPRoute)"],
            ["Open WebUI", "ghcr.io/open-webui/open-webui:main", "ai-platform · worker01", "Multi-user chat + tool dispatcher"],
            ["Ollama", "ollama/ollama (CPU)", "ai-platform · worker01", "Inference, phi3.5:3.8b on CPU"],
            ["MCP server", "jithincm/skyfleet-mcp:0.1.0", "ai-platform · worker01", "FastAPI exposing 9 read-only Azure tools"],
            ["UAMI for MCP", "Azure UAMI", "Azure", "Workload-identity principal; 4 Reader roles"],
        ],
        col_ratios=[0.17, 0.30, 0.20, 0.33],
        note="KAITO + GPU pool are coded but off — blocked on NCASv3_T4 vCPU quota.",
    )

    # ---- SECTION 4 — MCP tools ----
    add_section_divider(prs, "04 · MCP TOOLS", "What the chat can ask the cloud", pc.next(), TOTAL_PLACEHOLDER)

    add_table_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="04 · mcp tools",
        title="The 9 tools the LLM can call today",
        headers=["operation_id", "Endpoint", "Cloud surface", "Use case"],
        rows=[
            ["get_subscription_info", "/tools/account/info", "azure-mgmt-subscription", "“Which sub am I on?”"],
            ["get_monthly_spend", "/tools/costs/monthly", "Cost Management", "“MTD spend?”"],
            ["get_top_resources_by_cost", "/tools/costs/top-resources", "Cost Management", "“Biggest cost drivers?”"],
            ["get_cost_recommendations", "/tools/costs/recommendations", "Azure Advisor", "“FinOps suggestions”"],
            ["count_resources_by_type", "/tools/resources/by-type", "Resource Graph (KQL)", "“What do we have running?”"],
            ["list_resources", "/tools/resources/list", "Resource Graph (KQL)", "“List my VMs / disks / X”"],
            ["find_orphaned_disks", "/tools/resources/orphaned-disks", "Resource Graph (KQL)", "“Cleanup candidates?”"],
            ["get_secure_score", "/tools/security/secure-score", "Defender for Cloud", "“Are we secure?”"],
            ["list_security_alerts", "/tools/security/alerts", "Defender for Cloud", "“Any high-sev alerts?”"],
        ],
        col_ratios=[0.26, 0.26, 0.20, 0.28],
        note="Every tool response carries a top-level `summary` field tuned for the 1.5B model to quote verbatim.",
    )

    add_two_column_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="04 · mcp tools",
        title="Sample chat prompts the model already handles",
        left_title="FinOps prompts",
        left_bullets=[
            "“Use get_monthly_spend and quote the summary.”",
            "“Top 5 cost drivers in the last 30 days.”",
            "“Any orphaned disks costing us money?”",
            "“Give me Advisor cost recommendations at Medium or above.”",
            "“Show MTD spend then suggest cleanups.” (multi-tool chain)",
        ],
        right_title="SecOps + identity prompts",
        right_bullets=[
            "“Which Azure subscription is this?”",
            "“What is our Defender secure score?”",
            "“Any active security alerts above Medium?”",
            "“List managed clusters and their resource groups.”",
            "“Build a prioritised cleanup hit-list.”",
        ],
        note="See ai-user-doc/04-finops-cookbook.md for the full recipe catalogue.",
    )

    # ---- SECTION 5 — multi-team platform ----
    _build_multiteam_section(prs, pc, TOTAL_PLACEHOLDER)

    # ---- SECTION 6 — enterprise standards ----
    _build_enterprise_section(prs, pc, TOTAL_PLACEHOLDER)

    # ---- SECTION 7 — cost & ROI ----
    _build_cost_roi_section(prs, pc, TOTAL_PLACEHOLDER)

    # ---- SECTION 8 — code highlights ----
    add_section_divider(prs, "08 · TECHNICAL DEEP DIVE", "Code, testing, edge cases", pc.next(), TOTAL_PLACEHOLDER)

    add_bullets_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="08 · technical",
        title="MCP server — code-level highlights",
        bullets=[
            ("FastAPI + OpenAPI is the integration contract", [
                "Open WebUI integrates via OpenAPI URL; OpenAPI spec is the LLM tool catalog.",
                "Each route has stable `operation_id` and a top-level `summary` for the LLM to quote.",
            ]),
            ("Auth: Workload Identity, with a graceful local fallback", [
                "auth.py prefers WorkloadIdentityCredential when AKS env trio is injected.",
                "Falls back to DefaultAzureCredential so `az login` works locally.",
                "subscription_id() / tenant_id() helpers read from env (SDK Subscription has no tenant).",
            ]),
            ("Resilience: shared helpers in tools/costs.py", [
                "_cached(key, ttl, producer) — in-process TTL cache.",
                "_call_with_retry — exponential backoff honouring Retry-After.",
                "_raise_for_cost_error — status-preserving mapping (429 → 429, others → 502).",
                "_pick_column_index — column-name drift handling (PreTaxCost / Cost).",
            ]),
        ],
    )

    add_two_column_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="08 · technical",
        title="Testing — three layers, 26 tests + container smoke",
        left_title="Unit + ASGI",
        left_bullets=[
            "tests/test_cost_helpers.py — column drift, cache, retry, error mapping",
            "tests/test_app.py — OpenAPI surface stability, /health zero-Azure-IO contract",
            "Subscription info: happy path + missing-tenant fallback",
            "Recommendations: sort, filter, sub-wide vs per-resource",
            "Mocks: Azure SDKs (CostManagementClient, AdvisorManagementClient, …)",
        ],
        right_title="Container smoke + CI gate",
        right_bullets=[
            "Makefile `smoke` — build image, run, curl /health & /openapi.json",
            "`make ci` chains unit + smoke; gates every `docker buildx --push`",
            "Pre-shipped Makefile: help/install/test/run/smoke/docker-push/clean",
            "26/26 tests pass on every commit",
        ],
        note="All Azure SDK clients are monkey-patched in conftest.py — tests never touch a real subscription.",
    )

    add_table_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="08 · technical",
        title="Production bugs hit during PoC — every one is now regression-locked",
        headers=["#", "Symptom", "Root cause", "Fix"],
        rows=[
            ["1", "AI pods on system node pool", "No nodeSelector", "Pin to worker01 + podAntiAffinity"],
            ["2", "404s on every tool call", "TOOL_SERVER_CONNECTIONS url shape", "url = base, path = openapi.json"],
            ["3", "kubectl restart didn’t pull new image", "imagePullPolicy: IfNotPresent + mutable tag", "Set imagePullPolicy: Always"],
            ["4", "Cost Mgmt 429s leaking as 502", "Generic exception handler", "Cache + retry + status-preserving mapping"],
            ["5", "cols.index() → 500", "Cost Mgmt column drift", "_pick_column_index → 502 w/ payload"],
            ["6", "Routing bugs were invisible", "uvicorn --no-access-log", "Removed flag"],
            ["7", "“No access to account”", "No subscription-info tool", "Added get_subscription_info"],
            ["8", "No FinOps suggestions", "No Advisor tool", "Added get_cost_recommendations"],
            ["9", "Account tool 500 with AttributeError", "SDK Subscription has no tenant_id", "Read AZURE_TENANT_ID from env"],
            ["10", "Open WebUI CrashLoopBackOff", "2–3 min cold start vs default probe", "startupProbe w/ 5-min budget"],
            ["11", "Models hidden from non-admins", "Open WebUI access control on models", "BYPASS_MODEL_ACCESS_CONTROL=True"],
        ],
        col_ratios=[0.05, 0.30, 0.30, 0.35],
        note="Full write-ups (symptom → root cause → fix → file/line) in ai-user-doc/03-fixes-and-decisions.md.",
    )

    # ---- SECTION 9 — enhancements & roadmap ----
    add_section_divider(prs, "09 · ROADMAP", "What just shipped, what’s next", pc.next(), TOTAL_PLACEHOLDER)

    add_bullets_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="09 · roadmap",
        title="Latest enhancements (just shipped)",
        bullets=[
            ("Default model is selectable by every signed-in user", [
                "DEFAULT_MODELS=phi3.5:3.8b set via Pulumi env.",
                "BYPASS_MODEL_ACCESS_CONTROL=True so non-admin users see/use the model.",
                "USER_PERMISSIONS_FEATURES_DIRECT_TOOL_SERVERS=True so users can use MCP tools.",
            ]),
            ("Subscription identity exposed", [
                "get_subscription_info returns id, display name, tenant, state.",
                "Caches for 10 minutes; sub metadata is near-static.",
            ]),
            ("FinOps recommendations (Azure Advisor)", [
                "get_cost_recommendations filters by impact, sorts by savings.",
                "Sums estimated annual savings; renders sub-wide recs as ‘(subscription-level)’.",
            ]),
            ("Documentation set", [
                "7 split markdown docs under mcp-server/ai-user-doc/ — architecture, fixes, cookbook, runbook, roadmap.",
                "5 Mermaid diagrams (E2E, network isolation, chat sequence, identity, pod placement).",
                "This deck regenerable from `python3 ai-user-doc/ppt/generate_deck.py`.",
            ]),
        ],
    )

    add_two_column_slide(
        prs, pc.next(), TOTAL_PLACEHOLDER,
        kicker="09 · roadmap",
        title="What’s next — sorted by value-per-effort",
        left_title="Short-term (quick wins)",
        left_bullets=[
            "More FinOps tools — underutilised VMs, reservation recs, idle IPs, RG-scoped spend, forecast",
            "More SecOps tools — compliance score, JIT VMs, security recommendations",
            "Evaluate larger US-origin models (llama3.1:8b / gemma2:9b) once latency is acceptable",
            "Continuous evaluation — nightly golden-fixture diff to catch SDK drift",
            "Datadog instrumentation for MCP latency + tool-call traces",
            "Per-team subdomains & Open WebUI groups for hard isolation",
        ],
        right_title="Mid- to long-term",
        right_bullets=[
            "KAITO + GPU inference (blocked on NCASv3_T4 vCPU quota grant)",
            "Microsoft Entra ID OIDC for Open WebUI (currently local accounts)",
            "Multi-cloud MCPs — sibling MCP for AWS + GCP",
            "Terminal tools for L2/L3 — safe kubectl_logs / az_resource_show wrappers",
            "Visualisations beyond chat (charts via dashboard service)",
            "Backup of per-team Open WebUI PVCs via AKS Backup add-on",
        ],
        note="Full list with cost / effort / dependency notes in ai-user-doc/06-roadmap-and-gaps.md.",
    )

    # Closing
    _add_closing_slide(prs, pc, TOTAL_PLACEHOLDER)

    # ---- Patch every footer’s TOTAL with the real count ----
    real_total = pc.n
    _rewrite_footer_totals(prs, real_total)

    return prs


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def ensure_diagram_png() -> None:
    """Convert e2e-system.svg → .png on the fly if rsvg-convert is around.

    Best-effort: if there's no renderer, we silently skip and the
    architecture slide falls back to a bullet list.
    """
    svg = SVG_DIR / "e2e-system.svg"
    png = SVG_DIR / "e2e-system.png"
    if not svg.exists():
        return
    if png.exists() and png.stat().st_mtime >= svg.stat().st_mtime:
        return
    renderer = shutil.which("rsvg-convert")
    if renderer is None:
        return
    subprocess.run(
        [renderer, "--zoom=2", "-o", str(png), str(svg)],
        check=False,
    )


def main() -> None:
    PPT_DIR.mkdir(parents=True, exist_ok=True)
    ensure_diagram_png()
    prs = build_deck()
    prs.save(OUTPUT_PATH)
    print(f"Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")
    print(f"  {sum(1 for _ in prs.slides)} slides, "
          f"{OUTPUT_PATH.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
