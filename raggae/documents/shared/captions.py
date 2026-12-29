"""Tell a caption by how it starts, such as "Table 1: Staff" or "Abb. 2 - Plan".

For documents that do not mark their captions: PDF, PowerPoint and Markdown
cannot, and Word and HTML files often do not.
"""

import re

# What captions start with, in English, German, French, Spanish, Italian,
# Portuguese, Dutch, Scandinavian languages, Turkish, Russian, Chinese, Japanese and Korean.
_LABELS = (
    "table|figure|fig|chart|graph|image|picture|photo|photograph|diagram|map|illustration|exhibit|plate|scheme"
    "|tabelle|tab|abbildung|abb|bild|diagramm|grafik|karte"
    "|tableau|graphique|carte|schéma"
    "|tabla|cuadro|figura|gráfico|gráfica|imagen|mapa|ilustración|esquema"
    "|tabella|grafico|immagine"
    "|tabela|quadro|imagem"
    "|tabel|figuur|afbeelding|grafiek"
    "|tabell|figur"
    "|tablo|çizelge|şekil|resim|görsel|fotoğraf|harita|şema"
    "|таблица|табл|рисунок|рис|диаграмма"
    "|表|图|圖|図|표|그림"
)
# 3, 2.1, 4-2, 3a, A.1, S2 and IV; not the start of a longer word or number.
_NUMBER = r"(?:(?-i:[A-Z])?[.-]?\d+(?:[.\-–]\d+)*[a-z]?|(?-i:[IVXLC]+))(?!\w|[.\-–]\d)"
_START = re.compile(rf"(?:{_LABELS})\.?\s*{_NUMBER}", re.IGNORECASE)
_SEPARATOR = re.compile(r"\s*(?:[:：]|[.)|\-–—](?=\s|$))|[^\S\n]*(?:\n|$)")
# A longer text is a paragraph about the table or picture, not its caption.
_LONGEST = 300


def is_caption(text: str) -> bool:
    """Whether a text is a table's or picture's caption by its start: a label, a number, then a title.

    "Table 1: Staff", "Table 1 Staff" and "Table 1" alone are captions; "Table 1
    shows the staff" is a sentence about one, since it goes on in lower case.
    """
    text = text.strip()
    start = _START.match(text) if len(text) <= _LONGEST else None
    if start is None:
        return False
    rest = text[start.end() :]
    return bool(_SEPARATOR.match(rest)) or (
        rest[:1].isspace() and rest.lstrip()[:1].isupper()
    )


def caption_label(text: str) -> str | None:
    """The label and number a text starts with, such as "table 3" of "Table 3 (continued)"; None without."""
    start = _START.match(text.strip())
    return None if start is None else " ".join(start.group().split()).casefold()
