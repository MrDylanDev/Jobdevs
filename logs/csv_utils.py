"""Utilidad centralizada de saneamiento contra inyección de fórmulas CSV (H-05)."""

_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r', '\n')
_CSV_LEADING_WHITESPACE = ' \t\r\n\x0b\x0c'


def sanitizar_celda_csv(value):
    """Neutraliza celdas que inicien con marcadores de fórmula incluso tras espacios/tabs/saltos."""
    text = '' if value is None else str(value)
    if not text:
        return text
    stripped = text.lstrip(_CSV_LEADING_WHITESPACE)
    if text[0] in _CSV_FORMULA_PREFIXES or (stripped and stripped[0] in _CSV_FORMULA_PREFIXES):
        return "'" + text
    return text
