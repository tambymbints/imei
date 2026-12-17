"""Utilitaires métier partagés par l'interface Flask et la douchette."""

import re


QWERTY_MAPPING = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "é": "2",
    '"': "2",
    "{": "2",
    "[": "3",
    "'": "7",
    "è": "7",
    "~": "0",
    "`": "0",
    "°": "0",
    "à": "0",
    "ç": "9",
    "-": "6",
    "_": "8",
}


def normalize_imei(raw: str, mode: str = "qwerty") -> str:
    """Normalise un IMEI de 15 chiffres ou un numéro de série de 10 chiffres."""
    if not raw:
        return ""
    result = []
    for char in raw.strip():
        if char.isdigit():
            result.append(char)
        elif mode != "azerty" and char in QWERTY_MAPPING:
            result.append(QWERTY_MAPPING[char])
    value = "".join(result)
    return value if len(value) in (10, 15) else ""


def split_codes(raw: str) -> list[str]:
    """Accepte les listes séparées par des retours, espaces, virgules ou points-virgules."""
    return [part.strip() for part in re.split(r"[\s,;]+", raw or "") if part.strip()]


def make_additional_number(start_code: str, offset: int) -> str:
    """Incrémente la partie numérique d'un code en conservant le remplissage."""
    match = re.search(r"(\d+)(?!.*\d)", start_code.strip())
    if not match:
        raise ValueError("Le code de départ doit contenir une partie numérique.")
    number = int(match.group(1)) + offset
    width = len(match.group(1))
    return f"{start_code[:match.start(1)]}{number:0{width}d}{start_code[match.end(1):]}"