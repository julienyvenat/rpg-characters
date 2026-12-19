"""Character sheet template (PDF-1): an original layout, close to the system's sheet in what it holds and where.

Page 1 reads like a paper sheet: identity and portrait, combat boxes, abilities, saving throws and skills, then
the attacks; equipment, spells, features and the story follow. The model is plain data already translated and
filtered by the caller (`rpg_characters.api.pdf_export`): this module never reads a sheet nor decides who sees what.
"""
import io

from PIL import Image

from .document import PdfDocument, Theme, clean

ROW = 5.0
MAX_PIXELS = 16_000_000  # a 4000 × 4000 portrait at most


def render_sheet(model: dict, theme: Theme) -> bytes:
    pdf = PdfDocument(theme, title=model['name'], lang=model['lang'], footer=model['footer'])
    t = model['t']
    pdf.add_page()
    _identity(pdf, model)
    if model.get('boxes'):
        _boxes(pdf, model['boxes'])
    if model.get('abilities'):
        _columns(pdf, model, t)
    if model.get('attacks'):
        _attacks(pdf, model['attacks'], t)
    if model.get('equipment'):
        _equipment(pdf, model['equipment'], t)
    if model.get('spells'):
        _spells(pdf, model['spells'], t)
    for title, items in model.get('traits') or []:
        if items:
            pdf.heading(title)
            for label, text in items:
                pdf.labelled(label + t['colon'], text)
    for title, text in model.get('story') or []:
        if text:
            pdf.heading(title)
            pdf.paragraph(text, story=True)
    return pdf.pdf_bytes()


def _identity(pdf, model):
    top, portrait = pdf.get_y(), _picture(model['portrait']) if model.get('portrait') else None
    width = pdf.epw - (34 if portrait else 0)
    pdf.font('title', 22)
    pdf.ink(pdf.theme.accent_text)
    pdf.multi_cell(width, 10, clean(model['name']), align='L', new_x='LMARGIN', new_y='NEXT')
    if model.get('subtitle'):
        pdf.font('ui', 10)
        pdf.ink(pdf.theme.muted)
        pdf.multi_cell(width, 5, clean(model['subtitle']), align='L', new_x='LMARGIN', new_y='NEXT')
    bottom = pdf.get_y()
    if portrait:
        x = pdf.l_margin + pdf.epw - 30
        pdf.image(portrait, x=x, y=top, w=30, h=30, keep_aspect_ratio=True)
        pdf.draw(pdf.theme.accent)
        pdf.rect(x, top, 30, 30, style='D')
        bottom = max(bottom, top + 30)
    pdf.set_y(bottom + 2)
    pdf.draw(pdf.theme.accent)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + pdf.epw, pdf.get_y())
    pdf.ln(3)


def _picture(content):
    """Only a PNG or JPEG of reasonable size is drawn; anything else leaves the frame out, never the sheet."""
    try:
        picture = Image.open(io.BytesIO(content), formats=('PNG', 'JPEG'))
        if picture.width * picture.height > MAX_PIXELS:
            return None
        picture.load()
        return picture
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _boxes(pdf, boxes):
    gap, y = 2, pdf.get_y()
    width = (pdf.epw - gap * (len(boxes) - 1)) / len(boxes)
    for index, (label, value) in enumerate(boxes):
        pdf.box(pdf.l_margin + index * (width + gap), y, width, 15, label, value)
    pdf.set_y(y + 18)


