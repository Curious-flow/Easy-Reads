import re
import os
from paper_metadata import preserve_original_date


TUNING_BLOCK_TEMPLATE = r"""
% === BEGIN AUTO FONT/FIG TUNING (inserted by script) =========================

\newcommand{\BaseFontSizePt}{__BASE_FONT_PT__pt}
\newcommand{\BaseBaselineSkipPt}{__BASELINE_PT__pt}

% === EASY_READS Font override =================

\makeatletter
\renewcommand\normalsize{
    \@setfontsize\normalsize{\BaseFontSizePt}{\BaseBaselineSkipPt}
}
\normalsize
\makeatother
% =====================================================
% === END AUTO FONT/FIG TUNING ================================================
""".lstrip("\n")

# Margin tuning for single-column mode
# Load geometry package with explicit margins to override AASTeX defaults
SINGLE_COLUMN_MARGIN_TEMPLATE = r"""
\usepackage[left=__MARGIN_IN__in,right=__MARGIN_IN__in,top=1in,bottom=1in]{geometry}
""".lstrip("\n")

# Use \newgeometry{} command to reset margins after document starts
SINGLE_COLUMN_GEOMETRY_RESET = r"""
\newgeometry{left=__MARGIN_IN__in,right=__MARGIN_IN__in,top=1in,bottom=1in}
""".lstrip("\n")


SINGLE_COLUMN_FIGURE_WIDTHS = r"""
% Preserve ordinary figures' original two-column width, not the wider body.
\newdimen\EasyReadsOriginalColumnWidth
\AtBeginDocument{%
  \global\EasyReadsOriginalColumnWidth=\dimexpr(\textwidth-\columnsep)/2\relax
}
\newcommand{\EasyReadsOriginalColumnPlot}[1]{%
  \begingroup
  \linewidth=\EasyReadsOriginalColumnWidth
  \columnwidth=\EasyReadsOriginalColumnWidth
  \plotone{#1}\par
  \endgroup
}
""".lstrip("\n")


def _preserve_single_column_figure_widths(tex):
    """Freeze supported ordinary graphics' column-relative size references."""
    active = re.sub(
        r"\\[\\%{}]|%[^\n]*",
        lambda m: ' ' * len(m[0]) if m[0].startswith('%') else m[0], tex,
    )
    declaration = re.search(
        r'^[ \t]*\\documentclass(?:\[([^\]]*)\])?\{([^}]+)\}',
        active, re.MULTILINE,
    )
    if not declaration or declaration[2] not in {'aastex631', 'aastex7', 'emulateapj'}:
        return tex, ''
    # Keep the definitions on repeated tuning of an already generated file.
    if r'\EasyReadsOriginalColumnWidth' in active:
        return tex, SINGLE_COLUMN_FIGURE_WIDTHS
    original_options = {option.strip() for option in (declaration[1] or '').split(',')}
    if 'twocolumn' not in original_options:
        return tex, ''

    edits = []
    for figure in re.finditer(
        r'\\begin\{figure\}.*?\\end\{figure\}', active, re.DOTALL,
    ):
        body = figure[0]
        # These journal classes default to full-width appendices. Honor that
        # and explicit author grid switches instead of halving those figures.
        original_two_column = True
        for switch in re.finditer(
            r'\\(onecolumngrid|twocolumngrid|onecolumn|twocolumn|appendix)\b'
            r'|\\begin\{appendix\}', active[:figure.start()],
        ):
            command = switch[1]
            if command in {'onecolumngrid', 'onecolumn'}:
                original_two_column = False
            elif command in {'twocolumngrid', 'twocolumn'}:
                original_two_column = True
            else:
                original_two_column = 'twocolappendix' in original_options
        if not original_two_column:
            continue
        if re.search(r'\\begin\{(?:subfigure|minipage|wrapfigure)\}|\\subfloat\b', body):
            print('Figure width unchanged: nested/custom figure needs review')
            continue
        for graphic in re.finditer(r'\\includegraphics\*?\[([^\]]*)\]', body):
            start = figure.start() + graphic.start(1)
            end = figure.start() + graphic.end(1)
            options = tex[start:end]
            # Change only width/height values; retain trim, scale, filenames,
            # explicit physical sizes and full-text-width references.
            options = re.sub(
                r'\b(?:width|height)\s*=\s*[^,]*',
                lambda m: re.sub(
                    r'\\(?:columnwidth|linewidth)\b',
                    lambda _: r'\EasyReadsOriginalColumnWidth', m[0],
                ), options,
            )
            if options != tex[start:end]:
                edits.append((start, end, options))
        for plot in re.finditer(r'\\plotone\b', body):
            edits.append((figure.start() + plot.start(),
                          figure.start() + plot.end(), r'\EasyReadsOriginalColumnPlot'))
    for start, end, replacement in reversed(sorted(edits)):
        tex = tex[:start] + replacement + tex[end:]
    return tex, SINGLE_COLUMN_FIGURE_WIDTHS if edits else ''


