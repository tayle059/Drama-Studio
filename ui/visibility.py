"""Progressive-disclosure helpers for the Gradio creative workspaces.

Keeping these decisions outside the main application module makes the default
workflow easier to audit and gives a future desktop shell the same visibility
rules without importing the episode repository.
"""

import gradio as gr


ADVANCED_CREATE_FOCUSES = (
    'None',
    'Story & screenplay',
    'Coverage & direction',
    'World continuity',
    'Production & delivery',
)

_ADVANCED_CREATE_FOCUS_CLASSES = {
    'Story & screenplay': 'advanced-create-story',
    'Coverage & direction': 'advanced-create-coverage',
    'World continuity': 'advanced-create-world',
    'Production & delivery': 'advanced-create-production',
}


def advanced_create_tools_style(show=False):
    """Hide legacy Create controls until the user explicitly opens Advanced."""
    if show:
        return ''
    return '<style>.advanced-create-panel{display:none!important}</style>'


def advanced_create_focus_style(show_all=False, focus='None'):
    """Show only one stage-specific Create inspector unless all are requested."""
    if bool(show_all):
        return ''
    selected = _ADVANCED_CREATE_FOCUS_CLASSES.get(str(focus or '').strip())
    all_classes = tuple(_ADVANCED_CREATE_FOCUS_CLASSES.values())
    ungrouped = '.advanced-create-panel' + ''.join(f':not(.{name})' for name in all_classes)
    selectors = [ungrouped]
    selectors.extend(f'.{name}' for name in all_classes if name != selected)
    return '<style>' + ','.join(selectors) + '{display:none!important}</style>'


def advanced_create_tools_visibility(show_all=False, focus='None'):
    """Keep the advanced Create inspector closed until the user asks for it."""
    selected = str(focus or '').strip()
    opened = bool(show_all) or selected not in ('', 'None')
    return advanced_create_focus_style(show_all, focus), gr.Column(visible=opened)


def advanced_character_tools_style(show=False):
    """Hide optional character-generation labs until they are requested."""
    if show:
        return ''
    return '<style>.advanced-character-panel{display:none!important}</style>'


def advanced_character_tools_visibility(show=False):
    """Keep the optional character labs closed until the user opens them."""
    return advanced_character_tools_style(show), gr.Column(visible=bool(show))


def advanced_review_tools_style(show=False):
    """Hide the detailed shot inspector until a shot needs hands-on editing."""
    if show:
        return ''
    return '<style>.advanced-review-panel{display:none!important}</style>'


def advanced_review_tools_visibility(show=False):
    """Update both the review panel visibility and its fallback CSS guard."""
    return advanced_review_tools_style(show), gr.Column(visible=bool(show))


def advanced_review_tools_visibility_all(show=False):
    """Open both the review labs and detailed shot inspector together."""
    visible = bool(show)
    return advanced_review_tools_style(show), gr.Column(visible=visible), gr.Column(visible=visible)


def advanced_export_tools_style(show=False):
    """Hide technical editorial and delivery controls behind one switch."""
    if show:
        return ''
    return '<style>.advanced-export-panel{display:none!important}</style>'


def advanced_export_tools_visibility(show=False):
    """Keep editorial and delivery internals closed until explicitly opened."""
    return advanced_export_tools_style(show), gr.Column(visible=bool(show))

