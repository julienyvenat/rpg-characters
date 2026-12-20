"""Notebook template (PDF-3): the player's entries as a flowing text, one section per kind.

The model is plain data already translated and filtered by the caller (`rpg_characters.api.pdf_export`): this module
never reads a notebook nor decides who sees what.
"""
from .document import PdfDocument, Theme, clean


def render_notebook(model: dict, theme: Theme) -> bytes:
    pdf = PdfDocument(theme, title=model['t']['title'] + ' – ' + model['name'], lang=model['lang'],
                      footer=model['footer'])
    t = model['t']
    pdf.add_page()
    pdf.font('title', 22)
    pdf.ink(theme.accent_text)
    pdf.multi_cell(0, 10, clean(model['name']), align='L', new_x='LMARGIN', new_y='NEXT')
    pdf.font('ui', 10)
    pdf.ink(theme.muted)
    pdf.cell(0, 5, clean(f"{t['title']} · {model['total']} {t['count']}"), new_x='LMARGIN', new_y='NEXT')
    if not model['sections']:
        pdf.ln(4)
        pdf.paragraph(t['empty'], story=True)
    for section in model['sections']:
        pdf.heading(section['title'])
        for entry in section['entries']:
            _entry(pdf, entry)
    return pdf.pdf_bytes()


def _entry(pdf, entry):
    """Title, a muted line (visibility, origin, date), then the text; the title never ends a page alone."""
    if pdf.will_page_break(22):
        pdf.add_page()
    pdf.ln(2.5)
    pdf.font('ui', 10.5, 'B')
    pdf.ink(pdf.theme.text)
    pdf.multi_cell(0, 5.2, clean(entry['title']), align='L', new_x='LMARGIN', new_y='NEXT')
    pdf.font('ui', 7.5)
    pdf.ink(pdf.theme.muted)
    pdf.multi_cell(0, 4, clean(entry['meta']), align='L', new_x='LMARGIN', new_y='NEXT')
    if entry['content']:
        pdf.ln(0.8)
        pdf.paragraph(entry['content'], story=True)