def _normalize_pt_value(value) -> str:
    """Return a numeric string for TeX point dimensions (without the 'pt' suffix)."""
    text = str(value).strip()
    if text.lower().endswith("pt"):
        text = text[:-2].strip()
    return text


def _repair_mnras_author_footnotes(tex: str) -> str:
    """Move simple author footnotes out of superscript math in MNRAS sources."""
    if not re.search(
        r"^[ \t]*\\documentclass(?:\[[^\]]*\])?\{mnras\}", tex, re.MULTILINE
    ):
        return tex

    author = re.search(r"^[ \t]*\\author(?:\[[^\]]*\])?\{", tex, re.MULTILINE)
    if not author:
        return tex

    # Locate the complete author argument, including nested TeX groups.
    start = author.end()
    depth, end = 1, start
    while end < len(tex) and depth:
        if tex[end] == "\\":
            end += 2
            continue
        if tex[end] == "%":
            newline = tex.find("\n", end)
            end = len(tex) if newline == -1 else newline + 1
            continue
        if tex[end] == "{":
            depth += 1
        elif tex[end] == "}":
            depth -= 1
        end += 1
    if depth:
        return tex

    author_text = tex[start:end - 1]
    author_text = re.sub(
        r"(\$\^\{[^{}$\n]+\})(\\thanks\{[^{}\n]*\})([ \t]*,?)[ \t]*\$",
        lambda match: match[1] + "$" + match[2] + match[3],
        author_text,
    )
    return tex[:start] + author_text + tex[end - 1:]


def _repair_aastex_longtable_paragraph_cells(tex: str) -> str:
    """Avoid AASTeX paragraph-column parsing for spanning longtable cells."""
    # Mask comments without changing offsets; retain escaped percent signs/braces.
    active = re.sub(
        r"\\[\\%{}]|%[^\n]*",
        lambda match: ' ' * len(match[0]) if match[0].startswith('%') else match[0],
        tex,
    )
    if not re.search(
        r"^[ \t]*\\documentclass(?:\[[^\]]*\])?\{aastex[^}]*\}",
        active, re.MULTILINE,
    ):
        return tex

    paragraph_cell = re.compile(
        r"\\multicolumn\s*\{\s*(\d+)\s*\}\s*"
        r"\{\s*p\s*\{([^{}]+)\}\s*\}\s*\{"
    )
    replacements = []
    for table in re.finditer(
        r"\\begin\{longtable\}.*?\\end\{longtable\}", active, re.DOTALL,
    ):
        for cell in paragraph_cell.finditer(active, table.start(), table.end()):
            # Find the complete cell content, including nested TeX groups.
            start = cell.end()
            end, depth = start, 1
            while end < table.end() and depth:
                if active[end] == '\\':
                    end += 2
                    continue
                if active[end] == '{':
                    depth += 1
                elif active[end] == '}':
                    depth -= 1
                end += 1
            if depth:
                continue
            content = tex[start:end - 1]
            replacement = (
                r'\multicolumn{' + cell[1] + r'}{l}{\parbox[t]{'
                + cell[2].strip() + '}{' + content + '}}'
            )
            replacements.append((cell.start(), end, replacement))

    for start, end, replacement in reversed(replacements):
        tex = tex[:start] + replacement + tex[end:]
    if replacements:
        print(f'Repaired {len(replacements)} AASTeX longtable paragraph cell(s)')
    return tex


