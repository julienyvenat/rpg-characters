"""Thème de l'univers du personnage (CDC « Direction artistique par univers », lot 6, DAU-17).

rpg-codex rend l'accent (déjà vérifié, avec ses variantes) et la police des titres de l'univers ; les écrans du personnage
les posent sur les variables de la charte par une feuille de style à part (la CSP interdit le style en ligne). Tout le reste
de la charte ne change pas. Sans univers, sans fiche, valeur invalide ou codex injoignable : la charte.
"""
import re

COLORS = {'accent': ('--da-gold', r'#[0-9a-f]{6}'), 'accent_strong': ('--da-gold-strong', r'#[0-9a-f]{6}'),
          'accent_soft': ('--da-gold-soft', r'#[0-9a-f]{8}'), 'on_accent': ('--da-on-gold', r'#[0-9a-f]{6}')}
FONT = re.compile(r'[A-Za-z0-9]+(?: [A-Za-z0-9]+){0,5}')
UNIVERSE = re.compile(r'codex:universe/[a-z0-9]+(?:[-_][a-z0-9]+)*')


def clean_theme(value):
    """Ce que les écrans posent ; None s'il ne change rien à la charte. Un accent va avec ses variantes, jamais à moitié."""
    if not isinstance(value, dict):
        return None
    theme = {key: value[key] if isinstance(value.get(key), str) and re.fullmatch(pattern, value[key]) else None
             for key, (_, pattern) in COLORS.items()}
    if None in theme.values():
        theme = dict.fromkeys(COLORS)
    font = value.get('title_font')
    theme['title_font'] = font if isinstance(font, str) and len(font) <= 60 and FONT.fullmatch(font) else None
    return theme if any(theme.values()) else None


def stylesheet(value):
    """Règle `:root` des variables remplacées ; vide pour la charte."""
    theme = clean_theme(value)
    if theme is None:
        return ''
    rules = [f'{COLORS[key][0]}:{theme[key]}' for key in COLORS if theme[key]]
    if theme['title_font']:
        rules.append(f"--da-font-title:'{theme['title_font']}',Georgia,serif")
    return ':root{' + ';'.join(rules) + '}\n'