def _columns(pdf, model, t):
    """Abilities on the left, saving throws and skills in the middle, proficiencies on the right."""
    top, left = pdf.get_y(), pdf.l_margin
    for index, (short, score, modifier) in enumerate(model['abilities']):
        y = top + index * 21
        pdf.fill(pdf.theme.surface)
        pdf.draw(pdf.theme.line)
        pdf.rect(left, y, 28, 19, style='DF', round_corners=True, corner_radius=1.5)
        pdf.set_xy(left, y + 1.2)
        pdf.font('ui', 7, 'B')
        pdf.ink(pdf.theme.accent_text)
        pdf.cell(28, 3, clean(short), align='C')
        pdf.set_xy(left, y + 5)
        pdf.font('ui', 15, 'B')
        pdf.ink(pdf.theme.text)
        pdf.cell(28, 8, clean(modifier), align='C')
        pdf.set_xy(left, y + 13.5)
        pdf.font('ui', 8)
        pdf.ink(pdf.theme.muted)
        pdf.cell(28, 4, clean(score), align='C')
    end = top + len(model['abilities']) * 21
    middle, width = left + 32, 72
    pdf.set_y(top)
    y = _marked_list(pdf, middle, top, width, t['saves'], model['saves'])
    y = _marked_list(pdf, middle, y + 2, width, t['skills'], model['skills'])
    end = max(end, y)
    right = middle + width + 4
    pdf.set_left_margin(right)
    pdf.set_xy(right, top)
    for title, items in model.get('proficiencies') or []:
        pdf.font('title', 9)
        pdf.ink(pdf.theme.accent_text)
        pdf.cell(0, 5, clean(title).upper(), new_x='LMARGIN', new_y='NEXT')
        pdf.paragraph(', '.join(items) if items else '—', size=8.5)
        pdf.ln(1.5)
    end = max(end, pdf.get_y())
    pdf.set_left_margin(left)
    pdf.set_xy(left, end + 2)


def _marked_list(pdf, x, y, width, title, rows):
    pdf.set_xy(x, y)
    pdf.font('title', 9)
    pdf.ink(pdf.theme.accent_text)
    pdf.cell(width, 5, clean(title).upper())
    y += 6
    for row in rows:
        label, proficient, expertise, bonus = row['label'], row['proficient'], row.get('expertise'), row['bonus']
        pdf.hexagon(x, y + 1, 2.8, filled=proficient)
        if expertise:
            pdf.hexagon(x + 3.4, y + 1, 2.8, filled=True)
        pdf.set_xy(x + 7.5, y)
        pdf.font('ui', 8.5, 'B')
        pdf.ink(pdf.theme.text)
        pdf.cell(10, ROW, clean(bonus), align='R')
        pdf.font('ui', 8.5)
        pdf.cell(width - 18, ROW, ' ' + clean(label))
        pdf.draw(pdf.theme.line)
        pdf.line(x, y + ROW, x + width, y + ROW)
        y += ROW
    return y


def _table(pdf, header, rows, widths):
    pdf.font('ui', 7, 'B')
    pdf.ink(pdf.theme.muted)
    for text, width in zip(header, widths):
        pdf.cell(width, 5, clean(text).upper())
    pdf.ln(5)
    for row in rows:
        if pdf.will_page_break(ROW + 1):
            pdf.add_page()
        y = pdf.get_y()
        pdf.font('ui', 8.5)
        pdf.ink(pdf.theme.text)
        for text, width in zip(row, widths):
            pdf.cell(width, ROW + 1, clean(text))
        pdf.ln(ROW + 1)
        pdf.draw(pdf.theme.line)
        pdf.line(pdf.l_margin, y + ROW + 1, pdf.l_margin + pdf.epw, y + ROW + 1)


def _attacks(pdf, attacks, t):
    pdf.heading(t['attacks'])
    _table(pdf, (t['attack_name'], t['attack_bonus'], t['damage'], t['notes']), attacks, (58, 22, 50, 52))


def _equipment(pdf, equipment, t):
    pdf.heading(t['equipment'])
    for label, text in equipment:
        pdf.labelled(label + t['colon'], text)


def _spells(pdf, spells, t):
    pdf.heading(t['spells'], keep=12 + ROW * (len(spells.get('slots', [])) + len(spells.get('lines', [])) + 2))
    for line in spells.get('lines', []):
        pdf.labelled(line['label'] + t['colon'], line['text'])
    if spells.get('slots'):
        pdf.ln(1)
        pdf.font('ui', 8.5, 'B')
        pdf.ink(pdf.theme.muted)
        pdf.cell(0, ROW, clean(t['slots']), new_x='LMARGIN', new_y='NEXT')
        for label, count in spells['slots']:
            if pdf.will_page_break(ROW):
                pdf.add_page()
            y = pdf.get_y()
            pdf.font('ui', 8.5)
            pdf.ink(pdf.theme.text)
            pdf.cell(30, ROW, clean(label))
            pdf.checkboxes(pdf.l_margin + 30, y + 1.2, count)
            pdf.ln(ROW)
    for level_label, names in spells.get('levels', []):
        pdf.labelled(level_label + t['colon'], ', '.join(names))