def set_tuning_values_newfile(
    tex_path: str,
    base_font_pt=None,
    baseline_pt=None,
    single_column: bool = False,
    single_column_margin=None,
    original_printed_date=None,
) -> str:
    with open(tex_path, "r", encoding="utf-8", errors="ignore") as f:
        tex = f.read()

    tex = _repair_mnras_author_footnotes(tex)
    tex = _repair_aastex_longtable_paragraph_cells(tex)
    figure_widths = ''
    if single_column:
        tex, figure_widths = _preserve_single_column_figure_widths(tex)

    resolved_base_font_pt = 12 if base_font_pt is None else base_font_pt
    if baseline_pt is None:
        resolved_baseline_pt = 1.2 * float(_normalize_pt_value(resolved_base_font_pt))
    else:
        resolved_baseline_pt = baseline_pt

    base_font_pt_text = _normalize_pt_value(resolved_base_font_pt)
    baseline_pt_text = _normalize_pt_value(resolved_baseline_pt)

    tuned_block = (
        TUNING_BLOCK_TEMPLATE
        .replace("__BASE_FONT_PT__", base_font_pt_text)
        .replace("__BASELINE_PT__", baseline_pt_text)
    )
    if figure_widths:
        tuned_block = tuned_block.replace(
            '% === END AUTO FONT/FIG TUNING',
            figure_widths + '% === END AUTO FONT/FIG TUNING',
        )

    block_pattern = re.compile(
        r"(% === BEGIN AUTO FONT/FIG TUNING.*?% === END AUTO FONT/FIG TUNING[^\n]*\n?)",
        flags=re.DOTALL,
    )
    block_match = block_pattern.search(tex)
    
    if not block_match:
        m = re.search(
            r"^[ \t]*\\(?:documentclass|documentstyle)(?:\[[^\]]*\])?\{[^\}]+\}",
            tex,
            flags=re.MULTILINE,
        )
        if m:
            new_tex = tex[: m.end()] + "\n" + tuned_block + "\n" + tex[m.end():]
        else:
            new_tex = tuned_block + "\n" + tex
    else:
        new_tex = tex[: block_match.start()] + tuned_block + tex[block_match.end():]

    # Single column: remove twocolumn from documentclass options if present, and inject single-column commands
    # NOTE: Margin application disabled temporarily for debugging
    if single_column:
        # Detect document class
        docclass_match = re.search(r'\\documentclass(?:\[[^\]]*\])?\{([^}]+)\}', new_tex)
        if docclass_match:
            doc_class = docclass_match.group(1).strip()
        else:
            doc_class = "unknown"
        
        # Calculate effective margin (scales with font size)
        # Base: 1.5" margin at 12pt, scales inversely with font size
        if single_column_margin is None:
            margin_value = 1.5 * (12.0 / float(_normalize_pt_value(resolved_base_font_pt)))
        else:
            margin_value = single_column_margin
        
        # Remove twocolumn from \documentclass[...] options if present
        new_tex = re.sub(
            r'(\\documentclass\[)([^\]]*)(\])',
            lambda m: m.group(1) + re.sub(r',?\btwocolumn\b,?', lambda mm: ',' if mm.group(0).count(',') == 2 else '', m.group(2)).strip(',') + m.group(3),
            new_tex,
        )
        
        if doc_class in {"aastex631", "aastex7", "emulateapj"}:
            # These classes manage their own column grids and undefine
            # \onecolumn. Select their native layout before initialization.
            def native_onecolumn(match):
                options = [option.strip() for option in (match[2] or '').split(',')
                           if option.strip() and option.strip() != 'onecolumn']
                options.append('onecolumn')
                return match[1] + '[' + ','.join(options) + ']' + match[3]

            new_tex = re.sub(
                r'(^[ \t]*\\documentclass)(?:\[([^\]]*)\])?(\{[^}]+\})',
                native_onecolumn, new_tex, count=1, flags=re.MULTILINE,
            )
        else:
            # Preserve existing handling for other journal classes.
            new_tex = re.sub(
                r'^([ \t]*)\\begin\{document\}',
                r'\1\\begin{document}\n\\onecolumn',
                new_tex,
                flags=re.MULTILINE,
            )
        
        print(f"✅ Single column mode applied for {doc_class}")

    new_tex = preserve_original_date(new_tex, original_printed_date)

    root, ext = os.path.splitext(tex_path)

    # ✅ If filename already ends with _formatted, overwrite it
    if root.endswith("_formatted"):
        new_path = tex_path
    else:
        new_path = root + "_formatted" + ext

    with open(new_path, "w", encoding="utf-8", errors="ignore") as f:
        f.write(new_tex)

    print(f"🆕 Updated TeX file: {new_path}")
    return new_path
