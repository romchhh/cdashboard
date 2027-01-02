#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Парсер цін конкурентів за назвою товару.

Шукає товар на сайтах конкурентів, витягує ціну, фото, обʼєм і варіанти,
і порівнює з нашою ціною.

Запуск CLI:
    python cosmy_parse.py

Веб-інтерфейс:
    python app.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import difflib
import unicodedata
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

try:
    from http_proxy import (  # type: ignore
        acquire_proxy,
        clear_host_proxy_preference,
        host_prefers_proxy,
        invalidate_sticky_proxy,
        mark_host_needs_proxy,
        proxy_configured,
        requests_proxies,
        response_looks_blocked,
        warm_proxy_pool,
    )
except ImportError:  # pragma: no cover — пакетний імпорт з web/
    from cosmyparser.http_proxy import (  # type: ignore
        acquire_proxy,
        clear_host_proxy_preference,
        host_prefers_proxy,
        invalidate_sticky_proxy,
        mark_host_needs_proxy,
        proxy_configured,
        requests_proxies,
        response_looks_blocked,
        warm_proxy_pool,
    )

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

TIMEOUT = 10
MAX_CANDIDATES = 10
# Скільки карток з лістингу оцінюємо матчингом (решту відсікаємо префетч-скором).
LISTING_MATCH_POOL = 64
MIN_PRICE = 10

VOLUME_RE = re.compile(
    r"(?<![a-zа-яіїєґё0-9])(\d+(?:[.,]\d+)?)\s*-?\s*"
    r"(мл|ml|мг|mg|гр|gr|г|g|кг|kg|шт|pcs|капсул\w*|capsules?|таблет\w*|tablets?)\b",
    flags=re.IGNORECASE,
)
LITER_RE = re.compile(
    r"(?<![a-zа-яіїєґё0-9])(\d+(?:[.,]\d+)?)\s*(?:літр\w*|литр\w*|л)\b",
    flags=re.IGNORECASE,
)
PERCENT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
RETINOID_STRENGTH_RE = re.compile(
    r"retin(?:al|ol|oid)?|ретинал|ретиналь|ретинол|ретиноїд",
    re.IGNORECASE,
)
SPF_RE = re.compile(r"\b(?:spf|fps)\s*[:\-]?\s*(\d+)\+?", flags=re.IGNORECASE)
SPF_FACTOR_RE = re.compile(r"\b(?:spf\s*[:\-]?\s*)?(\d{2})\s*\+", flags=re.IGNORECASE)
# Магазин пише доступні варіанти однією карткою: «SPF 6/15/50» або «SPF 6, 15, 50».
SPF_LIST_RE = re.compile(
    r"\b(?:spf|fps)\s*[:\-]?\s*(\d+(?:\s*[/,]\s*\d+)+)\+?",
    flags=re.IGNORECASE,
)
# Поріг назви й статистики. Нижче — більше порівнянь, хибні SKU лишаються під капом.
MIN_NAME_SIMILARITY = 0.52
NAME_REJECT_CAP = 0.48
PRICE_IN_TEXT_RE = re.compile(
    r"(\d[\d\s]{0,8}(?:[.,]\d{1,2})?)\s*(?:грн|₴|UAH)",
    flags=re.IGNORECASE,
)
LOGO_RE = re.compile(r"logo|favicon|sprite|placeholder|og-logo", re.IGNORECASE)
LATIN_NAME_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9&+]{1,}(?:[ \-]+[A-Za-z0-9&+]{1,}(?:[.,]\d+)?%?)+"
)
PACKAGING_RE = re.compile(
    r"(refill|рефіл|рефил|змінн\w*|сменн\w*|normal|стандарт|звичайн\w*|туба|банка|коробк\w*)",
    flags=re.IGNORECASE,
)

UNIT_MAP = {
    "мл": "ml",
    "ml": "ml",
    "мг": "mg",
    "mg": "mg",
    "г": "g",
    "гр": "g",
    "gr": "g",
    "g": "g",
    "кг": "kg",
    "kg": "kg",
    "шт": "pcs",
    "pcs": "pcs",
    "капсул": "pcs",
    "капсула": "pcs",
    "капсули": "pcs",
    "капсулах": "pcs",
    "capsule": "pcs",
    "capsules": "pcs",
    "таблет": "pcs",
    "таблетка": "pcs",
    "таблетки": "pcs",
    "таблеток": "pcs",
    "tablet": "pcs",
    "tablets": "pcs",
}
UNIT_LABEL = {
    "ml": "мл",
    "mg": "мг",
    "g": "г",
    "kg": "кг",
    "pcs": "шт",
}

KIND_TOKENS = {
    "cream": ("cream", "creme", "крем", "крему", "крема"),
    "gel": ("gel", "гель", "гелю"),
    "serum": ("serum", "сироват", "сыворот"),
    "cleanser": ("cleansing", "cleanser", "очищаюч", "вмиван", "умыван", "liquid wash"),
    "mask": ("mask", "маска", "masque", "маску", "treatment"),
    "oil": ("oil", "олія", "масло"),
    "toner": ("toner", "tonic", "tonique", "тонік", "тоник", "тонер"),
    "peel": ("peel", "пілінг", "пилинг"),
    "scrub": ("scrub", "скраб", "exfoliat", "гомаж", "gommage"),
    "shampoo": ("shampoo", "шампунь"),
    "conditioner": ("conditioner", "кондиціонер", "кондиционер"),
    "mousse": ("mousse", "мус", "мусс"),
    "lotion": ("lotion", "лосьйон", "лосьон"),
    "spray": ("spray", "спрей", "hairspray", "лак швидковисих", "лак для волосс", "лак для уклад"),
    "mist": ("mist", "міст"),
    "fluid": ("fluid", "флюїд", "флюид"),
    "milk": ("milk", "lait", "молочко"),
    "stick": ("stick", "стік", "стик"),
    "balm": ("balm", "бальзам"),
    "brush": ("brush", "brush-on", "щітк", "кист", "гребін", "расчес"),
    "powder": ("powder", "пудра", "розсипчаст"),
    "mascara": ("mascara", "туш"),
    "wipe": ("wipe", "wipes", "серветк"),
    "pad": ("pad", "pads", "пади", "педи"),
    # Капсули / вітаміни / добавки — окрема форма, не змішувати з топікою (лосьйон тощо).
    "ampoule": ("ampoule", "ampoules", "ampule", "ампул"),
    "capsule": ("capsule", "capsules", "капсул", "softgel", "tablet", "tablets", "таблетк", "пігул"),
    # Токени вже під normalize_text (і→и), бо product_kinds шукає в нормалізованому blob.
    "supplement": (
        "supplement", "добавк", "дієтичн", "drinkable", "питна",
        "food supplement", "молекулярнии комплекс", "молекулярний комплекс",
        "molecular food", "molecular complex", "hair growth complex", "молекулярн",
    ),
}
_TOPICAL_KINDS = frozenset({
    "cream", "gel", "serum", "cleanser", "mask", "oil", "toner", "peel",
    "shampoo", "conditioner", "mousse", "lotion", "spray", "mist", "fluid", "milk",
    "stick", "balm", "brush", "powder", "mascara", "wipe", "scrub", "pad", "ampoule",
})
_ORAL_KINDS = frozenset({"capsule", "supplement"})
KIND_CONFLICTS = (
    ({"cream"}, {"cleanser", "gel", "peel", "scrub", "mousse", "shampoo", "stick", "brush", "powder", "mascara", "wipe"}),
    ({"scrub"}, {"cream", "serum", "shampoo", "oil"}),
    ({"cleanser", "gel"}, {"cream", "serum"}),
    ({"serum"}, {"cleanser", "mask", "cream", "gel", "fluid", "stick", "balm"}),
    ({"cream"}, {"serum"}),
    ({"fluid"}, {"serum"}),
    ({"milk"}, {"cream", "gel", "serum"}),
    ({"mask"}, {"cream", "serum", "cleanser", "shampoo", "fluid", "gel", "spray", "mist", "mousse"}),
    ({"spray", "mist"}, {"mask", "mousse"}),
    ({"mousse"}, {"mask", "spray", "mist"}),
    ({"shampoo"}, {"conditioner", "mask", "spray", "cream"}),
    ({"conditioner"}, {"shampoo"}),
    ({"mousse"}, {"cream", "gel"}),
    ({"mousse"}, {"lotion"}),
    ({"lotion"}, {"mousse"}),
    ({"spray", "mist"}, {"shampoo", "cream", "stick"}),
    ({"toner"}, {"cream", "serum", "shampoo", "milk"}),
    ({"milk"}, {"toner", "cream", "gel", "serum"}),
    ({"cream", "gel", "serum", "lotion"}, {"oil"}),
    ({"oil"}, {"cream", "gel", "serum", "mask", "lotion"}),
    ({"stick"}, {"cream", "serum", "lotion", "balm", "brush", "powder"}),
    ({"balm"}, {"cream", "serum", "stick", "mascara"}),
    ({"brush"}, {"cream", "stick", "powder", "balm", "mascara"}),
    ({"powder"}, {"cream", "stick", "brush", "balm"}),
    ({"mascara"}, {"cream", "balm", "brush", "powder"}),
    ({"wipe"}, {"cream", "serum", "lotion", "mask"}),
    ({"pad"}, {"toner", "cream", "serum", "cleanser", "mask"}),
    ({"ampoule"}, {"cream", "serum", "mask", "cleanser"}),
    ({"cream"}, {"ampoule"}),
    ({"toner"}, {"pad"}),
    ({"cleanser"}, {"mask", "pad"}),
    ({"mask"}, {"pad"}),
    ({"balm"}, {"scrub", "gel"}),
    ({"lotion"}, {"gel"}),
    (_ORAL_KINDS, _TOPICAL_KINDS),
    (_TOPICAL_KINDS, _ORAL_KINDS),
)
BRAND_ALIASES = {
    "sesderma": ["sesderma", "ses derma", "сесдерма"],
    "cuskin": ["cuskin", "cu skin", "cu-skin"],
    "xiaomoxuan": ["xiaomoxuan", "xiao mo xuan"],
    "sensilis": ["sensilis"],
    "braderm": ["braderm"],
    "vivant": ["vivant"],
    "sultane": ["sultane", "la sultane"],
    "dsd": ["dsd", "divination"],
    "dermaseries": ["derma series", "dermaseries"],
    "academie": [
        "academie", "académie", "академі", "академи", "академія", "академия",
        "academie scientifique", "academie scientifique de beaute",
        "académie scientifique", "asb",
    ],
    "erayba": ["erayba", "ерайба"],
    "medik8": ["medik8", "medik 8", "медік8", "медик8"],
    "moroccanoil": ["moroccanoil", "moroccan oil", "марокканойл"],
    "babor": ["babor", "бабор"],
    "acnemy": ["acnemy", "акнемі", "акнеми"],
    "christina": ["christina", "кристіна", "кристина", "христина"],
    "gigi": ["gigi", "gigi cosmetic", "джіджі", "джиджи"],
    "holyland": ["holy land", "holyland", "холі ленд", "холиленд"],
    "americancrew": ["american crew", "americancrew", "american-crew", "американ крю", "американcrew"],
    "labonita": ["labonita", "la bonita", "лабоніта", "лабонита"],
    "cos de baha": ["cos de baha", "cosdebaha", "кос де баха", "кос де бага"],
    "ag skin dermocosmetics": [
        "ag skin", "agskin", "ag skin dermocosmetics", "agskindermocosmetics",
        "аг скін", "аг скин",
    ],
    "rare paris": ["rare paris", "rareparis"],
}
# Якщо в назві конкурента є ознака з групи, а в запиті немає жодного слова з цієї ж групи —
# це інший товар лінійки (крем для очей замість крему для обличчя, пробник, набір тощо).
MODIFIER_GROUPS = {
    "eye": ("eye", "eyes", "очей", "глаз", "повік"),
    "sun": ("spf", "sun", "sunscreen", "сонцезахис", "солнцезащит"),
    "body": ("body", "тіла", "тела", "тіло", "тело"),
    "hand": ("hand", "hands", "рук"),
    "lip": ("lip", "lips", "губ"),
    "hair": ("hair", "scalp", "волос", "шкіри голови", "кожи головы", "seskavel", "гребін", "расчес"),
    "sample": ("sample", "mini", "travel", "пробник", "міні", "мини", "tester", "тестер"),
    "set": ("set", "kit", "набір", "набор", "komplekt", "multipack"),
    "duo": ("2в1", "2in1", "2 in 1", "duo"),
    "bb": ("bb",),
    "cc": ("cc",),
    "patch": ("patch", "patches", "патч"),
    "cushion": ("cushion", "кушон"),
    "men": ("men", "man", "чоловіч", "мужск", "for men"),
    "night": ("night", "нічн", "ночн"),
    "shower": ("shower", "душ"),
    "shampoo": ("shampoo", "шампун"),
    "ampoule": ("ampoule", "ampoules", "ampule", "ампул"),
    "spray": ("spray", "mist", "спрей"),
    "tint": ("tinted", "tint", "color", "colour", "makeup", "тонуюч", "тональн", "foundation", "black", "brown", "purple", "violet", "фіолет", "blond", "блонд", "туш"),
    "neck": ("neck", "шиї", "шеи", "декольте"),
    "supplement": (
        "supplement", "drinkable", "capsules", "capsule", "добавка", "питна", "капсул",
        "молекулярнии комплекс", "молекулярний комплекс", "molecular food",
        "дієтичн", "вітамінн", "молекулярн",
    ),
}
MODIFIER_TOKENS = {token for group in MODIFIER_GROUPS.values() for token in group if " " not in token}
MODIFIER_PHRASES = tuple(token for group in MODIFIER_GROUPS.values() for token in group if " " in token)
# Слова, які магазини додають до бренду й не несуть сенсу для ідентифікації товару.
BRAND_NOISE = {
    "laboratories", "laboratorios", "laboratoire", "laboratoires", "labs",
    "cosmetics", "cosmetic", "professional", "original", "new", "official",
    "ml", "мл", "gr", "pcs", "шт", "uk", "ua",
}
# Описові слова: трохи допомагають, але самі по собі не ідентифікують товар.
DESCRIPTOR_TOKENS = {
    "face", "facial", "skin", "moisturizing", "moisturising", "moisturizer", "moisturiser",
    "hydrating", "cream", "creme", "gel", "serum", "lotion", "fluid", "emulsion", "foam",
    "anti", "aging", "ageing", "antiaging", "antiageing", "care", "daily", "intensive",
    "treatment", "solution", "liposomal", "liposome", "liposomic", "cleanser", "cleansing",
    "formula", "concentrate", "spray", "mist", "milk", "oil", "mask", "toner",
    "tonic", "balm", "stick", "drops", "ampoules", "ampoule", "contour",
    "repair", "protective", "protection", "sensitive", "all", "types",
    "body", "scalp", "hair", "day", "effect", "ecological", "cellulose",
    "lash", "lashes", "eyebrow", "eyebrows", "brow", "growth", "booster",
    "toothpaste", "toothbrush", "detergente", "detergent", "emulsion",
}
# Прикметники, які магазин вставляє в ту саму назву («Ceramic», «Rejuvenating», «Antiwrinkle»).
# Короткі слова посередині (rose, purple) лишаються ознакою іншої позиції лінійки.
MARKETING_INSERTS = {
    "ceramic", "rejuvenating", "regenerative", "antiwrinkle", "antiwrinkles",
    "depigmenting", "depigmentation", "organic", "professional", "original",
    "next", "gen", "distilled", "nourishing", "nourish",
}
# Скорочення в фіді ↔ повне слово в картці магазину.
TOKEN_ALIASES = {
    "moist": {"moisturizer", "moisturiser", "moisturizing", "moisturising"},
    "moisturizer": {"moist", "moisturiser", "moisturizing"},
    "moisturiser": {"moist", "moisturizer", "moisturising"},
    "moisturizing": {"moist", "moisturizer", "moisturiser", "moisturising"},
    "moisturising": {"moist", "moisturizer", "moisturiser", "moisturizing"},
    "conc": {"concentrate"},
    "concentrate": {"conc"},
    "masque": {"mask"},
    "mask": {"masque"},
    "hyaluronic": {"ha"},
    "ha": {"hyaluronic"},
    "azlaic": {"azelaic"},
    "azelaic": {"azlaic"},
    "intense": {"intence"},
    "intence": {"intense"},
    "alpha": {"альфа"},
    "dixidox": {"restructuring"},
    "restructuring": {"dixidox"},
    "soap": {"wash"},
    "wash": {"soap", "wasch"},
    "wasch": {"wash", "soap"},
    "rinse": {"conditioner"},
    "conditioner": {"rinse"},
    "scrub": {"korperpeeling", "korper peeling"},
    "korperpeeling": {"scrub", "peeling"},
    "sleeping": {"night"},
    "night": {"sleeping"},
    "abr": {"beta"},
    "beta": {"abr"},
    "intimate": {"intim"},
    "intim": {"intimate"},
    "hydratant": {"hydrating", "moisturizing", "hidratant"},
    "hidratant": {"hydratant", "hydrating", "moisturizing"},
    "hydrating": {"hydratant", "hidratant", "moisturizing"},
    "moisturizing": {"moist", "moisturizer", "moisturiser", "moisturising", "hydratant", "hidratant", "hydrating"},
    "fluide": {"fluid"},
    "fluid": {"fluide"},
    "haute": {"high"},
    "high": {"haute"},
    "lait": {"lotion", "milk"},
    "lotion": {"lait"},
    "collagene": {"collagen"},
    "collagen": {"collagene"},
    "marin": {"marine", "sea"},
    "marine": {"marin"},
    "veloutee": {"velvety", "veloute"},
    "veloute": {"veloutee", "velvety"},
    "velvety": {"veloutee", "veloute"},
    "lissant": {"smoothing"},
    "smoothing": {"lissant"},
    "eclaircissante": {"brightening"},
    "eclaircissant": {"brightening"},
    "brightening": {"eclaircissante", "eclaircissant"},
    "tonique": {"toner"},
    "toner": {"tonique"},
    "hydratation": {"hydrating", "hydration"},
    "confort": {"comfort"},
    "comfort": {"confort"},
    "micellaire": {"micellar"},
    "micellar": {"micellaire"},
    "yeux": {"eye", "eyes"},
    "levres": {"lip", "lips"},
    "corps": {"body"},
    "body": {"corps"},
    "vitamine": {"vitamin"},
    "vitamin": {"vitamine"},
    "vitamines": {"vitamins", "vitamin"},
    "multivitamin": {"vitamine", "vitamin"},
    "provitamine": {"multivitamin", "vitamin", "vitamine"},
    "mild": {"delicate"},
    "delicate": {"mild"},
    "box": {"can"},
    "can": {"box"},
    "matifiant": {"mattifying", "matifying"},
    "mattifying": {"matifiant", "matifying"},
    "matifying": {"matifiant", "mattifying"},
    "baume": {"balm"},
    "balm": {"baume"},
    "programme": {"program"},
    "program": {"programme"},
    "rougeurs": {"redness"},
    "redness": {"rougeurs"},
    "epilation": {"depilation", "depilatory"},
    "depilation": {"epilation", "depilatory"},
    "depilatory": {"epilation", "depilation"},
    "eclat": {"radiance"},
    "radiance": {"eclat"},
    "peeling": {"exfoliating"},
    "exfoliating": {"peeling"},
    "detergente": {"detergent", "gel"},
    "detergent": {"detergente", "gel"},
    "tonifiante": {"tonifying"},
    "tonifying": {"tonifiante"},
    "emulsion": {"emulsione", "емульсія"},
}
# Слова форми/призначення, які не роблять товар іншим, навіть якщо їх немає в запиті.
GENERIC_FORM_TOKENS = {
    "face", "facial", "skin", "cream", "creme", "gel", "serum", "lotion", "fluid", "emulsion",
    "detergente", "detergent",
    "foam", "care", "daily", "treatment", "solution", "formula", "all", "types", "body", "day",
    "effect", "anti", "aging", "ageing", "and", "for", "with", "system",
    "new", "sesderma", "laboratories", "tube", "bottle", "scalp", "hair", "eye", "eyes",
    "contour", "neck", "hand", "hands", "lip", "lips",
}
# Українські/російські основи в назві картки, які підтверджують англійські слова запиту.
# Використовуються лише для покриття запиту, а не як «зайві» слова назви.
CYRILLIC_HINTS = {
    "обличч": "face", "лиц": "face", "тіла": "body", "тела": "body", "тіло": "body",
    "волос": "hair", "шкіри голови": "scalp", "кожи головы": "scalp", "очей": "eye",
    "глаз": "eye", "рук": "hand", "губ": "lip", "крем": "cream", "гель": "gel",
    "сироват": "serum", "сыворот": "serum", "лосьйон": "lotion", "лосьон": "lotion",
    "флюїд": "fluid", "флюид": "fluid", "пінк": "foam", "пенк": "foam", "маск": "mask",
    "шампун": "shampoo", "тонік": "toner", "тоник": "toner", "олі": "oil", "масл": "oil",
    "молочк": "milk", "бальзам": "balm", "ампул": "ampoules", "спрей": "spray",
    "зволож": "moisturizing", "увлажн": "moisturizing", "антивік": ("antiaging", "wrinkle"),
    "омолод": "antiaging", "інтенсив": "intensive", "интенсив": "intensive",
    "ліпосом": "liposomal", "липосом": "liposomal", "очищ": "cleanser", "вмиван": "cleanser",
    "умыван": "cleanser", "денн": "day", "дневн": "day", "нічн": "night", "ночн": "night",
    "набір": "set", "набор": "set", "миттєв": "flash", "мгновен": "flash",
    "контур": "contour", "захис": "protective",
    "зморш": "wrinkle", "морщин": "wrinkle",
    "перфектор": "perfector", "перфект": "perfector",
    "альфа": "alpha", "контроль": "control", "гіалурон": "hyaluronic", "матуюч": "matt",
    "матувал": "matt", "розсипчаст": "powder",
    "кристал": "crystal", "ретиналь": "retinal", "ретинал": "retinal",
    "ретинол": "retinol", "церамід": "ceramide", "церамид": "ceramide",
    "ніацинамід": "niacinamide", "ниацинамид": "niacinamide",
    "гиалурон": "hyaluronic",
    "пептид": "peptide", "колаген": "collagen", "вітамін": "vitamin",
    "витамин": "vitamin",
    "гідрохінон": "hydroquinone", "гидрохинон": "hydroquinone",
    "азелаїн": "azelaic", "азелеїн": "azelaic", "азелаин": "azelaic", "азелеин": "azelaic",
    "бакучіол": "bakuchiol", "бакучиол": "bakuchiol",
    "галактоміс": "galactomyces", "галактомис": "galactomyces",
    "кофеїн": "caffeine", "кофеин": "caffeine",
    "транексам": "tranexamic",
    "пантенол": "panthenol",
    "цинк": "zinc",
    "арбутин": "arbutin",
    "саліцил": "salicylic", "салицил": "salicylic",
    "глікол": "glycolic", "гликол": "glycolic",
    "центел": "centella",
    "пілінг": "peeling", "пилинг": "peeling", "відлущ": "peeling", "отшелуш": "peeling",
    "кондиціонер": "conditioner", "кондиционер": "conditioner",
    "арган": "argan",
    "себорегул": "sebo", "себорегуляц": "sebo",
    "лупи": "dandruff", "перхот": "dandruff",
    "випадан": "caduta", "выпаден": "caduta",
    "активатор": "activating",
    "екзосом": "exosome",
    "розглад": "smoothing",
    "разглаж": "smoothing",
    "экзосом": "exosome",
    "заповн": "filler",
    "заполн": "filler",
    "сяйв": ("eclat", "radiance"),
    "почервон": ("rougeurs", "redness"),
    "депіляц": ("epilation", "depilation", "depilatory"),
    "епіляц": ("epilation", "depilation", "depilatory"),
    "депиляц": ("epilation", "depilation", "depilatory"),
    "эпиляц": ("epilation", "depilation", "depilatory"),
}
# Слова лінійки в одному бренді: якщо є в запиті, інша в назві — інший SKU (не штраф за «зайві» SPF/опис).
LINE_DISCRIMINATORS: dict[str, tuple[str, ...]] = {
    "essential": ("nutritive", "healing", "intoning", "restoring", "toner"),
    "nutritive": ("essential", "healing", "intoning"),
    "healing": ("essential", "nutritive", "hydration"),
    "hydration": ("nutritive", "healing", "intoning"),
    "charging": ("regenetic", "regenerating", "deto2x", "detox", "deto"),
    "regenetic": ("charging", "deto2x", "detox"),
    "deto2x": ("charging", "regenetic", "hydra3"),
    "c-tetra": ("total", "moisture", "advanced"),
    "radiance": ("moisturizing", "total", "eye"),
    "volume": ("moisture", "repair", "curl"),
    "moisture": ("volume", "repair", "curl"),
    "repair": ("volume", "moisture", "curl"),
    "curl": ("volume", "moisture", "repair"),
    "dry": ("silk",),
    "silk": ("dry",),
    "eclipse": ("extreme",),
    "extreme": ("eclipse",),
    "tone": ("firmness",),
    "firmness": ("tone",),
    "fade": ("red",),
    "red": ("fade",),
    "lait": ("tonique", "tonic", "toner"),
    "tonique": ("lait", "milk"),
}
# Групи, відсутність яких у картці означає інший товар (запит «Eye», а в картці — ні).
REQUIRED_MODIFIER_GROUPS = {
    "eye", "sun", "bb", "cc", "set", "duo", "men", "night", "tint", "lip", "hand",
    "patch", "cushion", "shampoo", "shower", "ampoule", "neck", "hair", "supplement",
    "sample",
}
MATCH_STOPWORDS = {
    "and", "for", "with", "the", "of", "de", "la", "le", "en", "et", "a", "in", "to",
    "by", "plus", "x", "ml", "mg", "g",
    "fps", "uva", "uvb", "pa",
}
PACKAGING_STOPWORDS = {
    "refill", "рефіл", "рефил", "normal", "стандарт", "звичайна", "звичайний",
    "змінний", "змінна", "сменный", "упаковка", "package", "туба", "банка",
}
QUERY_STOPWORDS = {
    "new", "original", "professional", "for", "the", "with", "and", "plus",
}
GENERIC_BRANDS = {
    "daily", "total", "the", "new", "super", "cream", "facial", "moisture",
    "complex", "advanced", "professional", "skin", "care",
}

EXTERNAL_HOSTS = (
    "instagram.com",
    "facebook.com",
    "t.me",
    "youtube.com",
    "tiktok.com",
    "twitter.com",
)


@dataclass
class SiteConfig:
    name: str
    base_url: str
    search_url_patterns: list = field(default_factory=list)
    result_link_selector: str = "a[href*='/product']"
    result_href_contains: str = ""
    min_similarity: float = MIN_NAME_SIMILARITY
    kind: str = "html"  # html | woocommerce | live_search | cards | brand_catalog | jsonld | microdata
    api_url: str = ""
    # Сторінки бренду: {slug} і {page}; перша сторінка може мати окремий шаблон.
    brand_first_url: str = ""
    brand_page_url: str = ""
    max_pages: int = 20
    # Розбір карток у списку (brand_catalog / cards)
    card_selector: str = ""
    card_title: str = ""
    card_title_attr: str = ""
    card_price: str = ""
    card_price_attr: str = ""
    card_volume_attr: str = ""
    card_link: str = "a[href]"
    card_image: str = "img"
    # Брати ціну й назву з картки, не відкриваючи сторінку товару.
    listing_only: bool = False
    # JoomShopping (Estetshop): GET ?search= не дає видачі — лише POST /search/result.
    search_post_url: str = ""
    search_post_form: dict = field(default_factory=dict)
    # Слабкий пошук: спочатку наявність URL у sitemap, потім фетч PDP.
    sitemap_urls: list = field(default_factory=list)
    sitemap_prefer: bool = False
    # Якщо задано — лишаємо лише loc з цим фрагментом шляху (/products/, /product/, …).
    sitemap_path_contains: str = ""
    # Shopify: повний каталог бренду через /collections/{slug}/products.json
    shopify_collection_url: str = ""


SITES = [
    SiteConfig(
        name="Lullaby",
        base_url="https://lullaby.ua",
        search_url_patterns=[
            "https://lullaby.ua/search?text={q}",
            "https://lullaby.ua/search?q={q}",
        ],
        result_link_selector="a[href*='/products/']",
        result_href_contains="/products/",
        sitemap_urls=["https://lullaby.ua/sitemap-products.xml"],
        sitemap_prefer=True,
        sitemap_path_contains="/products/",
    ),
    SiteConfig(
        name="Fabo",
        base_url="https://fabo.ua",
        search_url_patterns=["https://fabo.ua/search/?q={q}"],
        result_link_selector="a[href*='/product/']",
        result_href_contains="/product/",
        sitemap_urls=["https://fabo.ua/sitemap.xml"],
        sitemap_prefer=True,
        sitemap_path_contains="/product/",
    ),
    SiteConfig(
        name="AS Laboratory",
        base_url="https://aslaboratory.com.ua",
        search_url_patterns=[
            "https://aslaboratory.com.ua/index.php?route=product/search&search={q}",
            "https://aslaboratory.com.ua/search/?search={q}",
            "https://aslaboratory.com.ua/ua/index.php?route=product/search&search={q}",
        ],
        result_link_selector=".product-thumb .caption a, .product-layout .caption a",
    ),
    SiteConfig(
        name="Krasota.shop",
        base_url="https://krasota.shop",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://krasota.shop/ua/search/?search={q}",
            "https://krasota.shop/search/?search={q}",
        ],
        # На пошуку h1.product-title = «Пошук - …» — НЕ PDP. Картки: li.catalog-product-item.
        card_selector="li.catalog-product-item, .catalog-product-item",
        card_title=".catalog-product-item__name a, .name a",
        card_price=".catalog-product-item__price, .price",
        card_link=".catalog-product-item__name a, .name a, a.catalog-product-item__thumb",
        card_image="img.catalog-product-item__img, img",
    ),
    SiteConfig(
        name="ByBeauty",
        base_url="https://bybeauty.com.ua",
        search_url_patterns=[
            "https://bybeauty.com.ua/index.php?route=product/search&filter_name={q}",
            "https://bybeauty.com.ua/ua/index.php?route=product/search&filter_name={q}",
        ],
        result_link_selector=".name a, .tb_listing .name a",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="All Face",
        base_url="https://all-face.com.ua",
        kind="woocommerce",
        api_url="https://all-face.com.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://all-face.com.ua/?s={q}&post_type=product"],
        result_link_selector="li.product a.woocommerce-LoopProduct-link, a.woocommerce-LoopProduct-link",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="Top Beauty",
        base_url="https://topbeauty.ua",
        search_url_patterns=[
            "https://topbeauty.ua/index.php?route=product/search&search={q}",
        ],
        result_link_selector=".product-thumb .caption a, .name a, .product-layout .caption a",
    ),
    SiteConfig(
        name="Pleka",
        base_url="https://pleka.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://pleka.ua/search/?search={q}"],
        card_selector="div.product-item, .product-item",
        card_title="a.product-item__title",
        card_price=".product-price__new",
        card_link="a.product-item__title",
        card_image="img",
    ),
    SiteConfig(
        name="Profistyle",
        base_url="https://profistyle.in.ua",
        kind="live_search",
        api_url="https://profistyle.in.ua/index.php?route=extension/module/live_search&filter_name={q}",
        search_url_patterns=[
            "https://profistyle.in.ua/index.php?route=product/search&search={q}",
        ],
        result_link_selector="a.products-item__title, .products-item__title a, .products-item__title",
    ),
    SiteConfig(
        name="Divine Skin",
        base_url="https://divineskin.com.ua",
        search_url_patterns=[
            "https://divineskin.com.ua/ua-search/?search={q}",
            "https://divineskin.com.ua/index.php?route=product/search&search={q}",
        ],
        result_link_selector=".product-layout .caption a, .product-layout a",
        result_href_contains=".html",
    ),
    SiteConfig(
        name="MELANI",
        base_url="https://melani.ua",
        search_url_patterns=[
            "https://melani.ua/search/?search={q}",
            "https://melani.ua/index.php?route=product/search&search={q}",
        ],
        result_link_selector=".name a, .product-thumb .caption a",
    ),
    SiteConfig(
        name="Beautycom",
        base_url="https://beautycom.com.ua",
        kind="live_search",
        api_url="https://beautycom.com.ua/index.php?route=extension/module/live_search&filter_name={q}",
        search_url_patterns=[
            "https://beautycom.com.ua/ua/search/?search={q}",
            "https://beautycom.com.ua/index.php?route=product/search&search={q}",
        ],
        result_link_selector=".product-thumb .caption a, .product-layout .caption a",
    ),
    SiteConfig(
        name="Makeup",
        base_url="https://makeup.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://makeup.com.ua/ua/search/?q={q}"],
        # CSS-modules додають суфікс shop_*: беремо title + EN subtitle (бренд+SKU).
        card_selector="[data-testid='product-tile'], .ProductCard__card",
        card_title=".ProductCard__title, .ProductCard__subTitle, [class*='ProductCard__title'], [class*='ProductCard__subTitle']",
        card_price=".Price__priceCurrent, [class*='Price__priceCurrent']",
        card_link="a.ProductCard__link, a[href*='/product/']",
        card_image="img[src]",
    ),
    SiteConfig(
        name="Dermal Cosmetics",
        base_url="https://dermal-cosmetics.com.ua",
        kind="brand_catalog",
        listing_only=True,
        brand_first_url="https://dermal-cosmetics.com.ua/product-brand/{slug}/",
        brand_page_url="https://dermal-cosmetics.com.ua/product-brand/{slug}/page/{page}/",
        search_url_patterns=[
            "https://dermal-cosmetics.com.ua/?s={q}&post_type=product",
            "https://dermal-cosmetics.com.ua/shop/?s={q}&post_type=product",
        ],
        card_selector="div.product-card",
        card_title=".title",
        card_price=".price-wrapper",
        card_link="a[href*='/product/']",
        card_image="img",
        max_pages=12,
    ),
    SiteConfig(
        name="Academie UA",
        base_url="https://academie.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://academie.com.ua/ua/search/?search={q}",
        ],
        # Картка = li.product-list-info (не ul.product: у WebAsyst він «протікає» на сусідів).
        card_selector="li.product-list-info",
        card_title=".lux-podzagolovok a, .product-list-title a",
        card_price="span.price",
        card_link=".product-list-title a, .lux-podzagolovok a",
        card_image="img",
    ),
    SiteConfig(
        name="DeadSea",
        base_url="https://deadsea.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://deadsea.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout",
        card_title=".rm-module-title a",
        card_price=".rm-module-price",
        card_link=".rm-module-title a",
        card_image="img",
    ),
    SiteConfig(
        name="Estetshop",
        base_url="https://estetshop.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[],
        search_post_url="https://estetshop.com.ua/search/result",
        search_post_form={
            "setsearchdata": "1",
            "search_type": "all",
            "search": "{q}",
        },
        card_selector="div.product.uk-card",
        card_title="a.uk-card-body",
        card_price=".uk-text-primary",
        card_link="a.uk-card-body",
        card_image="img",
    ),
    SiteConfig(
        name="Kstore",
        base_url="https://kstore.com.ua",
        kind="brand_catalog",
        listing_only=True,
        brand_first_url="https://kstore.com.ua/shop/brendi/{slug}/",
        brand_page_url="https://kstore.com.ua/shop/brendi/{slug}/page-{page}/",
        card_selector="div.product-block",
        card_title=".product-name",
        card_price="price[data-price]",
        card_price_attr="data-price",
        card_volume_attr="data-unit",
        card_link=".product-name a",
        card_image="img[data-src*='roduct'], img[src*='roduct']",
    ),
    SiteConfig(
        name="Beautis",
        base_url="https://beautis.com.ua",
        kind="brand_catalog",
        listing_only=True,
        brand_first_url="https://beautis.com.ua/ua/brand/{slug}/",
        brand_page_url="https://beautis.com.ua/ua/brand/{slug}/?page={page}",
        card_selector="div.product-slider-item",
        card_title=".brand-name, .eng-title",
        card_title_attr="title",
        card_price=".new-price",
        card_link="a[href]",
        card_image="img[src]",
    ),
    SiteConfig(
        name="Kosmetolog",
        base_url="https://kosmetolog.ua",
        kind="brand_catalog",
        listing_only=True,
        brand_first_url="https://kosmetolog.ua/ua/{slug}/",
        brand_page_url="https://kosmetolog.ua/ua/{slug}/filter/page={page}/",
        search_url_patterns=["https://kosmetolog.ua/ua/kataloh/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
    ),
    SiteConfig(
        name="Dr.Beauty",
        base_url="https://drbeauty.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://drbeauty.com.ua/ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout",
        card_title=".caption h4 a, .caption a",
        card_price=".price",
        card_link=".caption a",
        card_image="img",
    ),
    SiteConfig(
        name="Laserhouse",
        base_url="https://laserhousecosmetics.com.ua",
        kind="brand_catalog",
        listing_only=True,
        brand_first_url="https://laserhousecosmetics.com.ua/ua/{slug}/",
        brand_page_url="https://laserhousecosmetics.com.ua/ua/{slug}/filter/page={page}/",
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
        max_pages=8,
    ),
    SiteConfig(
        name="Skinkits",
        base_url="https://skinkits.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://skinkits.com.ua/search?type=product&q={q}",
            "https://skinkits.com.ua/search?q={q}",
        ],
        card_selector="div.product-card",
        card_title="a.product-card__title",
        card_price=".price",
        card_link="a.product-card__title",
        card_image="img",
    ),
    SiteConfig(
        name="Ptashuni",
        base_url="https://ptashuni.com",
        kind="cards",
        listing_only=True,
        min_similarity=0.56,
        search_url_patterns=[
            "https://ptashuni.com/search?type=product&q={q}",
        ],
        card_selector="li.grid__item",
        card_title="h3.card__heading",
        card_price=".price-item--sale, .price-item--regular",
        card_link="h3.card__heading a, a[href*='/products/']",
        card_image="img",
    ),
    SiteConfig(
        name="Skin Health",
        base_url="https://skin-health.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://skin-health.com.ua/index.php?route=product/search&search={q}"],
        card_selector="div.product-thumb",
        # h4 часто без бренду; перший абзац опису містить «Академі» / Academie.
        card_title=".caption h4 a, .caption > p:not(.price)",
        card_price=".price",
        card_link=".caption h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Notino",
        base_url="https://www.notino.ua",
        kind="jsonld",
        listing_only=True,
        search_url_patterns=["https://www.notino.ua/search.asp?exps={q}"],
        min_similarity=0.54,
    ),
    # --- нові конкуренти (2026-11) ---
    SiteConfig(
        name="Femi",
        base_url="https://femi.in.ua",
        kind="live_search",
        api_url="https://femi.in.ua/index.php?route=extension/module/live_search&filter_name={q}",
        search_url_patterns=["https://femi.in.ua/search/?search={q}"],
        result_link_selector=".product-thumb .caption a, .product-layout .caption a, .name a",
    ),
    SiteConfig(
        name="Top Beauty Shop",
        base_url="https://top-beauty-shop.com.ua",
        kind="cards",
        listing_only=True,
        # MODX mSearch2: параметр query на /poshuk-na-sajti/ (не OC ?search=).
        search_url_patterns=[
            "https://top-beauty-shop.com.ua/poshuk-na-sajti/?query={q}",
        ],
        card_selector="div.product-item",
        card_title=".product-item__title, .product-item__name a",
        # select_one бере перший матч у DOM: не ставити батьківський .product-item__price
        # (там ще «0 ₴» з modification-old-price).
        card_price=".product-item__price-item.modification-price, .product-item__price > .modification-price",
        card_link=".product-item__title a, a.product-item__title, a[href*='/produkti/']",
        card_image="img",
    ),
    SiteConfig(
        name="The Beauty Room",
        base_url="https://thebeautyroom.store",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://thebeautyroom.store/ua/index.php?route=product/search&search={q}",
            "https://thebeautyroom.store/ua/?s={q}&post_type=product",
        ],
        card_selector="div.product-layout, div.product-thumb",
        card_title=".caption a, h4 a",
        card_price=".price",
        card_link=".caption a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Beauty Systema",
        base_url="https://www.beauty-systema.com",
        kind="woocommerce",
        api_url="https://www.beauty-systema.com/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://www.beauty-systema.com/?s={q}&post_type=product"],
        result_link_selector="li.product a.woocommerce-LoopProduct-link, a.woocommerce-LoopProduct-link",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="Cosmodrugs",
        base_url="https://cosmodrugs.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://cosmodrugs.com.ua/?s={q}&post_type=product"],
        card_selector="div.product_preview.fn_product, div.fn_product",
        card_title=".product_preview__name a, .product_preview__name",
        card_price=".fn_price, .price",
        card_link="a[href*='/products/']",
        card_image="img",
    ),
    SiteConfig(
        name="Cosmari",
        base_url="https://cosmari.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://cosmari.com.ua/index.php?route=product/search&search={q}",
            "https://cosmari.com.ua/ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.catalogue__products-list-item, li.catalogue__products-list-item",
        card_title=".products-list__name, .catalogue__product-name, .products-list__caption a",
        card_price=".catalogue__price, .products-list__price",
        card_link="a.products-list__link, .products-list__name a, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="EOS",
        base_url="https://eos.kiev.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://eos.kiev.ua/ua/search/?query={q}",
            "https://eos.kiev.ua/ua/search/?search={q}",
        ],
        card_selector="div.products__item",
        card_title=".products__item-name a, .products__item-info a",
        card_price=".products__item-price, .price",
        card_link=".products__item-name a, a.products__sgallery-link",
        card_image="img",
        sitemap_urls=["https://eos.kiev.ua/sitemap-shop.xml"],
    ),
    SiteConfig(
        name="Clarity UA",
        base_url="https://clarity-ua.com",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://clarity-ua.com/index.php?route=product/search&search={q}",
            "https://clarity-ua.com/ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout",
        card_title=".ds-module-title, a[title]",
        card_title_attr="title",
        card_price=".ds-price-new, .ds-module-price, .price",
        card_link="a[href*='cosmetics'], a[href]:not([href*='javascript'])",
        card_image="img",
    ),
    SiteConfig(
        name="Zvizda",
        base_url="https://zvizda.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://zvizda.com.ua/?s={q}&post_type=product"],
        card_selector="div.product_item",
        card_title=".product_item-title, .us-module-title a",
        card_price=".us-module-price, .price",
        card_link="a[href*='/product/']",
        card_image="img",
    ),
    SiteConfig(
        name="Dazzle",
        base_url="https://dazzle.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://dazzle.com.ua/catalogsearch/result/?q={q}",
            "https://dazzle.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="li.product-item, div.product-item",
        card_title=".product-item-link, .product-item-name a, .name a",
        card_price=".price, .price-wrapper",
        card_link="a.product-item-link, a.product-item-photo, .name a",
        card_image="img",
    ),
    SiteConfig(
        name="Moonali",
        base_url="https://moonali.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://moonali.com.ua/index.php?route=product/search&search={q}",
            "https://moonali.com.ua/search/?search={q}",
        ],
        card_selector="article.item-v1",
        card_title=".item-brand, .item-name, .item-name-orig",
        card_price="p.item-price, .item-price",
        card_link="a.item-v1-link",
        card_image="img.item-photo-img, img",
        sitemap_urls=["https://moonali.com.ua/sitemap_ua.xml"],
    ),
    SiteConfig(
        name="Bonvivant",
        base_url="https://bonvivant.ua",
        kind="live_search",
        api_url="https://search.edgelab.com.ua/v1/bonvivant/search?q={q}",
        search_url_patterns=["https://bonvivant.ua/products/search?search={q}"],
        result_link_selector="a[href*='/ua-']",
    ),
    SiteConfig(
        name="IsNuYou",
        base_url="https://isnuyou.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://isnuyou.com.ua/shop/?search={q}",
        ],
        card_selector="div.product-block",
        card_title=".product-name",
        card_price=".product-price-regular, .product-prices",
        card_link="a[href*='/shop/']",
        card_image="img",
    ),
    SiteConfig(
        name="Paradiz",
        base_url="https://paradiz.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://paradiz.com.ua/ua/search/?search={q}",
            "https://paradiz.com.ua/ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout, div.product-thumb",
        card_title=".caption a, h4 a",
        card_price=".price",
        card_link=".caption a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="FLTR",
        base_url="https://fltr.shop",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://fltr.shop/index.php?route=product/search&search={q}",
            "https://fltr.shop/?s={q}&post_type=product",
        ],
        card_selector="div.product-layout, .ds-module-item",
        card_title=".ds-module-title, a[title]",
        card_title_attr="title",
        card_price=".ds-price-new, .ds-module-price, .price",
        card_link="a[href]:not([href*='javascript'])",
        card_image="img",
    ),
    SiteConfig(
        name="Angel Beauty",
        base_url="https://angel-beauty.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://angel-beauty.com.ua/ua/catalogsearch/result/?q={q}",
            "https://angel-beauty.com.ua/catalogsearch/result/?q={q}",
        ],
        card_selector="li.product-item",
        card_title=".product-item-link, .product-item-name a, .name a",
        card_price=".price, .price-wrapper",
        card_link="a.product-item-link, a.product-item-photo",
        card_image="img",
    ),
    SiteConfig(
        name="Skini",
        base_url="https://skini.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://skini.com.ua/ru/search/?search={q}",
            "https://skini.com.ua/ua/search/?search={q}",
            "https://skini.com.ua/ru/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-thumb, div.product-layout",
        card_title=".caption a, h4 a",
        card_price=".price",
        card_link=".caption a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="MiSo Shop",
        base_url="https://misoshop.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://misoshop.com.ua/?q={q}"],
        card_selector="div.product-item-component",
        card_title="a.name, .name",
        card_price=".price, .price-wraper .price",
        card_link="a.name, a.img",
        card_image="img",
    ),
    SiteConfig(
        name="Japan Shampoo",
        base_url="https://japan-shampoo.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://japan-shampoo.com.ua/products/search?search={q}"],
        card_selector="div.product-item",
        card_title=".title a, .title",
        card_price=".price, .product-price",
        card_link=".title a",
        card_image="img",
        sitemap_urls=["https://japan-shampoo.com.ua/sitemap-site.xml"],
    ),
    SiteConfig(
        name="Krem UA",
        base_url="https://krem-ua.com",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://krem-ua.com/?route=product/search&search={q}",
            "https://krem-ua.com/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product",
        card_title="img[alt], a[title], a",
        card_price=".price, .p_price",
        card_link="a.p_img_href, a[href*='/p-']",
        card_image="img",
    ),
    SiteConfig(
        name="Paradise Fruit",
        base_url="https://paradisefruit.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://paradisefruit.com.ua/uk/search?text={q}",
            "https://paradisefruit.com.ua/uk/search?keys={q}",
        ],
        card_selector="div.product",
        card_title="a.product-link-wrapper, a[href*='/product/']",
        card_price=".price, .product-price, .field--price",
        card_link="a[href*='/product/']",
        card_image="img",
    ),
    SiteConfig(
        name="Profcare",
        base_url="https://profcare.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://profcare.com.ua/index.php?route=product/search&search={q}",
            "https://profcare.com.ua/search/?search={q}",
        ],
        card_selector="div.product-layout, div.product-thumb",
        card_title=".caption h4 a, h4 a",
        card_price=".price",
        card_link=".caption h4 a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Daviani",
        base_url="https://daviani.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://daviani.com.ua/index.php?route=product/search&search={q}",
            "https://daviani.com.ua/?s={q}&post_type=product",
        ],
        card_selector="div.product-item",
        card_title=".product-item__brand, .product-item__brand_name, img[alt]",
        card_price=".product-item__price, .price",
        card_link="a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="Jouvence",
        base_url="https://jouvence.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://jouvence.com.ua/shop/search/?query={q}",
            "https://jouvence.com.ua/shop/search/?search={q}",
        ],
        card_selector="li.product-card-li",
        card_title=".product-title a, .product-card-title a, [itemprop='name']",
        card_price=".price, [itemprop='price']",
        card_link=".product-title a, a[href*='/shop/product/']",
        card_image="img",
    ),
    SiteConfig(
        name="Kapitanova",
        base_url="https://kapitanova.com.ua",
        kind="live_search",
        api_url="https://kapitanova.com.ua/api/search?q={q}",
        search_url_patterns=["https://kapitanova.com.ua/search?q={q}"],
        result_link_selector="a[href]",
    ),
    SiteConfig(
        name="Cosmohit",
        base_url="https://cosmohit.ua",
        search_url_patterns=["https://cosmohit.ua/?q={q}"],
        result_link_selector='a[href*="/catalogue/product/"]',
        result_href_contains="/catalogue/product/",
    ),
    SiteConfig(
        name="Amoris",
        base_url="https://amoris.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://amoris.com.ua/index.php?route=product/search&search={q}",
            "https://amoris.com.ua/search/?search={q}",
        ],
        card_selector="div.product-thumb.product-wrapper, div.product-wrapper",
        card_title=".name a, .caption h4 a, h4 a",
        card_price=".price",
        card_link=".name a, .caption h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Luxmarafet",
        base_url="https://luxmarafet.com",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://luxmarafet.com/ua/searchml/?query={q}",
            "https://luxmarafet.com/ua/search/?search={q}",
        ],
        card_selector="li.lux-list-prod, .lux-list-prod",
        card_title="a[title], .lux-podzagolovok a, a",
        card_title_attr="title",
        card_price=".lux-div-price, .price, span.price",
        card_link="a[href*='/ua/']",
        card_image="img",
        sitemap_urls=["https://luxmarafet.com/sitemap-shop.xml"],
    ),
    # SPA / захист: додаємо з типовими URL — увімкнути після перевірки на VPS
    SiteConfig(
        name="Korea Beauty Store",
        base_url="https://koreabeautystore.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://koreabeautystore.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="R1 Beauty",
        base_url="https://r1beauty.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://r1beauty.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="Hitomi",
        base_url="https://hitomi.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://hitomi.com.ua/search/?search={q}",
            "https://hitomi.com.ua/search?q={q}",
            "https://hitomi.com.ua/?s={q}&post_type=product",
        ],
        card_selector="div.product-item, div.product-card, .product-thumb, li.product",
        card_title=".name a, .title a, h3 a, a",
        card_price=".price",
        card_link="a[href]",
        card_image="img",
        sitemap_urls=[
            "https://hitomi.com.ua/wp-sitemap-posts-product-1.xml",
            "https://hitomi.com.ua/wp-sitemap-posts-product-2.xml",
        ],
        sitemap_path_contains="/product/",
    ),
    SiteConfig(
        name="Profline",
        base_url="https://profline.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://profline.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="Oh My Beauty",
        base_url="https://ohmybeauty.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://ohmybeauty.com.ua/kataloh/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="VBeauty",
        base_url="https://vbeauty.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://vbeauty.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
        sitemap_urls=["https://vbeauty.com.ua/sitemap.xml"],
    ),
    SiteConfig(
        name="Bye Shop",
        base_url="https://bye-shop.com",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://bye-shop.com/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="Okrylena",
        base_url="https://okrylena.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://okrylena.ua/search?q={q}",
            "https://okrylena.ua/ua/search/?search={q}",
            "https://okrylena.ua/?s={q}&post_type=product",
        ],
        card_selector="div.product-item, div.product-card, .product-thumb, li.product",
        card_title=".name a, .title a, h3 a, a",
        card_price=".price",
        card_link="a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="Abril UA",
        base_url="https://abril.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://abril.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector=".product-layout",
        card_title=".caption h4 a",
        card_price="p.price",
        card_link=".caption h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Beaver Professional",
        base_url="https://beaver-professional.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://beaver-professional.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector=".product-layout",
        card_title=".us-module-title a",
        card_price=".us-module-price-actual",
        card_link=".us-module-title a",
        card_image="img",
    ),
    SiteConfig(
        name="MesoBeauty",
        base_url="https://mesobeauty.com.ua",
        kind="woocommerce",
        api_url="https://mesobeauty.com.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://mesobeauty.com.ua/?s={q}&post_type=product"],
        result_link_selector="a[href*='/product/']",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="RevitaLash",
        base_url="https://revitalash.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://revitalash.ua/search?q={q}"],
        card_selector="div.product[data-product]",
        card_title=".product__ttl a",
        card_price=".product__price-holder span.price",
        card_link=".product__ttl a",
        card_image="img",
    ),
    SiteConfig(
        name="Maska Cosmetics",
        base_url="https://maskacosmetics.com.ua",
        kind="woocommerce",
        api_url="https://maskacosmetics.com.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://maskacosmetics.com.ua/?s={q}&post_type=product"],
        result_link_selector="a.woocommerce-LoopProduct-link",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="EKABEAUTY",
        base_url="https://ekabeauty.com.ua",
        kind="woocommerce",
        api_url="https://ekabeauty.com.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://ekabeauty.com.ua/?s={q}"],
        result_link_selector="a[href*='/product/']",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="Take Beauty",
        base_url="https://takebeauty.com.ua",
        kind="woocommerce",
        api_url="https://takebeauty.com.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://takebeauty.com.ua/?s={q}&post_type=product"],
        result_link_selector="a[href*='/product/']",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="Makoko",
        base_url="https://makoko.shop",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://makoko.shop/search?type=product&q={q}",
            "https://makoko.shop/search?q={q}",
        ],
        card_selector="div.product-card, li.grid__item, div.product-item",
        card_title="a.product-card__title, h3 a, .name a, a",
        card_price=".price, .price-item",
        card_link="a[href*='/products/'], a[href]",
        card_image="img",
    ),
    # Магазини під бренди, де в поточних сайтах майже немає збігів.
    SiteConfig(
        name="HAIR",
        base_url="https://hair.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://hair.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
    ),
    SiteConfig(
        name="JOJOBA",
        base_url="https://jojoba.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://jojoba.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
    ),
    SiteConfig(
        name="Mikas",
        base_url="https://mikas.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://mikas.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
    ),
    SiteConfig(
        name="KoreYana",
        base_url="https://koreyana.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://koreyana.com.ua/catalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
    ),
    SiteConfig(
        name="N.COSMETICS",
        base_url="https://ncosmetics.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://ncosmetics.com.ua/katalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img",
    ),
    SiteConfig(
        name="SISTERS",
        base_url="https://sisters.co.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://sisters.co.ua/product/search?keyword={q}"],
        card_selector=".product-card",
        card_title=".product-card__title, .product-card__description",
        card_price=".product-card__price-current",
        card_link="a.product-card__title-link",
        card_image="img",
    ),
    SiteConfig(
        name="Poplook",
        base_url="https://poplook.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://poplook.com.ua/poshuk/?search={q}"],
        card_selector="div.card-product.style-2",
        card_title="a.title",
        card_price=".price",
        card_link="a.title",
        card_image="img",
    ),
    SiteConfig(
        name="Beaut",
        base_url="https://beaut.ua",
        kind="cards",
        listing_only=True,
        api_url="https://beaut.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://beaut.ua/?s={q}&post_type=product"],
        card_selector="div.wd-product",
        card_title=".wd-product-brands-links, .wd-entities-title",
        card_price=".woocommerce-Price-amount",
        card_link="a.wd-product-img-link",
        card_image="img",
        result_link_selector="a.wd-product-img-link",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="Jokosmet",
        base_url="https://jokosmet.com.ua",
        kind="woocommerce",
        api_url="https://jokosmet.com.ua/wp-json/wc/store/v1/products?search={q}&per_page=10",
        search_url_patterns=["https://jokosmet.com.ua/?s={q}&post_type=product"],
        result_link_selector="a.woocommerce-LoopProduct-link",
        result_href_contains="/product/",
    ),
    SiteConfig(
        name="BeyondMe",
        base_url="https://beyondme.com.ua",
        kind="live_search",
        api_url="https://search.edgelab.com.ua/v1/beyondme/search?q={q}",
        search_url_patterns=["https://beyondme.com.ua/ua/search?query={q}"],
        result_link_selector="a[href]",
    ),
    SiteConfig(
        name="MEI Beauty Code",
        base_url="https://meibeautycode.com.ua",
        kind="live_search",
        api_url="https://meibeautycode.com.ua/search/suggest.json?q={q}&resources[type]=product&resources[limit]=10",
        search_url_patterns=["https://meibeautycode.com.ua/search?type=product&q={q}"],
        result_link_selector="a[href*='/products/']",
        result_href_contains="/products/",
        shopify_collection_url="https://meibeautycode.com.ua/collections/{slug}/products.json?limit=250",
    ),
    SiteConfig(
        name="MyKeratin",
        base_url="https://mkeratin.com",
        kind="live_search",
        api_url="https://mkeratin.com/search/suggest.json?q={q}&resources[type]=product&resources[limit]=10",
        search_url_patterns=["https://mkeratin.com/search?type=product&q={q}"],
        result_link_selector="a[href*='/products/']",
        result_href_contains="/products/",
        shopify_collection_url="https://mkeratin.com/collections/{slug}/products.json?limit=250",
    ),
    # --- нові конкуренти під слабке покриття (2026-12) ---
    SiteConfig(
        name="Beauty Family",
        base_url="https://beauty-family.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://beauty-family.com.ua/search/?search={q}",
            "https://beauty-family.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-thumb",
        card_title=".caption a, h4 a",
        card_price=".price-new, .price",
        card_link=".caption a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Kabani",
        base_url="https://kabani.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://kabani.com.ua/uk/?controller=search&s={q}"],
        card_selector="article",
        card_title="h3 a, .product-title a",
        card_price=".price, .product-price",
        card_link="h3 a, a.product-thumbnail, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="LaCrema",
        base_url="https://lacrema.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://lacrema.com.ua/search/?search={q}",
            "https://lacrema.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-thumb",
        card_title=".caption a, h4 a",
        card_price=".price-new, .price",
        card_link=".caption a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Everyday Pretty",
        base_url="https://www.everydaypretty.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://www.everydaypretty.com.ua/uk/?s={q}&post_type=product",
            "https://www.everydaypretty.com.ua/?s={q}&post_type=product",
        ],
        card_selector="div.product, li.product, ul.products li",
        card_title="h3 a, .wd-entities-title a, .woocommerce-loop-product__title",
        card_price=".price .amount, .price bdi, .price",
        card_link="h3 a, a.woocommerce-LoopProduct-link, a[href*='/product/']",
        card_image="img",
    ),
    SiteConfig(
        name="Beauty Factory",
        base_url="https://beautyfactory.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://beautyfactory.com.ua/search/?search={q}",
            "https://beautyfactory.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout",
        card_title="a.sc-module-title, a[title]",
        card_title_attr="title",
        card_price=".sc-module-price, .price-new, .price",
        card_link="a.sc-module-title, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="Stepen",
        base_url="https://stepen.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://stepen.ua/ua/search/?query={q}"],
        search_post_url="https://stepen.ua/ua/search/",
        search_post_form={"query": "{q}"},
        card_selector="div.goods-item",
        card_title=".goods-item_name a, .goods-item_name",
        card_price=".goods-item_cost",
        card_link=".goods-item_name a, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="Cosibella",
        base_url="https://cosibella.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://cosibella.com.ua/uk/search?text={q}"],
        card_selector="div.product",
        card_title=".product__name",
        card_price=".product__prices, .price",
        card_link="a.product__icon, a[href*='/products/']",
        card_image="img",
    ),
    SiteConfig(
        name="Krasa Shop",
        base_url="https://krasa-shop.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://krasa-shop.com.ua/search/?search={q}",
            "https://krasa-shop.com.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-thumb",
        card_title=".caption a, h4 a",
        card_price=".price-new, .price",
        card_link=".caption a, h4 a",
        card_image="img",
    ),
    SiteConfig(
        name="Avocado",
        base_url="https://avocado.ua",
        kind="live_search",
        api_url="https://avocado.ua/search/?q={q}&ajax=1",
        search_url_patterns=["https://avocado.ua/search/?q={q}"],
        result_link_selector="a.product-item__names, a[href*='/item/']",
        result_href_contains="/item/",
    ),
    SiteConfig(
        name="Skinbar",
        base_url="https://skinbar.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://skinbar.com.ua/uk/?keywords={q}"],
        card_selector="div.product",
        card_title=".model_product, a.model_product",
        card_price=".new_price, .price",
        card_link="a.model_product, a[href*='/p-']",
        card_image="img",
    ),
    SiteConfig(
        name="Mona",
        base_url="https://mona.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://mona.ua/ua-search/?search={q}",
            "https://mona.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout",
        card_title=".rm-module-title a, .rm-module-title",
        card_price=".rm-module-price",
        card_link=".rm-module-title a, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="BeautyOnline",
        base_url="https://beautyonline.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://beautyonline.com.ua/catalog/?q={q}"],
        card_selector="li.pitem",
        card_title=".pitem__title",
        card_price=".pitem__price",
        card_link=".pitem__title, a.pitem__media",
        card_image="img",
    ),
    SiteConfig(
        name="Lokon",
        base_url="https://lokon.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://lokon.com.ua/search?search={q}"],
        card_selector="div.c_item",
        card_title="a.title, .title",
        card_price="meta[itemprop='price']",
        card_price_attr="content",
        card_link="a.title, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="Liora",
        base_url="https://liora.in.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://liora.in.ua/index.php?route=product/search&search={q}",
        ],
        card_selector="div.product-layout",
        card_title="a.ds-module-title, .ds-module-caption a",
        card_price=".ds-price-new, .ds-module-price",
        card_link="a.ds-module-title, a[href]",
        card_image="img",
    ),
    SiteConfig(
        name="Lasal",
        base_url="https://lasalcosmetics.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://lasalcosmetics.com.ua/catalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="Procosmetos",
        base_url="https://procosmetos.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=["https://procosmetos.com.ua/catalog/search/?q={q}"],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
    SiteConfig(
        name="Prof Derma",
        base_url="https://prof-derma.com.ua",
        kind="cards",
        listing_only=True,
        search_url_patterns=[
            "https://prof-derma.com.ua/katalog/search/?q={q}",
            "https://prof-derma.com.ua/catalog/search/?q={q}",
        ],
        card_selector="div.catalogCard",
        card_title=".catalogCard-title",
        card_price=".catalogCard-price",
        card_link=".catalogCard-title a",
        card_image="img.catalogCard-img, img",
    ),
]

# Жорсткі маркери «немає» — по всій сторінці (без кнопок «повідомити»: вони бувають і на in-stock).
OUT_OF_STOCK_MARKERS = (
    "немає в наявності", "немає у наявності", "нет в наличии",
    "закінчився", "закончился", "очікується поставка", "ожидается поставка",
    "out of stock", "sold out", "temporarily unavailable",
)
# «Під замовлення» / notify — лише в блоці наявності або як CTA замість купівлі.
SOFT_OUT_OF_STOCK_MARKERS = (
    "під замовлення", "под заказ", "на замовлення", "на заказ",
    "очікується", "ожидается",
)
IN_STOCK_MARKERS = (
    "є в наявності", "есть в наличии", "в наявності", "в наличии",
    "in stock", "available for sale",
)
NOTIFY_WHEN_AVAILABLE_RE = re.compile(
    r"повідомити[, ]*(?:про\s+наявність|коли\s+з['ʼ]?явит)|"
    r"сообщить[, ]*(?:о\s+наличии|когда\s+появит)|"
    r"уведомить\s+о\s+поступлен|"
    r"notify\s+(?:me\s+)?when\s+available|email\s+(?:me\s+)?when\s+available|"
    r"waitlist|join\s+the\s+waitlist",
    re.I,
)
BUY_CTA_RE = re.compile(
    # Без загального «Оформити замовлення» з шапки — воно є й на OOS (VBeauty).
    r"купити|купить|в\s+кошик|до\s+кошик|в\s+корзин|додати\s+в\s+кошик|"
    r"add\s+to\s+cart|buy\s+now|добавить\s+в\s+корзин",
    re.I,
)
STOCK_BLOCK_SELECTORS = (
    ".product-avail",
    ".autocalc_stock",
    ".product-stock",
    "#stock",
    ".stock-status",
    ".count-status",
    ".availability",
    ".product-header__availability",
    "[data-stock-status]",
    ".product-info .stock",
    "#product .stock",
    ".product-availability",
    ".availability-status",
)
HIDDEN_CLASS_RE = re.compile(r"(?:^|[\s_-])(?:hidden|d-none|hide|invisible)(?:$|[\s_-])", re.I)
OOS_CLASS_RE = re.compile(
    r"out-?of-?stock|sold-?out|--out-of-stock|availability--o|is-unavailable|product-unavailable",
    re.I,
)
IN_STOCK_CLASS_RE = re.compile(r"(?:^|[\s_-])(?:in-?stock|is-available|availability--in)(?:$|[\s_-])", re.I)


def fetch(url: str, debug: bool = False, extra_headers: Optional[dict] = None) -> Optional[BeautifulSoup]:
    html = fetch_text(url, debug=debug, extra_headers=extra_headers)
    if html is None:
        return None
    return BeautifulSoup(html, "lxml")


_HTTP_CACHE: dict = {}
# Скільки живе кеш відповідей: достатньо для одного прогону, але повторний запуск бере свіжі ціни.
HTTP_CACHE_TTL = 900.0
EMPTY_SEARCH_404_HOSTS = {"lullaby.ua"}
_HOST_COOKIES: dict = {}
_HTTP_LOCK = threading.Lock()
# Заглушка «зачекай і перезавантаж»: скрипт кладе фіксований хеш у cookie.
JS_COOKIE_CHALLENGE_RE = re.compile(
    r'defaultHash\s*=\s*"(?P<value>[0-9a-f]{16,})".*?document\.cookie\s*=\s*"(?P<name>\w+)="',
    re.S,
)


def clear_http_cache() -> None:
    with _HTTP_LOCK:
        _HTTP_CACHE.clear()


# Скільки одночасних запитів до одного хоста.
# 4 SKU паралельно б’ють у ті самі пріоритетні магазини — 2 слоти на хост,
# решта чекає в черзі замість таймаутів і хибного «не відповів».
HOST_CONCURRENCY = 2
# Підряд невдалих запитів (таймаут/мережа), після яких хост відкладається на HOST_COOLDOWN секунд.
HOST_FAIL_LIMIT = 6
HOST_COOLDOWN = 40.0
# Хости, які без cookie з головної часто віддають 403 / порожній пошук.
COOKIE_WARMUP_ORIGINS = {
    "www.notino.ua": "https://www.notino.ua/",
    "notino.ua": "https://www.notino.ua/",
    "ptashuni.com": "https://ptashuni.com/",
    "skin-health.com.ua": "https://skin-health.com.ua/",
    "skinkits.com.ua": "https://skinkits.com.ua/",
    "academie.com.ua": "https://academie.com.ua/",
}
_HOST_SEMS: dict = {}
_HOST_FAILS: dict = {}
_HOST_DOWN_UNTIL: dict = {}
_HOST_NOTE: dict = {}
# Підряд порожній пошук при живому HTTP — це зірваний пошук, не «товару немає».
_HOST_EMPTY_STREAK: dict = {}
_EMPTY_STREAK_LIMIT = 3
_HOST_WARMED: set = set()
CARD_OOS_CLASS_RE = re.compile(
    r"outofstock|out.?of.?stock|cardisoutofstock|isoutofstock|sold.?out|outofstockfooter",
    re.I,
)


def _host_sem(host: str) -> threading.BoundedSemaphore:
    with _HTTP_LOCK:
        sem = _HOST_SEMS.get(host)
        if sem is None:
            sem = _HOST_SEMS[host] = threading.BoundedSemaphore(HOST_CONCURRENCY)
        return sem


def _host_is_down(host: str) -> bool:
    with _HTTP_LOCK:
        until = _HOST_DOWN_UNTIL.get(host, 0.0)
        if until and time.time() < until:
            return True
        if until:  # cooldown минув — «напіввідкритий» стан: дозволяємо пробні запити
            _HOST_DOWN_UNTIL.pop(host, None)
            _HOST_FAILS[host] = HOST_FAIL_LIMIT - 2
        return False


def _host_result(host: str, ok: bool) -> None:
    with _HTTP_LOCK:
        if ok:
            _HOST_FAILS[host] = 0
            _HOST_DOWN_UNTIL.pop(host, None)
            return
        _HOST_FAILS[host] = _HOST_FAILS.get(host, 0) + 1
        if _HOST_FAILS[host] >= HOST_FAIL_LIMIT:
            _HOST_DOWN_UNTIL[host] = time.time() + HOST_COOLDOWN


def _host_attempt_budget(host: str) -> int:
    """Після серії збоїв хост не пропускаємо. Інакше 8 товарів паралельно ловлять
    таймаут, магазин лягає на 40 с, і решта бренду пишеться «не відповів» без запиту.
    """
    with _HTTP_LOCK:
        until = _HOST_DOWN_UNTIL.get(host, 0.0)
    now = time.time()
    if until and now < until:
        time.sleep(min(8.0, until - now))
        return 1
    return 3


def _note_search_yield(host: str, found: bool) -> int:
    with _HTTP_LOCK:
        if found:
            _HOST_EMPTY_STREAK[host] = 0
            return 0
        streak = _HOST_EMPTY_STREAK.get(host, 0) + 1
        _HOST_EMPTY_STREAK[host] = streak
        return streak


def release_host_pressure(*, keep_hung: bool = False) -> None:
    """Зняти паузу і пропуски. Cookie і прогрів лишаються — інакше наступна пачка знову ловить 403.

    keep_hung: у межах одного бренду магазин, який уже завис, не питаємо знову.
    """
    with _HTTP_LOCK:
        _HOST_FAILS.clear()
        _HOST_DOWN_UNTIL.clear()
        _HOST_NOTE.clear()
    if not keep_hung:
        reset_hung_sites()
    reset_site_strikes()


def reset_host_state() -> None:
    release_host_pressure()
    with _HTTP_LOCK:
        _HOST_WARMED.clear()
        _HOST_COOKIES.clear()
        _HOST_EMPTY_STREAK.clear()
    try:
        clear_host_proxy_preference()
    except Exception:
        pass


def _bounded_io(fn, sem):
    """HTTP під семафором хоста. Завислий DNS або сокет не тримає потік товару вічно.

    Якщо виклик не повернувся, дозвіл семафора лишається за фоновим потоком і
    звільниться, коли той нарешті вийде. Наступні запити до цього хоста не чекають его.
    """
    if not sem.acquire(timeout=TIMEOUT + 5):
        return "busy"
    done = threading.Event()
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — віддаємо виняток у потік товару
            box["error"] = exc
        finally:
            done.set()
            sem.release()

    threading.Thread(target=run, daemon=True).start()
    if not done.wait(TIMEOUT + 2):
        return "hung"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _cookie_pairs_from_response(response) -> list[tuple[str, str]]:
    """requests CookieJar і curl_cffi (інколи dict/рядки) → [(name, value)]."""
    jar = getattr(response, "cookies", None)
    if not jar:
        return []
    pairs: list[tuple[str, str]] = []
    try:
        if isinstance(jar, dict):
            for name, value in jar.items():
                if name and value is not None:
                    pairs.append((str(name), str(value)))
            return pairs
        for cookie in jar:
            if isinstance(cookie, str):
                if "=" in cookie:
                    name, value = cookie.split("=", 1)
                    pairs.append((name.strip(), value.strip()))
                continue
            name = getattr(cookie, "name", None)
            value = getattr(cookie, "value", None)
            if name is not None and value is not None:
                pairs.append((str(name), str(value)))
    except Exception:
        return []
    return pairs


def _merge_host_cookies(host: str, response) -> None:
    fresh_pairs = _cookie_pairs_from_response(response)
    if not fresh_pairs:
        return
    with _HTTP_LOCK:
        existing = _HOST_COOKIES.get(host, "")
        merged: dict[str, str] = {}
        for part in (existing.split(";") if existing else []):
            part = part.strip()
            if "=" in part:
                name, value = part.split("=", 1)
                merged[name.strip()] = value.strip()
        for name, value in fresh_pairs:
            merged[name] = value
        _HOST_COOKIES[host] = "; ".join(f"{k}={v}" for k, v in merged.items())


_CURL_IMPERSONATE = (os.getenv("PARSER_IMPERSONATE") or "chrome131").strip() or "chrome131"
_CURL_IMPERSONATE_FALLBACKS = ("chrome131", "chrome124", "chrome120", "safari17_0")


def _curl_cffi_available() -> bool:
    try:
        import curl_cffi  # noqa: F401
        return True
    except ImportError:
        return False


# Хости, де TLS fingerprint Chrome реально допомагає (навіть напряму).
_CURL_HOST_HINTS = frozenset(
    {
        "notino.ua",
        "www.notino.ua",
        "makoko.shop",
        "www.makoko.shop",
        "bybeauty.com.ua",
        "www.bybeauty.com.ua",
        "pleka.ua",
        "www.pleka.ua",
        "ptashuni.com",
        "www.ptashuni.com",
    }
)


def _should_impersonate(host: str, proxy_url: Optional[str]) -> bool:
    """curl_cffi дорожчий — лише через проксі або на «важких» хостах."""
    if not _curl_cffi_available():
        return False
    if proxy_url:
        return True
    host_l = (host or "").strip().lower()
    if host_l in _CURL_HOST_HINTS or host_prefers_proxy(host_l):
        return True
    return False


def _raw_http(
    method: str,
    url: str,
    *,
    headers: dict,
    data: Optional[dict] = None,
    timeout: float = TIMEOUT,
    proxy_url: Optional[str] = None,
    host: str = "",
    impersonate: Optional[bool] = None,
):
    """Один HTTP-запит. curl_cffi лише коли треба (проксі / CF-хост)."""
    proxies = requests_proxies(proxy_url)
    use_curl = _should_impersonate(host, proxy_url) if impersonate is None else bool(impersonate)
    if use_curl and _curl_cffi_available():
        from curl_cffi import requests as curl_requests

        # Один fingerprint за запит; fallback — лише при мережевій помилці проксі.
        candidates = [_CURL_IMPERSONATE]
        if proxy_url:
            candidates.extend(
                item for item in _CURL_IMPERSONATE_FALLBACKS if item != _CURL_IMPERSONATE
            )
        last_exc: Optional[BaseException] = None
        for imp in candidates[:2]:
            try:
                kwargs = {
                    "headers": headers,
                    "timeout": timeout,
                    "proxies": proxies,
                    "impersonate": imp,
                }
                if method.upper() == "POST":
                    return curl_requests.post(url, data=data, **kwargs)
                return curl_requests.get(url, **kwargs)
            except Exception as exc:  # noqa: BLE001 — пробуємо наступний fingerprint
                last_exc = exc
                continue
        if last_exc:
            raise last_exc
    if method.upper() == "POST":
        return requests.post(
            url, data=data, headers=headers, timeout=timeout, proxies=proxies
        )
    return requests.get(url, headers=headers, timeout=timeout, proxies=proxies)


def _http_with_proxy_fallback(
    method: str,
    url: str,
    *,
    headers: dict,
    data: Optional[dict] = None,
    timeout: float = TIMEOUT,
    host: str = "",
):
    """Прямий → sticky (на хост) → ротація IP цього хоста.

    Якщо хост уже різав IP у цьому процесі — одразу з проксі (економія часу).
    """
    prefer = bool(host and host_prefers_proxy(host) and proxy_configured())
    modes: list[str] = []
    if prefer:
        modes.extend(["sticky", "rotate"])
    else:
        modes.append("direct")
        if proxy_configured():
            modes.extend(["sticky", "rotate"])

    last = None
    for mode in modes:
        proxy_url = None
        if mode == "sticky":
            proxy_url = acquire_proxy(sticky=True, rotate=False, host=host)
            if not proxy_url:
                continue
        elif mode == "rotate":
            invalidate_sticky_proxy(host)
            proxy_url = acquire_proxy(sticky=True, rotate=True, host=host)
            if not proxy_url:
                continue
        try:
            last = _raw_http(
                method,
                url,
                headers=headers,
                data=data,
                timeout=timeout,
                proxy_url=proxy_url,
                host=host,
            )
        except Exception as exc:  # noqa: BLE001 — curl_cffi кидає свої ConnectionError
            if not isinstance(exc, requests.RequestException):
                # Нормалізуємо під існуючу обробку fetch_text.
                exc = requests.RequestException(str(exc))
            if mode == "direct" and proxy_configured():
                mark_host_needs_proxy(host)
                continue
            if mode == "sticky":
                invalidate_sticky_proxy(host)
                continue
            raise exc
        body = ""
        try:
            body = last.text or ""
        except Exception:
            body = ""
        if not response_looks_blocked(last.status_code, body):
            return last
        if mode == "direct":
            mark_host_needs_proxy(host)
            with _HTTP_LOCK:
                if host:
                    _HOST_NOTE[host] = "блок/капча — повтор через проксі"
            continue
        if mode == "sticky":
            invalidate_sticky_proxy(host)
            continue
        # rotate теж заблокований — віддаємо як є
        break
    return last


def _warmup_host(host: str, headers: dict, debug: bool = False) -> None:
    origin = COOKIE_WARMUP_ORIGINS.get(host)
    if not origin:
        return
    with _HTTP_LOCK:
        if host in _HOST_WARMED:
            return
        _HOST_WARMED.add(host)
    try:
        response = _bounded_io(
            lambda: _http_with_proxy_fallback("GET", origin, headers=headers, host=host),
            _host_sem(host),
        )
        if response in ("busy", "hung") or response is None:
            return
        _merge_host_cookies(host, response)
        if debug:
            print(f"    [debug] warmup {origin} → {response.status_code}")
    except requests.RequestException as exc:
        if debug:
            print(f"    [debug] warmup {origin} → {exc}")


def fetch_text(url: str, debug: bool = False, extra_headers: Optional[dict] = None, as_json: bool = False):
    """GET з кешем у межах процесу, лімітом паралельності на хост і повтором при збоях мережі/5xx/429.

    Кешуються лише успішні відповіді (200 / спец-404); таймаути, 403 і 5xx не кешуються,
    щоб тимчасовий збій не став «постійним» на весь прогін.
    При 403/капчі — повтор через Webshare-проксі (як у Carbot); хост далі одразу через проксі.
    """
    headers = dict(HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    key = (url, as_json, tuple(sorted((extra_headers or {}).items())))
    with _HTTP_LOCK:
        hit = _HTTP_CACHE.get(key)
        if hit is not None and time.time() - hit[0] < HTTP_CACHE_TTL:
            return hit[1]
    if _site_budget_exceeded():
        return None

    host = urlparse(url).netloc
    attempts = _host_attempt_budget(host)
    if host in COOKIE_WARMUP_ORIGINS:
        _warmup_host(host, headers, debug=debug)
    result = None
    cacheable = False
    sem = _host_sem(host)
    for attempt in range(attempts):
        if _site_budget_exceeded():
            break
        with _HTTP_LOCK:
            cookie = _HOST_COOKIES.get(host)
        req_headers = dict(headers)
        if cookie:
            req_headers["Cookie"] = cookie
        try:
            _hdrs = req_headers
            r = _bounded_io(
                lambda hdrs=_hdrs: _http_with_proxy_fallback(
                    "GET", url, headers=hdrs, host=host
                ),
                sem,
            )
            if r in ("busy", "hung") or r is None:
                _host_result(host, False)
                # Зависання часто = блок: наступні спроби/товари цього хоста — через проксі.
                if proxy_configured():
                    mark_host_needs_proxy(host)
                break
            _merge_host_cookies(host, r)
            challenge = JS_COOKIE_CHALLENGE_RE.search(r.text[:3000]) if len(r.content) < 4000 else None
            if challenge and attempt < 2:
                name, value = challenge.group("name"), challenge.group("value")
                with _HTTP_LOCK:
                    existing = _HOST_COOKIES.get(host, "")
                    piece = f"{name}={value}"
                    _HOST_COOKIES[host] = f"{existing}; {piece}" if existing else piece
                continue
            if debug:
                print(f"    [debug] GET {url} → статус {r.status_code}, {len(r.content)} байт")
            if response_looks_blocked(r.status_code, r.text or ""):
                # Fallback уже відпрацював усередині; фіксуємо хост і не крутимо далі.
                mark_host_needs_proxy(host)
                with _HTTP_LOCK:
                    _HOST_NOTE[host] = "магазин показав перевірку безпеки"
                _host_result(host, False)
                break
            if r.status_code >= 500 and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code >= 500:
                _host_result(host, False)
                break
            _host_result(host, True)
            if r.status_code == 404 and host in EMPTY_SEARCH_404_HOSTS and len(r.content) > 20000:
                result = r.json() if as_json else r.text
                cacheable = True
                break
            if r.status_code != 200:
                break
            if "charset" not in (r.headers.get("content-type") or "").lower():
                r.encoding = "utf-8"
            result = r.json() if as_json else r.text
            cacheable = True
            break
        except (json.JSONDecodeError, ValueError) as e:
            if debug:
                print(f"    [debug] GET {url} → не JSON: {e}")
            break
        except requests.RequestException as e:
            if debug:
                print(f"    [debug] GET {url} → помилка: {e}")
            _host_result(host, False)
            if proxy_configured():
                mark_host_needs_proxy(host)
            if attempt == 0 and not _host_is_down(host):
                time.sleep(1.0)
                continue
            break
    if cacheable:
        with _HTTP_LOCK:
            _HTTP_CACHE[key] = (time.time(), result)
    return result


def fetch_post_text(
    url: str,
    data: dict,
    debug: bool = False,
    extra_headers: Optional[dict] = None,
) -> Optional[str]:
    """POST форми пошуку (JoomShopping / Estetshop) з тим самим кешем і лімітом на хост."""
    headers = dict(HEADERS)
    headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    if extra_headers:
        headers.update(extra_headers)
    key = ("POST", url, tuple(sorted(data.items())), tuple(sorted((extra_headers or {}).items())))
    with _HTTP_LOCK:
        hit = _HTTP_CACHE.get(key)
        if hit is not None and time.time() - hit[0] < HTTP_CACHE_TTL:
            return hit[1]
    if _site_budget_exceeded():
        return None

    host = urlparse(url).netloc
    attempts = _host_attempt_budget(host)
    if host in COOKIE_WARMUP_ORIGINS:
        _warmup_host(host, headers, debug=debug)

    result = None
    cacheable = False
    sem = _host_sem(host)
    for attempt in range(attempts):
        if _site_budget_exceeded():
            break
        with _HTTP_LOCK:
            cookie = _HOST_COOKIES.get(host)
        req_headers = dict(headers)
        if cookie:
            req_headers["Cookie"] = cookie
        try:
            _hdrs = req_headers
            r = _bounded_io(
                lambda hdrs=_hdrs: _http_with_proxy_fallback(
                    "POST", url, headers=hdrs, data=data, host=host
                ),
                sem,
            )
            if r in ("busy", "hung") or r is None:
                _host_result(host, False)
                if proxy_configured():
                    mark_host_needs_proxy(host)
                break
            _merge_host_cookies(host, r)
            if debug:
                print(f"    [debug] POST {url} → статус {r.status_code}, {len(r.content)} байт")
            if response_looks_blocked(r.status_code, r.text or ""):
                mark_host_needs_proxy(host)
                with _HTTP_LOCK:
                    _HOST_NOTE[host] = "магазин показав перевірку безпеки"
                _host_result(host, False)
                break
            if r.status_code >= 500 and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code >= 500:
                _host_result(host, False)
                break
            _host_result(host, True)
            if r.status_code != 200:
                break
            if "charset" not in (r.headers.get("content-type") or "").lower():
                r.encoding = "utf-8"
            result = r.text
            cacheable = True
            break
        except requests.RequestException as e:
            if debug:
                print(f"    [debug] POST {url} → помилка: {e}")
            _host_result(host, False)
            if proxy_configured():
                mark_host_needs_proxy(host)
            if attempt == 0 and not _host_is_down(host):
                time.sleep(1.0)
                continue
            break
    if cacheable:
        with _HTTP_LOCK:
            _HTTP_CACHE[key] = (time.time(), result)
    return result


def _search_post_form(site: SiteConfig, query: str) -> dict:
    form = {}
    for key, value in (site.search_post_form or {}).items():
        if isinstance(value, str):
            form[key] = value.replace("{q}", query)
        else:
            form[key] = value
    return form


def _iter_search_pages(site: SiteConfig, query: str, debug: bool = False):
    """Усі сторінки пошуку для одного варіанта запиту (GET patterns + опційний POST)."""
    if site.search_post_url:
        html = fetch_post_text(site.search_post_url, _search_post_form(site, query), debug=debug)
        if html:
            yield site.search_post_url, BeautifulSoup(html, "lxml")
    for pattern in site.search_url_patterns:
        url = pattern.format(q=quote(query))
        soup = fetch(url, debug=debug)
        if soup is not None:
            yield url, soup


def fold_diacritics(text: str) -> str:
    """Académie / crème → Academie / creme — для URL-пошуку й порівняння назв."""
    # NFKD розкладає ™ у «TM» і клеїть його до слова: Pro™ стає ProTM і ламає пошук.
    cleaned = (text or "").replace("™", " ").replace("®", " ").replace("©", " ").replace("℠", " ")
    decomposed = unicodedata.normalize("NFKD", cleaned)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _brand_alias_compacts(brand: str) -> set:
    names = set()
    for alias in BRAND_ALIASES.get(brand, [brand] if brand else []):
        compact = normalize_text(alias).replace(" ", "")
        if len(compact) >= 6:
            names.add(compact)
    if brand:
        compact = normalize_text(brand).replace(" ", "")
        if len(compact) >= 6:
            names.add(compact)
    return names


def _is_brand_typo_token(token: str, brand: str) -> bool:
    """Colorescince при вже правильному Colorescience — описка бренду, не назва товару."""
    token = normalize_text(token).replace(" ", "")
    if len(token) < 6 or not brand:
        return False
    for alias in _brand_alias_compacts(brand):
        if token == alias or token.startswith(alias) or alias.startswith(token) or alias in token or token in alias:
            return False
        if abs(len(token) - len(alias)) <= 2 and difflib.SequenceMatcher(None, token, alias).ratio() >= 0.86:
            return True
    return False


def _drop_brand_typos(text: str, brand: str = "") -> str:
    """Прибирає описку бренду лише тоді, коли правильна назва бренду вже є в рядку."""
    if not text:
        return ""
    hay = normalize_text(text)
    brands = [brand] if brand else []
    if not brands:
        compact = hay.replace(" ", "")
        for canon, aliases in BRAND_ALIASES.items():
            if any(
                normalize_text(alias) and (
                    normalize_text(alias) in hay or normalize_text(alias).replace(" ", "") in compact
                )
                for alias in aliases
            ):
                brands.append(canon)
        # Бренд ще не в таблиці аліасів: перше довге латинське слово і є назвою бренду.
        if not brands:
            latin = [token for token in hay.split() if token.isascii() and token.isalpha() and len(token) >= 6]
            if latin:
                brands.append(latin[0])
    kept = []
    for word in text.split():
        token = normalize_text(word).replace(" ", "")
        drop = False
        if token:
            for canon in brands:
                aliases = [normalize_text(alias) for alias in BRAND_ALIASES.get(canon, [canon])]
                brand_present = any(alias and alias.replace(" ", "") in hay.replace(" ", "") for alias in aliases)
                if not brand_present and canon == token:
                    brand_present = True
                if not brand_present and canon not in BRAND_ALIASES:
                    brand_present = canon in hay
                if brand_present and _is_brand_typo_token(token, canon):
                    drop = True
                    break
        if not drop:
            kept.append(word)
    return " ".join(kept)


def latin_product_name(query: str) -> str:
    # Спочатку знімаємо діакритики, інакше «Académie …» дає хибний матч з «mie …».
    query = _drop_brand_typos(query or "")
    folded = fold_diacritics(query or "")
    # «Dr.Ceuracle» / «5α» інакше випадають з латинського імені і бренд стає «Control».
    folded = re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z])", " ", folded)
    # «L'anza» / «D'oranger»: апостроф інакше лишає однолітерний хвіст і назва починається з «anza».
    folded = re.sub(r"(?<=[A-Za-z])['’ʼ](?=[A-Za-z])", "", folded)
    folded = folded.replace("α", "a").replace("Α", "A")
    matches = LATIN_NAME_RE.findall(folded)
    if matches:
        # Артикул фіда не повинен робити хвостовий фрагмент довшим за саму назву
        # («Freestyle 109573-9542 75ml» інакше перемагає «Keune Free Styler»).
        cleaned = []
        for match in matches:
            piece = re.sub(r"\s+", " ", _without_feed_articles(match)).strip(" -–—")
            if piece:
                cleaned.append(piece)
        name = max(cleaned, key=len).strip(" -–—") if cleaned else ""
    else:
        singles = re.findall(r"\b[A-Za-z][A-Za-z0-9&+]{2,}\b", folded)
        if len(singles) >= 2:
            name = " ".join(singles[:8])
        else:
            name = singles[0] if singles else ""
    # «Cleanser 250 мл» після відрізання кирилиці лишає голе «250» і ламає скор.
    vols = extract_volumes(query or "")
    if name and vols and vols[0][0] > 0:
        amount = str(int(vols[0][0])) if float(vols[0][0]).is_integer() else str(vols[0][0])
        name = re.sub(rf"\s+{re.escape(amount)}$", "", name).strip()
    # Артикул фіда (114666, 104942-2233) магазин у назві не пише — це не частина SKU.
    # Короткі номери лінійки (Reedle Shot 300, Depot 101, Exosome 2000) лишаються.
    if name:
        name = re.sub(r"\s+", " ", _without_feed_articles(name)).strip(" -–—")
    return name


def identity_query(query: str) -> str:
    latin = latin_product_name(query)
    if latin and len(latin.split()) >= 2:
        return latin
    return query


_BRAND_WEAK_WORDS = GENERIC_BRANDS | {
    "beauty", "dr", "doctor", "natural", "organic", "organics", "laboratories", "laboratory",
    "derma", "dermo", "cosmetics", "korean", "japan", "pro", "bio", "eco", "color", "colour",
    "hair", "body", "skin", "face", "line", "lab", "labs", "la", "le", "les", "the", "of", "by",
}


def register_brand(name: str) -> str:
    """Додає бренд з фіда до таблиці аліасів: повна назва, склеєна, через дефіс і (для довгих назв) перше слово.

    Повертає канонічний ключ. Без цього рушій знав лише ~10 брендів і для решти брав перше слово.
    """
    raw = (name or "").strip()
    norm = normalize_text(raw)
    if not norm or not re.search(r"[a-z]", norm):
        return ""
    # бренд, який уже відомий за аліасом, — не дублюємо
    for canon, aliases in BRAND_ALIASES.items():
        if norm == canon or norm in {normalize_text(a) for a in aliases}:
            return canon
    words = norm.split()
    aliases = [norm]
    if len(words) > 1:
        aliases.append("".join(words))
        first = words[0]
        if len(first) >= 5 and first not in _BRAND_WEAK_WORDS and first.isascii():
            aliases.append(first)
    BRAND_ALIASES[norm] = list(dict.fromkeys(aliases))
    return norm


def brand_slugs(brand: str) -> list:
    """Варіанти slug для сторінки бренду в магазині: abril-et-nature, abriletnature, abril."""
    out = []
    for alias in BRAND_ALIASES.get(brand, [brand]):
        for candidate in (brand_slug(normalize_text(alias)), brand_slug(alias).replace("-", "")):
            if candidate and candidate not in out:
                out.append(candidate)
    return out


def ensure_brand_in_query(query: str, brand: str) -> str:
    """Додає бренд на початок запиту, якщо його там немає (щоб рушій впізнав бренд з фіда)."""
    canon = register_brand(brand)
    if not canon:
        return query
    # у фіді трапляється «SesDermaREPASKIN …» — склеєне з назвою бренд розділяємо пробілом
    glued = re.match(rf"^({re.escape(brand.strip())})(?=[A-Za-z0-9])", query, flags=re.IGNORECASE)
    if glued:
        query = f"{glued.group(1)} {query[glued.end():]}"
    if extract_brand(query) == canon:
        return query
    return f"{brand} {query}".strip()


def extract_brand(query: str) -> str:
    haystack = normalize_text(query)
    compact = haystack.replace(" ", "")
    best = ""
    best_alias = ""
    for canon, aliases in BRAND_ALIASES.items():
        for alias in aliases:
            alias_n = normalize_text(alias)
            if not alias_n:
                continue
            if alias_n in haystack or alias_n.replace(" ", "") in compact:
                if len(alias_n) > len(best_alias):
                    best = canon
                    best_alias = alias_n
    if best:
        return best
    latin = latin_product_name(query)
    tokens = [
        token.lower() for token in latin.split()
        if token.lower() not in GENERIC_BRANDS and len(token) >= 3
    ]
    return tokens[0] if tokens else ""


def _group_hits(blob: str, tokens: set) -> set:
    hits = set()
    # «SPF50» і «SPF 50» — одна ознака сонцезахисту.
    expanded = set(tokens)
    for token in tokens:
        glued = re.match(r"spf(\d{1,3})", token)
        if glued:
            expanded.add("spf")
            expanded.add(glued.group(1))
    tokens = expanded
    for group, members in MODIFIER_GROUPS.items():
        for member in members:
            member_n = normalize_text(member)
            if not member_n:
                continue
            if " " in member_n or not member_n.isascii():
                # кирилиця — за початком слова (очей, тіла, сонцезахисний…)
                if f" {member_n}" in blob:
                    hits.add(group)
                    break
            elif member_n in tokens:
                hits.add(group)
                break
    return hits


_LINE_CODE_RE = re.compile(r"\b\d+(?:[.,]\d+){1,3}[a-zа-яіїєґ]?\b", flags=re.IGNORECASE)


def _line_codes(text: str) -> set:
    codes = set()
    for raw in _LINE_CODE_RE.findall(text or ""):
        codes.add(raw.lower().replace(",", "."))
    return codes


_SHORT_SKU_TOKENS = {
    "luxe", "gold", "cold", "baby", "kids", "homme", "luxe",
}


_CDB_CODE_RE = re.compile(
    r"(?<![a-z0-9])("
    r"az15|t15|l1|l2|l3|a5|"
    r"hb|nt|cn|lh|lt|gn|nd|nz|rs|ss|rt|va|vm|ab|gs|az|"
    r"ah|al|es|at|ct|ls|ch"
    r")(?![a-z0-9])"
)
_CDB_ALIAS_FAMILIES = {
    "az_unknown": {"az10"},
    "zinc_unknown": {"n10"},
}


def _is_cdb(text: str) -> bool:
    brand = extract_brand(text or "")
    if brand in {"cos de baha", "cosdebaha"}:
        return True
    blob = normalize_text(text or "").replace(" ", "")
    return "cosdebaha" in blob or "cosdebaha" in normalize_text(text or "")


def _cdb_blob(text: str) -> str:
    return f" {normalize_text(text or '')} "


def _cdb_has(blob: str, *needles: str) -> bool:
    """Латиниця лише цілим токеном: «aha» не має ловитись у «baha»."""
    for needle in needles:
        folded = normalize_text(needle)
        if not folded:
            continue
        if folded.isascii() and " " not in folded:
            if f" {folded} " in blob:
                return True
        elif folded in blob:
            return True
    return False


def _cdb_codes(text: str) -> set:
    if not text:
        return set()
    return {match.group(1) for match in _CDB_CODE_RE.finditer(normalize_text(text))}


def _cdb_families(text: str) -> set:
    """Сім'я SKU Cos De Baha: короткий код або актив + сила."""
    blob = _cdb_blob(text)
    codes = _cdb_codes(text)
    families = set()
    code_family = {
        "l1": "l1", "l2": "l2", "l3": "l3",
        "az15": "az15", "a5": "a5", "az": "az10",
        "ab": "ab", "gs": "gs", "hb": "hb", "nt": "nt",
        "nz": "nz20", "rs": "rs", "cn": "cn", "lh": "lh", "lt": "lt",
        "gn": "gn", "nd": "nd", "rt": "rt", "va": "va", "vm": "vm",
        "ah": "ah", "al": "al", "es": "es", "at": "at", "ct": "ct",
        "ls": "lactic", "ss": "ss", "t15": "t15", "ch": "ch",
    }
    for code in codes:
        families.add(code_family[code])

    azelaic = _cdb_has(blob, " azelaic ", " azlaic ", " азелаїн", " азелеїн", " азелаин", " азелеин")
    hinokitiol = _cdb_has(blob, " hinokitiol ", " хінокітіол", " хинокитиол")
    bakuchiol = _cdb_has(blob, " bakuchiol ", " бакучіол", " бакучиол")
    retinol = _cdb_has(blob, " retinol ", " ретинол")
    tranexamic = _cdb_has(blob, " tranexamic ", " транексам")
    niacinamide = _cdb_has(blob, " niacinamide ", " ніацинамід", " ниацинамид")
    zinc = _cdb_has(blob, " zinc ", " цинк")
    hyaluronic = _cdb_has(blob, " hyaluronic ", " гіалурон", " гиалурон")
    centella = _cdb_has(blob, " centella ", " центел")
    toner = _cdb_has(blob, " toner ", " тонер ", " тонік ", " тоник ")
    serum = _cdb_has(blob, " serum ", " сироват", " сыворот", " серум ")
    percents = {round(value, 3) for value in extract_specs(text)["percents"]}
    numbers = set()
    for token in normalize_text(text or "").split():
        if token.isdigit():
            numbers.add(int(token))
    for raw in re.findall(r"\d+[.,]\d+", text or ""):
        try:
            numbers.add(float(raw.replace(",", ".")))
        except ValueError:
            pass

    if bakuchiol and retinol and not ({"l1", "l2", "l3"} & families):
        families.add("bakuchiol_retinol")
    if retinol and not bakuchiol and (2.5 in numbers or 25 in numbers or " rs " in blob):
        families.add("rs")
    if retinol and tranexamic:
        families.add("rt")
    if _cdb_has(blob, " hydroquinone ", " гідрохінон", " гидрохинон"):
        families.add("hb")
    if azelaic and hinokitiol:
        families.add("hinokitiol")
    elif azelaic and (15 in numbers or 15.0 in percents):
        families.add("az15")
    elif azelaic and (5 in numbers or 5.0 in percents) and 15 not in numbers:
        families.add("a5")
    elif azelaic and (10 in numbers or 10.0 in percents):
        families.add("az10")
    elif azelaic and not families & {"az15", "a5", "az10", "hinokitiol", "at"}:
        families.add("az_unknown")
    if _cdb_has(blob, " peeling ", " пілінг", " пилинг") and (
        " ab " in blob or " aha " in blob or " bha " in blob
    ):
        families.add("ab")
    if toner and (_cdb_has(blob, " aha ", " bha ", " gs ") or " кислот" in blob) and not azelaic:
        families.add("gs")
    if niacinamide and toner and (5 in numbers or 5.0 in percents or " nt " in blob or " panthenol " in blob or " пантенол" in blob):
        families.add("nt")
    if niacinamide and zinc and (20 in numbers or 20.0 in percents or 4 in numbers or 4.0 in percents or " nz " in blob):
        families.add("nz20")
    elif niacinamide and zinc and (10 in numbers or 10.0 in percents):
        families.add("n10")
    elif niacinamide and zinc and not families & {"nz20", "n10"}:
        families.add("zinc_unknown")
    if _cdb_has(blob, " galactomyces ", " галактоміс", " галактомис"):
        families.add("gn")
    if _cdb_has(blob, " caffeine ", " кофеїн", " кофеин") and niacinamide:
        families.add("cn")
    if centella and hyaluronic and serum:
        families.add("ch")
    if centella and toner:
        families.add("ct")
    if hyaluronic and (_cdb_has(blob, " b5 ", " vitamin b5 ") or (4 in numbers or 4.0 in percents) and " vitamin " in blob):
        families.add("b5")
    if hyaluronic and _cdb_has(blob, " aloe ", " алое "):
        families.add("ah")
    low_ha = _cdb_has(blob, " низькомолекул", " низкомолекул", " lmw ")
    if low_ha and hyaluronic and serum:
        families.add("lh")
    if low_ha and toner:
        families.add("lt")
    if (
        hyaluronic
        and serum
        and not families & {"ch", "b5", "ah", "lh"}
        and not centella
    ):
        families.add("ha")
    if _cdb_has(blob, " msm "):
        families.add("vm")
    elif _cdb_has(blob, " vitamin c ", " вітамін с", " витамин с", " vitamin c") and (15 in numbers or 15.0 in percents):
        families.add("va")
    if tranexamic and not retinol and (15 in numbers or 15.0 in percents or " glutathione " in blob or " глутатион" in blob):
        families.add("t15")
    elif tranexamic and not retinol and (10 in numbers or 10.0 in percents):
        families.add("tx10")
    elif tranexamic and toner and (3 in numbers or 3.0 in percents):
        families.add("tx_toner")
    elif tranexamic and serum and not retinol and not families & {"t15", "tx10"}:
        families.add("tx_plain")
    if _cdb_has(blob, " salicylic ", " саліцил", " салицил") and (4 in numbers or 4.0 in percents):
        families.add("s4")
    elif _cdb_has(blob, " salicylic ", " саліцил", " салицил") and serum and (2 in numbers or 2.0 in percents):
        families.add("ss")
    if _cdb_has(blob, " glycolic ", " глікол", " гликол"):
        families.add("glycolic")
    if _cdb_has(blob, " lactic ", " молочн"):
        families.add("lactic")
    if _cdb_has(blob, " arbutin ", " арбутин") and niacinamide:
        families.add("arbutin_n")
    if _cdb_has(blob, " matrixyl ", " матриксил", " матраксил") and niacinamide:
        families.add("nd")
    return families


def _cdb_families_compatible(query_families: set, title_families: set) -> bool:
    if query_families & title_families:
        return True
    for title_family in title_families:
        if _CDB_ALIAS_FAMILIES.get(title_family, set()) & query_families:
            return True
    return False


def _cdb_supports(query: str, title: str, url: str, query_families: set) -> bool:
    title_families = _cdb_families(title_match_text(title, url))
    if _cdb_families_compatible(query_families, title_families):
        return True
    blob = _cdb_blob(title_match_text(title, url))
    hinted = _cyrillic_hint_tokens(title_match_text(title, url))
    markers = {
        "l1": ("bakuchiol", "l1"),
        "l2": ("bakuchiol", "l2"),
        "l3": ("bakuchiol", "l3"),
        "bakuchiol_retinol": ("bakuchiol",),
        "rs": ("retinol", "ретинол"),
        "rt": ("tranexamic", "транексам"),
        "hb": ("hydroquinone", "гідрохінон", "гидрохинон"),
        "az15": ("azelaic", "azlaic", "азела", "азеле"),
        "a5": ("azelaic", "azlaic", "азела", "азеле"),
        "az10": ("azelaic", "azlaic", "азела", "азеле"),
        "az_unknown": ("azelaic", "azlaic", "азела", "азеле"),
        "hinokitiol": ("hinokitiol", "хінокіт", "хинокит"),
        "ab": ("peeling", "пілінг", "пилинг", " ab "),
        "gs": ("aha", "bha", " gs ", "кислот"),
        "nt": ("niacinamide", "ніацинамід", "ниацинамид"),
        "nz20": ("zinc", "цинк", " nz "),
        "n10": ("zinc", "цинк"),
        "zinc_unknown": ("zinc", "цинк"),
        "gn": ("galactomyces", "галактоміс", "галактомис"),
        "cn": ("caffeine", "кофеїн", "кофеин", " cn "),
        "ch": ("centella", "центел"),
        "ct": ("centella", "центел"),
        "b5": ("b5",),
        "ah": ("aloe", "алое"),
        "lh": ("hyaluronic", "гіалурон", "гиалурон"),
        "lt": ("hyaluronic", "гіалурон", "гиалурон"),
        "ha": ("hyaluronic", "гіалурон", "гиалурон"),
        "vm": ("msm",),
        "va": ("vitamin c", "вітамін", "витамин"),
        "t15": ("tranexamic", "транексам"),
        "tx10": ("tranexamic", "транексам"),
        "tx_toner": ("tranexamic", "транексам"),
        "tx_plain": ("tranexamic", "транексам"),
        "s4": ("salicylic", "саліцил", "салицил"),
        "ss": ("salicylic", "саліцил", "салицил"),
        "glycolic": ("glycolic", "глікол", "гликол"),
        "lactic": ("lactic", "молочн"),
        "arbutin_n": ("arbutin", "арбутин"),
        "nd": ("matrixyl", "матриксил", "матраксил"),
        "at": ("azelaic", "azlaic", "азела", "азеле", " at "),
        "al": ("arbutin", "арбутин", " licorice ", "лакриц"),
        "es": ("egf", "peptide", "пептид"),
    }
    for family in query_families:
        for marker in markers.get(family, ()):
            folded = normalize_text(marker)
            if not folded:
                continue
            if folded.isascii() and " " not in folded:
                if f" {folded} " in blob or folded in hinted:
                    return True
            elif folded in blob or folded in hinted:
                return True
    return False


def _cdb_conflict(query: str, title: str, url: str = "") -> bool:
    """L1 ≠ L2, AZ15 ≠ 10%, Retinol 2.5 ≠ Bakuchiol, HA ≠ B5."""
    if not _is_cdb(query):
        return False
    query_families = _cdb_families(query)
    if not query_families:
        return False
    title_text = title_match_text(title, url)
    title_families = _cdb_families(title_text)
    if title_families and not _cdb_families_compatible(query_families, title_families):
        return True
    if not title_families and not _cdb_supports(query, title, url, query_families):
        return True
    return False


def _cdb_same_product(query: str, title: str, url: str = "") -> bool:
    if not _is_cdb(query) or _cdb_conflict(query, title, url):
        return False
    query_families = _cdb_families(query)
    title_families = _cdb_families(title_match_text(title, url))
    return bool(query_families) and (
        _cdb_families_compatible(query_families, title_families)
        or _cdb_supports(query, title, url, query_families)
    )


def _cdb_search_aliases(query: str) -> list[str]:
    if not _is_cdb(query):
        return []
    brand = "cos de baha"
    families = _cdb_families(query)
    aliases = []
    mapping = {
        "az15": f"{brand} azelaic acid 15",
        "a5": f"{brand} azelaic acid 5",
        "az10": f"{brand} azelaic acid 10",
        "hb": f"{brand} hydroquinone serum",
        "ab": f"{brand} ab peeling serum",
        "gs": f"{brand} aha bha toner",
        "nt": f"{brand} niacinamide 5 toner",
        "nz20": f"{brand} niacinamide 20 zinc",
        "n10": f"{brand} niacinamide 10 zinc",
        "rs": f"{brand} retinol 2.5 serum",
        "l1": f"{brand} l1 bakuchiol retinol",
        "l2": f"{brand} l2 bakuchiol retinol",
        "l3": f"{brand} l3 bakuchiol retinol",
        "gn": f"{brand} galactomyces serum",
        "cn": f"{brand} caffeine niacinamide",
        "rt": f"{brand} retinol tranexamic",
        "va": f"{brand} vitamin c 15",
        "vm": f"{brand} vitamin c msm",
        "ha": f"{brand} hyaluronic acid serum",
        "b5": f"{brand} hyaluronic vitamin b5",
        "ch": f"{brand} centella hyaluronic",
    }
    for family, alias in mapping.items():
        if family in families:
            aliases.append(alias)
    return aliases


def _is_ag_skin(text: str) -> bool:
    blob = normalize_text(text)
    return "ag skin" in blob or "agskin" in blob.replace(" ", "") or "аг скин" in blob


def _ag_skin_serum_query(query: str) -> bool:
    blob = normalize_text(query)
    if "serum" not in blob and "сироват" not in blob:
        return False
    return ("3 types" in blob or "smart c" in blob) and ("vitamin c" in blob or "smart c" in blob or "витамин" in blob)


def _ag_skin_same_product(query: str, title: str, url: str = "") -> bool:
    """Фід: 3 Types Of Vitamin C Face Serum. Магазин: Smart C Face Serum."""
    if not _ag_skin_serum_query(query):
        return False
    hay = normalize_text(title_match_text(title, url))
    if "smart c" not in hay and "smartc" not in hay.replace(" ", ""):
        return False
    if any(marker in hay for marker in ("cream", "крем", "milk", "молочк", "eye", "очей", "body", "тила")):
        return False
    return "serum" in hay or "сироват" in hay or "сыворот" in hay


def _ag_skin_conflict(query: str, title: str, url: str = "") -> bool:
    if not _is_ag_skin(query) or not _ag_skin_serum_query(query):
        return False
    hay = normalize_text(title_match_text(title, url))
    if "smart c" not in hay and "smartc" not in hay.replace(" ", ""):
        return False
    return any(marker in hay for marker in ("cream", "крем", "milk", "молочк", "eye cream"))


def _moist_cyte_same(query: str, title: str, url: str = "") -> bool:
    """Moist-Cyte Conditioner і магазинне Moist-Cyte Therapy — той самий кондиціонер."""
    q_blob = f" {normalize_text(query)} "
    t_blob = f" {normalize_text(title_match_text(title, url))} "
    if " moist " not in q_blob or " cyte " not in q_blob:
        return False
    if " moist " not in t_blob or " cyte " not in t_blob:
        return False
    if " final " in t_blob and " finish " in t_blob:
        return False
    return (
        " conditioner " in t_blob
        or " therapy " in t_blob
        or " кондицонер " in t_blob
        or " кондиционер " in t_blob
    )


def _rare_paris_glace_same(query: str, title: str, url: str = "") -> bool:
    """Carbone Glace у фіді й Carbone Glacé / Purifying у магазині — одна лінійка."""
    q_blob = normalize_text(query)
    t_blob = normalize_text(title_match_text(title, url))
    if "carbone" not in q_blob or "glace" not in q_blob:
        return False
    if "carbone" not in t_blob or not ({"glace", "glac"} & set(t_blob.split())):
        return False
    if ("creamy" in q_blob) != ("creamy" in t_blob):
        return False
    return kinds_compatible(query, title)


def _ag_skin_search_aliases(query: str) -> list[str]:
    if not _is_ag_skin(query):
        return []
    blob = normalize_text(query)
    aliases = []
    if _ag_skin_serum_query(query):
        aliases.extend(["ag skin smart c face serum", "ag skin smart c serum", "ag skin 3 types vitamin c serum"])
    elif "smart c" in blob and "eye" in blob:
        aliases.append("ag skin smart c eye cream")
    elif "smart c" in blob and ("milk" in blob or "body" in blob):
        aliases.append("ag skin smart c body milk")
    elif "smart c" in blob:
        aliases.append("ag skin smart c face cream")
    return aliases


def _short_sku_conflict(query: str, title: str, url: str = "") -> bool:
    """Luxe / Gold / Baby відрізняють SKU, навіть якщо коротші за звичайне identity-слово."""
    q_blob = f" {normalize_text(query)} "
    t_blob = f" {normalize_text(title_match_text(title, url))} "
    q_hits = {tok for tok in _SHORT_SKU_TOKENS if f" {tok} " in q_blob}
    t_hits = {tok for tok in _SHORT_SKU_TOKENS if f" {tok} " in t_blob}
    if q_hits and t_hits and q_hits.isdisjoint(t_hits):
        return True
    if q_hits and not t_hits:
        return True
    return False


def _without_feed_articles(text: str) -> str:
    """Артикул фіда 104942-2233 — не номер моделі Depot 101 чи Exosome Shot 2000."""
    return re.sub(r"\b\d{5,7}(?:-\d{2,6})?\b", " ", text or "")


def _url_model_text(url: str) -> str:
    """З URL лишаємо номер моделі в назві товару, без id картки, обʼєму і хвоста s-001."""
    if not url:
        return ""
    path = urlparse(_decoded_url(url)).path
    slug = path.rstrip("/").split("/")[-1]
    slug = re.sub(r"\.[a-z0-9]+$", "", slug, flags=re.I)
    slug = re.sub(r"(?<=[A-Za-z])-\d{1,2}$", "", slug)
    if not slug or slug.isdigit():
        return ""
    slug = slug.replace("_", "-")
    slug = re.sub(r"^\d{4,7}-\d{1,2}-", "", slug)
    slug = re.sub(r"^(?:\d{4,7}-)+", "", slug)
    slug = re.sub(r"-s-\d{2,4}$", "", slug, flags=re.I)
    text = re.sub(r"[-_]+", " ", slug)
    text = VOLUME_RE.sub(" ", text)
    text = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:h|g|ml|gr|мг|г)\b", " ", text, flags=re.I)
    return text


def _model_numbers(text: str) -> set:
    raw = _scrub_match_text(_without_feed_articles(text or ""))
    # Вік «4-12 років» і діаметр щетини «d 0,08 мм» знімаємо до нормалізації: дефіс і кома зникають.
    raw = re.sub(r"\b\d{1,2}\s*-\s*\d{1,2}\s*(?:рок\w*|рік|year\w*|лет)\b", " ", raw, flags=re.I)
    raw = re.sub(r"\bd\s*\d+(?:[.,]\d+)?\s*(?:мм|mm)?\b", " ", raw, flags=re.I)
    raw = re.sub(r"\b\d+[.,]\d+\s*(?:мм|mm)\b", " ", raw, flags=re.I)
    # CHX 0.05 — та сама позиція, що CHX 205.
    raw = re.sub(
        r"\bchx\s*0[.,](\d{2})\b",
        lambda match: f" chx 2{match.group(1)} ",
        raw,
        flags=re.I,
    )
    blob = normalize_text(raw)
    # «50 pads» / «60 шт» — кількість у пачці, не номер моделі.
    blob = re.sub(r"\b\d{2,4}\s*(?:pads?|pcs|шт|sachets?)\b", " ", blob)
    found = set()
    for token in blob.split():
        if token.isdigit() and 2 <= len(token) <= 4 and token not in {"spf"}:
            found.add(token)
    return found


def _title_has_latin_name(title: str) -> bool:
    return any(
        len(token) >= 5 and not token.isdigit() and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
        for token in _latin_tokens(title or "", set())
    )


def _model_number_conflict(query: str, title: str, url: str = "") -> bool:
    """Depot 101 і Depot 100 — різні шампуні, навіть у спільній серії."""
    q_nums = _model_numbers(query)
    title_nums = _model_numbers(title)
    t_nums = set(title_nums)
    # Id картки в URL не є моделлю, якщо видима назва вже називає товар.
    if url and (title_nums or not _title_has_latin_name(title)):
        t_nums |= _model_numbers(_url_model_text(url))
    if not q_nums or not t_nums:
        return False
    return q_nums.isdisjoint(t_nums)


def _line_code_conflict(query: str, title: str, url: str = "") -> bool:
    """DSD 3.4.2 і 3.4.5 — різні позиції, навіть якщо обидві «лосьйон для волосся»."""
    q_codes = _line_codes(query)
    t_codes = _line_codes(f"{title} {slug_text(url)}")
    if not q_codes or not t_codes:
        return False
    return q_codes.isdisjoint(t_codes)


_COLOR_TOKENS = {
    "black", "white", "orange", "pink", "red", "blue", "green", "purple", "yellow",
    "lilac", "grey", "gray", "gold", "silver", "neon", "brown", "beige", "nude", "mint",
    "чорн", "біл", "помаранч", "рожев", "червон", "син", "зелен", "фіолет",
    "жовт", "сір", "золот", "срібл", "коричнев", "бежев",     "мятн",
}


def _handle_colors(text: str) -> set:
    """Колір ручки щітки — слова до «щетин», а не колір щетини."""
    blob = normalize_text(text or "")
    # «синьою щетиною» — колір щетини, не ручки.
    blob = re.sub(r"\b\S+\s+(?:щетин\w*|bristles?)\b", " ", blob)
    head = blob
    found = set()
    padded = f" {head} "
    for token in _COLOR_TOKENS:
        token_n = token if token.isascii() else normalize_text(token)
        if token.isascii():
            if f" {token_n} " in padded:
                found.add(token)
        elif f" {token_n}" in padded:
            found.add(token_n[:4])
    if "мятн" in head.replace(" ", "") or " mint " in padded:
        found.add("mint")
    return found


def _color_conflict(query: str, title: str) -> bool:
    def colors(text: str) -> set:
        blob = f" {normalize_text(text)} "
        found = set()
        for token in _COLOR_TOKENS:
            token_n = token if token.isascii() else normalize_text(token)
            if token.isascii():
                if f" {token_n} " in blob:
                    found.add(token)
            elif f" {token_n}" in blob:
                found.add(token_n[:4])
        if "мятн" in blob.replace(" ", ""):
            found.add("mint")
        return found
    q_colors, t_colors = colors(query), colors(title)
    if q_colors and t_colors and q_colors.isdisjoint(t_colors):
        return True
    # Жовта ручка і синя картка — різні щітки, навіть якщо в запиті синя щетина.
    if _brush_like(query) or _brush_like(title):
        q_handle, t_handle = _handle_colors(query), _handle_colors(title)
        if q_handle and t_handle and q_handle.isdisjoint(t_handle):
            return True
    # Sky Blue / Dark Blue / Gray Blue — не той самий відтінок, що просто Blue.
    # «Black is White» містить black із запиту «Curaprox Black»: зайве white в назві лінійки не конфлікт.
    q_phrases, t_phrases = _color_phrases(query), _color_phrases(title)
    return bool(q_phrases and t_phrases and not q_phrases <= t_phrases)


_VARIANT_TOKENS = {
    "clarifying", "activator", "repair", "restore", "volume", "smooth",
    "fortify", "purify", "hydrate", "hydrating", "curl", "curls",
}


def _extra_distinct_tokens(query: str, title: str) -> set:
    drop = _brand_tokens(query)
    q_tokens = set(_latin_tokens(identity_query(query) or query, drop))
    t_tokens = _latin_tokens(title, drop)
    extra = set()
    for token in t_tokens:
        if token.isdigit() or len(token) < 5 or _token_present(token, q_tokens):
            continue
        if token in DESCRIPTOR_TOKENS or token in GENERIC_FORM_TOKENS or token in MARKETING_INSERTS:
            continue
        if _token_present(token, _cyrillic_hint_tokens(query)):
            continue
        if token in {"kunst", "korperpflege", "aroma"}:
            continue
        if token == "therapy" and {"moist", "cyte"} <= q_tokens:
            continue
        if token == "purifying" and {"carbone", "glace"} <= q_tokens:
            continue
        if TOKEN_ALIASES.get(token, set()) & q_tokens:
            continue
        if any(token in TOKEN_ALIASES.get(q, set()) for q in q_tokens):
            continue
        q_blob = normalize_text(query)
        t_blob = normalize_text(title)
        if token in {"beauty", "enhance"} and "enhancer" in q_blob and "enhancer" in t_blob:
            continue
        if _fuzzy_twin(token, q_tokens):
            continue
        if _compound_part_covered(token, set(t_tokens), q_tokens):
            continue
        # Магазин пише Moisture там, де у фіді вже є hydratant / зволожуючий.
        if token == "complex" and ({"abr", "retinol", "alpha"} & q_tokens or "abr" in normalize_text(query)):
            continue
        if token == "moisture" and (
            {"hydratant", "hydrating", "moisturizing", "moisturising", "moisturizer", "moisturiser"} & q_tokens
            or "зволож" in normalize_text(query)
            or "увлажн" in normalize_text(query)
        ):
            continue
        extra.add(token)
    return extra


def _line_token_conflict(query: str, title: str, url: str = "") -> bool:
    """Чи назва конкурента належить іншій лінійці того ж бренду (Essential vs Nutritive)."""
    drop = _brand_tokens(query)
    q_tokens = set(_latin_tokens(identity_query(query) or query, drop))
    t_text = title_match_text(title, url)
    t_tokens = set(_latin_tokens(t_text, drop))
    for tok in q_tokens:
        if tok not in LINE_DISCRIMINATORS:
            continue
        for other in LINE_DISCRIMINATORS[tok]:
            if other in t_tokens and other not in q_tokens:
                return True
    return False


_LINE_CONTENT_SKIP = (
    DESCRIPTOR_TOKENS
    | GENERIC_FORM_TOKENS
    | MARKETING_INSERTS
    | MATCH_STOPWORDS
    | BRAND_NOISE
    | QUERY_STOPWORDS
    | {
        "spf", "set", "kit", "duo", "mini", "refill", "homme", "ritual", "rituals",
        "the", "and", "with", "for", "from", "acid", "acids", "oil", "free",
        "invisible", "healthy", "solutions", "alpha", "melting", "peeling",
        "kunst", "korperpflege", "naturcosmetic",
    }
)
# Лінійки на кшталт Hydrating ≠ Curl лишаються в порівнянні, навіть якщо слово ще й опис.
_LINE_CONTENT_KEEP = {"booster", "dual", "hydrating", "curl", "curls", "protective"}
# Магазин часто опускає назву колекції, лишаючи ту саму позицію: Style Glossing Spray → Glossing Spray.
_OPTIONAL_LINE_TOKENS = frozenset({"style", "sunforgettable", "total", "vegan", "soin", "actif", "synergy"})


def _line_content_tokens(text: str, drop: set) -> set:
    found = set()
    for token in _latin_tokens(text, drop):
        if token.isdigit() or len(token) < 3:
            continue
        if token in _LINE_CONTENT_SKIP and token not in _LINE_CONTENT_KEEP:
            continue
        found.add(token)
    for hint in _cyrillic_hint_tokens(text):
        if isinstance(hint, tuple):
            found.update(item for item in hint if item not in _LINE_CONTENT_SKIP and len(item) >= 3)
        elif hint not in _LINE_CONTENT_SKIP and len(hint) >= 3:
            found.add(hint)
    return found


def _concat_covers(token: str, title_tokens: set, query_tokens: set) -> bool:
    """Clean у запиті покривається злитим Cleanformance, якщо друга частина теж є в запиті."""
    if len(token) < 3:
        return False
    for cand in title_tokens:
        if len(cand) < 6:
            continue
        if cand.startswith(token) and cand[len(token):] in query_tokens:
            return True
        if cand.endswith(token) and cand[:-len(token)] in query_tokens:
            return True
    return False


# Curaprox Be You: магазин часто пише смак або Rising Star замість кольору тюбика.
_BE_YOU_FLAVOR_MARKERS = {
    "yellow": (("грейпфрут", "grapefruit"), ("бергамот", "bergamot")),
    "blue": (("лохин", "blueberry", "blackberry"), ("лакриц", "licorice", "liquorice")),
    "green": (("яблук", "яблок", "apple"), ("алое", "алоэ", "aloe")),
    "orange": (("персик", "peach"), ("абрикос", "apricot")),
    "pink": (("кавун", "арбуз", "watermelon"),),
    "purple": (("джин", "gin"), ("тонік", "тоник", "tonic")),
}


def _flavor_groups_present(text: str, groups: tuple) -> bool:
    blob = normalize_text(text or "")
    return all(any(normalize_text(marker) in blob for marker in group) for group in groups)


def _be_you_flavor_covers(query: str, title: str, token: str) -> bool:
    """Колір Be You покривається смаком, а Rising Star — це та сама жовта паста."""
    q_blob = normalize_text(query or "")
    if "be you" not in q_blob and "beyou" not in q_blob:
        return False
    if token in {"rising", "star"}:
        flavor = _BE_YOU_FLAVOR_MARKERS["yellow"]
        return _flavor_groups_present(query, flavor) and _flavor_groups_present(title, flavor)
    groups = _BE_YOU_FLAVOR_MARKERS.get(token)
    if not groups:
        return False
    return _flavor_groups_present(query, groups) and _flavor_groups_present(title, groups)


def _be_you_colors_in(text: str) -> set:
    blob = normalize_text(text or "")
    found = set()
    for color, groups in _BE_YOU_FLAVOR_MARKERS.items():
        if re.search(rf"\b{color}\b", blob) or _flavor_groups_present(text, groups):
            found.add(color)
    return found


def _be_you_variant_conflict(query: str, title: str, url: str = "") -> bool:
    """Be You Green ≠ gin-tonic і ≠ загальна «відбілююча паста» без смаку."""
    q_blob = normalize_text(query or "")
    if "be you" not in q_blob and "beyou" not in q_blob:
        return False
    query_colors = _be_you_colors_in(query)
    if not query_colors:
        return False
    card = f"{title or ''} {url or ''}"
    card_colors = _be_you_colors_in(card)
    if card_colors and query_colors.isdisjoint(card_colors):
        return True
    if card_colors & query_colors:
        return False
    return True


def _token_present(token: str, pool: set) -> bool:
    if token in pool or _fuzzy_twin(token, pool):
        return True
    # Holy Land ABR Complex — скорочення Alpha-Beta & Retinol.
    if token in {"alpha", "beta", "retinol"} and "abr" in pool:
        return True
    if token == "abr" and {"beta", "retinol"} <= pool:
        return True
    if token.endswith("s") and token[:-1] in pool:
        return True
    if f"{token}s" in pool:
        return True
    if TOKEN_ALIASES.get(token, set()) & pool:
        return True
    if any(token in TOKEN_ALIASES.get(other, set()) for other in pool):
        return True
    compact = {item.replace("-", "") for item in pool}
    if token.replace("-", "") in compact:
        return True
    if token == "oilfree" and ({"oil", "free", "oilfree"} & pool or "free" in pool):
        return True
    # oilfree ↔ oil + free; Cleanformance ↔ Clean + Formance
    parts = list(pool)
    for i, left in enumerate(parts):
        for right in parts[i + 1:]:
            if left + right == token or right + left == token:
                return True
    compact_token = token.replace("-", "")
    for item in compact:
        if len(item) < 6 or item == compact_token:
            continue
        if item.startswith(compact_token) and item[len(compact_token):] in compact:
            return True
        if item.endswith(compact_token) and item[:-len(compact_token)] in compact:
            return True
    # Короткий друкарський зсув у картці: Use → Usu. day/dry не збігаються, бо різний початок.
    if len(compact_token) == 3 and compact_token.isalpha():
        for item in compact:
            if len(item) == 3 and item.isalpha() and item[:2] == compact_token[:2] and item != compact_token:
                if sum(a != b for a, b in zip(item, compact_token)) == 1:
                    return True
    return False


def _expand_concat_tokens(tokens: set, other: Optional[set] = None) -> set:
    """Cleanformance і Clean Formance — та сама лінійка, різний пробіл."""
    expanded = set(tokens)
    pool = {token.replace("-", "") for token in set(tokens) | set(other or ())}
    items = [token.replace("-", "") for token in tokens if len(token) >= 6]
    shorts = [token for token in pool if 3 <= len(token) <= 12]
    for item in items:
        for left in shorts:
            if item.startswith(left) and len(item) - len(left) >= 3:
                right = item[len(left):]
                if right in pool:
                    expanded.add(left)
                    expanded.add(right)
    return expanded


def _sibling_line_conflict(query: str, title: str, url: str = "") -> bool:
    """Hammam ≠ Ayurveda, Ultimate ≠ Wet, Ferulac ≠ Mediderma — навіть у спільній формі.

    Конфлікт лише коли в запиті бракує свого слова лінійки і картка ставить інше.
    Зайве маркетингове слово при повному збігу назви не відкидає той самий SKU.
    """
    if (
        _moist_cyte_same(query, title, url)
        or _ag_skin_same_product(query, title, url)
        or _cdb_same_product(query, title, url)
        or _rare_paris_glace_same(query, title, url)
    ):
        return False
    drop = _brand_tokens(query)
    query_tokens = _line_content_tokens(identity_query(query) or query, drop)
    # Кирилиця фіда підтверджує склад у картці, але не вимагає цього слова в англійській назві.
    query_hints = {
        hint for hint in _cyrillic_hint_tokens(query)
        if hint not in _LINE_CONTENT_SKIP and len(hint) >= 3
    }
    # Для «іншої лінійки» дивимось видиму назву. Трансліт зі slug (dlya, gub, stik)
    # не є іншим SKU, але slug лишається для покриття назви запиту.
    title_tokens = _line_content_tokens(title or "", drop)
    covered = _line_content_tokens(title_match_text(title, url), drop)
    latin_title = {
        token for token in _latin_tokens(title or "", drop)
        if not token.isdigit() and len(token) >= 3 and token not in _LINE_CONTENT_SKIP
    }
    if not latin_title:
        return False
    if not query_tokens or not covered:
        return False
    raw_query = set(_latin_tokens(identity_query(query) or query, drop))
    raw_title = set(_latin_tokens(title or "", drop))
    query_tokens = _expand_concat_tokens(query_tokens, covered)
    covered = _expand_concat_tokens(covered, query_tokens)
    title_tokens = _expand_concat_tokens(title_tokens, query_tokens)
    # Hair pack ↔ Hairpack: hair відкинуте як форма, але злите слово лишається тією ж позицією.
    title_pool = title_tokens | raw_title
    query_pool = query_tokens | raw_query | query_hints
    slug_pool = set(_latin_tokens(slug_match_text(url), drop)) if url else set()
    query_durations = {token for token in query_tokens if re.fullmatch(r"\d{1,2}h", token)}
    title_durations = {token for token in title_tokens if re.fullmatch(r"\d{1,2}h", token)}
    duration_conflict = bool(query_durations and title_durations and query_durations != title_durations)
    # Слово запиту, яке є лише в slug, не скасовує іншу лінійку у видимій назві.
    # Якщо видима назва не називає чужу лінійку, slug може підтвердити пропущене слово (Cover у URL).
    visible_foreign = {
        token for token in title_tokens
        if (len(token) >= 4 or token in {"red", "tan"})
        and token not in DESCRIPTOR_TOKENS
        and token not in GENERIC_FORM_TOKENS
        and token not in {"sun", "spf"}
        and not _token_present(token, query_pool)
        and not _be_you_flavor_covers(query, title, token)
    }
    query_only = {
        token for token in query_tokens
        if token not in _OPTIONAL_LINE_TOKENS
        and not (re.fullmatch(r"\d{1,2}h", token) and not duration_conflict)
        and not _token_present(token, title_pool)
        and not _be_you_flavor_covers(query, title, token)
        and not (slug_pool and not visible_foreign and _token_present(token, slug_pool))
    }
    title_only = {
        token for token in title_tokens
        if (
            not (re.fullmatch(r"\d{1,2}h", token) and not duration_conflict)
            and not _token_present(token, query_pool)
            and not _be_you_flavor_covers(query, title, token)
            and token not in _SHADE_TOKENS
            and token not in {"refill", "refil", "refillable"}
        )
    }
    # Магазин обрізав назву: «Abril et Natu...» — видимий початок свій, хвіст не інша лінійка.
    if re.search(r"(?:\.\.\.|…)\s*$", title or ""):
        brand_pool = set(drop) | query_pool
        visible_foreign = {
            token for token in title_only
            if not any(item.startswith(token) and len(token) >= 3 for item in brand_pool)
        }
        if not visible_foreign:
            return False
    if query_only and title_only and _paraphrase_same_sku(query, title, url, query_tokens, title_tokens):
        return False
    if query_only and title_only and _renamed_same_sku(query, title, url):
        return False
    return bool(query_only and title_only)


_CATEGORY_LINE_TOKENS = {
    "protect", "protection", "protective", "sunblock", "sunscreen", "sun", "matt",
    "spf", "cream", "serum", "lotion", "shampoo", "mask", "fluid", "hair", "scalp",
    "skin", "face", "facial", "care", "plus", "anti",
}


def _paraphrase_same_sku_now(query: str, title: str, url: str = "") -> bool:
    drop = _brand_tokens(query)
    query_tokens = _line_content_tokens(identity_query(query) or query, drop)
    title_tokens = _line_content_tokens(title or "", drop)
    return _paraphrase_same_sku(query, title, url, query_tokens, title_tokens)


def _soft_rename_token(token: str) -> bool:
    return token in _SHADE_TOKENS or (len(token) >= 6 and token.endswith("ing"))


def _hair_loss_claim(text: str) -> bool:
    blob = normalize_text(text or "")
    return any(marker in blob for marker in ("випадан", "выпаден", "hair loss", "hairloss", "проти випад", "від випад"))


def _paraphrase_same_sku(query: str, title: str, url: str, query_tokens: set, title_tokens: set) -> bool:
    """Магазин переклав ту саму позицію іншими словами, але лишив унікальну назву й укр. опис.

    Fepean Prevention ≠ Vitamin Lotion: спільних унікальних слів має бути щонайменше два.
    Eclipse ≠ Extreme Protect: чужа назва лінійки не стає перекладом.
    """
    if not _specific_cyrillic_confirmed(query, title):
        return False
    q_kinds, t_kinds = product_kinds(query), product_kinds(title)
    if q_kinds and t_kinds and not (q_kinds & t_kinds):
        return False
    if not kinds_compatible(identity_query(query) + " " + query, title):
        return False
    query_spf, title_spf = extract_specs(query)["spf"], extract_specs(title)["spf"]
    if query_spf is not None and title_spf is not None and query_spf != title_spf:
        return False
    if not strengths_compatible(query, title, url):
        return False
    shared = {
        token for token in (query_tokens & title_tokens)
        if len(token) >= 5
        and token not in _CATEGORY_LINE_TOKENS
        and token not in DESCRIPTOR_TOKENS
        and token not in GENERIC_FORM_TOKENS
        and token not in _SHADE_TOKENS
        and not token.isdigit()
    }
    if len(shared) < 2:
        return False
    drop = _brand_tokens(query)
    present = set(_latin_tokens(title_match_text(title, url), drop))
    collection_rename = {"essential", "light"} <= shared and "тонк" in normalize_text(query) and "тонк" in normalize_text(title)
    missing_identity = []
    for token in _identity_tokens(query):
        if _token_present(token, present) or _soft_rename_token(token):
            continue
        if collection_rename and token in {"cells", "stem"}:
            continue
        missing_identity.append(token)
    if missing_identity:
        return False
    hair_loss = _hair_loss_claim(query) and _hair_loss_claim(title)
    query_pool = set(_latin_tokens(identity_query(query) or query, drop)) | _cyrillic_hint_tokens(query)
    for token in title_tokens:
        if len(token) < 5 or _token_present(token, query_pool) or _soft_rename_token(token):
            continue
        if hair_loss and token in {"loss", "growth", "grow", "hairloss"}:
            continue
        if collection_rename and token in {"fine", "ends", "hair"}:
            continue
        # Магазин назвав ту саму сироватку Wrinkles Control, лишивши Face & Neck.
        raw_query = set(_latin_tokens(query, drop))
        raw_title = set(_latin_tokens(title, drop))
        if token in {"wrinkle", "wrinkles"} and "lift" in raw_query and {"face", "neck"} <= raw_query and {"face", "neck"} <= raw_title:
            continue
        return False
    query_strength = strength_keys(query)
    title_strength = strength_keys(title_match_text(title, url) if url else title)
    if query_strength and not (query_strength & title_strength):
        return False
    return True


_SHADE_TOKENS = {
    "ivory", "beige", "sand", "bisque", "porcelain", "alabaster", "ochre", "caramel",
    "honey", "almond",     "tan", "espresso", "mocha", "nude", "sable", "linen", "buff",
    "porcelain", "sunlight", "berry", "cherry", "coral", "peach", "rose", "bronze",
}


def _shade_tokens(text: str) -> set:
    blob = f" {normalize_text(text)} "
    return {token for token in _SHADE_TOKENS if f" {token} " in blob}


_COLOR_MODIFIERS = ("sky", "dark", "light", "gray", "grey", "deep", "pale")
_CYR_LOOKALIKE = str.maketrans({
    "а": "a", "в": "b", "с": "c", "е": "e", "і": "i", "ї": "i",
    "А": "a", "В": "b", "С": "c", "Е": "e",
})


def _color_phrases(text: str) -> set:
    blob = f" {normalize_text(text)} "
    found = set()
    colors = [token for token in _COLOR_TOKENS if token.isascii()]
    for color in colors:
        if f" {color} " not in blob:
            continue
        mods = tuple(mod for mod in _COLOR_MODIFIERS if f" {mod} {color} " in blob or f" {color} {mod} " in blob)
        if mods:
            found.add(f"{mods[0]} {color}")
        else:
            found.add(color)
    return found


def _curl_codes(text: str) -> set:
    blob = normalize_text(text or "").translate(_CYR_LOOKALIKE)
    found = set()
    # normalize_text уже замінює дефіс на пробіл: «4A-4C» → «4a 4c».
    for match in re.finditer(r"\b([1-4])\s*([abc])\s+([1-4])\s*([abc])\b", blob):
        found.add("".join(match.groups()))
    return found


def _curl_conflict(query: str, title: str, url: str = "") -> bool:
    """Leave-In Coily 4A-4C і 3A-4C — різні типи кучеря."""
    query_codes = _curl_codes(query)
    title_codes = _curl_codes(f"{title} {slug_text(url)}")
    return bool(query_codes and title_codes and query_codes.isdisjoint(title_codes))


def _all_in_one_mark(text: str) -> bool:
    blob = f" {normalize_text(text)} "
    return bool(re.search(r"all in one|10\s*(?:в|in)\s*1|10in1|10в1", blob))


def _all_in_one_conflict(query: str, title: str, url: str = "") -> bool:
    """All in One / 10 в 1 — окрема позиція, не будь-який засіб тієї ж лінійки."""
    if not _all_in_one_mark(query):
        return False
    return not _all_in_one_mark(f"{title} {slug_text(url)}")


def _shade_conflict(query: str, title: str, url: str = "") -> bool:
    """Light Ivory і Light Beige — різні відтінки, навіть якщо назва пудри збіглась."""
    query_shades = _shade_tokens(query)
    title_shades = _shade_tokens(f"{title} {slug_text(url)}")
    if query_shades and title_shades and query_shades.isdisjoint(title_shades):
        return True
    q_blob = f" {normalize_text(query)} "
    t_blob = f" {normalize_text(title)} {normalize_text(slug_text(url))} "
    # «Natural Bronze Golden Tan» — одна назва. Конфлікт лише коли tan і natural стоять на різних боках.
    q_tan, q_nat = " tan " in q_blob, " natural " in q_blob
    t_tan, t_nat = " tan " in t_blob, " natural " in t_blob
    if (q_tan and not q_nat and t_nat and not t_tan) or (q_nat and not q_tan and t_tan and not t_nat):
        return True
    return False


def _zone_flags(text: str) -> set:
    blob = f" {normalize_text(text)} "
    flags = set()
    if re.search(r"\b(face|facial)\b| облич| лиц", blob):
        flags.add("face")
    if re.search(r"\bbody\b| тила| тела| тило| тело", blob):
        flags.add("body")
    return flags


def _zone_conflict(query: str, title: str, url: str = "") -> bool:
    """Крем для тіла і крем для обличчя — різні зони, навіть у спільній SPF-лінійці."""
    query_zones = _zone_flags(query)
    title_zones = _zone_flags(f"{title} {slug_text(url)}")
    if "body" in query_zones and "face" not in query_zones and "face" in title_zones and "body" not in title_zones:
        return True
    if "face" in query_zones and "body" not in query_zones and "body" in title_zones and "face" not in title_zones:
        return True
    return False


def _naked_variant_conflict(query: str, title: str, url: str = "") -> bool:
    """Naked / без аромату — інша версія того ж бальзаму, якщо цього немає в запиті."""
    q_blob = f" {normalize_text(query)} "
    t_blob = f" {normalize_text(title)} {normalize_text(slug_text(url))} "
    markers = (" naked ", " unscented ", " fragrance free ", " без аромату ", " без запаха ")
    q_hit = any(marker in q_blob for marker in markers)
    t_hit = any(marker in t_blob for marker in markers)
    return q_hit != t_hit


def _query_has_mini(text: str) -> bool:
    blob = f" {normalize_text(text)} "
    return any(marker in blob for marker in (" mini ", " mini", " міні ", " мини ", " travel ", " пробник "))


def _brush_like(text: str) -> bool:
    blob = f" {normalize_text(text)} "
    return any(marker in blob for marker in ("brush", "гребин", "расчес", "щитк"))


def _packaging_conflict(query: str, title: str, product: Optional[dict] = None) -> bool:
    """Міні/рефіл — інший SKU, навіть якщо назва лінійки збіглась."""
    title_pack = parse_packaging(title) or parse_packaging((product or {}).get("packaging") or "")
    query_pack = parse_packaging(query)
    if title_pack == "Refill" and query_pack != "Refill":
        return True
    if query_pack == "Refill" and title_pack and title_pack != "Refill":
        return True
    title_mini = _query_has_mini(title) or _query_has_mini((product or {}).get("title") or "")
    # «Міні-гребінець» — розмір щітки, а не пробник: магазин часто пише лише Folding Brush.
    if _query_has_mini(query) and not title_mini and not _brush_like(query):
        # Travel-набір і Discovery Kit — та сама міні-фасовка, магазин лише інакше назвав набір.
        query_set = bool(re.search(r"\b(kit|set)\b|набир|набор", normalize_text(query)))
        title_set = bool(re.search(r"\b(kit|set)\b|набир|набор", normalize_text(title)))
        if not (query_set and title_set):
            return True
    if title_mini and not _query_has_mini(query) and "set" not in extra_modifiers(query, title):
        # Мініатюра без позначки в запиті — інша фасовка, не повний розмір.
        vols = extract_volumes(title)
        if not vols or (vols and vols[0][0] <= 30):
            return True
    return False


def _latin_required_missing(query: str, missing: set) -> set:
    """Кириличне «для волосся» у фіді не робить англійську картку іншим товаром."""
    latin_blob = f" {' '.join(_latin_tokens(query, set()))} "
    latin_groups = _group_hits(latin_blob, set(latin_blob.split()))
    if SPF_RE.search(query or "") or SPF_FACTOR_RE.search(query or ""):
        latin_groups.add("sun")
    keep = set()
    for group in missing:
        if group in latin_groups or group in {"eye", "sun", "set", "sample", "lip", "tint", "duo"}:
            keep.add(group)
    return keep


def _soft_covered_extras(query: str, title: str, extras: set) -> set:
    """Дописки магазину, які не змінюють SKU, якщо унікальна назва вже збіглась."""
    keep = set(extras)
    qn = normalize_text(query)
    tn = normalize_text(title)
    # «For Men» у тій самій назві — та сама позиція; окрема чоловіча лінійка лишає інші слова.
    if "men" in keep and not any(marker in qn for marker in ("women", "woman", "жиноч", "женск")):
        other = keep - {"men", "hair"}
        if not other and not _extra_distinct_tokens(query, title):
            keep.discard("men")
    if "patch" in keep and any(marker in qn for marker in ("mask", "masks", "patch", "патч")):
        keep.discard("patch")
    if "neck" in keep and ("облич" in tn or "face" in tn or "facial" in tn):
        keep.discard("neck")
    if "hair" in keep and not product_kinds(query):
        keep.discard("hair")
    if "spray" in keep and not (product_kinds(query) - {"spray", "mist"}):
        keep.discard("spray")
    if "hair" in keep and re.search(r"\b(shampoo|conditioner|hair|scalp|волос)", normalize_text(query)):
        keep.discard("hair")
    return keep


_PACK_KIT_RE = re.compile(r"\bkit\b", flags=re.IGNORECASE)


def _kit_sku_conflict(query: str, title: str, url: str = "") -> bool:
    """Firm Favourites і Firm Favourites Kit — різні набори."""
    if _renamed_same_sku(query, title, url):
        return False
    q_kit = bool(_PACK_KIT_RE.search(normalize_text(query)))
    t_kit = bool(_PACK_KIT_RE.search(normalize_text(f"{title} {url}")))
    if q_kit == t_kit:
        return False
    # Travel-size Discovery Set і Discovery Kit — той самий міні-набір.
    q_pack = bool(re.search(r"\b(kit|set)\b|набир|набор", normalize_text(query)))
    t_pack = bool(re.search(r"\b(kit|set)\b|набир|набор", normalize_text(f"{title} {url}")))
    if q_pack and t_pack and (_query_has_mini(query) or _query_has_mini(title)):
        return False
    return True


def _soften_pack_modifiers(
    q_blob: str,
    t_blob: str,
    q_groups: set,
    t_groups: set,
    groups: set,
    *,
    missing: bool,
) -> set:
    """Дует / набір / duo — та сама фасовка. Kit лишається окремим SKU, якщо його немає в запиті."""
    pack = {"set", "duo"}
    if not (groups & pack):
        return groups
    q_kit = bool(_PACK_KIT_RE.search(q_blob))
    t_kit = bool(_PACK_KIT_RE.search(t_blob))
    q_pack = bool(q_groups & pack) or (" дует" in q_blob) or (" дуо" in q_blob)
    t_pack = bool(t_groups & pack) or (" дует" in t_blob) or (" дуо" in t_blob)
    softened = set(groups)
    if missing:
        # Kit у запиті без kit у назві — інший SKU. Набір↔дует на картці можна опустити
        # лише якщо картка теж позначена як набір/дует.
        if q_kit and not t_kit:
            return softened
        if q_pack and t_pack:
            softened -= pack
        return softened
    # Зайвий «набір» на картці дуету не робить інший SKU; kit без kit у запиті — робить.
    if t_kit and not q_kit:
        return softened
    if q_pack:
        softened -= pack
    return softened


def extra_modifiers(query: str, *texts: str) -> set:
    """Групи ознак, які є в назві конкурента, але відсутні в запиті."""
    title = " ".join(texts)
    q_blob = f" {normalize_text(_with_compound_parts(query, title))} "
    t_blob = f" {normalize_text(_with_compound_parts(title, query))} "
    q_groups = _group_hits(q_blob, set(q_blob.split()))
    t_groups = _group_hits(t_blob, set(t_blob.split()))
    if SPF_FACTOR_RE.search(query or "") or SPF_RE.search(query or ""):
        q_groups.add("sun")
    extras = t_groups - q_groups
    extras = _soften_pack_modifiers(q_blob, t_blob, q_groups, t_groups, extras, missing=False)
    # «для обличчя і тіла» — універсальний засіб, а не окремий товар для тіла.
    if "body" in extras and re.search(r"\b(face|facial)\b| облич| лиц", t_blob):
        extras.discard("body")
    # «Solar Dew» у запиті — лінійка SPF; укр. «сонцезахисн» у картці не інший SKU.
    if "sun" in extras:
        q_blob = normalize_text(query)
        # Магазин часто дописує SPF до тієї самої позиції. Якщо у фіді SPF немає,
        # це не інший товар: Even Up без SPF у назві лишається Even Up.
        title_sun_product = bool(re.search(
            r"sunscreen|sun screen|сонцезахис|солнцезащит|\bsun\b",
            t_blob,
        ))
        if (
            not title_sun_product
            and not extract_specs(query)["spf"]
            and "сонц" not in q_blob
            and not re.search(r"\b(spf|sun|solar|sunscreen)\b", q_blob)
        ):
            extras.discard("sun")
        elif "spf" in q_blob or "сонц" in q_blob or re.search(r"\b(sun|solar|repaskin)\b", q_blob):
            extras.discard("sun")
    return extras


def missing_modifiers(query: str, *texts: str) -> set:
    """Групи ознак із запиту, яких немає в назві конкурента (запит «Eye», а в картці — ні)."""
    title = " ".join(texts)
    q_blob = f" {normalize_text(_with_compound_parts(query, title))} "
    t_blob = f" {normalize_text(_with_compound_parts(title, query))} "
    q_groups = _group_hits(q_blob, set(q_blob.split()))
    t_groups = _group_hits(t_blob, set(t_blob.split()))
    missing = (q_groups - t_groups) & REQUIRED_MODIFIER_GROUPS
    missing = _soften_pack_modifiers(q_blob, t_blob, q_groups, t_groups, missing, missing=True)
    # Шампунь уже означає догляд за волоссям: «Scalp … Shampoo» ≠ інша зона, якщо в картці просто Shampoo.
    if "hair" in missing and re.search(r"\b(shampoo|шампун|conditioner|кондицонер|кондиционер)", q_blob):
        missing.discard("hair")
    # Паста для укладки: магазин пише «паста», без слова hair.
    if "hair" in missing and re.search(r"\b(paste|паста)\b", q_blob) and re.search(r"\b(paste|паста)\b", t_blob):
        missing.discard("hair")
    if "shampoo" in missing and re.search(r"\bwash\b", t_blob) and re.search(r"\b(hair|волос|scalp)", t_blob):
        missing.discard("shampoo")
    if "tint" in missing and re.search(r"\bmake ?up\b|тональн|\bfoundation\b", t_blob):
        missing.discard("tint")
    # Collection / regimen у назві — той самий набір, навіть якщо магазин не пише «набір».
    if "set" in missing and re.search(r"\b(collection|regimen|kit)\b", t_blob):
        missing.discard("set")
    # iS Clinical продає Clinical Facial як спа-набір; магазин часто пише лише «спа-догляд».
    if "set" in missing and re.search(r"спа[\s-]*догляд|spa[\s-]*care", q_blob) and re.search(r"спа[\s-]*догляд|spa[\s-]*care", t_blob):
        missing.discard("set")
    # Міні-гребінець у фіді — компактна щітка, магазин не зобовʼязаний писати «міні».
    if "sample" in missing and _brush_like(query):
        missing.discard("sample")
    # «Набір міні-засобів» і картка того ж набору без слова «міні» — та сама фасовка.
    if "sample" in missing and re.search(r"\b(kit|set)\b|набир|набор", q_blob) and re.search(r"\b(kit|set)\b|набир|набор", t_blob):
        missing.discard("sample")
    # Пачка тканинних масок «30 шт» — той самий набір, навіть без слова set.
    if "set" in missing and re.search(r"\b(?:[2-9]|\d{2,})\s*(?:шт|pcs|sachets)\b", t_blob):
        missing.discard("set")
    # Повна латинська назва ритуалу вже є в картці; «набір» лишився лише в українському описі.
    if "set" in missing and re.search(r"\b(routine|trio|step)\b", q_blob) and re.search(r"\b(routine|trio|step)\b", t_blob):
        missing.discard("set")
    # «Набір для пілінгу» в укр. описі — тип засобу, не мультипак, якщо в англ. назві немає set/kit.
    if "set" in missing and "peel" in product_kinds(query):
        latin = f" {normalize_text(latin_product_name(query))} "
        if not re.search(r"\b(set|kit)\b", latin) and re.search(r"набир для пилинг|набор для пилинг", q_blob):
            missing.discard("set")
    return missing


_KIND_FALSE_FRIENDS = re.compile(
    r"\bcreamy\b|\bcreamier\b|кремов\w*|кремоподоб\w*|кремоподіб\w*",
    flags=re.IGNORECASE,
)


def product_kinds(text: str) -> set:
    # «Світло-кремовий» і «Creamy» — колір або текстура, не форма «крем».
    blob = f" {_KIND_FALSE_FRIENDS.sub(' ', normalize_text(text))} "
    found = set()
    for kind, tokens in KIND_TOKENS.items():
        if any(normalize_text(token) in blob for token in tokens):
            found.add(kind)
    # «Очищаюча маска» — маска, а не окремий гель для вмивання.
    if "mask" in found and "cleanser" in found:
        found.discard("cleanser")
    return found


def _supplement_signal(text: str) -> bool:
    blob = f" {normalize_text(text)} "
    if product_kinds(text) & _ORAL_KINDS:
        return True
    for token in MODIFIER_GROUPS["supplement"]:
        needle = normalize_text(token)
        if not needle:
            continue
        if " " in needle:
            if needle in blob:
                return True
        elif needle in set(blob.split()):
            return True
    return False


def _harmonize_cream_serum_kinds(q_kinds: set, t_kinds: set) -> tuple[set, set]:
    """«Крем-сироватка» у фіді — та сама форма, що «сироватка» або «крем» у магазині."""
    hybrid = {"cream", "serum"}
    q_kinds, t_kinds = set(q_kinds), set(t_kinds)
    if hybrid <= q_kinds and (t_kinds & hybrid):
        t_kinds |= hybrid
    if hybrid <= t_kinds and (q_kinds & hybrid):
        q_kinds |= hybrid
    return q_kinds, t_kinds


def _shower_oil_kinds(text: str, kinds: set) -> set:
    """Гель-олія для душу і олія для душу — той самий засіб, не гель і не крем."""
    kinds = set(kinds)
    blob = normalize_text(text)
    shower = any(marker in blob for marker in ("душ", "shower", "douche"))
    gel_oil = "гельол" in blob.replace(" ", "").replace("-", "") or "gel oil" in blob or "huile de douche" in blob
    if "oil" in kinds and (shower or gel_oil) and "gel" in kinds:
        kinds.discard("gel")
    return kinds


_ACCESSORY_RE = re.compile(
    r"\b(?:case|cover|pouch)\b|чохол|чехол|футляр",
    flags=re.IGNORECASE,
)


def _accessory_conflict(query: str, title: str) -> bool:
    """Чохол або кейс — окрема позиція, навіть якщо в назві є модель пристрою."""
    return bool(_ACCESSORY_RE.search(query or "")) != bool(_ACCESSORY_RE.search(title or ""))


def kinds_compatible(query: str, title: str) -> bool:
    q_kinds, t_kinds = product_kinds(query), product_kinds(title)
    q_oral = bool(q_kinds & _ORAL_KINDS) or _supplement_signal(query)
    t_oral = bool(t_kinds & _ORAL_KINDS) or _supplement_signal(title)
    q_topical = bool(q_kinds & _TOPICAL_KINDS)
    t_topical = bool(t_kinds & _TOPICAL_KINDS)
    # Добавка / капсули ≠ лосьйон / крем / шампунь тієї ж лінійки.
    if q_oral and t_topical and not t_oral:
        return False
    if t_oral and q_topical and not q_oral:
        return False
    if not q_kinds or not t_kinds:
        return True
    q_kinds, t_kinds = _harmonize_cream_serum_kinds(q_kinds, t_kinds)
    q_kinds = _shower_oil_kinds(query, q_kinds)
    t_kinds = _shower_oil_kinds(title, t_kinds)
    for left, right in KIND_CONFLICTS:
        if q_kinds & left and t_kinds & right and not (t_kinds & left):
            return False
        # Конфлікт симетричний: крем для очей ≠ гідрогелева маска тієї ж лінійки.
        if t_kinds & left and q_kinds & right and not (q_kinds & left) and not (q_kinds & t_kinds):
            return False
    return True


def _single_mask_fill(query: str, title: str, q_vol, t_vol) -> bool:
    """Одна тканинна маска у фіді часто «1 шт», а магазин пише обʼєм саше."""
    if not q_vol or not t_vol:
        return False
    units = {q_vol[1], t_vol[1]}
    if "pcs" not in units or not (units & {"ml", "g"}):
        return False
    pcs = q_vol if q_vol[1] == "pcs" else t_vol
    if pcs[0] != 1:
        return False
    return "mask" in product_kinds(query) and "mask" in product_kinds(title)


def volume_units_compatible(query: str, title: str, product: Optional[dict] = None) -> bool:
    """шт/капсули не змішуємо з мл/г у назві конкурента."""
    q_vols = extract_volumes(query)
    t_vols = extract_volumes(title)
    if product:
        for key in ("volume", "volume_raw"):
            raw = product.get(key)
            if isinstance(raw, tuple) and len(raw) == 2:
                t_vols = t_vols or [raw]
            elif isinstance(raw, str) and raw.strip():
                t_vols = t_vols or extract_volumes(raw)
    if not q_vols or not t_vols:
        return True
    if q_vols[0][1] == t_vols[0][1]:
        return True
    if _single_mask_fill(query, title, q_vols[0], t_vols[0]):
        return True
    return _same_fill(q_vols[0], t_vols[0])


def brand_matches(query: str, title: str, url: str = "") -> bool:
    brand = extract_brand(query)
    if not brand:
        return True
    haystack = f"{normalize_text(title)} {normalize_text(slug_text(url))}"
    compact = haystack.replace(" ", "")
    for alias in BRAND_ALIASES.get(brand, [brand]):
        alias_n = normalize_text(alias)
        if alias_n and (alias_n in haystack or alias_n.replace(" ", "") in compact):
            return True
    return brand in haystack or brand.replace(" ", "") in compact


def parse_packaging(text: str) -> Optional[str]:
    match = PACKAGING_RE.search(text or "")
    if not match:
        return None
    token = match.group(1).lower()
    if token.startswith(("refill", "рефіл", "рефил", "змін", "смен")):
        return "Refill"
    if token.startswith(("normal", "стандарт", "звичай")):
        return "стандарт"
    return match.group(1)


def core_title_key(title: str) -> str:
    text = VOLUME_RE.sub(" ", title or "")
    tokens = [
        token for token in normalize_text(text).split()
        if token not in PACKAGING_STOPWORDS and len(token) >= 2
    ]
    return " ".join(tokens)


def valid_price(value) -> Optional[float]:
    price = parse_price(value) if not isinstance(value, (int, float)) else float(value)
    if price is None or price < MIN_PRICE:
        return None
    return price


def option_label(option: dict) -> str:
    parts = [option.get("volume"), option.get("packaging"), option.get("label")]
    seen, clean = set(), []
    for part in parts:
        text = re.sub(r"\s+", " ", str(part or "")).strip(" ·")
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        clean.append(text)
    return " · ".join(clean[:3]) or "варіант"


ARTICLE_CODE_RE = re.compile(r"\b\d{4,7}(?:-\d{2,6})?\b")


def article_codes(query: str) -> list[str]:
    """Артикули з фіда / назви (02261, 03047-1444) — сильний ключ для пошуку в UA-магазинах."""
    return list(dict.fromkeys(ARTICLE_CODE_RE.findall(query or "")))


def cyrillic_search_phrase(query: str, *, max_words: int = 5) -> str:
    """Значуща кирилична частина запиту (укр. назва з фіда) без обʼєму."""
    text = VOLUME_RE.sub(" ", query or "")
    words = [
        w for w in normalize_text(text).split()
        if not w.isascii() and len(w) >= 4 and w not in QUERY_STOPWORDS
    ]
    return " ".join(words[:max_words]).strip()


_SEARCH_MODEL = threading.local()


def set_search_feed_model(model: Optional[str]) -> None:
    """Артикул з фіда (product.model) для query_variants у межах поточного потоку."""
    _SEARCH_MODEL.value = (str(model).strip() if model else "") or None


def _feed_model_codes(query: str) -> list[str]:
    model = getattr(_SEARCH_MODEL, "value", None)
    if not model:
        return []
    codes = [model] if model not in article_codes(query) else []
    return codes


def all_article_codes(query: str) -> list[str]:
    """Артикули з назви + product.model з фіда."""
    return list(dict.fromkeys([*article_codes(query), *_feed_model_codes(query)]))


def query_variants(query: str) -> list:
    """Спочатку точний ключ (форма без мл), потім укр. фраза, артикул, широка лінійка остання.

    Широкий «бренд + лінійка» першим зупиняв пошук на чужих картках тієї ж серії.
    """
    latin = latin_product_name(query)
    stripped = " ".join(
        token for token in (latin or query).split()
        if token.lower() not in QUERY_STOPWORDS
    )
    stripped_no_vol = re.sub(r"\s+", " ", VOLUME_RE.sub(" ", stripped)).strip()
    brand = extract_brand(query)
    alias = BRAND_ALIASES.get(brand, [brand])[0] if brand else ""
    cyr = cyrillic_search_phrase(query)
    cyr_brand = f"{alias} {cyr}".strip() if alias and cyr else (cyr or "")
    article = ""
    feed_codes = _feed_model_codes(query)
    codes = list(dict.fromkeys([*article_codes(query), *feed_codes]))
    if codes:
        article = f"{alias} {codes[0]}".strip() if alias else codes[0]
    line = brand_line_query(query)
    specific = stripped_no_vol or latin or stripped
    spaced = ""
    if specific and "-" in specific:
        spaced = re.sub(r"\s+", " ", specific.replace("-", " ")).strip()
    brand_tokens = set(normalize_text(alias or brand or "").split())
    specific_tokens = set(normalize_text(specific).split())
    # Голий бренд першим зупиняє пошук на чужих картках тієї ж марки.
    brand_only = bool(brand_tokens) and bool(specific_tokens) and specific_tokens <= brand_tokens

    ordered: list[str] = []

    def _push(raw: str) -> None:
        cleaned = re.sub(r"\s+", " ", (raw or "")).strip(" -–—")
        if len(cleaned) < 3:
            return
        low = fold_diacritics(cleaned).lower()
        # Склеєні «sesdermacvit» магазини не шукають і лише палять бюджет.
        if low.replace(" ", "") == low and len(low) > 18:
            return
        if low not in ordered:
            ordered.append(low)

    # Спочатку коротка латинська назва: довгий рядок фіда з укр. описом частина магазинів шукає гірше.
    # Якщо латиниця — лише бренд, спочатку українська назва й артикул.
    lead = (cyr_brand, query, article) if brand_only else (specific, query)
    for raw in (*lead, specific, query, spaced, *_name_search_aliases(query), *_strength_search_aliases(query), cyr_brand, article, line, stripped):
        _push(raw)
        if len(ordered) >= 6:
            break
    return ordered[:6]


# Фід і магазин називають той самий засіб по-різному. Пара діє лише всередині бренду.
_RENAMED_SKU_GROUPS = (
    ("smooth island cream", "islands luscious cream"),
    ("islands shower oil", "spa relaxing shower oil", "relaxing shower oil", "олія для душу острови", "олiя для душу острови"),
    ("masque anti soif", "anti soif", "thirst quenching"),
    ("booster denergie", "booster d energie", "energy booster shot"),
    ("micro exploded marine algae", "micronized marine algae", "micronised marine algae"),
    ("hydration beauty set", "hydration beauty kit"),
    ("post peeling marin", "soothing repairing balm"),
)


def _rename_blob(text: str) -> str:
    blob = normalize_text(text or "").replace("-", " ")
    return re.sub(r"\s+", " ", blob).strip()


def _renamed_same_sku(query: str, title: str, url: str = "") -> bool:
    """Магазин продає той самий SKU під іншою офіційною назвою."""
    brand = extract_brand(query)
    if brand != "thalgo":
        return False
    q_blob = _rename_blob(identity_query(query) or query)
    t_blob = _rename_blob(f"{title} {slug_text(url)}")
    if not q_blob or not t_blob:
        return False
    if _renamed_form_conflict(query, title):
        return False
    for group in _RENAMED_SKU_GROUPS:
        q_hit = any(phrase in q_blob for phrase in group)
        # Картка має назвати саме іншу назву, а не повторити слово з фіда.
        t_alt = any(phrase in t_blob and phrase not in q_blob for phrase in group)
        if q_hit and t_alt:
            return True
    return False


def _renamed_form_conflict(query: str, title: str) -> bool:
    q_blob = _rename_blob(query)
    t_blob = _rename_blob(title)
    markers = ("soap", "cleansing bar", "мило", "sunscreen", "spf")
    return any(marker in t_blob and marker not in q_blob for marker in markers)


def _renamed_search_aliases(query: str) -> list[str]:
    """Пошук має питати магазин тією назвою, яку він сам друкує на картці."""
    if extract_brand(query) != "thalgo":
        return []
    q_blob = _rename_blob(identity_query(query) or query)
    aliases = []
    for group in _RENAMED_SKU_GROUPS:
        if not any(phrase in q_blob for phrase in group):
            continue
        for phrase in group:
            if phrase in q_blob:
                continue
            if re.search(r"[а-яіїєґ]", phrase):
                continue
            aliases.append(f"thalgo {phrase}")
    return aliases


def _name_search_aliases(query: str) -> list[str]:
    """Ключі, які магазин індексує інакше, ніж фід: Oil Free, 5 alpha, I Beauty."""
    latin = latin_product_name(query) or query
    low = fold_diacritics(latin).lower()
    aliases = []
    aliases.extend(_cdb_search_aliases(query))
    aliases.extend(_ag_skin_search_aliases(query))
    if "final finish" in low and "conditioner" in low:
        aliases.append(re.sub(r"\bconditioner\b", "rinse", low))
    if "moist" in low and "cyte" in low and "conditioner" in low:
        aliases.append(re.sub(r"\bconditioner\b", "therapy", low))
    if "carbone glace" in normalize_text(low) or "carbone glac" in normalize_text(low):
        aliases.append("rare paris carbone glace")
    repaired = _cyrillic_repaired_latin(query)
    if repaired:
        aliases.append(repaired)
    if re.search(r"\b(set|kit)\b|набир|набор", normalize_text(query)):
        latin_name = latin_product_name(query)
        if latin_name:
            aliases.append(f"{latin_name} set")
    aliases.extend(_renamed_search_aliases(query))
    if "oilfree" in low.replace(" ", "").replace("-", ""):
        aliases.append(re.sub(r"oil[\s\-]?free", "oil free", low, flags=re.I))
        aliases.append(re.sub(r"oilfree", "oil free", low, flags=re.I))
    if re.search(r"\b5\s*a\b|\b5a\b|5α|5-альфа|5 альфа", query or "", flags=re.I) or "5a" in normalize_text(query):
        aliases.append(re.sub(r"\b5\s*a\b", "5 alpha", normalize_text(latin)))
    if "enhance" in low and "enhancer" in low:
        aliases.append(re.sub(r"\benhance\b", "beauty", low))
    if "intense" in low:
        aliases.append(low.replace("intense", "intence"))
    if "intence" in low:
        aliases.append(low.replace("intence", "intense"))
    return aliases


def _cyrillic_repaired_latin(query: str) -> str:
    """Фід пише Rerfector, а українська назва вже містить «перфектор» → Perfector."""
    latin = latin_product_name(query) or ""
    if not latin:
        return ""
    hints = set()
    for hint in _cyrillic_hint_tokens(query):
        if isinstance(hint, tuple):
            hints.update(hint)
        else:
            hints.add(hint)
    if not hints:
        return ""
    words = latin.split()
    changed = False
    repaired = []
    for word in words:
        token = normalize_text(word)
        twin = _fuzzy_twin(token, hints - {token}) if token else None
        if twin and twin != token and len(twin) >= 5:
            repaired.append(twin)
            changed = True
        else:
            repaired.append(word)
    return " ".join(repaired) if changed else ""


def _strength_search_aliases(query: str) -> list[str]:
    """Додаткові ключі пошуку: 24 ↔ 0,24%, бо магазин індексує лише один запис."""
    keys = strength_keys(query)
    if not keys:
        return []
    base = brand_line_query(query) or (extract_brand(query) or "")
    if not base:
        return []
    nums = [key[2:] for key in keys if key.startswith("n:")]
    pcts = [key[2:] for key in keys if key.startswith("p:")]
    has_percent = bool(extract_specs(query)["percents"])
    aliases = []
    if _retinoid_uses_scale(query):
        # Фід часто пише і «3», і «0,03%»; магазин індексує лише один запис.
        for number in nums:
            aliases.append(f"{base} {number}")
        for pct in pcts:
            aliases.append(f"{base} {pct.replace('.', ',')}%")
            dotted = f"{base} {pct}%"
            if dotted not in aliases:
                aliases.append(dotted)
    elif has_percent:
        percents = extract_specs(query)["percents"]
        primary = max(percents) if percents else None
        if primary is not None:
            label = str(int(primary)) if float(primary).is_integer() else str(primary)
            aliases.append(f"{base} {label}")
        else:
            for number in nums:
                aliases.append(f"{base} {number}")
    return aliases


def brand_line_query(query: str) -> str:
    """Бренд + 1–2 слова лінійки («Sesderma C-Vit», «Medik8 Crystal Retinal»)."""
    brand = extract_brand(query)
    drop = _brand_tokens(query)
    words = [
        w for w in (latin_product_name(query) or query).split()
        if normalize_text(w) and not set(normalize_text(w).split()) <= drop
        and normalize_text(w) not in QUERY_STOPWORDS
    ]
    if not brand or not words:
        return ""
    alias = BRAND_ALIASES.get(brand, [brand])[0]
    picked: list[str] = []
    for word in words:
        token = normalize_text(word)
        if token in DESCRIPTOR_TOKENS or token in GENERIC_FORM_TOKENS or token in MATCH_STOPWORDS:
            continue
        if token.isdigit() or VOLUME_RE.search(word):
            continue
        picked.append(word)
        if len(picked) >= 2:
            break
    if not picked:
        picked = words[:1]
    return f"{alias} {' '.join(picked)}"


def _strong_listing_hit(query: str, item: dict, site: SiteConfig) -> bool:
    if not isinstance(item, dict):
        return False
    title, url = item.get("title") or "", item.get("url") or ""
    score = candidate_prefetch_score(query, item)
    hay = f"{title} {url}".lower()
    if any(code.lower() in hay for code in all_article_codes(query)) and score >= 0.72:
        return True
    if score >= 0.78 and brand_matches(query, title, url):
        return True
    if score >= 0.86 and brand_matches(query, title, url):
        return True
    return score >= site.min_similarity and brand_matches(query, title, url)


def _listing_is_exact(query: str, item: dict, site: SiteConfig) -> bool:
    """Картка вже той самий SKU: форма сумісна, обʼєм не суперечить, скор не нижче порога сайту."""
    if not isinstance(item, dict):
        return False
    title = item.get("title") or ""
    url = item.get("url") or ""
    if not title or not brand_matches(query, title, url):
        return False
    if not kinds_compatible(query, title):
        return False
    if not volume_units_compatible(query, title, item):
        return False
    q_vols = extract_volumes(query)
    t_vols = extract_volumes(title) or extract_volumes(url_volume_text(url))
    same_volume = bool(
        q_vols
        and t_vols
        and (
            volumes_equal(q_vols[0], t_vols[0])
            or _single_mask_fill(query, title, q_vols[0], t_vols[0])
        )
    )
    if q_vols and t_vols and not same_volume:
        return False
    product = {
        "title": title,
        "url": url,
        "price": item.get("price"),
        "options": item.get("options") or [],
        "spf": item.get("spf"),
        "volume_match": "exact" if same_volume else "unknown",
    }
    try:
        score = candidate_score(query, product)
    except Exception:
        return False
    return score >= float(site.min_similarity)


def results_good_enough(site: SiteConfig, query: str, items: list) -> bool:
    """Зупиняємо варіанти лише коли в видачі вже є точний товар, не «6 карток бренду»."""
    for item in items or []:
        if _listing_is_exact(query, item, site):
            return True
    return False


def normalize_product_url(url: str) -> str:
    url = url.split("#")[0].strip()
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=False)
    kept = {}
    if "route" in qs or "product_id" in qs:
        return url
    if "variant" in qs:
        raw = qs["variant"][0]
        digits = re.match(r"(\d+)", raw or "")
        if digits:
            kept["variant"] = digits.group(1)
    query = urlencode(kept) if kept else ""
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", query, ""))


def collect_result_links(site: SiteConfig, soup) -> list:
    items = []
    by_url = {}
    skip_paths = ("/delivery", "/about", "/contact", "/blog", "/cart", "/account", "/login")
    for a in soup.select(site.result_link_selector):
        node = a if a.name == "a" else a.find("a") or a.find_parent("a")
        if node is None:
            continue
        href = (node.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:")):
            continue
        full = normalize_product_url(urljoin(site.base_url, href))
        host = urlparse(full).netloc
        if any(skip in host for skip in EXTERNAL_HOSTS):
            continue
        shop_host = urlparse(site.base_url).netloc
        if host and host != shop_host and not host.endswith("." + shop_host):
            continue
        if site.result_href_contains and site.result_href_contains not in full:
            continue
        path = urlparse(full).path.lower()
        if any(skip in path for skip in skip_paths):
            continue
        title = (node.get_text(" ", strip=True) or a.get_text(" ", strip=True) or "").strip()
        parent = node.find_parent(["article", "li", "div"])
        if not title:
            scope = parent or node.parent
            if scope is not None:
                for img in scope.select("img[alt]"):
                    alt = (img.get("alt") or "").strip()
                    if alt and len(alt) > 3 and not LOGO_RE.search(alt):
                        title = re.sub(r"\s*\(Фото-?\d+\)\s*", " ", alt, flags=re.I).strip()
                        break
        if parent and len((parent.get_text(" ", strip=True) or "")) < 280:
            parent_title = parent.get_text(" ", strip=True)
            if len(parent_title) > len(title) + 8:
                title = parent_title
        existing = by_url.get(full)
        if existing:
            if len(title) > len(existing.get("title") or ""):
                existing["title"] = title
            continue
        item = {"url": full, "title": title}
        by_url[full] = item
        items.append(item)
    # Посилання з назвою корисніші за порожні img-лінкі на той самий товар.
    items.sort(key=lambda row: (0 if (row.get("title") or "").strip() else 1, row.get("url") or ""))
    return items


def _brand_filtered_results(query: str, items: list) -> list:
    """Якщо серед видачі є картки з брендом — лишаємо лише їх (Shopify часто підсовує чуже)."""
    branded = [
        item for item in items
        if isinstance(item, dict)
        and brand_matches(query, item.get("title") or "", item.get("url") or "")
    ]
    if extract_brand(query):
        return branded
    return branded or items


def _article_filtered_results(query: str, items: list) -> list:
    """Якщо в запиті є артикул — лишаємо картки, де він є в назві або URL."""
    codes = [c.lower() for c in all_article_codes(query)]
    if not codes or not items:
        return items
    matched = []
    for item in items:
        if not isinstance(item, dict):
            continue
        hay = f"{item.get('title') or ''} {item.get('url') or ''}".lower()
        if any(code in hay for code in codes):
            matched.append(item)
    return matched or items


def _search_results_for_query(query: str, items: list) -> list:
    items = _brand_filtered_results(query, items)
    return _article_filtered_results(query, items)


def _stop_silent_variants(opened: bool, silent: list) -> bool:
    """Два варіанти запиту підряд без відповіді сайту — далі не гатимо дедлайн."""
    if opened:
        silent[0] = 0
        return False
    silent[0] += 1
    return silent[0] >= 2


def find_html_search_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    found = []
    seen = set()
    responded = False
    silent = [0]
    for q in query_variants(query):
        opened = False
        for pattern in site.search_url_patterns:
            url = pattern.format(q=quote(q))
            soup = fetch(url, debug=debug)
            if soup is None:
                continue
            opened = True
            responded = True
            items = collect_result_links(site, soup)
            if debug:
                print(
                    f"    [debug] {url} — {len(items)} посилань за селектором "
                    f"'{site.result_link_selector}'"
                )
            for item in items:
                if item["url"] not in seen:
                    seen.add(item["url"])
                    found.append(item)
            # Чужі картки не зупиняють пошук — пробуємо наступний варіант запиту.
            if results_good_enough(site, query, found):
                return _search_results_for_query(query, found)
        if results_good_enough(site, query, found):
            return _search_results_for_query(query, found)
        if _stop_silent_variants(opened, silent):
            break
    if not responded:
        return None
    return _search_results_for_query(query, found)


def _woo_product_title(item: dict) -> str:
    """На картці Woo бренд часто окремо від назви («CC-крем» + бренд UNICO)."""
    name = (item.get("name") or "").strip()
    brands = item.get("brands") or []
    brand = ""
    if brands and isinstance(brands[0], dict):
        brand = (brands[0].get("name") or "").strip()
    if brand and brand.lower() not in name.lower():
        name = f"{brand} {name}".strip()
    return name


def find_woocommerce_api_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    products = []
    responded = False
    silent = [0]
    for q in query_variants(query):
        url = site.api_url.format(q=quote(q))
        data = fetch_text(
            url,
            debug=debug,
            extra_headers={"Accept": "application/json"},
            as_json=True,
        )
        if data is None:
            if _stop_silent_variants(False, silent):
                break
            continue
        responded = True
        _stop_silent_variants(True, silent)
        if not isinstance(data, list) or not data:
            continue
        for item in data:
            name = _woo_product_title(item)
            permalink = item.get("permalink") or ""
            if not permalink:
                continue
            prices = item.get("prices") or {}
            minor_raw = prices.get("currency_minor_unit")
            minor = 2 if minor_raw in (None, "") else int(minor_raw)
            raw_price = prices.get("sale_price") or prices.get("price")
            price = None
            try:
                if raw_price not in (None, ""):
                    price = float(str(raw_price)) / (10 ** minor)
            except ValueError:
                price = None
            images = item.get("images") or []
            image = None
            if images and isinstance(images[0], dict):
                image = images[0].get("src")
            elif images and isinstance(images[0], str):
                image = images[0]
            products.append(
                {
                    "title": clean_title(name),
                    "price": price,
                    "url": permalink,
                    "image": image,
                    "preloaded": True,
                }
            )
        if results_good_enough(site, query, products):
            return products
    if products:
        return products
    if not responded:
        return None
    return []


def find_woocommerce_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    products = find_woocommerce_api_results(site, query, debug=debug)
    if products:
        return products
    html = find_html_search_results(site, query, debug=debug)
    if html:
        return html
    if html is None and products is None:
        return None
    return html or []


def _live_search_rows(data) -> list:
    """OpenCart live search, Edgelab (`items`) і Shopify suggest (`resources.results.products`)."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    rows = data.get("products") or data.get("items") or []
    if rows:
        return rows
    resources = data.get("resources") or {}
    results = resources.get("results") if isinstance(resources, dict) else None
    if isinstance(results, dict):
        return results.get("products") or []
    return []


def find_live_search_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    products = []
    responded = False
    silent = [0]
    for q in query_variants(query):
        url = site.api_url.format(q=quote(q))
        data = fetch_text(
            url,
            debug=debug,
            extra_headers={
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
            },
            as_json=True,
        )
        if data is None:
            if _stop_silent_variants(False, silent):
                break
            continue
        responded = True
        _stop_silent_variants(True, silent)
        items = _live_search_rows(data)
        for item in items:
            if not isinstance(item, dict):
                continue
            title_bits = []
            for key in ("title", "nameAlias", "name", "product_name"):
                raw_name = item.get(key)
                if not raw_name or isinstance(raw_name, (dict, list)):
                    continue
                text = BeautifulSoup(str(raw_name), "lxml").get_text(" ", strip=True)
                if text and text not in title_bits:
                    title_bits.append(text)
            name = " ".join(title_bits)
            href = item.get("url") or item.get("href") or item.get("link") or item.get("permalink") or ""
            if not href or not name:
                continue
            raw_price = item.get("special") or item.get("price") or item.get("sale_price")
            if isinstance(raw_price, dict):
                raw_price = raw_price.get("current") or raw_price.get("price") or raw_price.get("value")
            image = item.get("image") or item.get("img") or item.get("thumbnail")
            if isinstance(image, dict):
                image = image.get("thumb") or image.get("preview") or image.get("src") or image.get("url")
            row = {
                "title": clean_title(name),
                "price": parse_price(raw_price),
                "url": normalize_product_url(urljoin(site.base_url, href)),
                "image": image if isinstance(image, str) else None,
                "preloaded": True,
            }
            if item.get("available") is False or item.get("isAvailable") is False:
                row["in_stock"] = False
            products.append(row)
        if results_good_enough(site, query, products):
            return products
    if products:
        return products
    html = find_html_search_results(site, query, debug=debug)
    if html:
        return html
    if html is None and not responded:
        return None
    return html or []


def _card_text(card, selectors: str) -> str:
    parts = []
    for el in card.select(selectors) if selectors else []:
        text = el.get_text(" ", strip=True)
        if not text:
            text = (
                (el.get("alt") or "").strip()
                or (el.get("title") or "").strip()
                or (el.get("aria-label") or "").strip()
            )
        if text and text not in parts:
            parts.append(text)
    return " ".join(parts)


def _card_image(site: SiteConfig, card) -> Optional[str]:
    for img in card.select(site.card_image or "img"):
        for attr in ("data-src", "data-original", "data-lazy", "src"):
            src = (img.get(attr) or "").strip()
            if src and not src.startswith("data:") and not src.endswith(".svg"):
                return urljoin(site.base_url, src)
    return None


def _schema_in_stock(soup) -> Optional[bool]:
    """True/False з JSON-LD / microdata, None якщо немає сигналу."""
    if soup is None:
        return None

    def from_avail(raw: str) -> Optional[bool]:
        text = (raw or "").lower()
        if not text:
            return None
        if "outofstock" in text or "soldout" in text or "discontinued" in text:
            return False
        if "instock" in text or "limitedavailability" in text or "onlineonly" in text:
            return True
        if "preorder" in text or "pre_order" in text or "backorder" in text:
            return False
        return None

    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw)
        except Exception:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                avail = node.get("availability")
                if avail is not None:
                    verdict = from_avail(str(avail))
                    if verdict is not None:
                        return verdict
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)

    for node in soup.select("[itemprop=availability]"):
        verdict = from_avail(
            " ".join(
                filter(
                    None,
                    [
                        node.get("content") or "",
                        node.get("href") or "",
                        node.get_text(" ", strip=True),
                    ],
                )
            )
        )
        if verdict is not None:
            return verdict
    return None


def _stock_element_visible(el) -> bool:
    classes = " ".join(el.get("class") or [])
    if HIDDEN_CLASS_RE.search(classes):
        return False
    style = (el.get("style") or "").lower().replace(" ", "")
    if "display:none" in style or "visibility:hidden" in style:
        return False
    return True


def _meta_product_in_stock(soup) -> Optional[bool]:
    """OpenGraph / meta product:availability (VBeauty: content=oos)."""
    if soup is None:
        return None
    for meta in soup.select(
        'meta[property="product:availability"], meta[name="product:availability"]'
    ):
        content = (meta.get("content") or "").strip().lower()
        if not content:
            continue
        if content in {"oos", "out of stock", "outofstock", "sold out", "unavailable"}:
            return False
        if content in {"in stock", "instock", "available", "in_stock"}:
            return True
    return None


def _primary_stock_nodes(soup) -> list:
    if soup is None:
        return []
    nodes = []
    seen = set()
    for sel in STOCK_BLOCK_SELECTORS:
        for el in soup.select(sel)[:6]:
            if id(el) in seen or not _stock_element_visible(el):
                continue
            seen.add(id(el))
            nodes.append(el)
            if len(nodes) >= 8:
                return nodes
    return nodes


def _primary_stock_text(soup) -> str:
    """Текст блоку наявності саме цього товару (не сусідніх карток)."""
    chunks: list[str] = []
    for el in _primary_stock_nodes(soup):
        data = (el.get("data-stock-status") or "").strip()
        text = (el.get_text(" ", strip=True) or "").strip()
        piece = f"{data} {text}".strip()
        if piece:
            chunks.append(piece)
    return " ".join(chunks).lower()


def _primary_stock_class_signal(soup) -> Optional[bool]:
    """True=in stock, False=OOS за CSS-класом видимого блоку наявності."""
    for el in _primary_stock_nodes(soup):
        classes = " ".join(el.get("class") or [])
        if OOS_CLASS_RE.search(classes):
            return False
        if IN_STOCK_CLASS_RE.search(classes):
            return True
    return None


def _page_has_buy_cta(soup) -> bool:
    if soup is None:
        return False
    for el in soup.select(
        "button, a.btn, a.button, input[type=submit], #button-cart, "
        ".btn-buy, .add-to-cart, [name=add], [class*='buy'], [class*='cart']"
    ):
        if not _stock_element_visible(el):
            continue
        text = " ".join(
            filter(
                None,
                [
                    el.get_text(" ", strip=True),
                    el.get("value") or "",
                    el.get("title") or "",
                    el.get("aria-label") or "",
                ],
            )
        )
        if BUY_CTA_RE.search(text):
            return True
    return False


def _page_has_notify_when_available(soup) -> bool:
    """Кнопка «Повідомити…» замість купівлі = немає в наявності.

    На Fabo «Повідомити про наявність» може бути й на in-stock (інші SKU/віджет) —
    тому вимагаємо відсутність видимої кнопки купівлі.
    """
    if soup is None:
        return False
    notify = False
    for el in soup.select(
        "a, button, .btn, .button, [class*='notify'], [class*='availability'], .btn-content"
    ):
        if not _stock_element_visible(el):
            continue
        text = el.get_text(" ", strip=True) or ""
        if NOTIFY_WHEN_AVAILABLE_RE.search(text):
            notify = True
            break
    if not notify:
        return False
    return not _page_has_buy_cta(soup)


def _soup_out_of_stock(soup) -> bool:
    """Сторінка товару позначена як відсутня в наявності.

    Порядок: schema → meta → CSS блоку → текст блоку → notify CTA → жорсткі маркери.
    Не скануємо всю сторінку на «під замовлення» / «повідомити» без контексту.
    """
    if soup is None:
        return False
    schema = _schema_in_stock(soup)
    if schema is not None:
        return not schema

    meta = _meta_product_in_stock(soup)
    if meta is not None:
        return not meta

    class_signal = _primary_stock_class_signal(soup)
    if class_signal is not None:
        return not class_signal

    stock = _primary_stock_text(soup)
    if stock:
        if any(marker in stock for marker in IN_STOCK_MARKERS):
            return False
        if any(marker in stock for marker in OUT_OF_STOCK_MARKERS):
            return True
        if any(marker in stock for marker in SOFT_OUT_OF_STOCK_MARKERS):
            return True
        if NOTIFY_WHEN_AVAILABLE_RE.search(stock):
            return True

    if _page_has_notify_when_available(soup):
        return True

    body = soup.find("body")
    classes = " ".join((body.get("class") or []) if body else []).lower()
    if CARD_OOS_CLASS_RE.search(classes):
        return True
    # По всій сторінці — лише жорсткі маркери; hidden «Немає…» у DOM ігноруємо через
    # те, що schema/meta/блок уже перевірені вище.
    text = soup.get_text(" ", strip=True).lower()
    # Якщо явно видно «є в наявності» біля товару — не ріжемо по випадковому маркеру в футері.
    if any(marker in stock for marker in IN_STOCK_MARKERS):
        return False
    return any(marker in text for marker in OUT_OF_STOCK_MARKERS)


def _card_out_of_stock(card) -> bool:
    card_text = card.get_text(" ", strip=True).lower()
    if any(marker in card_text for marker in IN_STOCK_MARKERS):
        return False
    if any(marker in card_text for marker in OUT_OF_STOCK_MARKERS):
        return True
    if any(marker in card_text for marker in SOFT_OUT_OF_STOCK_MARKERS):
        return True
    for el in card.find_all(True):
        classes = " ".join(el.get("class") or [])
        compact = classes.replace("_", "").replace("-", "").replace(" ", "")
        if CARD_OOS_CLASS_RE.search(classes) or CARD_OOS_CLASS_RE.search(compact):
            return True
    return False


def _embedded_product_volumes(soup) -> dict:
    """Один розмір на id товару, якщо сторінка ховає його в назві схеми, а не в картці (Makeup)."""
    if soup is None:
        return {}
    blob = str(soup)
    by_id: dict[str, set] = {}
    patterns = (
        re.compile(r'/product/(\d+)/.{0,320}?name\\":\\"([^\\"]{0,200})', re.I),
        re.compile(r'/product/(\d+)/.{0,320}?"name"\s*:\s*"([^"]{0,200})"', re.I),
    )
    for pattern in patterns:
        for pid, name in pattern.findall(blob):
            volumes = extract_volumes(name)
            if volumes:
                by_id.setdefault(pid, set()).add(volumes[0])
    return {pid: next(iter(volumes)) for pid, volumes in by_id.items() if len(volumes) == 1}


def parse_cards(site: SiteConfig, soup) -> list:
    """Картки товарів зі сторінки пошуку або каталогу бренду: назва, ціна, посилання, наявність."""
    items = []
    seen = set()
    embedded_volumes = _embedded_product_volumes(soup)
    for card in soup.select(site.card_selector):
        link = card.select_one(site.card_link) if site.card_link else None
        href = (link.get("href") if link else "") or ""
        if not href or href.startswith(("javascript:", "#")):
            # IsNuYou тощо: URL товару лише в data-product-url, а <a href="#">.
            href = (
                (card.get("data-product-url") or "")
                or (card.get("data-url") or "")
                or (card.get("data-href") or "")
            ).strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        # кошик / wishlist — не сторінка товару
        if any(x in href.lower() for x in ("/cart", "add-to-cart", "wishlist", "compare")):
            continue
        url = normalize_product_url(urljoin(site.base_url, href))
        if url in seen or _is_search_or_listing_url(url):
            continue
        parts = []
        if site.card_title_attr and link is not None:
            parts.append((link.get(site.card_title_attr) or "").strip())
        parts.append(_card_text(card, site.card_title))
        title = ""
        for part in parts:
            if part and normalize_text(part) not in normalize_text(title):
                title = f"{title} {part}".strip()
        if not title and link is not None:
            title = link.get_text(" ", strip=True)
        price_el = card.select_one(site.card_price) if site.card_price else None
        raw_price = None
        if price_el is not None:
            raw_price = price_el.get(site.card_price_attr) if site.card_price_attr else price_el.get_text(" ", strip=True)
        price = valid_price(raw_price)
        if site.card_volume_attr and price_el is not None:
            unit = (price_el.get(site.card_volume_attr) or "").strip()
            if unit and not extract_volumes(title):
                title = f"{title} {re.sub(r'(?<=[0-9])(?=[a-zA-Zа-яА-Я])', ' ', unit)}"
        title = clean_title(title)
        if not extract_volumes(title):
            product_id = re.search(r"/product/(\d+)", url)
            hidden = embedded_volumes.get(product_id.group(1)) if product_id else None
            if hidden:
                title = f"{title} {format_volume(hidden)}"
        # Довгі описи з карток (Skin Health) лише для бренду — обрізаємо шум.
        if len(title) > 160:
            title = title[:160].rsplit(" ", 1)[0].strip()
        if not title or _is_junk_product_title(title):
            continue
        in_stock = not _card_out_of_stock(card)
        # Немає в наявності — лишаємо картку навіть без ціни в списку.
        if price is None and in_stock:
            continue
        seen.add(url)
        items.append(
            {
                "title": title,
                "price": price,
                "url": url,
                "image": _card_image(site, card),
                "in_stock": in_stock,
                "options": volume_choices(card),
                "preloaded": True,
            }
        )
    return items


def _is_search_or_listing_url(url: str) -> bool:
    """Посилання на пошук/фільтр каталогу — не сторінка товару."""
    low = (url or "").lower()
    if not low:
        return True
    path = low.split("?", 1)[0]
    # Lokon: картка товару лежить під /brand/search/<slug>, це не видача пошуку.
    if "/brand/search/" in path and not path.rstrip("/").endswith("/brand/search"):
        return False
    # Top Beauty (MODX): /poshuk-na-sajti/; інші UA/DE-шляхи пошуку.
    if re.search(r"/(poshuk|poisk|suche)(?:[-_/]|$)", path):
        return True
    if any(x in low for x in (
        "/search", "/search?", "search.asp", "route=product/search",
        "?search=", "&search=", "?s=", "&s=", "?q=", "&q=",
        "filter_name=", "post_type=product&s=",
    )):
        # PDP інколи містить ?search= у query — рідко; типовий шлях товару інший.
        if path.rstrip("/").endswith("/search") or "/search/" in path or path.endswith("search.asp"):
            return True
        if "route=product/search" in low or "/search?" in low:
            return True
        # krasota/opencart: https://host/ua/search/?search=...
        if re.search(r"/search/?$", path) or re.search(r"/search/?\?", low):
            return True
    return False


def _is_junk_product_title(title: str) -> bool:
    t = (title or "").strip().lower()
    if not t:
        return True
    return t.startswith((
        "пошук", "поиск", "search", "результати пошуку", "результаты поиска",
        "ничего не найдено", "нічого не знайдено",
    ))


def _looks_like_product_page(soup, page_url: str = "") -> bool:
    """WooCommerce / OpenCart часто редіректять точний пошук на картку товару."""
    if page_url and _is_search_or_listing_url(page_url):
        return False
    body = soup.find("body")
    classes = " ".join((body.get("class") or []) if body else []).lower()
    # Krasota.shop: body.product-search + h1.product-title «Пошук - …» — це НЕ PDP.
    if "product-search" in classes or "search-results" in classes or "page-search" in classes:
        return False
    h1 = soup.select_one("h1")
    if h1 is not None and _is_junk_product_title(h1.get_text(" ", strip=True)):
        return False
    if any(token in classes for token in ("single-product", "product-template", "product-detail")):
        return True
    # Не використовувати голий h1.product-title — на Krasota так називається заголовок пошуку.
    if soup.select_one("h1.product_title, meta[property='og:type'][content='product']"):
        return True
    if soup.select_one("h1.product-title") and "product-search" not in classes:
        # Лише якщо це схоже на картку (ціна + gallery), не пошук.
        if soup.select_one(".woocommerce-product-gallery, .product-images, .product-info, #product"):
            return True
    return False


def parse_single_product_page(site: SiteConfig, soup, fallback_url: str = "") -> Optional[dict]:
    """Один товар зі сторінки PDP (коли пошук зробив редірект замість видачі списку)."""
    if not _looks_like_product_page(soup, page_url=fallback_url):
        return None
    title_el = soup.select_one(
        "h1.product_title, h1[itemprop='name'], "
        ".product_title, .product-info h1, .product-essential h1"
    )
    # h1.product-title лише якщо вже підтвердили PDP (не пошук).
    if title_el is None and _looks_like_product_page(soup, page_url=fallback_url):
        title_el = soup.select_one("h1.product-title")
    title = ""
    if title_el is not None:
        title = title_el.get_text(" ", strip=True)
    if not title:
        og = soup.select_one("meta[property='og:title']")
        title = (og.get("content") or "").strip() if og else ""
    title = clean_title(title)
    if not title or _is_junk_product_title(title):
        return None
    if fallback_url and _is_search_or_listing_url(fallback_url):
        return None
    price = None
    for sel in (
        "p.price ins .woocommerce-Price-amount",
        "p.price .woocommerce-Price-amount",
        ".summary p.price",
        "p.price",
        ".product-price",
        ".rm-module-price",
        "span.price",
        "[itemprop='price']",
    ):
        el = soup.select_one(sel)
        if el is None:
            continue
        raw = el.get("content") or el.get_text(" ", strip=True)
        price = valid_price(raw)
        if price is not None:
            break
    if price is None:
        return None
    href = ""
    canonical = soup.select_one("link[rel='canonical']")
    if canonical is not None:
        href = (canonical.get("href") or "").strip()
    if not href:
        og_url = soup.select_one("meta[property='og:url']")
        href = (og_url.get("content") or "").strip() if og_url else ""
    if not href:
        href = fallback_url
    if not href:
        return None
    url = normalize_product_url(urljoin(site.base_url, href))
    image = None
    for sel in (
        "meta[property='og:image']",
        ".woocommerce-product-gallery img",
        ".product-images img",
        "img.wp-post-image",
    ):
        el = soup.select_one(sel)
        if el is None:
            continue
        src = (el.get("content") or el.get("data-src") or el.get("src") or "").strip()
        if src and not src.startswith("data:"):
            image = urljoin(site.base_url, src)
            break
    return {
        "title": title,
        "price": price,
        "url": url,
        "image": image,
        "in_stock": not _soup_out_of_stock(soup),
        "preloaded": True,
    }


def find_card_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    """None — жодна сторінка пошуку не відкрилась. [] — магазин відповів порожньою видачею."""
    products, seen = [], set()
    responded = False
    silent = [0]
    for q in query_variants(query):
        opened = False
        for url, soup in _iter_search_pages(site, q, debug=debug):
            opened = True
            responded = True
            # Редірект на PDP: related-картки зі сторінки товару гірші за сам товар.
            # Ніколи не плутати сторінку пошуку (Krasota h1.product-title «Пошук») з товаром.
            cards = []
            if not _is_search_or_listing_url(url):
                single = parse_single_product_page(site, soup, fallback_url=url)
                if single is not None:
                    cards = [single]
            if not cards:
                cards = parse_cards(site, soup)
            if debug:
                branded_n = sum(
                    1 for card in cards
                    if brand_matches(query, card.get("title") or "", card.get("url") or "")
                )
                print(f"    [debug] {url} — {len(cards)} карток (бренд {branded_n})")
            for card in cards:
                if card["url"] not in seen:
                    seen.add(card["url"])
                    products.append(card)
            if results_good_enough(site, query, products):
                return _search_results_for_query(query, products)
        if results_good_enough(site, query, products):
            return _search_results_for_query(query, products)
        if _stop_silent_variants(opened, silent):
            break
    # Назва на вітрині буває без латиниці запиту («CC-крем»), тож добиваємо пошук брендом.
    brand = extract_brand(query)
    if brand and not results_good_enough(site, query, products):
        alias = (BRAND_ALIASES.get(brand) or [brand])[0]
        tried = {fold_diacritics(v).lower() for v in query_variants(query)}
        if alias and fold_diacritics(alias).lower() not in tried:
            for url, soup in _iter_search_pages(site, alias, debug=debug):
                responded = True
                cards = parse_cards(site, soup)
                if debug:
                    print(f"    [debug] {url} — бренд {alias}: {len(cards)} карток")
                for card in cards:
                    if card["url"] not in seen:
                        seen.add(card["url"])
                        products.append(card)
    if site.api_url:
        api_rows = find_woocommerce_api_results(site, query, debug=debug) or []
        for row in api_rows:
            url = row.get("url") or ""
            if url and url not in seen:
                seen.add(url)
                products.append(row)
    if not responded and not products:
        return None
    return _search_results_for_query(query, products)


def parse_jsonld_list(site: SiteConfig, soup) -> list:
    """Картки з JSON-LD (CollectionPage → mainEntity[Product]) — так віддає список Notino."""
    items, seen = [], set()

    def add(node):
        if not isinstance(node, dict):
            return
        types = str(node.get("@type", ""))
        if "Product" not in types:
            return
        raw_offers = node.get("offers")
        offer_list = raw_offers if isinstance(raw_offers, list) else [raw_offers]
        offer_list = [offer for offer in offer_list if isinstance(offer, dict)]
        sized_options = []
        for offer in offer_list:
            volumes = extract_volumes(str(offer.get("name") or ""))
            price = valid_price(offer.get("price") or offer.get("lowPrice"))
            if not volumes or price is None:
                continue
            sized_options.append({
                "volume": format_volume(volumes[0]),
                "volume_raw": volumes[0],
                "price": price,
                "active": False,
                "label": clean_title(str(offer.get("name") or ""))[:90],
                "url": offer.get("url") or "",
            })
        offers = offer_list[0] if offer_list else {}
        href = offers.get("url") or node.get("url") or ""
        title = clean_title(str(node.get("name") or ""))
        if len(sized_options) == 1 and not extract_volumes(title):
            title = sized_options[0]["label"] or title
        elif len(sized_options) > 1 and not extract_volumes(title):
            title = clean_title(str(node.get("name") or title))
        if not href or not title:
            return
        url = normalize_product_url(urljoin(site.base_url, href))
        if url in seen:
            return
        seen.add(url)
        availability = str(offers.get("availability") or "")
        items.append({
            "title": title,
            "price": valid_price(offers.get("price") or offers.get("lowPrice")),
            "url": url,
            "image": pick_image_url(node.get("image")),
            "in_stock": "OutOfStock" not in availability,
            "options": sized_options if len(sized_options) > 1 else [],
            "preloaded": True,
        })

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue
        def walk(node):
            if isinstance(node, list):
                for sub in node:
                    walk(sub)
                return
            if not isinstance(node, dict):
                return
            add(node)
            for val in node.values():
                if isinstance(val, (dict, list)):
                    walk(val)

        for node in data if isinstance(data, list) else [data]:
            walk(node)
    return items


def find_jsonld_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    products, seen = [], set()
    responded = False
    silent = [0]
    for q in query_variants(query):
        opened = False
        for pattern in site.search_url_patterns:
            soup = fetch(pattern.format(q=quote(q)), debug=debug)
            if soup is None:
                continue
            opened = True
            responded = True
            cards = parse_jsonld_list(site, soup)
            if not cards:
                cards = parse_microdata_products(site, soup)
            if debug:
                print(f"    [debug] {site.name} «{q}» — {len(cards)} карток JSON-LD")
            for card in cards:
                if card["url"] not in seen:
                    seen.add(card["url"])
                    products.append(card)
            if results_good_enough(site, query, products):
                return _search_results_for_query(query, products)
        if results_good_enough(site, query, products):
            return _search_results_for_query(query, products)
        if _stop_silent_variants(opened, silent):
            break
    if not responded:
        return None
    return _search_results_for_query(query, products)


def extract_jsonld_options(soup, page_url: str) -> list:
    """Варіанти обʼєму з JSON-LD Product.offers[] (назва пропозиції містить обʼєм)."""
    options, seen = [], set()
    page_path = urlparse(page_url).path.rstrip("/")

    def walk(node):
        if isinstance(node, list):
            for sub in node:
                walk(sub)
            return
        if not isinstance(node, dict):
            return
        if node.get("@graph"):
            walk(node["@graph"])
        if "Product" not in str(node.get("@type", "")):
            return
        offers = node.get("offers")
        offers = offers.get("offers") if isinstance(offers, dict) and offers.get("offers") else offers
        if isinstance(offers, dict):
            offers = [offers]
        if not isinstance(offers, list) or len(offers) < 2:
            return
        for offer in offers:
            if not isinstance(offer, dict):
                continue
            label = str(offer.get("name") or "")
            volumes = extract_volumes(label)
            price = valid_price(offer.get("price"))
            if not volumes or price is None:
                continue
            href = urljoin(page_url, offer.get("url") or "")
            key = (volumes[0], price)
            if key in seen:
                continue
            seen.add(key)
            options.append({
                "volume": format_volume(volumes[0]),
                "volume_raw": volumes[0],
                "packaging": parse_packaging(label),
                "price": price,
                "active": bool(href) and urlparse(href).path.rstrip("/") == page_path,
                "label": label[:90],
                "url": normalize_product_url(href) if href else page_url,
                "in_stock": "OutOfStock" not in str(offer.get("availability") or ""),
            })

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(script.string or script.get_text() or ""))
        except (json.JSONDecodeError, TypeError):
            continue
    return options


def brand_slug(brand: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (brand or "").lower()).strip("-")


_LISTING_CACHE: dict = {}
_LISTING_LOCKS: dict = {}
_LISTING_PARTIAL: set = set()
_LISTING_GUARD = threading.Lock()


def listing_is_partial(site_name: str, brand: str) -> bool:
    """Каталог бренду обірвався на помилці мережі, тож відсутність SKU ще не доведена."""
    return (site_name, brand) in _LISTING_PARTIAL


def _shopify_brand_products(site: SiteConfig, brand: str, debug: bool = False) -> list | None:
    """Повний каталог бренду з Shopify collections/{slug}/products.json."""
    template = (site.shopify_collection_url or "").strip()
    if not template or not brand:
        return None
    saw_response = False
    for slug in brand_slugs(brand):
        url = template.format(slug=slug)
        data = fetch_text(
            url,
            debug=debug,
            extra_headers={"Accept": "application/json"},
            as_json=True,
        )
        if not isinstance(data, dict) or "products" not in data:
            continue
        saw_response = True
        products = data.get("products") or []
        if not isinstance(products, list) or not products:
            continue
        items = []
        seen = set()
        for product in products:
            if not isinstance(product, dict):
                continue
            handle = (product.get("handle") or "").strip()
            title = clean_title(product.get("title") or "")
            if not handle or not title:
                continue
            href = normalize_product_url(urljoin(site.base_url, f"/products/{handle}"))
            if href in seen:
                continue
            variants = product.get("variants") or []
            variant = variants[0] if variants and isinstance(variants[0], dict) else {}
            price = parse_price(variant.get("price") or product.get("price"))
            image = ""
            images = product.get("images") or []
            if images and isinstance(images[0], dict):
                image = images[0].get("src") or ""
            row = {
                "title": title,
                "price": price,
                "url": href,
                "image": image,
                "preloaded": True,
            }
            if variant.get("available") is False:
                row["in_stock"] = False
            seen.add(href)
            items.append(row)
        if items:
            if debug:
                print(f"    [debug] {site.name} Shopify {brand} ({slug}): {len(items)} карток")
            return items
    if saw_response:
        return []
    return None


def brand_listing(site: SiteConfig, brand: str, debug: bool = False) -> list | None:
    """Увесь асортимент бренду в магазині (з пагінацією). Кешується на процес.

    None — сторінка бренду не відкрилась. Порожній список — магазин відповів і товарів немає.
    Частковий список після обриву пагінації не вважається повним каталогом.
    """
    key = (site.name, brand)
    with _LISTING_GUARD:
        lock = _LISTING_LOCKS.setdefault(key, threading.Lock())
    with lock:
        if key in _LISTING_CACHE:
            return _LISTING_CACHE[key]
        items, seen = [], set()
        stopped_on_error = False
        if site.shopify_collection_url:
            shopify_items = _shopify_brand_products(site, brand, debug=debug)
            if shopify_items:
                _LISTING_CACHE[key] = shopify_items
                return shopify_items
            if shopify_items is None and not site.brand_page_url:
                return None
            if shopify_items == [] and not site.brand_page_url:
                # Порожню відповідь не кешуємо: 429/збій не має стати «бренду немає» на весь прогін.
                return []
        if site.brand_page_url:
            for slug in brand_slugs(brand):
                for page in range(1, site.max_pages + 1):
                    template = site.brand_first_url if page == 1 and site.brand_first_url else site.brand_page_url
                    url = template.format(slug=slug, page=page)
                    soup = fetch(url, debug=debug)
                    if soup is None:
                        stopped_on_error = True
                        break
                    cards = [card for card in parse_cards(site, soup) if card["url"] not in seen]
                    if debug:
                        print(f"    [debug] {site.name} бренд {brand} ({slug}) стор. {page}: {len(cards)} нових карток")
                    if not cards:
                        break
                    for card in cards:
                        seen.add(card["url"])
                        items.append(card)
                if items or stopped_on_error:
                    break
        if stopped_on_error and not items:
            return None
        if stopped_on_error:
            _LISTING_PARTIAL.add(key)
        else:
            _LISTING_PARTIAL.discard(key)
        _LISTING_CACHE[key] = items
        return items


_PRESENCE_CACHE: dict = {}
_PRESENCE_LOCKS: dict = {}
_PRESENCE_INFLIGHT: dict = {}


NO_RESULTS_RE = re.compile(
    r"не\s+знайдено|не\s+найдено|нічого\s+не\s+знайдено|"
    r"запитувана\s+сторінка\s+не\s+знайдена|nothing\s+found|no\s+products\s+found",
    re.IGNORECASE,
)


def clear_listing_cache() -> None:
    with _LISTING_GUARD:
        _LISTING_CACHE.clear()
        _LISTING_PARTIAL.clear()


def clear_presence_cache() -> None:
    with _LISTING_GUARD:
        _PRESENCE_CACHE.clear()
        _PRESENCE_INFLIGHT.clear()


def cached_brand_presence(site_name: str, query: str) -> Optional[bool]:
    """Швидкий peek: True/False якщо вже знаємо, None якщо ще не питали."""
    brand = extract_brand(query)
    if not brand:
        return None
    with _LISTING_GUARD:
        if (site_name, brand) in _PRESENCE_CACHE:
            return _PRESENCE_CACHE[(site_name, brand)]
    return None


def clear_scrape_runtime_caches() -> None:
    """HTTP + стан хостів/магазинів; каталог бренду (_LISTING_CACHE) лишається."""
    clear_http_cache()
    try:
        reset_site_strikes()
        reset_host_state()
    except NameError:
        pass


def clear_http_memory_cache() -> None:
    """Лише тіла сторінок. Cookies і «хост лежить» лишаються, інакше середина прогону
    знову б'є вже заблоковані магазини і пише хибне «не знайдено»."""
    clear_http_cache()


def clear_sitemap_cache() -> None:
    with _SITEMAP_LOCK:
        _SITEMAP_CACHE.clear()


def clear_brand_presence_cache() -> None:
    """Повне очищення на старт/фін catalog job."""
    clear_presence_cache()
    clear_listing_cache()
    clear_sitemap_cache()
    clear_scrape_runtime_caches()


_SITEMAP_CACHE: dict = {}
_SITEMAP_LOCK = threading.Lock()
SITEMAP_TTL = 6 * 3600.0
SITEMAP_MAX_MAPS = 28
_SITEMAP_NON_PRODUCT_RE = re.compile(
    r"/(?:category|categories|katalog|catalog|catalogue|brand|brands|collection|collections|"
    r"blog|page|pages|news|info|contact|cart|checkout|account|search|tag|tags|filter|"
    r"promotions?|akcii|sale/?$|novinki)/|"
    r"/(?:ua|ru|uk)/?$|/sitemap|/feed(?:/|$)",
    re.I,
)
_SITEMAP_MAP_HINT_RE = re.compile(
    r"(?:product|shop|catalog|catalogue|site|posts-product)",
    re.I,
)


def _sitemap_loc_urls(xml_text: str) -> list[str]:
    locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml_text or "", flags=re.I)
    return [u.replace("&amp;", "&").strip() for u in locs if u.strip()]


def _looks_like_sitemap_index(xml_text: str, locs: list[str]) -> bool:
    head = (xml_text or "")[:800].lower()
    if "<sitemapindex" in head:
        return True
    sample = locs[:8]
    if sample and sum(1 for u in sample if u.lower().endswith(".xml") or ".xml.gz" in u.lower()) >= max(1, len(sample) // 2):
        return True
    return False


def _is_sitemap_product_url(url: str, site: SiteConfig) -> bool:
    path = urlparse(url).path or ""
    if site.sitemap_path_contains and site.sitemap_path_contains not in path:
        return False
    if _SITEMAP_NON_PRODUCT_RE.search(path):
        return False
    if re.search(
        r"/(?:sklad|sostav|composition|reviews?|comments?|otzyvy?|harakteristik\w*|characteristics?)(?:/|$)",
        path,
        flags=re.I,
    ):
        return False
    clean = path.rstrip("/")
    if not clean or clean in ("/ua", "/ru", "/uk"):
        return False
    slug = clean.split("/")[-1]
    if len(slug) < 5 and not site.sitemap_path_contains:
        return False
    host = (urlparse(site.base_url).netloc or "").lower()
    if "vbeauty" in host and not path.lower().endswith(".html"):
        return False
    # japan-shampoo: UA без /ru/ префікса
    if "japan-shampoo" in host and re.search(r"(?:^|/)ru(?:/|$)", path, flags=re.I):
        return False
    if any(h in host for h in ("eos.kiev", "luxmarafet")):
        if path.count("/") < 2:
            return False
    return True


def _fetch_sitemap_product_urls(site: SiteConfig) -> Optional[list[str]]:
    """Завантажує sitemap (і вкладені індекси). None — нічого не вдалося скачати."""
    seeds = list(site.sitemap_urls or [])
    if not seeds:
        return []
    queue = list(seeds)
    seen_maps: set[str] = set()
    product_urls: list[str] = []
    fetched_any = False
    while queue and len(seen_maps) < SITEMAP_MAX_MAPS:
        map_url = queue.pop(0)
        if map_url in seen_maps:
            continue
        seen_maps.add(map_url)
        text = fetch_text(
            map_url,
            extra_headers={"Accept": "application/xml,text/xml,*/*;q=0.8"},
        )
        if not text:
            continue
        fetched_any = True
        locs = _sitemap_loc_urls(text)
        if _looks_like_sitemap_index(text, locs):
            preferred, rest = [], []
            for loc in locs:
                if loc in seen_maps:
                    continue
                (preferred if _SITEMAP_MAP_HINT_RE.search(loc) else rest).append(loc)
            queue = preferred + queue + rest
            continue
        for loc in locs:
            if _is_sitemap_product_url(loc, site):
                product_urls.append(loc)
    if not fetched_any:
        return None
    # унікальні, порядок збережений
    out, seen = [], set()
    for url in product_urls:
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
    return out


def load_site_sitemap_urls(site: SiteConfig) -> Optional[list[str]]:
    if not site.sitemap_urls:
        return []
    key = site.name
    now = time.time()
    with _SITEMAP_LOCK:
        hit = _SITEMAP_CACHE.get(key)
        if hit and now - hit[0] < SITEMAP_TTL:
            return hit[1]
    urls = _fetch_sitemap_product_urls(site)
    if urls is not None:
        with _SITEMAP_LOCK:
            _SITEMAP_CACHE[key] = (now, urls)
    return urls


# Окремі шматки бренду, які самі по собі ловлять чужі товари (oil→Davroe, derma→Dermalogica).
_SITEMAP_WEAK_BRAND_PARTS = frozenset({
    "oil", "derma", "ses", "land", "holy", "de", "la", "le", "les", "the", "of", "and",
    "cream", "beauty", "pro", "lab", "labs", "skin", "hair", "care", "cosmetic", "cosmetics",
    "ua", "ru", "uk", "asb", "beaute", "scientifique", "american", "crew",
})
_SITEMAP_KIT_RE = re.compile(r"(?:^|[\s/_-])(?:kit|nabir|nabor|set|duo|trio|tester)(?:$|[\s/_-])", re.I)
SITEMAP_MIN_SCORE = 0.42


def _sitemap_brand_patterns(query: str) -> list[tuple[str, tuple[str, ...]]]:
    """(compact, parts): збіг якщо compact у slug АБО всі parts присутні (для multi-word брендів)."""
    brand = extract_brand(query)
    if not brand:
        return []
    patterns: list[tuple[str, tuple[str, ...]]] = []
    seen: set[str] = set()
    aliases = list(dict.fromkeys([*BRAND_ALIASES.get(brand, []), brand]))
    for alias in aliases:
        norm = normalize_text(fold_diacritics(alias or ""))
        if not norm:
            continue
        compact = norm.replace(" ", "")
        if len(compact) < 4 or compact in seen:
            continue
        parts = tuple(
            t for t in norm.split()
            if len(t) >= 3 and t not in _SITEMAP_WEAK_BRAND_PARTS and t not in QUERY_STOPWORDS
        )
        # Слабкі частини бренду (holy/land, moroccan/oil) — лише склеєний alias.
        use_parts = parts if len(parts) >= 2 else ()
        seen.add(compact)
        patterns.append((compact, use_parts))
    return patterns


def _sitemap_name_tokens(query: str, brand_compacts: set[str]) -> set[str]:
    name_tokens: set[str] = set()
    latin = latin_product_name(query) or ""
    for token in normalize_text(fold_diacritics(latin)).split():
        if len(token) < 3 or token in QUERY_STOPWORDS or token in GENERIC_BRANDS:
            continue
        if token in brand_compacts or any(token in c and len(token) >= 4 for c in brand_compacts):
            continue
        name_tokens.add(token)
    for code in article_codes(query):
        if code:
            name_tokens.add(code.lower())
    return name_tokens


def _sitemap_line_tokens(name_tokens: set[str]) -> set[str]:
    """Токени лінійки/моделі (не форма cream/serum і не marketing)."""
    return {
        t for t in name_tokens
        if len(t) >= 4
        and t not in DESCRIPTOR_TOKENS
        and t not in GENERIC_FORM_TOKENS
        and t not in MATCH_STOPWORDS
    }


def _sitemap_url_tokens(url: str) -> tuple[set[str], str, str]:
    path = urlparse(url).path or ""
    vol_slug = url_volume_text(url)
    # Порядок слів зі шляху важливий: compact «americancrew» має лишатись підряд.
    slug_blob = normalize_text(
        fold_diacritics(f"{path.replace('-', ' ').replace('_', ' ').replace('/', ' ')} {vol_slug}")
    )
    tokens = {t for t in slug_blob.split() if len(t) >= 2}
    joined = slug_blob.replace(" ", "")
    return tokens, joined, vol_slug


def _sitemap_url_has_brand(url: str, patterns: list[tuple[str, tuple[str, ...]]]) -> bool:
    if not patterns:
        return False
    tokens, joined, _ = _sitemap_url_tokens(url)
    for compact, parts in patterns:
        if compact in joined:
            return True
        if parts and all(p in tokens or p in joined for p in parts):
            return True
    return False


def _sitemap_dedupe_key(url: str) -> str:
    path = (urlparse(url).path or "").lower().rstrip("/")
    path = re.sub(r"^/(?:ua|ru|uk)(?=/)", "", path)
    return path


def _sitemap_score_url(query: str, url: str, name_tokens: set[str], line_tokens: set[str]) -> float:
    tokens, joined, vol_slug = _sitemap_url_tokens(url)
    slug_title = f"{slug_text(url)} {vol_slug}".strip()
    if not kinds_compatible(query, slug_title):
        return 0.0
    if name_tokens:
        covered = sum(1 for t in name_tokens if t in tokens or t in joined)
        if covered <= 0:
            return 0.0
    if line_tokens:
        line_hits = sum(1 for t in line_tokens if t in tokens or t in joined)
        need = 1 if len(line_tokens) == 1 else max(1, (len(line_tokens) + 1) // 2)
        if line_hits < need:
            return 0.0
    elif name_tokens:
        # Немає «лінійкових» слів (лише serum/treatment) — потрібне добре покриття форми.
        covered = sum(1 for t in name_tokens if t in tokens or t in joined)
        if covered < max(1, (len(name_tokens) + 1) // 2):
            return 0.0

    score = candidate_prefetch_score(query, {"title": slug_title, "url": url})
    # Батьківська картка лінійки без сили в slug (Crystal Retinal → варіанти 10/20/24).
    if strength_keys(query) and not strength_keys(f"{slug_title} {url}"):
        line_query = brand_line_query(query)
        if line_query:
            score = max(
                score,
                candidate_prefetch_score(line_query, {"title": slug_title, "url": url}),
            )
    q_vols = extract_volumes(query)
    u_vols = extract_volumes(vol_slug)
    if q_vols and u_vols:
        if volumes_equal(q_vols[0], u_vols[0]):
            score += 0.12
        else:
            score -= 0.1
    q_kit = bool(_SITEMAP_KIT_RE.search(normalize_text(query)))
    if _SITEMAP_KIT_RE.search(url) and not q_kit:
        score -= 0.28
    if line_tokens:
        line_hits = sum(1 for t in line_tokens if t in tokens or t in joined)
        score *= 0.6 + 0.4 * (line_hits / len(line_tokens))
    return max(0.0, min(1.15, score))


def sitemap_brand_presence(site: SiteConfig, brand: str) -> Optional[bool]:
    """True/False за sitemap; None — sitemap не завантажився."""
    if not site.sitemap_urls or not brand:
        return None
    urls = load_site_sitemap_urls(site)
    if urls is None:
        return None
    patterns = _sitemap_brand_patterns(brand)
    if not patterns:
        # Fallback: точний compact бренду з extract_brand.
        compact = normalize_text(fold_diacritics(brand)).replace(" ", "")
        if len(compact) < 4:
            return None
        patterns = [(compact, ())]
    return any(_sitemap_url_has_brand(url, patterns) for url in urls)


def find_sitemap_results(site: SiteConfig, query: str, debug: bool = False, limit: int = 8) -> Optional[list]:
    """Кандидати з sitemap (без цін). None — sitemap недоступний; [] — бренд/товар не знайдено."""
    if not site.sitemap_urls:
        return None
    urls = load_site_sitemap_urls(site)
    if urls is None:
        if debug:
            print(f"    [debug] {site.name}: sitemap не завантажився")
        return None
    patterns = _sitemap_brand_patterns(query)
    if not patterns:
        return []
    brand_compacts = {c for c, _ in patterns}
    name_tokens = _sitemap_name_tokens(query, brand_compacts)
    line_tokens = _sitemap_line_tokens(name_tokens)
    scored: list[tuple[float, str]] = []
    for url in urls:
        if not _sitemap_url_has_brand(url, patterns):
            continue
        score = _sitemap_score_url(query, url, name_tokens, line_tokens)
        if score < SITEMAP_MIN_SCORE:
            continue
        scored.append((score, url))
    scored.sort(key=lambda item: item[0], reverse=True)
    out = []
    seen_keys: set[str] = set()
    best = scored[0][0] if scored else 0.0
    for score, url in scored:
        if best and score < best - 0.22:
            break
        key = _sitemap_dedupe_key(url)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        title = url_volume_text(url).strip() or slug_text(url).strip() or url
        out.append({"title": title, "url": url, "from_sitemap": True, "sitemap_score": round(score, 3)})
        if len(out) >= limit:
            break
    if debug:
        print(f"    [debug] {site.name}: sitemap → {len(out)} кандидатів (з {len(urls)} URL)")
    return out


def site_carries_brand(site: SiteConfig, query: str, samples: tuple = (), debug: bool = False) -> Optional[bool]:
    """Чи продає магазин цей бренд.

    True — знайшли товари з брендом (пошук або каталог бренду).
    False — пошук за назвою бренду відповів, але Sesderma немає (порожньо / «не знайдено»).
    None — сайт не відповів або пошук ненадійний (не можна стверджувати «немає»).
    """
    del samples  # лише alias бренду; довгі назви SKU на зламаному пошуку давали хибне «ні»
    brand = extract_brand(query)
    if not brand:
        return None
    key = (site.name, brand)
    with _LISTING_GUARD:
        lock = _PRESENCE_LOCKS.setdefault(key, threading.Lock())
        inflight = _PRESENCE_INFLIGHT.get(key)
        if inflight is None and key not in _PRESENCE_CACHE:
            inflight = threading.Event()
            _PRESENCE_INFLIGHT[key] = inflight
            owner = True
        else:
            owner = False
    if not owner:
        if inflight is not None:
            inflight.wait(timeout=SITE_CALL_BUDGET)
        with lock:
            if key in _PRESENCE_CACHE:
                return _PRESENCE_CACHE[key]
        return None
    try:
        result: Optional[bool] = None
        if site.sitemap_urls:
            sm = sitemap_brand_presence(site, brand)
            if sm is True:
                result = True
            elif sm is False and site.sitemap_prefer:
                result = False
        if result is None and site.kind == "brand_catalog" and brand_listing(site, brand, debug=debug):
            result = True
        if result is None:
            aliases = BRAND_ALIASES.get(brand, [brand])
            probes = list(dict.fromkeys([brand, *aliases[:3]]))
            if brand == "sesderma":
                probes.append("сесдерма")
            got_response = False
            saw_confirmed_empty = False
            saw_unrelated_hits = False
            for probe in probes:
                if _site_budget_exceeded():
                    break
                items = raw_search(site, probe, debug=debug, exhaustive=False)
                if items is None:
                    continue
                got_response = True
                def _presence_hit(it) -> bool:
                    if isinstance(it, dict):
                        title = it.get("title") or ""
                        href = it.get("url") or ""
                    else:
                        title, href = "", it or ""
                    if _is_junk_product_title(title) or _is_search_or_listing_url(href):
                        return False
                    return brand_matches(query, title, href)

                if any(_presence_hit(it) for it in items):
                    result = True
                    break
                if not items:
                    saw_confirmed_empty = True
                else:
                    # Чужі картки на ім'я бренду не доводять, що бренду немає:
                    # пошук «Abril» ловить інші товари, а точна назва ще знаходиться.
                    saw_unrelated_hits = True
            if result is None:
                if got_response and saw_confirmed_empty and not saw_unrelated_hits:
                    result = False
                elif got_response and site.kind in ("live_search", "woocommerce") and not saw_unrelated_hits:
                    # JSON-пошук: порожній список — реальна відсутність бренду.
                    result = False
                else:
                    # Чужі картки на коротке імʼя бренду не означають, що точного SKU немає:
                    # пошук «Abril» ловить APRILSKIN, а повна назва ще може знайтися.
                    result = None
        with lock:
            _PRESENCE_CACHE[key] = result
        return result
    finally:
        with _LISTING_GUARD:
            _PRESENCE_INFLIGHT.pop(key, None)
        inflight.set()


def parse_microdata_products(site: SiteConfig, soup) -> list:
    """Товари зі schema.org/Product у мікророзмітці (так віддає видачу Епіцентр)."""
    items, seen = [], set()
    for node in soup.select("[itemscope][itemtype]"):
        if not str(node.get("itemtype") or "").rstrip("/").endswith("Product"):
            continue
        title = ""
        for el in node.select("[itemprop=name]"):
            if el.find_parent(attrs={"itemprop": "potentialAction"}):
                continue
            text = el.get_text(" ", strip=True)
            if text and len(text) > 3:
                title = clean_title(text)
                break
        link = node.select_one("a[itemprop=url][href]") or node.select_one("[itemprop=url][href]")
        href = (link.get("href") if link else "") or ""
        if not href or not title:
            continue
        url = normalize_product_url(urljoin(site.base_url, href))
        if url in seen:
            continue
        prices = []
        for pr in node.select("[itemprop=price]"):
            spec = pr.find_parent(attrs={"itemprop": "priceSpecification"})
            if spec is not None:
                ptype = spec.select_one("[itemprop=priceType]")
                if ptype is not None and "Strikethrough" in (ptype.get("content") or ""):
                    continue
            price = valid_price(pr.get("content") or pr.get("value") or pr.get_text(" ", strip=True))
            if price is not None:
                prices.append(price)
        if not prices:
            continue
        avail = node.select_one("[itemprop=availability]")
        availability = ""
        if avail is not None:
            availability = avail.get("content") or avail.get("href") or ""
        img = node.select_one("img[itemprop=image], [itemprop=image]")
        image = None
        if img is not None:
            image = img.get("src") or img.get("content") or img.get("href")
            if image:
                image = urljoin(site.base_url, image)
        seen.add(url)
        items.append({
            "title": title,
            "price": min(prices),
            "url": url,
            "image": image,
            "in_stock": "OutOfStock" not in availability,
            "preloaded": True,
        })
    if items:
        return items
    # Епіцентр інколи віддає картки без itemscope: назва в [data-product-card-name], ціна поруч у тексті.
    for name_el in soup.select("[data-product-card-name]"):
        title = clean_title(name_el.get_text(" ", strip=True))
        node = name_el
        link = name_el.find("a", href=True)
        blob = ""
        for _ in range(5):
            node = node.parent
            if node is None:
                break
            if link is None:
                link = node.find("a", href=True)
            blob = node.get_text(" ", strip=True)
            if len(blob) > 420:
                break
        href = (link.get("href") if link else "") or ""
        if not title or "/shop/" not in href:
            continue
        url = normalize_product_url(urljoin(site.base_url, href))
        if url in seen:
            continue
        unit = re.search(r"(\d[\d\s]{0,8})\s*₴\s*/", blob)
        price = valid_price(unit.group(1)) if unit else None
        if price is None:
            nums = [valid_price(n) for n in re.findall(r"(\d[\d\s]{0,8})\s*₴", blob)]
            nums = [n for n in nums if n]
            price = min(nums) if nums else None
        if price is None:
            continue
        seen.add(url)
        items.append({
            "title": title,
            "price": price,
            "url": url,
            "image": None,
            "in_stock": True,
            "preloaded": True,
        })
    if not items:
        # Ціни інколи є лише в JSON-LD (Organization.owns → Product), без мікророзмітки карток.
        items = parse_jsonld_list(site, soup)
    return items


def find_microdata_results(site: SiteConfig, query: str, debug: bool = False) -> list | None:
    products, seen = [], set()
    responded = False
    silent = [0]
    for q in query_variants(query):
        opened = False
        for pattern in site.search_url_patterns:
            soup = fetch(pattern.format(q=quote(q)), debug=debug)
            if soup is None:
                continue
            opened = True
            responded = True
            cards = parse_microdata_products(site, soup)
            if debug:
                print(f"    [debug] {site.name} «{q}» — {len(cards)} карток мікророзмітки")
            for card in cards:
                if card["url"] not in seen:
                    seen.add(card["url"])
                    products.append(card)
            if cards:
                break
        if results_good_enough(site, query, products):
            return products
        if _stop_silent_variants(opened, silent):
            break
    if not responded:
        return None
    return products


def raw_search(site: SiteConfig, query: str, debug: bool = False, exhaustive: bool = True):
    """Один запит до пошуку сайту без варіантів (для перевірки бренду). None — сайт не відповів."""
    if site.kind == "microdata":
        for pattern in site.search_url_patterns:
            soup = fetch(pattern.format(q=quote(query)), debug=debug)
            if soup is not None:
                return parse_microdata_products(site, soup)
        return None
    if site.kind == "jsonld":
        for pattern in site.search_url_patterns:
            soup = fetch(pattern.format(q=quote(query)), debug=debug)
            if soup is not None:
                cards = parse_jsonld_list(site, soup)
                if not cards:
                    cards = parse_microdata_products(site, soup)
                return cards
        return None
    if site.kind in ("cards", "brand_catalog") and (site.search_url_patterns or site.search_post_url):
        for _url, soup in _iter_search_pages(site, query, debug=debug):
            return parse_cards(site, soup)
        return None
    if site.kind == "brand_catalog":
        return []
    if site.kind == "woocommerce" and site.api_url:
        data = fetch_text(site.api_url.format(q=quote(query)), debug=debug,
                          extra_headers={"Accept": "application/json"}, as_json=True)
        if isinstance(data, list):
            return [{"title": _woo_product_title(it), "url": it.get("permalink") or ""} for it in data]
    if site.kind == "live_search" and site.api_url:
        data = fetch_text(site.api_url.format(q=quote(query)), debug=debug, extra_headers={
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }, as_json=True)
        if isinstance(data, (dict, list)):
            rows = _live_search_rows(data)
            out = []
            for it in rows:
                if not isinstance(it, dict):
                    continue
                raw_name = it.get("name") or it.get("title") or it.get("product_name") or ""
                title = BeautifulSoup(str(raw_name), "lxml").get_text(" ", strip=True)
                href = it.get("url") or it.get("href") or it.get("link") or it.get("permalink") or ""
                if not href:
                    continue
                out.append({"title": title, "url": href})
            return out
    responded = False
    for pattern in site.search_url_patterns:
        soup = fetch(pattern.format(q=quote(query)), debug=debug)
        if soup is None:
            continue
        responded = True
        items = collect_result_links(site, soup)
        if items:
            return items
    return [] if responded else None


def _find_primary_search_results(site: SiteConfig, query: str, debug: bool = False):
    if site.kind == "woocommerce" and site.api_url:
        return find_woocommerce_results(site, query, debug=debug)
    if site.kind == "live_search" and site.api_url:
        return find_live_search_results(site, query, debug=debug)
    if site.kind == "cards":
        return find_card_results(site, query, debug=debug)
    if site.kind == "jsonld":
        return find_jsonld_results(site, query, debug=debug)
    if site.kind == "microdata":
        return find_microdata_results(site, query, debug=debug)
    if site.kind == "brand_catalog":
        listing = brand_listing(site, extract_brand(query), debug=debug)
        if listing:
            return listing
        if site.search_url_patterns:
            return find_card_results(site, query, debug=debug)
        return listing
    return find_html_search_results(site, query, debug=debug)


def _search_needs_sitemap_fallback(site: SiteConfig, query: str, results) -> bool:
    """Звичайний пошук порожній / не відповів / лише шум без бренду чи слабкий prefetch."""
    if results is None or not results:
        return True
    if results_good_enough(site, query, results):
        return False
    branded = []
    for item in results:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or ""
        url = item.get("url") or ""
        if not brand_matches(query, title, url):
            continue
        if candidate_prefetch_score(query, item) >= float(site.min_similarity) * 0.85:
            branded.append(item)
    return not branded


def find_search_results(site: SiteConfig, query: str, debug: bool = False):
    """Пошук сайту + sitemap: prefer спочатку, інакше sitemap як фолбек при слабкій видачі."""
    sitemap_tried = False
    # True лише коли sitemap завантажився і точно не дав кандидатів ([]), не коли впав (None).
    sitemap_confirmed_miss = False
    if site.sitemap_urls and site.sitemap_prefer:
        sitemap_hits = find_sitemap_results(site, query, debug=debug)
        sitemap_tried = True
        if sitemap_hits:
            return sitemap_hits
        sitemap_confirmed_miss = sitemap_hits is not None
        # [] / None — далі звичайний пошук.

    primary = _find_primary_search_results(site, query, debug=debug)

    if site.sitemap_urls and _search_needs_sitemap_fallback(site, query, primary):
        if not sitemap_tried:
            sitemap_hits = find_sitemap_results(site, query, debug=debug)
            if sitemap_hits:
                if debug:
                    print(f"    [debug] {site.name}: sitemap fallback → {len(sitemap_hits)} кандидатів")
                return sitemap_hits
        elif sitemap_confirmed_miss and site.sitemap_prefer:
            # Батьківська картка лінійки в пошуку важливіша за порожній sitemap:
            # сила SKU часто сидить у варіантах, а не в URL.
            if primary and _search_has_parent_line(query, primary):
                return primary
            # Sitemap уже проглянув каталог — не підміняємо «немає SKU» шумними картками пошуку.
            return [] if primary is not None else None
    return primary


def _search_has_parent_line(query: str, results: list) -> bool:
    line_tokens = [
        token
        for token in _latin_tokens(identity_query(query) or query, _brand_tokens(query))
        if not token.isdigit() and len(token) >= 5
    ]
    if not line_tokens:
        return False
    for item in results or []:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or ""
        url = item.get("url") or ""
        if not brand_matches(query, title, url):
            continue
        hay = normalize_text(f"{title} {slug_text(url)}")
        compact = hay.replace(" ", "")
        if all(token in hay or token in compact for token in line_tokens):
            return True
    return False


def dedupe_title_repetition(title: str) -> str:
    """Прибирає дубль фрази, коли назву зібрано з кількох селекторів."""
    text = re.sub(r"\s+", " ", (title or "").strip())
    if not text:
        return text
    words = text.split()
    n = len(words)
    for span in range(n // 2, 2, -1):
        if words[:span] == words[span : 2 * span]:
            return " ".join(words[:span])
    for span in range(min(14, n // 2), 3, -1):
        chunk = " ".join(words[:span])
        if len(chunk) < 12:
            continue
        first = text.find(chunk)
        second = text.find(chunk, first + len(chunk))
        if second > 0:
            merged = (text[:second] + text[second + len(chunk) :]).strip()
            merged = re.sub(r"\s+", " ", merged)
            if merged != text:
                return merged
    return text


def clean_title(title: str) -> str:
    """Прибирає типове маркетингове сміття з заголовків сторінок товару."""
    title = dedupe_title_repetition((title or "").replace("ᐉ", "").strip())
    title = re.sub(r"\s*\(\d{6,}\)\s*$", "", title)
    cut_markers = [
        " - купити", " – купити", " - Купити", " – Купити",
        " ➤ Купити", " ➤ Купить",
        " | Інтернет-магазин", " | Интернет-магазин",
        " | A’s Laboratory", " | A's Laboratory",
        " | Інтернет магазин",
        " купити в Києві", " купити за найкращою",
        " – купити за",
    ]
    lower = title.lower()
    cut_at = None
    for sep in cut_markers:
        idx = lower.find(sep.lower())
        if idx > 0 and (cut_at is None or idx < cut_at):
            cut_at = idx
    if cut_at is not None:
        title = title[:cut_at]
    return title.strip(" -–—|")


def parse_price(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[\xa0\u202f\u2009\u2007]|&nbsp;|&thinsp;", " ", text)
    # 1,053.00 або 12,500 — кома як роздільник тисяч (Shopify). Інакше кома лишається десятковою: 1053,50.
    thousands = re.search(r"(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?)", text)
    if thousands:
        try:
            return float(thousands.group(1).replace(",", ""))
        except ValueError:
            return None
    # «30 мл 3 250 ₴»: обʼєм не ціна. Сума з валютою надійніша за перше число.
    currency = re.findall(
        r"(\d[\d\s]{0,8}(?:[.,]\d{1,2})?)\s*(?:грн|₴|uah)",
        text,
        flags=re.IGNORECASE,
    )
    priced: list[float] = []
    for raw in currency:
        try:
            priced.append(float(raw.replace(" ", "").replace(",", ".")))
        except ValueError:
            continue
    for price in priced:
        if price > 0:
            return price
    # Кілька чисел («0 ₴ 2 022 ₴» або «1450 грн 1700 грн») — перше валідне > 0
    # (акційна / поточна зазвичай йде першою; 0 з old-price пропускаємо).
    cleaned = VOLUME_RE.sub(" ", text)
    matches = re.findall(r"(\d[\d\s]{0,8}(?:[.,]\d{1,2})?)", cleaned)
    parsed: list[float] = []
    for raw in matches:
        try:
            parsed.append(float(raw.replace(" ", "").replace(",", ".")))
        except ValueError:
            continue
    for price in parsed:
        if price > 0:
            return price
    return parsed[-1] if parsed else None


def _normalize_volume_unit(unit: str) -> Optional[str]:
    raw = (unit or "").lower()
    norm = UNIT_MAP.get(raw)
    if norm:
        return norm
    if raw.startswith(("капсул", "capsule", "таблет", "tablet", "пігул")):
        return "pcs"
    return None


def extract_volumes(text: str) -> list:
    found = []
    seen = set()

    def _add(value: float, unit: str) -> None:
        key = (value, unit)
        if key not in seen:
            seen.add(key)
            found.append(key)

    for amount, unit in VOLUME_RE.findall(text or ""):
        try:
            value = float(amount.replace(",", "."))
        except ValueError:
            continue
        norm = _normalize_volume_unit(unit)
        if not norm:
            continue
        _add(value, norm)
    # «1 л» / «0,5 літра» → мл, щоб збігалось з «1000 мл» / «500 мл» у фіда.
    for amount in LITER_RE.findall(text or ""):
        try:
            value = float(amount.replace(",", "."))
        except ValueError:
            continue
        if 0 < value <= 20:
            _add(value * 1000, "ml")
    return found


def format_volume(volume) -> Optional[str]:
    if not volume:
        return None
    value, unit = volume
    if value.is_integer():
        amount = str(int(value))
    else:
        amount = str(value).replace(".", ",")
    return f"{amount} {UNIT_LABEL.get(unit, unit)}"


def _volume_family(unit: str) -> str:
    unit = (unit or "").lower()
    if unit in {"ml", "мл", "g", "г", "gr"}:
        return "fill"
    return unit


def _same_fill(a, b) -> bool:
    """100 ml і 100 g / 105 g — та сама банка, магазини пишуть одиницю по-різному."""
    if not a or not b:
        return False
    if _volume_family(a[1]) != "fill" or _volume_family(b[1]) != "fill":
        return False
    gap = abs(a[0] - b[0])
    return gap <= max(8.0, 0.1 * max(a[0], b[0]))


def volumes_equal(a, b) -> bool:
    if not a or not b:
        return False
    if abs(a[0] - b[0]) < 0.001 and a[1] == b[1]:
        return True
    return _same_fill(a, b)


def spf_values(text: str) -> set:
    """Усі SPF з назви. «SPF 6/15/50» містить і 50, не лише перше число."""
    found = set()
    blob = text or ""
    for match in SPF_LIST_RE.finditer(blob):
        found.update(int(part) for part in re.findall(r"\d+", match.group(1)))
    for match in SPF_RE.finditer(blob):
        found.add(int(match.group(1)))
    return found


def extract_specs(text: str) -> dict:
    percents = []
    for raw in PERCENT_RE.findall(text or ""):
        try:
            percents.append(float(raw.replace(",", ".")))
        except ValueError:
            continue
    values = spf_values(text or "")
    spf = None
    spf_match = SPF_RE.search(text or "")
    if spf_match:
        spf = int(spf_match.group(1))
    elif values:
        spf = min(values)
    return {
        "percents": percents,
        "spf": spf,
        "spf_values": sorted(values),
        "volumes": extract_volumes(text),
    }


def extract_jsonld_product(soup):
    """Повертає (name, price, image) з JSON-LD schema.org/Product."""
    name, price, image = None, None, None

    def walk(item):
        nonlocal name, price, image
        if not isinstance(item, dict):
            return
        if item.get("@graph"):
            for nested in item["@graph"]:
                walk(nested)
            return
        types = item.get("@type", "")
        if types != "Product" and "Product" not in str(types):
            return
        if item.get("name") and not name:
            name = item.get("name")
        offers = item.get("offers")
        offer_price = None
        offer_name = None
        if isinstance(offers, dict):
            offer_price = offers.get("price") or offers.get("lowPrice")
            offer_name = offers.get("name")
        elif isinstance(offers, list) and offers:
            named = [
                offer for offer in offers
                if isinstance(offer, dict) and extract_volumes(str(offer.get("name") or ""))
            ]
            chosen = named[0] if len(named) == 1 else offers[0]
            if isinstance(chosen, dict):
                offer_price = chosen.get("price") or chosen.get("lowPrice")
                offer_name = chosen.get("name")
        if (
            offer_name
            and extract_volumes(str(offer_name))
            and not extract_volumes(str(item.get("name") or ""))
        ):
            name = str(offer_name)
        parsed = parse_price(offer_price)
        if parsed is not None:
            price = parsed
        img = item.get("image")
        picked = pick_image_url(img)
        if picked:
            image = picked

    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            walk(item)
            if name and price is not None and image:
                return name, price, image
    return name, price, image


def pick_image_url(value) -> Optional[str]:
    candidates = []
    if isinstance(value, str):
        candidates = [value]
    elif isinstance(value, dict):
        candidates = [value.get("url") or value.get("src") or value.get("contentUrl") or ""]
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                candidates.append(item)
            elif isinstance(item, dict):
                candidates.append(item.get("url") or item.get("src") or item.get("contentUrl") or "")
    for url in candidates:
        url = (url or "").strip()
        if url and not LOGO_RE.search(url):
            return url
    return None


def collect_page_titles(soup) -> list:
    titles = []
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        titles.append(h1.get_text(" ", strip=True))
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        titles.append(og_title["content"])
    if soup.title:
        titles.append(soup.title.get_text(strip=True))
    cleaned, seen = [], set()
    for title in titles:
        title = clean_title(title)
        if title and title not in seen:
            seen.add(title)
            cleaned.append(title)
    return cleaned


def pick_best_title(titles: list, query: str, fallback: str) -> str:
    if not titles:
        return fallback
    if not query:
        return titles[0]
    best = titles[0]
    best_score = similarity(query, best)
    for title in titles[1:]:
        score = similarity(query, title)
        if score > best_score + 0.03:
            best, best_score = title, score
    return best


def extract_page_image(soup, page_url: str, jsonld_image: Optional[str] = None) -> Optional[str]:
    candidates = []
    if jsonld_image:
        candidates.append(jsonld_image)
    for prop in ("og:image", "og:image:secure_url", "twitter:image"):
        tag = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if tag and tag.get("content"):
            candidates.append(tag["content"])
    for sel in (
        ".product-image img",
        ".product-photo img",
        ".thumbnails a",
        "a.thumbnail img",
        "#content .image img",
        ".product-info img",
        "img.product-image",
    ):
        for node in soup.select(sel)[:4]:
            src = node.get("href") or node.get("src") or node.get("data-src") or node.get("content")
            if src:
                candidates.append(src)
    for url in candidates:
        full = urljoin(page_url, url.strip())
        if full.startswith("http") and not LOGO_RE.search(full):
            return full
    return None


def extract_visible_price(soup) -> Optional[float]:
    scopes = [
        soup.select_one(
            ".product-info, #product, .product-page, .tb_product, "
            ".product-details, .product-essential, .info-section"
        ),
        soup,
    ]
    selectors = (
        ".info-section__price",
        ".price-original",
        "span[itemprop='price']",
        "meta[itemprop='price']",
        ".price-new",
        ".autocalc-product-special",
        ".autocalc-product-price",
        ".product-price .price",
        ".product-item__price-new",
        "p.price",
    )
    seen = set()
    for scope in scopes:
        if scope is None or id(scope) in seen:
            continue
        seen.add(id(scope))
        for sel in selectors:
            node = scope.select_one(sel)
            if node is None:
                continue
            raw = node.get("content") or node.get_text(" ", strip=True)
            price = valid_price(raw)
            if price is not None:
                return price
    return None


def _node_price(node) -> Optional[float]:
    if node is None:
        return None
    prices = []
    for attr in ("data-minprice", "data-price", "data-price-value", "content"):
        raw = node.get(attr)
        if not raw:
            continue
        price = valid_price(raw)
        if price is not None:
            prices.append(price)
    if not prices:
        return None
    # data-price інколи є старою ціною, а data-minprice — тією, що на картці.
    return min(prices)


def volume_choices(node) -> list:
    """Розміри, які сайт показує не в назві: option у списку (Krasota) або вкладки SKU (Beautis)."""
    if node is None:
        return []
    found = []
    seen = set()

    def add(text: str, price, active: bool, url: str = "") -> None:
        volumes = extract_volumes(text or "")
        if not volumes:
            return
        volume_raw = volumes[0]
        key = (volume_raw, price)
        if key in seen:
            return
        seen.add(key)
        choice = {
            "volume": format_volume(volume_raw),
            "volume_raw": volume_raw,
            "packaging": parse_packaging(text or ""),
            "price": price,
            "active": bool(active),
            "label": (text or "")[:90],
        }
        if url:
            choice["url"] = url
        found.append(choice)

    for opt in node.select("select option"):
        text = re.sub(r"\s+", " ", opt.get_text(" ", strip=True))
        price = _node_price(opt)
        if price is None:
            match = PRICE_IN_TEXT_RE.search(text)
            price = valid_price(match.group(1)) if match else None
        active = opt.has_attr("selected") or "active" in (opt.get("class") or [])
        add(text, price, active)
    for item in node.select(".sku-tabs-header__item"):
        label = item.select_one("a") or item
        text = re.sub(r"\s+", " ", label.get_text(" ", strip=True))
        price = _node_price(item.select_one("[data-price]"))
        active = "active" in (item.get("class") or []) or item.select_one("input[checked]") is not None
        add(text, price, active)
    for button in node.select(".sku-list button"):
        text = re.sub(r"\s+", " ", button.get_text(" ", strip=True))
        sku_id = (button.get("data-sku-id") or "").strip()
        price = None
        if sku_id:
            price_node = node.select_one(f".price-sku_{sku_id} .new-price, .price-sku_{sku_id}")
            if price_node is not None:
                price = valid_price(price_node.get_text(" ", strip=True))
        add(text, price, "selected" in (button.get("class") or []))
    for block in node.select(".product-variation"):
        size_node = block.select_one(".product-sizes")
        text = re.sub(r"\s+", " ", size_node.get_text(" ", strip=True)) if size_node else ""
        price_node = block.select_one(".final-price, .new-price")
        price = valid_price(price_node.get_text(" ", strip=True)) if price_node else None
        link = block.select_one("a[href]")
        add(text, price, False, (link.get("href") if link else "") or "")
    return found


def extract_options(soup) -> list:
    options = []
    seen = set()
    scope = soup.select_one(
        ".product-info, .product-variants, #product, .product-details, "
        ".product-page, .tb_product, .options"
    ) or soup
    nodes = scope.select(
        "select option, .options label, .product-options label, .radio label, "
        ".form-group option, .products-item__select option"
    )
    for node in nodes:
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
        if len(text) < 2 or len(text) > 120:
            continue
        volumes = extract_volumes(text)
        packaging = parse_packaging(text)
        if not volumes and not packaging:
            continue
        price = None
        price_match = PRICE_IN_TEXT_RE.search(text)
        if price_match:
            price = valid_price(price_match.group(1))
        active = "active" in (node.get("class") or []) or node.has_attr("selected")
        volume_raw = volumes[0] if volumes else None
        key = (volume_raw, packaging, price, text.lower())
        if key in seen:
            continue
        seen.add(key)
        options.append(
            {
                "volume": format_volume(volume_raw) if volume_raw else None,
                "volume_raw": volume_raw,
                "packaging": packaging,
                "price": price,
                "active": active,
                "label": text[:90],
            }
        )
    for choice in volume_choices(scope):
        key = (
            choice.get("volume_raw"),
            choice.get("packaging"),
            choice.get("price"),
            (choice.get("label") or "").lower(),
        )
        if key in seen:
            continue
        seen.add(key)
        options.append(choice)
    return options


def apply_matching_option(product: dict, query_volume) -> dict:
    if not query_volume:
        return product
    options = product.get("options") or []
    current = product.get("volume_raw")
    if current and volumes_equal(current, query_volume):
        product["volume_match"] = "exact"
        return product
    if (
        current
        and query_volume
        and query_volume[1] == "pcs"
        and query_volume[0] == 1
        and current[1] in ("ml", "g")
        and "mask" in product_kinds(product.get("title") or "")
    ):
        product["volume_match"] = "exact"
        return product
    for option in options:
        if not volumes_equal(option.get("volume_raw"), query_volume):
            continue
        if option.get("price") is not None:
            product["volume"] = option["volume"]
            product["volume_raw"] = option["volume_raw"]
            product["volume_match"] = "exact"
            product["price"] = option["price"]
            product["price_note"] = f"ціна для {option['volume']}"
            if option.get("url"):
                product["url"] = option["url"]
            return product
        if option.get("active"):
            product["volume"] = option["volume"]
            product["volume_raw"] = option["volume_raw"]
            product["volume_match"] = "exact"
            return product
        shown = next(
            (item for item in options if item.get("active") and item.get("volume_raw")),
            None,
        )
        if shown:
            product["volume"] = shown["volume"]
            product["volume_raw"] = shown["volume_raw"]
            product["volume_match"] = "mismatch"
        else:
            product["volume_match"] = "option_no_price"
        product["price_note"] = (
            f"на сторінці є {option['volume']}, але показана ціна може бути за інший обʼєм"
        )
        return product
    if current or options:
        product["volume_match"] = "mismatch"
    return product


def extract_strength_options(soup) -> list:
    """Варіанти концентрації/сили: «0,24%», «Retinal 24», окремо від обʼєму в мл."""
    options = []
    seen = set()
    nodes = []
    for item in soup.select(".product-variants .variant-item"):
        heading = item.select_one(".variant-item__title")
        heading_n = normalize_text(heading.get_text() if heading else "")
        if heading_n and not any(
            marker in heading_n
            for marker in ("концентрац", "concentration", "strength", "ретинол", "ретинал", "%")
        ):
            if not any(PERCENT_RE.search(badge.get_text() or "") for badge in item.select(".ui-badge-item")):
                continue
        nodes.extend(item.select(".ui-badge-item"))
    nodes.extend(
        soup.select(
            "select option, .variations option, .variations label, "
            ".product-options label, .swatch, [data-attribute_pa_concentration] option"
        )
    )
    for node in nodes:
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
        if len(text) < 1 or len(text) > 80:
            continue
        keys = strength_keys(text)
        if not keys and not PERCENT_RE.search(text):
            continue
        # Обʼєм «30 мл» не є силою.
        if extract_volumes(text) and not PERCENT_RE.search(text) and not _is_retinoid_text(text):
            continue
        price = None
        price_match = PRICE_IN_TEXT_RE.search(text)
        if price_match:
            price = valid_price(price_match.group(1))
        active = "active" in (node.get("class") or []) or node.has_attr("selected")
        key = (text.lower(), price, active)
        if key in seen:
            continue
        seen.add(key)
        options.append(
            {
                "label": text[:90],
                "strength_label": text[:90],
                "price": price,
                "active": active,
                "url": node.get("href") or "",
            }
        )
    return options


def apply_matching_strength(product: dict, query: str) -> dict:
    """Підставляє варіант концентрації під силу з запиту (24 ↔ 0,24%)."""
    q_keys = strength_keys(query)
    if not q_keys:
        return product
    title = product.get("title") or ""
    url = product.get("url") or ""
    options = [
        opt for opt in (product.get("options") or [])
        if opt.get("strength_label") or strength_keys(opt.get("label") or "")
    ]
    title_keys = strength_keys(title_match_text(title, url))
    if title_keys and (title_keys & q_keys):
        product["strength_match"] = "exact"
        return product
    matched = None
    for opt in options:
        label = opt.get("strength_label") or opt.get("label") or ""
        if strength_keys(label) & q_keys:
            matched = opt
            if opt.get("active") or opt.get("price") is not None:
                break
    if matched:
        label = matched.get("strength_label") or matched.get("label") or ""
        if label and label.lower() not in title.lower():
            product["title"] = f"{title} {label}".strip()
        if matched.get("price") is not None:
            product["price"] = matched["price"]
        if matched.get("url"):
            product["url"] = matched["url"]
        product["strength_match"] = "exact"
        specs = extract_specs(product["title"])
        if specs["percents"]:
            product["percents"] = specs["percents"][:4]
        return product
    if options:
        product["strength_match"] = "mismatch"
        return product
    if title_keys and not (title_keys & q_keys):
        product["strength_match"] = "mismatch"
    return product


def parse_fabo_active_variant(html: str, page_url: str) -> Optional[dict]:
    soup = BeautifulSoup(html, "lxml")
    attrs = {}
    for item in soup.select(".product-variants .variant-item"):
        title = item.select_one(".variant-item__title")
        active = item.select_one(".ui-badge-item.active")
        if title is None or active is None:
            continue
        attrs[normalize_text(title.get_text())] = active.get_text(" ", strip=True)
    volume_text = None
    packaging = None
    strength_label = None
    for key, value in attrs.items():
        if "упаков" in key or "package" in key:
            packaging = parse_packaging(value) or value
        if "об" in key or "volume" in key or "об ем" in key:
            volume_text = value
        if any(marker in key for marker in ("концентрац", "concentration", "strength", "ретинол", "ретинал")):
            strength_label = value
        elif PERCENT_RE.search(value or "") and not extract_volumes(value):
            strength_label = strength_label or value
    if not volume_text:
        for value in attrs.values():
            if extract_volumes(value):
                volume_text = value
                break
    price = extract_visible_price(soup)
    if price is None:
        price = valid_price(extract_jsonld_product(soup)[1])
    volume_raw = extract_volumes(volume_text or "")[:1]
    volume_raw = volume_raw[0] if volume_raw else None
    if price is None and not volume_raw and not packaging and not strength_label:
        return None
    label_bits = [format_volume(volume_raw) if volume_raw else None, packaging, strength_label]
    return {
        "volume": format_volume(volume_raw) if volume_raw else None,
        "volume_raw": volume_raw,
        "packaging": packaging,
        "price": price,
        "active": True,
        "label": " · ".join(bit for bit in label_bits if bit),
        "strength_label": strength_label,
        "url": page_url,
    }


def soup_has_strength_variants(html: str) -> bool:
    blob = normalize_text(html or "")
    return "концентрац" in blob


def parse_fabo_variants(html: str, page_url: str, query: str = "") -> list:
    """Збирає всі комбінації обʼєму/упаковки fabo.ua зі сторінок варіантів."""
    options = []
    seen = set()
    q_keys = strength_keys(query) if query else set()
    wants_strength = soup_has_strength_variants(html)

    def add(option: Optional[dict]):
        if not option:
            return
        if wants_strength and not option.get("strength_label"):
            return
        key = (
            option.get("volume"),
            option.get("packaging"),
            option.get("strength_label"),
            option.get("price"),
            option.get("url"),
        )
        if key in seen:
            return
        seen.add(key)
        options.append(option)

    active = parse_fabo_active_variant(html, page_url)
    add(active)
    if q_keys and active and (strength_keys(active.get("strength_label") or "") & q_keys):
        return options
    base = page_url.split("?")[0]
    current = urlparse(page_url).query
    current_id = (parse_qs(current).get("variant") or [None])[0]
    ids = []
    for vid in re.findall(r"variant=(\d+)", html):
        if vid not in ids:
            ids.append(vid)
    fetch_limit = 12 if wants_strength else 6
    for vid in ids[:fetch_limit]:
        if vid == current_id:
            continue
        variant_url = normalize_product_url(f"{base}?variant={vid}")
        page_html = fetch_text(variant_url)
        if not page_html:
            continue
        option = parse_fabo_active_variant(page_html, variant_url)
        add(option)
        if q_keys and option and (strength_keys(option.get("strength_label") or "") & q_keys):
            break
    return options


def _decoded_url(url: str) -> str:
    """%D0%BB у slug інакше стає токеном bb і чужою ознакою BB-крему."""
    text = url or ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text)
    for _ in range(2):
        nxt = unquote(text)
        if nxt == text:
            break
        text = nxt
    return text


def slug_text(url: str) -> str:
    path = urlparse(_decoded_url(url)).path
    slug = path.rstrip("/").split("/")[-1]
    slug = re.sub(r"\.[a-z0-9]+$", "", slug, flags=re.I)
    # Krasota: ...-siyanie-7.html. Короткий хвіст після слова — id картки, не сила 12h.
    slug = re.sub(r"(?<=[A-Za-z])-\d{1,2}$", "", slug)
    # Kosmetolog/Laserhouse: 118048-1-nazva. Хвіст -1- після id картки — не сила SKU.
    slug = re.sub(r"^\d{4,7}-\d{1,2}-", "", slug)
    slug = re.sub(r"\d{3,}", " ", slug)
    slug = re.sub(r"[-_]+", " ", slug)
    # Kosmetolog пише обʼєм як 30-h: це фасовка, не сила і не номер моделі.
    slug = re.sub(r"\b\d{1,4}\s*(?:ml|g|h|gr|mg)\b", " ", slug, flags=re.I)
    return re.sub(r"\s+", " ", slug).strip()


# Трансліт форми в Shopify-handle: «krem» у URL має покривати англійське Cream із фіда.
_SLUG_FORM_ALIASES = {
    "krem": "cream",
    "syrovatka": "serum",
    "syrovatky": "serum",
    "oliia": "oil",
    "oliya": "oil",
    "pinka": "foam",
    "maska": "mask",
    "ampula": "ampoule",
    "ampuly": "ampoule",
    "mylo": "soap",
    "skrab": "scrub",
    "balzam": "balm",
    "esentsiia": "essence",
    "esentsiya": "essence",
    "stik": "stick",
    "pilinh": "peel",
    "piling": "peel",
}


def slug_match_text(url: str) -> str:
    """Slug плюс англійські відповідники форми, без зайвого шуму в назві картки."""
    slug = slug_text(url).strip() if url else ""
    if not slug:
        return ""
    extras = [_SLUG_FORM_ALIASES[token] for token in slug.split() if token in _SLUG_FORM_ALIASES]
    # Femi ріже Glacé до glac у slug.
    if "glac" in slug.split() and "glace" not in slug.split():
        extras.append("glace")
    slug_tokens = slug.split()
    if any(token.startswith("azelain") for token in slug_tokens):
        extras.append("azelaic")
    if any(token.startswith(("tseramid", "ceramid")) for token in slug_tokens):
        extras.append("ceramide")
    if extras:
        return f"{slug} {' '.join(extras)}".strip()
    return slug


def title_match_text(title: str, url: str = "") -> str:
    """Назва картки плюс slug: у магазині часто лише бренд і лінійка, а SKU сидить в URL."""
    title = title or ""
    slug = slug_match_text(url)
    if not slug:
        return title
    return f"{title} {slug}".strip()


def url_volume_text(url: str) -> str:
    """Slug для обʼєму. Цифри лишаються: `slug_text` стирає 150 і 500, і 500 мл стає чужим розміром."""
    path = urlparse(_decoded_url(url)).path
    slug = path.rstrip("/").split("/")[-1]
    slug = re.sub(r"\.[a-z0-9]+$", "", slug, flags=re.I)
    return re.sub(r"[-_]+", " ", slug)


def candidate_prefetch_score(query: str, item: dict) -> float:
    title = item.get("title") or ""
    url = item.get("url") or ""
    score = max(
        product_match_score(query, title, url),
        product_match_score(query, slug_text(url)),
    )
    extras = extra_modifiers(query, title, slug_text(url))
    if extras:
        # тип засобу («спрей», «шампунь») у кириличній частині назви — не інша лінійка
        extras = _cyrillic_only_type_extras(extras, title, _title_has_full_phrase(query, title, url))
    if extras:
        score = max(0.0, score - 0.45 * min(len(extras), 2))
    return score


def extract_product_from_page(url: str, query: str = "", preloaded: Optional[dict] = None):
    """Дістає назву, ціну, фото, обʼєм і варіанти зі сторінки товару."""
    html = fetch_text(url)
    if html is None:
        if preloaded and (
            valid_price(preloaded.get("price")) is not None or preloaded.get("in_stock") is False
        ):
            return _preloaded_product(preloaded, query)
        return None
    soup = BeautifulSoup(html, "lxml")
    in_stock = preloaded.get("in_stock", True) if preloaded else True
    if _soup_out_of_stock(soup):
        in_stock = False

    jsonld_name, jsonld_price, jsonld_image = extract_jsonld_product(soup)
    titles = collect_page_titles(soup)
    if jsonld_name:
        jsonld_name = clean_title(jsonld_name)
        if jsonld_name not in titles:
            titles.insert(1 if titles else 0, jsonld_name)
    if preloaded and preloaded.get("title") and preloaded["title"] not in titles:
        titles.append(preloaded["title"])
    title = pick_best_title(titles, identity_query(query), fallback=(preloaded or {}).get("title") or url)

    visible_price = extract_visible_price(soup)
    price = valid_price(jsonld_price) or visible_price
    if price is None:
        for prop in ["og:price:amount", "product:price:amount"]:
            tag = soup.find("meta", property=prop)
            if tag and tag.get("content"):
                price = valid_price(tag["content"])
                if price is not None:
                    break
    if price is None:
        text = soup.get_text(" ", strip=True)
        matches = re.findall(r"(\d[\d\s]{0,7}(?:[.,]\d{1,2})?)\s?(?:грн|₴|UAH)", text)
        for match in matches:
            price = valid_price(match)
            if price is not None:
                break
    if price is None and preloaded:
        price = valid_price(preloaded.get("price"))
    if price is None and not in_stock and title:
        product = {
            "title": title,
            "price": None,
            "url": url,
            "image": extract_page_image(soup, url, jsonld_image) or (preloaded or {}).get("image"),
            "volume": None,
            "volume_raw": None,
            "volume_match": "unknown",
            "packaging": parse_packaging(title) or parse_packaging(url),
            "options": [],
            "percents": [],
            "spf": None,
            "in_stock": False,
            "price_note": "немає в наявності",
        }
        return finalize_product(product, query)
    if price is None:
        return None

    image = extract_page_image(soup, url, jsonld_image)
    if not image and preloaded:
        image = preloaded.get("image")

    options = extract_options(soup)
    if not any(opt.get("price") is not None for opt in options):
        ld_options = extract_jsonld_options(soup, url)
        if ld_options:
            options = ld_options
            active = next((opt for opt in ld_options if opt.get("active")), None)
            if active and active.get("price") is not None:
                price = active["price"]
    strength_options = extract_strength_options(soup)
    if strength_options:
        options = list(options) + strength_options
    if "fabo.ua" in url:
        fabo_options = parse_fabo_variants(html, url, query=query)
        if fabo_options:
            options = fabo_options + [
                opt for opt in strength_options
                if opt.get("strength_label")
            ]
    packaging = parse_packaging(title) or parse_packaging(url)
    combined_text = " ".join([title, soup.get_text(" ", strip=True)[:2000]])
    specs = extract_specs(combined_text)
    # SPF і відсотки з тексту сторінки часто належать сусіднім товарам/банерам.
    title_specs = extract_specs(title)
    specs["spf"] = title_specs["spf"]
    specs["percents"] = title_specs["percents"] or specs["percents"]
    volume_raw = None
    title_volumes = extract_volumes(title)
    if title_volumes:
        volume_raw = title_volumes[0]
    else:
        slug_volumes = extract_volumes(url_volume_text(url))
        if slug_volumes:
            volume_raw = slug_volumes[0]
    if not volume_raw and jsonld_name:
        named = extract_volumes(jsonld_name)
        if len(named) == 1:
            volume_raw = named[0]
    if not volume_raw and options:
        active = next((opt for opt in options if opt.get("active")), None)
        if active:
            volume_raw = active.get("volume_raw")

    product = {
        "title": title,
        "price": price,
        "url": url,
        "image": image,
        "volume": format_volume(volume_raw),
        "volume_raw": volume_raw,
        "volume_match": "unknown",
        "packaging": packaging,
        "options": options,
        "percents": specs["percents"][:4],
        "spf": specs["spf"],
        "in_stock": in_stock,
    }
    if not in_stock:
        product["price_note"] = "немає в наявності"
    return finalize_product(product, query)


def serialize_option(opt: dict) -> dict:
    label = opt.get("label") or option_label(opt)
    return {
        "volume": opt.get("volume"),
        "packaging": opt.get("packaging"),
        "price": opt.get("price"),
        "active": bool(opt.get("active")),
        "label": label,
        "url": opt.get("url"),
        "strength_label": opt.get("strength_label"),
    }


def option_from_product(product: dict) -> dict:
    packaging = product.get("packaging") or parse_packaging(product.get("title") or "")
    volumes = extract_volumes(product.get("volume") or product.get("title") or "")
    volume_raw = volumes[0] if volumes else None
    return {
        "volume": product.get("volume") or format_volume(volume_raw),
        "volume_raw": volume_raw,
        "packaging": packaging,
        "price": product.get("price"),
        "active": True,
        "label": " · ".join(
            bit for bit in [
                product.get("volume"),
                packaging or ("стандарт" if not is_refill_product(product) else "Refill"),
            ] if bit
        ),
        "url": product.get("url"),
    }


def dedupe_options(options: list) -> list:
    unique, seen = [], set()
    for opt in options:
        if not opt:
            continue
        key = (
            opt.get("volume") or "",
            (opt.get("packaging") or "").lower(),
            (opt.get("strength_label") or "").lower(),
            opt.get("price"),
        )
        if key in seen:
            # Prefer the copy that has a product URL.
            if opt.get("url"):
                for idx, existing in enumerate(unique):
                    existing_key = (
                        existing.get("volume") or "",
                        (existing.get("packaging") or "").lower(),
                        existing.get("price"),
                    )
                    if existing_key == key and not existing.get("url"):
                        unique[idx] = opt
                        break
            continue
        if (
            not opt.get("volume")
            and not opt.get("packaging")
            and not opt.get("strength_label")
            and opt.get("price") is None
        ):
            continue
        seen.add(key)
        unique.append(opt)
    return unique


def prefer_option(query: str, options: list) -> Optional[dict]:
    if not options:
        return None
    query_volume = extract_specs(query)["volumes"]
    query_volume = query_volume[0] if query_volume else None
    want_refill = bool(parse_packaging(query) == "Refill")
    q_strength = strength_keys(query)
    if q_strength:
        strength_opts = []
        unlabeled = []
        for opt in options:
            label = opt.get("strength_label") or opt.get("label") or ""
            keys = strength_keys(label)
            if keys & q_strength:
                strength_opts.append(opt)
            elif not keys:
                unlabeled.append(opt)
        if strength_opts:
            options = strength_opts
        elif any(strength_keys(opt.get("strength_label") or opt.get("label") or "") for opt in options):
            return None
        elif unlabeled:
            options = unlabeled
    ranked = []
    for opt in options:
        score = 0
        vol = opt.get("volume_raw")
        if not vol:
            extracted = extract_volumes(" ".join(filter(None, [opt.get("volume"), opt.get("label")])))
            vol = extracted[0] if extracted else None
        if query_volume and volumes_equal(vol, query_volume):
            score += 5
        packaging = (opt.get("packaging") or "").lower()
        if want_refill and packaging == "refill":
            score += 4
        elif not want_refill and packaging in {"", "стандарт", "normal"}:
            score += 3
        if opt.get("price") is not None:
            score += 1
        ranked.append((score, opt))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if query_volume:
        for _score, opt in ranked:
            vol = opt.get("volume_raw")
            if not vol:
                extracted = extract_volumes(
                    " ".join(filter(None, [opt.get("volume"), opt.get("label")]))
                )
                vol = extracted[0] if extracted else None
            if volumes_equal(vol, query_volume):
                return opt
        # Жодного розміру з запиту: не підставляти ціну «стандарт» від іншої фасовки.
        return None
    return ranked[0][1]


def same_product_line(left: dict, right: dict) -> bool:
    left_title = left.get("title") or ""
    right_title = right.get("title") or ""
    left_core = core_title_key(latin_product_name(left_title) or left_title)
    right_core = core_title_key(latin_product_name(right_title) or right_title)
    return similarity(left_core, right_core) >= 0.78


def is_refill_product(product: dict) -> bool:
    text = " ".join(
        filter(None, [product.get("title"), product.get("packaging"), product.get("url")])
    )
    return parse_packaging(text) == "Refill"


def merge_site_matches(query: str, matches: list) -> dict:
    want_refill = parse_packaging(query) == "Refill"
    primary = None
    for item in matches:
        refill = is_refill_product(item)
        if want_refill and refill:
            primary = item
            break
        if not want_refill and not refill:
            primary = item
            break
    best = dict(primary or matches[0])
    options = list(best.get("options") or [])
    options.append(option_from_product(best))
    for other in matches:
        if other is primary:
            continue
        if not same_product_line(best, other):
            continue
        options.extend(other.get("options") or [])
        options.append(option_from_product(other))
    best["options"] = dedupe_options(options)
    chosen = prefer_option(query, best["options"])
    if chosen and chosen.get("price") is not None:
        best["price"] = chosen["price"]
        best["volume"] = chosen.get("volume") or best.get("volume")
        best["packaging"] = chosen.get("packaging")
        if chosen.get("url"):
            best["url"] = chosen["url"]
            for item in matches:
                if item.get("url") == chosen.get("url") and item.get("title"):
                    best["title"] = item["title"]
                    break
        bits = [chosen.get("volume"), chosen.get("packaging") or ("стандарт" if not want_refill else None)]
        best["price_note"] = "ціна для " + " · ".join(bit for bit in bits if bit)
    return best


def finalize_product(product: dict, query: str) -> dict:
    query_specs = extract_specs(query)
    query_volume = query_specs["volumes"][0] if query_specs["volumes"] else None
    if not product.get("volume_raw"):
        title_volumes = extract_volumes(product.get("title") or "") or extract_volumes(
            url_volume_text(product.get("url") or "")
        )
        if title_volumes:
            product["volume_raw"] = title_volumes[0]
            product["volume"] = format_volume(title_volumes[0])
    if not product.get("packaging"):
        product["packaging"] = parse_packaging(product.get("title") or "")
    product = apply_matching_option(product, query_volume)
    product = apply_matching_strength(product, query)
    product["spec_notes"] = spec_notes(query_specs, product)
    product["options"] = [serialize_option(opt) for opt in dedupe_options(product.get("options") or [])]
    product.pop("volume_raw", None)
    return product


def spec_notes(query_specs: dict, product: dict) -> list:
    notes = []
    q_vol = query_specs["volumes"][0] if query_specs["volumes"] else None
    p_vol = extract_volumes(product.get("volume") or "")
    p_vol = p_vol[0] if p_vol else None
    if q_vol and p_vol:
        if volumes_equal(q_vol, p_vol):
            notes.append(f"обʼєм збігається: {format_volume(q_vol)}")
        else:
            notes.append(
                f"обʼєм інший: у запиті {format_volume(q_vol)}, у товарі {format_volume(p_vol)}"
            )
    elif q_vol and product.get("volume_match") == "unknown":
        notes.append(f"обʼєм {format_volume(q_vol)} у картці не знайдено")

    if query_specs["percents"]:
        q_set = {round(x, 3) for x in query_specs["percents"]}
        p_set = {round(x, 3) for x in (product.get("percents") or [])}
        if q_set & p_set:
            notes.append("концентрація % збігається")
        elif p_set:
            notes.append("концентрація % може відрізнятися")

    if query_specs["spf"] is not None:
        if product.get("spf") == query_specs["spf"]:
            notes.append(f"SPF {query_specs['spf']} збігається")
        elif product.get("spf"):
            notes.append(f"SPF інший: {product.get('spf')} замість {query_specs['spf']}")
    return notes


_LATIN_IN_CYRILLIC = str.maketrans({
    "a": "а", "c": "с", "e": "е", "i": "і", "o": "о", "p": "р", "x": "х", "y": "у",
})


_CYRILLIC_IN_LATIN = str.maketrans({
    "а": "a", "с": "c", "е": "e", "і": "i", "о": "o", "р": "p", "х": "x", "у": "y",
})


def _fix_mixed_script_token(token: str) -> str:
    """Змішане слово лишається в тому алфавіті, яких літер більше: Chromаctive і cироватка."""
    latin = sum(1 for ch in token if "a" <= ch <= "z")
    cyr = sum(1 for ch in token if "а" <= ch <= "я" or ch in "іїєґё")
    if latin and cyr:
        if latin >= cyr:
            return token.translate(_CYRILLIC_IN_LATIN)
        return token.translate(_LATIN_IN_CYRILLIC)
    return token


def normalize_text(text: str) -> str:
    text = fold_diacritics((text or "").lower().replace("ʼ", "'").replace("’", "'"))
    text = text.replace("α", "a").replace("™", " ").replace("®", " ").replace("©", " ")
    # Українська й російська назви одного товару: і/ї/и, є/е, ё/е, ґ/г.
    text = (
        text.replace("і", "и")
        .replace("ї", "и")
        .replace("є", "е")
        .replace("ё", "е")
        .replace("ґ", "г")
    )
    # Той самий латинський апостроф, що й у latin_product_name: l'anza → lanza.
    text = re.sub(r"(?<=[a-z])'(?=[a-z])", "", text)
    text = text.replace("мл", " ml ").replace("мг", " mg ")
    text = text.replace("nº", " no ").replace("n°", " no ").replace("№", " no ")
    text = re.sub(r"\bno\.?\s*(\d+)", r"no \1", text)
    text = re.sub(r"\bspf\s*[:\-]?\s*(\d+)\+?", r" spf \1 ", text)
    # B.IO і BIO — та сама назва лінійки.
    text = re.sub(r"\b([a-z])\.([a-z]{2,})\b", r"\1\2", text)
    text = re.sub(r"[^a-z0-9а-яіїєґё]+", " ", text)
    text = " ".join(_fix_mixed_script_token(token) for token in text.split())
    return re.sub(r"\s+", " ", text).strip()


def similarity(a: str, b: str) -> float:
    """Максимум із SequenceMatcher і покриття токенів запиту в назві товару."""
    a_n, b_n = normalize_text(a), normalize_text(b)
    if not a_n or not b_n:
        return 0.0
    seq = difflib.SequenceMatcher(None, a_n, b_n).ratio()
    query_tokens = {t for t in a_n.split() if len(t) >= 2}
    title_tokens = {t for t in b_n.split() if len(t) >= 2}
    coverage = (len(query_tokens & title_tokens) / len(query_tokens)) if query_tokens else 0.0
    contained = 1.0 if a_n in b_n else 0.0
    core = normalize_text(VOLUME_RE.sub("", a))
    if core and core in b_n:
        contained = max(contained, 0.95)
    score = max(seq, coverage, contained)
    extra = {
        t for t in title_tokens
        if t.isascii() and t.isalpha() and len(t) >= 4
        and t not in query_tokens
        and t not in PACKAGING_STOPWORDS
    }
    if extra:
        score = max(0.0, score - 0.16 * min(len(extra), 2))
    missing = {
        t for t in query_tokens
        if t.isascii() and t.isalpha() and len(t) >= 5
        and t not in title_tokens
        and t not in PACKAGING_STOPWORDS
        and t not in GENERIC_BRANDS
        and t not in QUERY_STOPWORDS
        and not any(
            alias in b_n
            for kind, aliases in KIND_TOKENS.items()
            if t in aliases
            for alias in aliases
        )
    }
    if missing:
        score = max(0.0, score - 0.18 * min(len(missing), 2))
    return score


def _brand_tokens(query: str) -> set:
    brand = extract_brand(query)
    tokens = set()
    for alias in BRAND_ALIASES.get(brand, [brand] if brand else []):
        alias_n = normalize_text(alias)
        tokens.update(alias_n.split())
        tokens.add(alias_n.replace(" ", ""))
    return tokens


def _is_retinoid_text(text: str) -> bool:
    return bool(RETINOID_STRENGTH_RE.search(text or ""))


def _retinoid_uses_scale(text: str) -> bool:
    """Crystal Retinal 24 ↔ 0,24%. Retinol 2.5% — уже звичайний відсоток, не соті."""
    if not _is_retinoid_text(text):
        return False
    blob = normalize_text(text or "")
    if "retinal" in blob or "ретинал" in blob or "ретиналь" in blob:
        return True
    percents = extract_specs(text or "")["percents"]
    return bool(percents) and min(percents) < 1


def _expand_percents_for_match(text: str) -> str:
    """«5%» → «5», ретиноїд «0,24%» → «24», щоб сила в назві збігалась із відсотком."""
    raw = text or ""
    retinoid = _is_retinoid_text(raw)

    def repl(match: re.Match) -> str:
        token = match.group(1).replace(",", ".")
        try:
            value = float(token)
        except ValueError:
            return " "
        bits: list[str] = []
        if value >= 1:
            bits.append(str(int(value)) if float(value).is_integer() else str(value).replace(".", ""))
        elif retinoid and 0 < value <= 0.25:
            hundred = value * 100.0
            nearest = round(hundred)
            if 1 <= nearest <= 25 and abs(hundred - nearest) < 0.051:
                bits.append(str(int(nearest)))
        return (" " + " ".join(bits) + " ") if bits else " "

    return PERCENT_RE.sub(repl, raw)


def _strip_non_strength_numbers(text: str) -> str:
    """3 у 3Luronic / 3-гіалуронова / 3 types — назва лінійки, не концентрація."""
    cleaned = text or ""
    # Лише злите «3Luronic» або «3-гіалуронова». «25 Hyaluronic» лишається силою.
    cleaned = re.sub(r"(?i)\b\d+luronic\b", " ", cleaned)
    cleaned = re.sub(
        r"(?i)\b\d+[-–](?:гіалурон\w*|гиалурон\w*|hyaluron\w*)",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"(?i)\b\d+\s*(?:types?|вид(?:и|ів|а|ы)?|тип(?:и|ів|а|ы|ами)?)\b", " ", cleaned)
    # «12h», «12 годин» і pH 6,0 — тривалість або кислотність, не сила SKU.
    cleaned = re.sub(r"(?i)\b\d{1,2}\s*h\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b\d{1,2}\s*(?:годин\w*|час(?:а|ов)?)\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\bph\s*\d+(?:[.,]\d+)?\b", " ", cleaned)
    # «30+30 мл» — дві фасовки, не сила 30.
    cleaned = re.sub(r"(?i)\b\d+(?:[.,]\d+)?\s*\+\s*\d+(?:[.,]\d+)?\s*(?:мл|ml|г|g)?\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b\d+\s*[-–]?\s*(?:retinol\s+system|ретинол\w*)", " ", cleaned)
    cleaned = re.sub(r"(?i)\b\d+\s*[-–]?\s*(?:in|в)\s*[-–]?\s*\d+\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b\d+\s*[-–]?\s*steps?\b", " ", cleaned)
    # Pelart R-5 / R-6 — код позиції, не концентрація 5% чи 6%.
    cleaned = re.sub(r"(?i)\b[rр]\s*-?\s*\d{1,2}\b", " ", cleaned)
    # Вік щітки і діаметр щетини не є концентрацією.
    cleaned = re.sub(r"(?i)\b\d{1,2}\s*[-–]\s*\d{1,2}\s*(?:рок\w*|рік|year\w*|лет)\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b(?:від|от|from)\s*\d{1,2}\s*(?:рок\w*|рік|year\w*|лет)\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\bd\s*\d+(?:[.,]\d+)?\s*(?:мм|mm)?\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b\d+[.,]\d+\s*(?:мм|mm)\b", " ", cleaned)
    return cleaned


def strength_keys(text: str) -> set[str]:
    """Ключі сили SKU: номер лінійки та відсоток, з урахуванням ретиноїдного 24 ↔ 0,24%."""
    raw = _strip_non_strength_numbers(text or "")
    # CHX 0.05 і CHX 205 — той самий ополіскувач, не сила 0,05%.
    raw = re.sub(
        r"\bchx\s*0[.,](\d{2})\b",
        lambda match: f" chx 2{match.group(1)} ",
        raw,
        flags=re.I,
    )
    cleaned = VOLUME_RE.sub(" ", raw)
    cleaned = SPF_RE.sub(" ", cleaned)
    keys: set[str] = set()
    retinoid = _retinoid_uses_scale(raw)
    retinoid_name = _is_retinoid_text(raw)
    for value in extract_specs(raw)["percents"]:
        keys.add(f"p:{round(float(value), 3)}")
        if value >= 1:
            keys.add(f"n:{int(value) if float(value).is_integer() else value}")
        elif retinoid and 0 < value <= 0.25:
            nearest = round(value * 100.0)
            if 1 <= nearest <= 25 and abs(value * 100.0 - nearest) < 0.051:
                keys.add(f"n:{int(nearest)}")
    # «2.5» інакше normalize_text ріже на 2 і 5, і Retinol 2.5% чіпляє чужі 2%/5%.
    for raw_decimal in re.findall(r"\d+[.,]\d+", cleaned):
        try:
            value = float(raw_decimal.replace(",", "."))
        except ValueError:
            continue
        if value <= 0 or value > 30:
            continue
        keys.add(f"n:{int(value) if float(value).is_integer() else value}")
        if retinoid and 0 < value <= 0.25:
            keys.add(f"p:{round(value, 3)}")
            nearest = round(value * 100.0)
            if 1 <= nearest <= 25 and abs(value * 100.0 - nearest) < 0.051:
                keys.add(f"n:{int(nearest)}")
    cleaned_ints = re.sub(r"\d+[.,]\d+", " ", cleaned)
    for token in normalize_text(cleaned_ints).split():
        if not token.isdigit():
            continue
        # У slug ретинолу «03» — це 0,3%, а не сила 3.
        if retinoid_name and len(token) == 2 and token.startswith("0"):
            value = int(token) / 10.0
            if 0 < value < 1:
                keys.add(f"n:{value}")
                keys.add(f"p:{round(value, 3)}")
            continue
        number = int(token)
        if 1 <= number <= 30:
            keys.add(f"n:{number}")
            if retinoid and number <= 25:
                keys.add(f"p:{round(number / 100.0, 3)}")
    return keys


_SCENT_MARKERS = {
    "apricot": ("apricot", "абрикос"),
    "cassis": ("cassis", "смородин", "currant"),
    "grapefruit": ("grapefruit", "греипфрут"),
    "bergamot": ("bergamot", "бергамот"),
    "apple": ("apple", "яблук", "яблок"),
    "watermelon": ("watermelon", "кавун", "арбуз"),
    "peach": ("peach", "персик"),
    "rose": ("rose", "троянд"),
    "lavender": ("lavender", "лаванд"),
}


def _scents_in(text: str) -> set:
    blob = f" {normalize_text(text or '')} "
    found = set()
    for name, markers in _SCENT_MARKERS.items():
        if any(normalize_text(marker) and normalize_text(marker) in blob for marker in markers):
            found.add(name)
    return found


def _scent_conflict(query: str, title: str, url: str = "") -> bool:
    """Абрикосова маска і маска зі смородиною — різні аромати однієї лінійки."""
    query_scents = _scents_in(query)
    title_scents = _scents_in(f"{title} {slug_text(url)}")
    return bool(query_scents and title_scents and query_scents.isdisjoint(title_scents))


def _duration_hours(text: str) -> set:
    blob = normalize_text(text or "")
    found = set()
    for match in re.finditer(r"\b(\d{1,2})\s*(?:h|годин\w*|час(?:а|ов)?)\b", blob):
        found.add(int(match.group(1)))
    return found


def _duration_conflict(query: str, title: str, url: str = "") -> bool:
    """12 годин і 8 годин — різна тривалість тієї самої сироватки."""
    query_hours = _duration_hours(query)
    title_hours = _duration_hours(title_match_text(title, url) if url else title)
    return bool(query_hours and title_hours and query_hours.isdisjoint(title_hours))


def strengths_compatible(query: str, title: str, url: str = "") -> bool:
    q_keys = strength_keys(query)
    t_keys = strength_keys(title_match_text(title, url) if url else title)
    if not q_keys or not t_keys:
        return True
    return bool(q_keys & t_keys)


def _scrub_match_text(text: str) -> str:
    text = text or ""
    text = re.sub(r"(?:отзыв\w*|відгук\w*|reviews?)\s*(?:\(\s*\d+\s*\))?.*$", " ", text, flags=re.IGNORECASE)
    text = PRICE_IN_TEXT_RE.sub(" ", text)
    text = re.sub(r"\b\d+\s*[xх×]\s*\d+(?:[.,]\d+)?", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:мл|ml)?\s*\+\s*\d+(?:[.,]\d+)?", " ", text, flags=re.IGNORECASE)
    text = VOLUME_RE.sub(" ", text)
    text = re.sub(r"\b(?:spf|fps)\s*[:\-]?\s*\d+\+?", " spf ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bph\s*\d+(?:[.,]\d+)?", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d\s*-?\s*retinol\s+system\b", " ", text, flags=re.IGNORECASE)
    text = _expand_percents_for_match(text)
    text = re.sub(r"\b[\w-]+\.svg\b", " ", text, flags=re.IGNORECASE)
    return text


def _canonical_token(token: str) -> str:
    if token.endswith("tm") and len(token) >= 7:
        token = token[:-2]
    return token


def _cyrillic_hint_tokens(text: str) -> set:
    blob = f" {normalize_text(text)} "
    hinted = set()
    for stem, english in CYRILLIC_HINTS.items():
        stem_n = normalize_text(stem)
        if not stem_n or f" {stem_n}" not in blob:
            continue
        if isinstance(english, tuple):
            hinted.update(english)
        else:
            hinted.add(english)
    return hinted


def _unglue_brand_token(token: str, drop: set) -> str:
    """«NatureBain» — бренд прилип до назви, лишаємо Bain."""
    for brand in sorted(drop, key=len, reverse=True):
        if len(brand) < 5 or not brand.isalpha():
            continue
        if token.startswith(brand):
            rest = token[len(brand):]
            if len(rest) >= 3 and rest.isalpha():
                return rest
    return token


def _compound_halves(token: str, other_tokens: set) -> Optional[tuple]:
    """PerfecTint ↔ Perfec + Tint, Multivitamin ↔ Multi + Vitamin."""
    compact = (token or "").replace("-", "")
    if len(compact) < 6 or not compact.isascii():
        return None
    others = {item.replace("-", "") for item in other_tokens if item}
    for left in others:
        if len(left) < 3 or not compact.startswith(left):
            continue
        right = compact[len(left):]
        if len(right) >= 3 and right in others and right != compact:
            return left, right
    return None


def _compound_part_covered(token: str, side_tokens: set, other_tokens: set) -> bool:
    """Половина розбитої назви не є іншим словом, якщо склейка є з іншого боку."""
    for other in side_tokens:
        if other == token or len(other) < 3:
            continue
        if token + other in other_tokens or other + token in other_tokens:
            return True
    return False


def _with_compound_parts(text: str, other: str) -> str:
    tokens = set(normalize_text(_scrub_match_text(text or "")).split())
    other_tokens = set(normalize_text(_scrub_match_text(other or "")).split())
    added = []
    for token in tokens:
        halves = _compound_halves(token, other_tokens)
        if halves:
            added.extend(halves)
    if not added:
        return text or ""
    return f"{text or ''} {' '.join(added)}"


def _latin_tokens(text: str, drop: set) -> list:
    tokens = []
    for token in normalize_text(_scrub_match_text(text)).split():
        if not token.isascii():
            continue
        token = _unglue_brand_token(_canonical_token(token), drop)
        if token in drop or token in BRAND_NOISE or token in MATCH_STOPWORDS:
            continue
        tokens.append(token)
        if token == "multivitamin":
            tokens.extend(["multi", "vitamin"])
    return tokens


def _cyrillic_tokens(text: str, drop: set) -> list:
    """Кириличні токени для збігу укр. назви фіда з карткою магазину."""
    stop = {
        "для", "від", "або", "та", "із", "со", "на", "по", "при", "без", "про",
        "это", "или", "при", "как", "все", "усі", "ваш", "наш",
    }
    tokens = []
    for token in normalize_text(_scrub_match_text(text)).split():
        if token.isascii() or len(token) < 4:
            continue
        if token in drop or token in stop or token in MATCH_STOPWORDS:
            continue
        tokens.append(token)
    return tokens


def _fuzzy_twin(token: str, candidates: set) -> Optional[str]:
    """Інше написання того ж слова: Epithelializing/Epithelizing, Filler/Filling, Wate/Water."""
    if len(token) < 4 or token.isdigit():
        return None
    for cand in candidates:
        if len(cand) < 4 or cand.isdigit() or abs(len(cand) - len(token)) > 3:
            continue
        short, long_ = sorted((token, cand), key=len)
        if token[:4] == cand[:4]:
            if long_.startswith(short) and len(long_) - len(short) <= 1:
                return cand
            if _stem(token) == _stem(cand) and len(_stem(token)) >= 4:
                return cand
        ratio = difflib.SequenceMatcher(None, token, cand).ratio()
        if min(len(token), len(cand)) >= 5 and abs(len(token) - len(cand)) <= 3 and ratio >= 0.72:
            return cand
        if len(token) >= 6 and len(cand) >= 6 and ratio >= 0.76:
            return cand
        if ratio >= 0.82:
            return cand
    return None


def _stem(token: str) -> str:
    for suffix in ("izing", "ising", "ing", "ers", "er", "ed", "ive", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def _token_weight(token: str) -> float:
    if token.isdigit():
        return 1.3
    if token in DESCRIPTOR_TOKENS:
        return 0.35
    if len(token) == 1:
        return 0.5
    return 1.0


def _phrase_in_title(q_tokens: list, t_tokens: list) -> bool:
    """Усі «характерні» токени запиту йдуть у назві конкурента підряд (довга назва з хвостом не заважає)."""
    core = list(q_tokens)
    # Короткий хвіст на кшталт «c vit» збігається з усією лінійкою — підсилюємо лише
    # фразу, у якій є справжнє імʼя товару (liposomal, dinamic, hydration…).
    if len(core) < 2 or not any(len(t) >= 5 and t not in DESCRIPTOR_TOKENS for t in core):
        return False
    n = len(core)
    for i in range(len(t_tokens) - n + 1):
        if t_tokens[i:i + n] == core:
            return True
    return False


def _token_set_score(
    q_tokens: list,
    t_tokens: list,
    *,
    title: str = "",
    use_cyrillic_hints: bool = True,
    extra_hints: Optional[set] = None,
) -> float:
    """F-β по токенах запиту/назви (латиниця або кирилиця)."""
    hints = set(extra_hints or ())
    if not q_tokens or (not t_tokens and not hints):
        return 0.0
    t_set = set(t_tokens)
    # VBeauty пише Moist-Cyte Therapy замість Moist-Cyte Conditioner.
    if {"moist", "cyte"} <= set(q_tokens) and "therapy" in t_set:
        t_set.add("conditioner")
    if "enhancer" in q_tokens and ("enhancer" in t_set or "enhancer" in normalize_text(title)):
        if "beauty" in t_set:
            t_set.add("enhance")
        if "enhance" in t_set:
            t_set.add("beauty")
    t_pairs = {t_tokens[i] + t_tokens[i + 1] for i in range(len(t_tokens) - 1)}
    q_pairs = {
        q_tokens[i] + q_tokens[i + 1]: (q_tokens[i], q_tokens[i + 1])
        for i in range(len(q_tokens) - 1)
    }
    t_blob = f" {normalize_text(title)} "
    hinted = set(hints)
    if use_cyrillic_hints:
        hinted.update(_cyrillic_hint_tokens(title))
    if SPF_RE.search(title or "") or SPF_FACTOR_RE.search(title or ""):
        hinted.add("sun")

    matched_q = set()
    matched_t = set()
    for token in q_tokens:
        if token in t_set:
            matched_q.add(token)
            if token in t_tokens:
                matched_t.add(token)
            elif token == "enhance" and "beauty" in t_tokens:
                matched_t.add("beauty")
            elif token == "beauty" and "enhance" in t_tokens:
                matched_t.add("enhance")
            elif token == "conditioner" and "therapy" in t_tokens and {"moist", "cyte"} <= set(q_tokens):
                matched_t.add("therapy")
            # Balm і Baume в одній картці — переклад, а не друге слово лінійки.
            matched_t.update(TOKEN_ALIASES.get(token, set()) & t_set)
            matched_t.update(cand for cand in t_set if token in TOKEN_ALIASES.get(cand, set()))
        elif token in hinted:
            matched_q.add(token)
            twin = next(iter(TOKEN_ALIASES.get(token, set()) & t_set), None)
            if twin:
                matched_t.add(twin)
            else:
                fuzzy = _fuzzy_twin(token, t_set - matched_t)
                if fuzzy:
                    matched_t.add(fuzzy)
        elif TOKEN_ALIASES.get(token, set()) & t_set:
            twin = next(iter(TOKEN_ALIASES[token] & t_set))
            matched_q.add(token)
            matched_t.add(twin)
        elif token in {"alpha", "beta", "retinol"} and "abr" in t_set and {"beta", "retinol"} <= set(q_tokens):
            matched_q.add(token)
            matched_t.add("abr")
        elif token == "abr" and {"beta", "retinol"} <= t_set:
            matched_q.add(token)
            matched_t.update({"beta", "retinol"} & t_set)
        elif len(token) == 3 and token.isalpha() and any(
            len(cand) == 3 and cand.isalpha() and cand[:2] == token[:2] and cand != token
            and sum(a != b for a, b in zip(cand, token)) == 1
            for cand in t_set
        ):
            twin = next(
                cand for cand in t_set
                if len(cand) == 3 and cand.isalpha() and cand[:2] == token[:2] and cand != token
                and sum(a != b for a, b in zip(cand, token)) == 1
            )
            matched_q.add(token)
            matched_t.add(twin)
        elif any(token in TOKEN_ALIASES.get(cand, set()) for cand in t_set):
            twin = next(cand for cand in t_set if token in TOKEN_ALIASES.get(cand, set()))
            matched_q.add(token)
            matched_t.add(twin)
        elif token in t_pairs:
            matched_q.add(token)
            for i in range(len(t_tokens) - 1):
                if t_tokens[i] + t_tokens[i + 1] == token:
                    matched_t.update({t_tokens[i], t_tokens[i + 1]})
        else:
            # Clean + Formance у запиті і Cleanformance в картці — та сама назва.
            q_set = set(q_tokens)
            joined = None
            if len(token) >= 3:
                joined = next(
                    (
                        cand for cand in t_set
                        if len(cand) >= 6 and (
                            (cand.startswith(token) and cand[len(token):] in q_set)
                            or (cand.endswith(token) and cand[:-len(token)] in q_set)
                        )
                    ),
                    None,
                )
            if joined:
                matched_q.add(token)
                matched_t.add(joined)
            else:
                twin = _fuzzy_twin(token, t_set - matched_t)
                if twin:
                    matched_q.add(token)
                    matched_t.add(twin)
                elif not token.isascii() and len(token) >= 5:
                    # Кирилиця: спільний префікс (≥5) — «пілінг»/«пілінгом», «водорост»/«водоростями»
                    for cand in t_set - matched_t:
                        if cand.isascii() or len(cand) < 5:
                            continue
                        if token[:5] == cand[:5] or (
                            len(token) >= 6 and len(cand) >= 6 and token[:6] == cand[:6]
                        ):
                            matched_q.add(token)
                            matched_t.add(cand)
                            break
    for joined, (left, right) in q_pairs.items():
        if joined in t_set:
            matched_q.update({left, right})
            matched_t.add(joined)

    positions = [i for i, t in enumerate(t_tokens) if t in matched_t]
    inner_extra = tail_extra = 0
    if positions:
        lo, hi = min(positions), max(positions)
        for i, t in enumerate(t_tokens):
            if t in matched_t or t in DESCRIPTOR_TOKENS or t in MARKETING_INSERTS or len(t) < 3:
                continue
            if lo < i < hi:
                inner_extra += 1
            else:
                tail_extra += 1

    q_weight = sum(_token_weight(t) for t in set(q_tokens))
    hit_weight = sum(_token_weight(t) for t in matched_q)
    recall = hit_weight / q_weight if q_weight else 0.0
    extra = [t for t in t_set - matched_t]
    extra_weight = sum(_token_weight(t) for t in extra)
    precision = hit_weight / (hit_weight + extra_weight) if hit_weight else 0.0
    if not recall or not precision:
        return 0.0
    beta2 = 4.0
    score = (1 + beta2) * precision * recall / (beta2 * precision + recall)
    if use_cyrillic_hints:
        score -= 0.4 * min(inner_extra, 2) + 0.04 * min(tail_extra, 3)
    else:
        # Кириличний опис між спільними словами — це переклад, а не інша лінійка.
        score -= 0.04 * min(tail_extra, 3)

    def significant(tokens):
        return [t for t in tokens if not t.isdigit() and len(t) > 2 and t not in GENERIC_FORM_TOKENS]

    lost = significant(set(q_tokens) - matched_q)
    added = significant(extra)
    shared_distinct = [
        token for token in matched_q
        if len(token) >= 5 and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
    ]
    # Укр. опис магазину часто інший («очищаючий» vs «себорегулюючий»), але унікальні слова збігаються.
    if lost and added and not (not use_cyrillic_hints and len(shared_distinct) >= 2):
        score -= 0.3 * min(len(lost), len(added), 2)
    cyr_generic = {
        "маска", "маску", "крем", "гелю", "гель", "волосся", "волосcя", "обличчя",
        "шкіри", "шкіра", "тканинна", "живильна", "тонік", "лосьйон", "шампунь",
        "сироватка", "аромакрем", "відновлююча", "відновлюючий", "відновлювальна",
    }
    shared_unique = [token for token in shared_distinct if token not in cyr_generic]
    if not use_cyrillic_hints and len(shared_unique) >= 2:
        score = max(score, 0.74)
    if _phrase_in_title(q_tokens, t_tokens) and not lost:
        score = max(score, 0.82)

    q_numbers = {t for t in q_tokens if t.isdigit()}
    t_numbers = {t for t in t_tokens if t.isdigit()}
    if q_numbers and t_numbers and not (q_numbers & t_numbers):
        score -= 0.35
    elif q_numbers and not t_numbers:
        score -= 0.3
    elif t_numbers - q_numbers and not q_numbers:
        score -= 0.25
    return max(0.0, min(1.0, score))


def product_match_score(query: str, title: str, url: str = "") -> float:
    """
    Оцінка 0…1, що назва конкурента — той самий товар, що й у запиті.
    Латинські токени (PHYTO-GOMMAGE) + кириличні з укр. назви фіда
    («рослинний пілінг»), щоб ловити UA-картки без французької назви.
    """
    drop = _brand_tokens(query)
    identity = identity_query(query) or query
    q_latin = _latin_tokens(identity, drop)
    t_latin = _latin_tokens(title, drop)
    # Be You: смак на картці підтверджує колір, а Rising Star не є іншою лінійкою.
    for color in _BE_YOU_FLAVOR_MARKERS:
        if color in q_latin and _be_you_flavor_covers(query, title, color) and color not in t_latin:
            t_latin.append(color)
    t_latin = [
        token for token in t_latin
        if not (token in {"rising", "star"} and _be_you_flavor_covers(query, title, token))
    ]
    # Код картки на кшталт «704» — не інша латинська лінійка і не привід гасити укр. назву.
    t_latin_named = [token for token in t_latin if not token.isdigit()]
    slug_hints = set(_latin_tokens(slug_match_text(url), drop)) if url else set()
    q_cyr = _cyrillic_tokens(query, drop)
    t_cyr = _cyrillic_tokens(title, drop)

    if not q_latin and not q_cyr:
        return similarity(query, title)

    latin_score = _token_set_score(
        q_latin,
        t_latin,
        title=title,
        use_cyrillic_hints=True,
        extra_hints=slug_hints,
    )
    cyr_score = _token_set_score(q_cyr, t_cyr, title=title, use_cyrillic_hints=False)

    distinct_latin = [
        token for token in q_latin
        if len(token) >= 5 and not token.isdigit()
        and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
    ]
    visible_line_tokens = [token for token in t_latin if not token.isdigit()]
    slug_line_tokens = [
        token for token in slug_hints
        if token not in t_latin and not token.isdigit()
    ]

    def _has_other_line(tokens: list) -> bool:
        return any(
            len(token) >= 5 and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
            for token in tokens
        )

    title_has_other_line = bool(distinct_latin) and _has_other_line(visible_line_tokens)
    # Трансліт української картки в URL (bioplazma, syrovatka) — не інша латинська лінійка.
    # Англійський slug іншої лінійки лишається відсіком, якщо назва картки лише загальна.
    if (
        not title_has_other_line
        and distinct_latin
        and _has_other_line(slug_line_tokens)
        and not _specific_cyrillic_confirmed(query, title)
    ):
        title_has_other_line = True
    # Slug уже несе назву з фіда: зайве Classic у картці не робить інший SKU.
    identity_for_slug = [
        token for token in distinct_latin
        if token not in _OPTIONAL_LINE_TOKENS
    ]
    if (
        title_has_other_line
        and identity_for_slug
        and all(token in slug_hints or token in set(t_latin) for token in identity_for_slug)
    ):
        title_has_other_line = False
    title_hinted = _cyrillic_hint_tokens(title)
    latin_identity_missing = bool(distinct_latin) and not any(
        token in set(t_latin) or token in title_hinted or _token_supported(token, set(t_latin), set())
        for token in distinct_latin
    )
    # Укр. опис «лосьйон проти …» не переважує іншу латинську лінійку в картці.
    if latin_identity_missing and t_latin_named:
        cyr_score = 0.0
    if not distinct_latin:
        generic_hints = {
            "face", "body", "hair", "scalp", "eye", "hand", "lip", "cream", "gel", "serum",
            "lotion", "fluid", "foam", "mask", "shampoo", "toner", "oil", "milk", "balm",
            "spray", "conditioner", "cleanser", "moisturizing", "day", "night", "set",
        }
        query_hints = _cyrillic_hint_tokens(query) - generic_hints
        title_hints = (title_hinted | set(t_latin)) - generic_hints
        if query_hints and query_hints <= title_hints:
            cyr_score = max(cyr_score, 0.74)
    if latin_score and cyr_score:
        # Обидві мови згодні — підсилюємо; інакше беремо сильнішу сторону.
        score = max(latin_score, cyr_score, 0.55 * latin_score + 0.45 * cyr_score)
    elif latin_score:
        score = latin_score
    elif cyr_score and title_has_other_line and not latin_score:
        # «Крем для волосся» збігся, але в картці інша латинська лінійка (Acumen ≠ Classic).
        score = 0.0
    elif cyr_score:
        # Укр. назва в запиті збіглась із карткою (французької в магазині немає).
        score = max(cyr_score, 0.72 if cyr_score >= 0.55 else cyr_score)
    else:
        # Латинський запит, чисто кирилична картка без спільних слів — слабкий fallback.
        score = similarity(query, title) * 0.45

    # Артикул у назві / URL конкурента — майже точний збіг.
    q_codes = {c.lower() for c in all_article_codes(query)}
    hay = f"{title} {url}".lower()
    if q_codes and any(code in hay for code in q_codes):
        score = max(score, 0.88)

    id_core = normalize_text(_scrub_match_text(latin_product_name(identity) or identity))
    id_tokens = [t for t in id_core.split() if t not in drop and len(t) >= 3]
    if len(id_tokens) >= 2:
        phrase = " ".join(id_tokens)
        title_core = normalize_text(_scrub_match_text(title_match_text(title, url)))
        if len(phrase) >= 8 and phrase in title_core:
            score = max(score, min(0.93, score + 0.14))

    # Магазин часто опускає каталожний номер («Purles 120»), лишаючи ту саму назву.
    query_strength = strength_keys(query)
    title_strength = strength_keys(title_match_text(title, url) if url else title)
    strength_omitted = bool(query_strength and not title_strength)
    if _identity_covered(query, title, url) and not strength_omitted:
        t_numbers = {tok for tok in _latin_tokens(title_match_text(title, url), drop) if tok.isdigit()}
        q_numbers = {tok for tok in q_latin if tok.isdigit()}
        if q_numbers and not t_numbers:
            score = max(score, min(0.84, score + 0.16))

    # Магазин пише лише українську назву: «5-альфа контроль» підтверджує Control.
    hinted = _cyrillic_hint_tokens(title_match_text(title, url) if url else title)
    id_tokens = _identity_tokens(query)
    query_kinds = product_kinds(query)
    title_kinds = product_kinds(title)
    if id_tokens and hinted and query_kinds and title_kinds and (query_kinds & title_kinds):
        hint_hits = sum(1 for token in id_tokens if token in hinted or _token_supported(token, hinted, set()))
        if hint_hits and hint_hits / len(id_tokens) >= 0.5:
            score = max(score, 0.74)

    return max(0.0, min(1.0, score))


# Форма й зона нанесення, які магазин дописує українською до унікальної назви
# («Zitback» → «спрей для тіла Zitback»). Очі, набір, відтінок, SPF лишаються окремим товаром.
_SOFT_FORM_EXTRAS = {"spray", "shampoo", "ampoule", "shower", "hair", "body"}


def _identity_tokens(query: str) -> list:
    """Слова, які відрізняють товар у лінійці: не бренд і не «крем/serum/treatment»."""
    drop = _brand_tokens(query)
    tokens = _latin_tokens(identity_query(query) or query, drop)
    unique = []
    seen = set()
    for token in tokens:
        if token in seen or token.isdigit() or len(token) < 5:
            continue
        if token in DESCRIPTOR_TOKENS or token in GENERIC_FORM_TOKENS or token in MATCH_STOPWORDS:
            continue
        if token in _OPTIONAL_LINE_TOKENS:
            continue
        seen.add(token)
        unique.append(token)
    if _is_cdb(query):
        for code in sorted(_cdb_codes(identity_query(query) or query)):
            if code not in seen:
                seen.add(code)
                unique.append(code)
    return unique


def _token_supported(token: str, t_set: set, t_pairs: set) -> bool:
    if token in t_set or token in t_pairs:
        return True
    if TOKEN_ALIASES.get(token, set()) & t_set:
        return True
    if any(token in TOKEN_ALIASES.get(cand, set()) for cand in t_set):
        return True
    if token in {"alpha", "beta", "retinol"} and "abr" in t_set:
        return True
    if token == "abr" and {"beta", "retinol"} <= t_set:
        return True
    if len(token) == 3 and token.isalpha():
        for cand in t_set:
            if len(cand) == 3 and cand.isalpha() and cand[:2] == token[:2] and cand != token:
                if sum(a != b for a, b in zip(cand, token)) == 1:
                    return True
    return bool(_fuzzy_twin(token, t_set))


def _identity_covered(query: str, title: str, url: str = "") -> bool:
    tokens = _identity_tokens(query)
    if not tokens:
        return False
    drop = _brand_tokens(query)
    t_text = title_match_text(title, url)
    t_tokens = _latin_tokens(t_text, drop)
    t_set = set(t_tokens)
    t_pairs = {t_tokens[i] + t_tokens[i + 1] for i in range(len(t_tokens) - 1)}
    hinted = _cyrillic_hint_tokens(t_text)
    q_blob = normalize_text(query)
    t_blob = normalize_text(t_text)
    if "enhancer" in q_blob and "enhancer" in t_blob:
        t_set = set(t_set)
        if "beauty" in t_set:
            t_set.add("enhance")
        if "enhance" in t_set:
            t_set.add("beauty")
    q_set = set(_latin_tokens(identity_query(query) or query, drop))
    return all(
        _token_supported(token, t_set, t_pairs)
        or token in hinted
        or _concat_covers(token, t_set, q_set)
        or _be_you_flavor_covers(query, title, token)
        for token in tokens
    )


def _cyrillic_name_supported(query: str, title: str) -> bool:
    drop = _brand_tokens(query)
    q_cyr = [tok for tok in _cyrillic_tokens(query, drop) if len(tok) >= 5]
    t_cyr = set(_cyrillic_tokens(title, drop))
    if not q_cyr or not t_cyr:
        return False
    hit = 0
    for tok in q_cyr:
        if tok in t_cyr or any(len(cand) >= 5 and tok[:5] == cand[:5] for cand in t_cyr):
            hit += 1
    return hit / len(q_cyr) >= 0.5


_CYR_GENERIC_IDENTITY = {
    "маска", "маску", "маскою", "маски", "крем", "крему", "кремом", "гелю", "гель",
    "волосся", "волосcя", "обличчя", "шкіри", "шкіра", "тканинна", "живильна",
    "тонік", "лосьйон", "шампунь", "сироватка", "аромакрем", "бальзам", "спрей",
    "денний", "нічний", "денна", "нічна", "молочко", "пінка", "емульсія",
}


def _specific_cyrillic_confirmed(query: str, title: str) -> bool:
    """Унікальні укр. слова запиту є в назві картки: Біоплазма, а не просто «крем для волосся»."""
    drop = _brand_tokens(query)
    q_cyr = _cyrillic_tokens(query, drop)
    t_cyr = set(_cyrillic_tokens(title, drop))
    specific = [
        tok for tok in q_cyr
        if len(tok) >= 6
        and tok not in _CYR_GENERIC_IDENTITY
        and not tok.startswith(("зволож", "очищ", "віднов", "пожив", "заспок", "живл"))
    ]
    if not specific or not t_cyr:
        return False
    hit = 0
    for tok in specific:
        if tok in t_cyr or any(len(cand) >= 5 and tok[:5] == cand[:5] for cand in t_cyr):
            hit += 1
    return hit >= 1 and hit / len(specific) >= 0.5


def _name_supported(query: str, title: str, url: str = "") -> bool:
    """Відсікає загальні картки «Крем для рук» і чужі активи на кшталт glycolic замість hyaluronic."""
    if _is_cdb(query) and _cdb_same_product(query, title, url):
        return True
    if _ag_skin_same_product(query, title, url):
        return True
    if _rare_paris_glace_same(query, title, url):
        return True
    if _moist_cyte_same(query, title, url):
        return True
    if _renamed_same_sku(query, title, url):
        return True
    tokens = _identity_tokens(query)
    if not tokens:
        return True
    if _identity_covered(query, title, url):
        return True
    drop = _brand_tokens(query)
    t_text = title_match_text(title, url)
    t_tokens = _latin_tokens(t_text, drop)
    t_set = set(t_tokens)
    t_pairs = {t_tokens[i] + t_tokens[i + 1] for i in range(len(t_tokens) - 1)}
    q_blob = normalize_text(query)
    t_blob = normalize_text(t_text)
    if "enhancer" in q_blob and "enhancer" in t_blob:
        if "beauty" in t_set:
            t_set.add("enhance")
        if "enhance" in t_set:
            t_set.add("beauty")
    hinted = _cyrillic_hint_tokens(t_text)
    hits = sum(
        1 for token in tokens
        if _token_supported(token, t_set, t_pairs) or token in hinted
    )
    if hits:
        return True
    q_distinct = [
        token for token in _latin_tokens(identity_query(query) or query, drop)
        if len(token) >= 4 and not token.isdigit()
        and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
    ]
    if q_distinct:
        covered = sum(1 for token in q_distinct if _token_supported(token, t_set, t_pairs))
        if covered / len(q_distinct) >= 0.67:
            return True
    # Трансліт у slug (zaspokiilyva, maska) не є іншою латинською лінійкою.
    # Іншу лінійку видно в назві картки або в англійському slug (acumen, naturplex).
    visible_tokens = _latin_tokens(title or "", drop)
    title_distinct = [
        token for token in visible_tokens
        if len(token) >= 5 and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
        and token not in drop
    ]
    if title_distinct and q_distinct and not any(_token_supported(token, set(title_distinct), set()) or token in title_distinct for token in q_distinct):
        return False
    if url and q_distinct and _slug_names_other_line(query, title, url, q_distinct):
        return False
    return _cyrillic_name_supported(query, title)


_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ie",
    "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l",
    "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ь": "",
    "ю": "iu", "я": "ia", "ы": "y", "э": "e", "ё": "e",
})


def _translit_token(token: str) -> str:
    return (token or "").translate(_TRANSLIT)


def _slug_key(token: str) -> str:
    """Один ключ для укр./рос. трансліту в slug: golovy/holovy, siaiva/siayva, bleska/blysku."""
    text = (token or "").lower()
    for src, dst in (
        ("shch", "sh"), ("sch", "sh"), ("shh", "sh"),
        ("kh", "h"), ("gh", "h"),
        ("ya", "ia"), ("yu", "iu"), ("ye", "ie"), ("jej", "ei"), ("yej", "ei"),
        ("yi", "i"), ("yj", "i"), ("yy", "i"), ("iy", "i"), ("ii", "i"),
        ("yo", "io"), ("jo", "io"),
        ("syvorot", "syrovat"), ("sirovat", "syrovat"), ("sirotk", "syrovat"),
        ("maslo", "oli"), ("kozhy", "shkir"), ("kozhi", "shkir"), ("kozh", "shkir"),
        ("blesk", "blysk"), ("uvlazh", "zvolozh"), ("vydnov", "vidnov"),
        ("losjon", "los"), ("losyon", "los"), ("loson", "los"),
    ):
        text = text.replace(src, dst)
    text = text.replace("g", "h").replace("y", "i")
    return text


def _slug_token_supported(token: str, translit: set) -> bool:
    key = _slug_key(token)
    if len(key) < 3:
        return False
    for item in translit:
        other = _slug_key(item)
        if len(key) < 4 or len(other) < 4:
            if len(other) >= 3 and (other.startswith(key) or key.startswith(other)):
                return True
            continue
        if key == other or key[:5] == other[:5] or other.startswith(key) or key.startswith(other[:5]):
            return True
        # Обрізаний трансліт: rovatka ⊂ syrovatka, ochjej ≈ ochey.
        if len(key) >= 5 and (other.endswith(key) or key.endswith(other)):
            return True
        if len(key) >= 5 and len(other) >= 5 and difflib.SequenceMatcher(None, key, other).ratio() >= 0.78:
            return True
    return False


def _slug_names_other_line(query: str, title: str, url: str, q_distinct: list) -> bool:
    """Англійське слово в slug, якого немає в запиті і яке не є транслітом укр. назви."""
    drop = _brand_tokens(query)
    q_pool = set(q_distinct) | set(_latin_tokens(identity_query(query) or query, drop))
    query_cyr = [tok for tok in _cyrillic_tokens(query, drop) if len(tok) >= 4]
    title_cyr = [tok for tok in _cyrillic_tokens(title, drop) if len(tok) >= 4]
    query_translit = {_translit_token(tok) for tok in query_cyr}
    title_translit = {_translit_token(tok) for tok in title_cyr}

    def cyr_overlap(left: str, pool: list) -> bool:
        stems = ("конопл", "канабіс", "канабис", "каннаб")
        if left.startswith(stems) and any(cand.startswith(stems) for cand in pool):
            return True
        return any(len(left) >= 5 and len(cand) >= 5 and left[:5] == cand[:5] for cand in pool)

    for token in _latin_tokens(slug_match_text(url), drop):
        if len(token) < 5 or token.isdigit():
            continue
        if token in DESCRIPTOR_TOKENS or token in GENERIC_FORM_TOKENS or token in MATCH_STOPWORDS:
            continue
        if token in {"product", "kupit", "heart", "svg", "oblychchia", "oblichchia", "oblichia", "volossia", "volos"}:
            continue
        if _token_supported(token, q_pool, set()):
            continue
        if _slug_token_supported(token, query_translit):
            continue
        # Трансліт слова з картки годиться лише якщо те саме слово є і в запиті.
        # Інакше slug «зволожуюча» підтверджує чужу маску, а не Restorative.
        title_hits = [
            cand for cand in title_cyr
            if _slug_token_supported(token, {_translit_token(cand)})
        ]
        if title_hits and any(cyr_overlap(cand, query_cyr) for cand in title_hits):
            continue
        if not title_hits and any(
            token[:5] == item[:5] or item.startswith(token) or token.startswith(item[:5])
            for item in query_translit if len(item) >= 4
        ):
            continue
        return True
    return False


def _covers_without_optional_line(query: str, title: str, url: str = "") -> bool:
    """True, якщо магазин прибрав лише необовʼязкову колекцію, а решта назви на місці."""
    drop = _brand_tokens(query)
    q_tokens = [
        token
        for token in _latin_tokens(identity_query(query) or query, drop)
        if token not in MATCH_STOPWORDS and token not in BRAND_NOISE and (len(token) >= 3 or token.isdigit())
    ]
    optional = [token for token in q_tokens if token in _OPTIONAL_LINE_TOKENS]
    if not optional:
        return False
    t_set = set(_latin_tokens(title_match_text(title, url), drop))
    if all(token in t_set for token in optional):
        return False
    needed = [
        token for token in q_tokens
        if token not in _OPTIONAL_LINE_TOKENS and not token.isdigit()
    ]
    if len(needed) < 2:
        return False
    q_set = set(needed)
    if not all(
        token in t_set or _concat_covers(token, t_set, q_set)
        for token in needed
    ):
        return False
    # Glow / No-Show лишаються іншим SKU, навіть якщо колекцію Sunforgettable магазин опустив.
    extra = [
        token for token in t_set
        if token not in q_set
        and token not in _OPTIONAL_LINE_TOKENS
        and not token.isdigit()
        and len(token) >= 4
        and token not in DESCRIPTOR_TOKENS
        and token not in GENERIC_FORM_TOKENS
        and token not in MARKETING_INSERTS
        and token not in MATCH_STOPWORDS
        and token not in BRAND_NOISE
    ]
    return not extra


def _strict_name_covered(query: str, title: str, url: str = "") -> bool:
    """Кожне змістовне слово запиту, включно з короткими (dry, 5, liposomal), є в назві.

    Зайві слова картки не заважають: «Zitback» покриває «Zitback Body Spray …».
    """
    drop = _brand_tokens(query)
    needed = []
    seen = set()
    for token in _latin_tokens(identity_query(query) or query, drop):
        if token in seen or token in MATCH_STOPWORDS or token in BRAND_NOISE:
            continue
        if len(token) < 3 and not token.isdigit():
            continue
        seen.add(token)
        needed.append(token)
    if _is_cdb(query):
        for code in sorted(_cdb_codes(identity_query(query) or query)):
            if code not in seen:
                seen.add(code)
                needed.append(code)
    if not needed:
        return False
    t_text = title_match_text(title, url)
    t_set = set(_latin_tokens(t_text, drop))
    q_set = set(needed)
    return all(token in t_set or _concat_covers(token, t_set, q_set) for token in needed)


def _cyrillic_only_type_extras(
    extras: set,
    title: str,
    phrase: bool = False,
    query: str = "",
) -> set:
    """Групи, що з'явились лише з кириличної частини назви («для волосся», «спрей»), — не інша лінійка.

    «hair» знімається завжди; тип засобу (спрей/шампунь/ампула/нічний) — лише коли назву запиту знайдено повністю.
    «Нічна сироватка» під повний ключ «Crystal Retinal 20» — той самий SKU, не інша лінійка.
    Якщо в запиті вже є day/денний — кириличне «нічн» лишаємо як конфлікт.
    """
    latin = set(_latin_tokens(title, set()))
    keep = set(extras)
    groups = ("hair", "spray", "shampoo", "ampoule", "shower", "body", "night") if phrase else ("hair",)
    qn = normalize_text(query)
    if any(marker in qn for marker in ("day", "денн", "morning", "ранков", "день")):
        groups = tuple(group for group in groups if group != "night")
    for group in groups:
        if group in keep and not (set(MODIFIER_GROUPS[group]) & latin):
            keep.discard(group)
    return keep


def _title_has_full_phrase(query: str, title: str, url: str = "") -> bool:
    drop = _brand_tokens(query)
    q_tokens = _latin_tokens(identity_query(query) or query, drop)
    t_text = title_match_text(title, url)
    return bool(q_tokens) and _phrase_in_title(q_tokens, _latin_tokens(t_text, drop))


def candidate_score(query: str, product: dict, *, trust_brand_context: bool = False) -> float:
    title = product.get("title") or ""
    url = product.get("url") or ""
    if not trust_brand_context and not brand_matches(query, title, url):
        return 0.0
    if _accessory_conflict(query, f"{title} {url}"):
        return 0.0
    identity = identity_query(query) + " " + query
    if not kinds_compatible(identity, title):
        return 0.0
    if not volume_units_compatible(identity, title, product):
        return 0.0
    if _line_token_conflict(query, title, url) or _sibling_line_conflict(query, title, url):
        return 0.0
    if _shade_conflict(query, title, url) or _zone_conflict(query, title, url):
        return 0.0
    if _curl_conflict(query, title, url) or _all_in_one_conflict(query, title, url):
        return 0.0
    if product.get("strength_match") == "mismatch":
        return 0.0
    if not strengths_compatible(query, title, url):
        return 0.0
    if _packaging_conflict(query, title, product):
        return 0.0
    query_spfs = spf_values(query)
    title_spfs = spf_values(title)
    if product.get("spf") is not None:
        title_spfs.add(int(product["spf"]))
    if query_spfs and title_spfs and query_spfs.isdisjoint(title_spfs):
        return 0.0
    if _line_code_conflict(query, title, url) or _model_number_conflict(query, title, url):
        return 0.0
    if _short_sku_conflict(query, title, url):
        return 0.0
    if _cdb_conflict(query, title, url):
        return 0.0
    if _ag_skin_conflict(query, title, url):
        return 0.0
    if _kit_sku_conflict(query, title, url):
        return 0.0
    if not _name_supported(query, title, url):
        return 0.0
    if _color_conflict(query, title) or _be_you_variant_conflict(query, title, url):
        return 0.0
    if _naked_variant_conflict(query, title, url):
        return 0.0
    if _duration_conflict(query, title, url):
        return 0.0
    if _scent_conflict(query, title, url):
        return 0.0
    score = product_match_score(query, title, url)
    covered = _identity_covered(query, title, url)
    strength_omitted = bool(strength_keys(query) and not strength_keys(title_match_text(title, url) if url else title))
    # Англійська назва є в URL, а видима картка лишила той самий український опис.
    if covered and _cyrillic_name_supported(query, title) and not strength_omitted:
        score = max(score, 0.72)
    # Магазин перейменував ту саму позицію, але унікальна назва й український опис збіглися.
    if not strength_omitted and _cyrillic_name_supported(query, title) and _paraphrase_same_sku_now(query, title, url):
        score = max(score, 0.74)
    missing_groups = missing_modifiers(query, title, slug_text(url))
    if covered:
        missing_groups = _latin_required_missing(query, missing_groups)
    if missing_groups:
        score = max(0.0, score - 0.25 * min(len(missing_groups), 2))
    volume_match = product.get("volume_match")
    if volume_match == "exact":
        score = min(1.0, score + 0.18)
    elif volume_match == "option_no_price":
        score = min(1.0, score + 0.06)
    elif volume_match == "mismatch":
        score = max(0.0, score - 0.38)
    query_specs = extract_specs(query)
    q_spf, p_spf = query_specs["spf"], product.get("spf")
    title_spfs = spf_values(title)
    if p_spf is not None:
        title_spfs.add(int(p_spf))
    if q_spf is not None:
        if q_spf in title_spfs or p_spf == q_spf:
            score = min(1.0, score + 0.05)
        elif title_spfs:
            score = max(0.0, score - 0.12)
    elif p_spf is not None:
        # У фіді SPF немає, а магазин дописав «SPF 30» — не відкидаємо правильну лінійку.
        base = product_match_score(query, title, url)
        if _identity_covered(query, title, url) or base >= 0.72:
            pass
        elif base >= 0.55:
            score = max(0.0, score - 0.05)
        else:
            score = max(0.0, score - 0.14)
    extras = extra_modifiers(query, title, slug_text(url))
    if extras:
        extras = _cyrillic_only_type_extras(
            extras,
            title,
            _title_has_full_phrase(query, title, url) or covered,
            query=query,
        )
    # Запит без форми («Acnemy Zitback»), а в картці «спрей для тіла» — той самий товар.
    # Якщо в запиті вже є крем/сироватка/маска, «для тіла» лишається іншою позицією.
    if covered and extras and not product_kinds(identity_query(query) or query):
        extras = {group for group in extras if group not in _SOFT_FORM_EXTRAS}
    if covered and extras:
        extras = _soft_covered_extras(query, title, extras)
    qn = normalize_text(query)
    query_has_time = any(
        marker in qn
        for marker in ("day", "денн", "night", "нічн", "ночн", "morning", "ранков", "день")
    )
    # «Crystal Retinal 24 Night Serum» — той самий нічний засіб, якщо в запиті немає day/night.
    if extras and "night" in extras and not query_has_time:
        extras = set(extras)
        extras.discard("night")
    if extras:
        score = max(0.0, score - 0.45 * min(len(extras), 2))
    extra_distinct = _extra_distinct_tokens(query, title)
    variant_extra = extra_distinct & _VARIANT_TOKENS
    # Одна унікальна назва вже є в картці; clarifying/blemish лише пояснюють той самий засіб.
    # Clarifying Shampoo лишається іншим SKU, бо в запиті кілька слів лінійки.
    if (
        len(_identity_tokens(query)) == 1
        and extra_distinct
        and extra_distinct <= {"clarifying", "blemish"}
        and _strict_name_covered(query, title, url)
    ):
        extra_distinct = set()
        variant_extra = set()
    if extra_distinct and (variant_extra or len(_identity_tokens(query)) >= 2):
        score = max(0.0, score - 0.22 * min(len(extra_distinct), 2))
    # Curl Gel і Curl Activator — різні засоби однієї лінійки.
    if variant_extra & {"activator", "clarifying"}:
        score = min(score, NAME_REJECT_CAP)
    if "tint" in extras:
        score = min(score, NAME_REJECT_CAP)
    q_pct = set(query_specs["percents"])
    t_pct = set(extract_specs(title)["percents"])
    strength_alias = bool(strength_keys(query) & strength_keys(title_match_text(title, url)))
    if strength_keys(query) and not strength_keys(title_match_text(title, url)):
        score = min(score, 0.50)
    elif _identity_covered(query, title, url) and 0.52 <= score < 0.70:
        drop = _brand_tokens(query)
        t_set = set(_latin_tokens(title_match_text(title, url), drop))
        short_missing = [
            token for token in _latin_tokens(identity_query(query) or query, drop)
            if token not in t_set and not token.isdigit() and len(token) <= 3
            and token not in DESCRIPTOR_TOKENS and token not in GENERIC_FORM_TOKENS
            and token not in MATCH_STOPWORDS
        ]
        if short_missing and not _extra_distinct_tokens(query, title):
            score = max(score, 0.70)
    if q_pct and t_pct and not (q_pct & t_pct) and not strength_alias:
        score = max(0.0, score - 0.4)
    elif q_pct and not t_pct and not strength_alias:
        score = max(0.0, score - 0.15)
    elif t_pct and not q_pct and not strength_alias:
        score = max(0.0, score - 0.1)
    # Картка з номером сили, якого немає в запиті: C-Vit і C-Vit 5 — різні позиції.
    if strength_keys(title_match_text(title, url) if url else title) and not strength_keys(query):
        score = min(score, 0.50)
    # Унікальна назва повністю в картці, а магазин лише дописав опис
    # («Zitback» → «Zitback Body Spray For Blemish-Prone Skin»).
    spf_conflict = bool(
        query_specs["spf"] is not None
        and title_spfs
        and query_specs["spf"] not in title_spfs
    )
    percent_conflict = bool(q_pct and t_pct and not (q_pct & t_pct))
    if (
        _strict_name_covered(query, title, url)
        and not extras
        and not (extra_distinct & _VARIANT_TOKENS)
        and not missing_groups
        and not spf_conflict
        and not percent_conflict
        and volume_match != "mismatch"
    ):
        score = max(score, 0.84)
    if (
        _covers_without_optional_line(query, title, url)
        and not extras
        and not missing_groups
        and not spf_conflict
        and not percent_conflict
        and volume_match != "mismatch"
    ):
        score = max(score, 0.84)
    if (
        _cdb_same_product(query, title, url)
        and volume_match != "mismatch"
        and product.get("strength_match") != "mismatch"
        and not percent_conflict
    ):
        score = max(score, 0.86)
    if (
        _ag_skin_same_product(query, title, url)
        and volume_match != "mismatch"
        and product.get("strength_match") != "mismatch"
    ):
        score = max(score, 0.86)
    if (
        _rare_paris_glace_same(query, title, url)
        and volume_match != "mismatch"
        and not missing_groups
    ):
        score = max(score, 0.84)
    if (
        _moist_cyte_same(query, title, url)
        and volume_match != "mismatch"
        and kinds_compatible(query, title)
    ):
        score = max(score, 0.84)
    if (
        _renamed_same_sku(query, title, url)
        and volume_match != "mismatch"
        and kinds_compatible(identity_query(query) + " " + query, title)
    ):
        score = max(score, 0.86)
    # Перейменована та сама позиція не має падати через зайві слова магазину.
    if (
        volume_match != "mismatch"
        and not strength_omitted
        and _cyrillic_name_supported(query, title)
        and _paraphrase_same_sku_now(query, title, url)
    ):
        score = max(score, 0.74)
    # 2в1 / набір / пробник лишаються іншим SKU навіть після бонусу за обʼєм.
    if missing_groups & {"duo", "set", "sample"} and not _renamed_same_sku(query, title, url):
        score = min(score, NAME_REJECT_CAP)
    # Крем для очей не стає кремом для обличчя лише через спільну назву лінійки.
    if "eye" in missing_groups:
        score = min(score, NAME_REJECT_CAP)
    return score


def rank_key(product: dict, our_price: Optional[float] = None):
    order = {"exact": 0, "option_no_price": 1, "unknown": 2, "mismatch": 3}
    closeness = 0.0
    price = valid_price(product.get("price"))
    if our_price and price:
        closeness = abs(price - our_price) / our_price
    return (
        order.get(product.get("volume_match"), 4),
        -round(product.get("match", 0) * 20) / 20,
        0 if product.get("in_stock", True) else 1,
        closeness,
    )


def _preloaded_product(item: dict, query: str) -> dict:
    title = item.get("title") or ""
    specs = extract_specs(title)
    product = finalize_product(
        {
            "title": title,
            "price": item.get("price"),
            "url": item["url"],
            "image": item.get("image"),
            "options": item.get("options") or [],
            "percents": specs["percents"][:4],
            "spf": specs["spf"],
            "volume_match": "unknown",
        },
        query,
    )
    product["in_stock"] = item.get("in_stock", True)
    if product["in_stock"] is False:
        product["price_note"] = item.get("price_note") or "немає в наявності"
    return product


def _match_threshold(site: SiteConfig, query: str, product: dict) -> float:
    """Поріг схожості для статусу ok (нижчий для каталогу бренду та артикулу)."""
    threshold = float(site.min_similarity)
    if site.kind == "brand_catalog":
        threshold = max(0.44, threshold - 0.06)
    hay = f"{product.get('title') or ''} {product.get('url') or ''}".lower()
    for code in all_article_codes(query):
        if code.lower() in hay:
            threshold = max(0.42, threshold - 0.10)
            break
    title = product.get("title") or ""
    url = product.get("url") or ""
    if _strict_name_covered(query, title, url):
        threshold = max(0.42, threshold - 0.06)
    match = float(product.get("match") or 0)
    if match >= 0.82:
        threshold = max(0.44, threshold - 0.04)
    elif match >= 0.74:
        threshold = max(0.46, threshold - 0.02)
    return threshold


def _near_misses(candidates: list, limit: int = 3) -> list:
    return [
        {
            "title": c.get("title"),
            "url": c.get("url"),
            "price": valid_price(c.get("price")),
            "match": round(c.get("match", 0), 2),
            "volume": c.get("volume"),
        }
        for c in candidates[:limit]
    ]


def _confirm_missing_volume(query: str, candidates: list, *, trust_brand: bool) -> None:
    """Одна сторінка товару, якщо ні назва, ні URL не містять мілілітрів."""
    volumes = extract_specs(query)["volumes"]
    if not volumes or not candidates:
        return
    ranked = sorted(candidates, key=lambda item: -float(item.get("match") or 0))
    product = next(
        (item for item in ranked if (item.get("volume_match") or "unknown") in ("unknown", "")),
        None,
    )
    if product is None:
        return
    url = product.get("url") or ""
    if not url or _is_search_or_listing_url(url):
        return
    detailed = extract_product_from_page(url, query=query)
    if not detailed or not detailed.get("volume"):
        return
    product["volume"] = detailed["volume"]
    product["volume_match"] = detailed.get("volume_match") or "unknown"
    if detailed.get("price") is not None:
        product["price"] = detailed["price"]
    if detailed.get("title"):
        product["title"] = detailed["title"]
    product["match"] = candidate_score(query, product, trust_brand_context=trust_brand)


def _listing_missing_query_strength(query: str, item: dict) -> bool:
    q_keys = strength_keys(query)
    if not q_keys:
        return False
    title = item.get("title") or ""
    url = item.get("url") or ""
    t_keys = strength_keys(title_match_text(title, url))
    if t_keys & q_keys:
        return False
    if t_keys:
        return False
    line = brand_line_query(query)
    hay = normalize_text(f"{title} {slug_text(url)}")
    if line:
        tokens = [tok for tok in normalize_text(line).split() if len(tok) >= 4]
        if tokens and not all(tok in hay or tok in normalize_text(title) for tok in tokens[-2:]):
            # лінійка має бути впізнавана, інакше не відкриваємо чужу картку
            latin = [tok for tok in _latin_tokens(identity_query(query) or query, _brand_tokens(query)) if not tok.isdigit() and len(tok) >= 5]
            if latin and not any(tok in hay for tok in latin):
                return False
    return True


def _confirm_missing_strength(query: str, candidates: list, *, trust_brand: bool) -> None:
    """Якщо в лістингу лінійка без сили (Crystal Retinal), відкриваємо картку з варіантами."""
    if not strength_keys(query) or not candidates:
        return
    if any(float(item.get("match") or 0) >= 0.58 and item.get("strength_match") != "mismatch" for item in candidates):
        if any(strength_keys(item.get("title") or "") & strength_keys(query) for item in candidates):
            return
    ranked = sorted(candidates, key=lambda item: -candidate_prefetch_score(query, item))
    opened = 0
    for product in ranked:
        if opened >= 2:
            break
        if not _listing_missing_query_strength(query, product):
            continue
        url = product.get("url") or ""
        if not url or _is_search_or_listing_url(url):
            continue
        detailed = extract_product_from_page(url, query=query)
        opened += 1
        if not detailed:
            continue
        product.update({
            "title": detailed.get("title") or product.get("title"),
            "price": detailed.get("price") if detailed.get("price") is not None else product.get("price"),
            "url": detailed.get("url") or url,
            "options": detailed.get("options") or product.get("options") or [],
            "percents": detailed.get("percents") or product.get("percents"),
            "strength_match": detailed.get("strength_match"),
            "in_stock": detailed.get("in_stock", product.get("in_stock", True)),
        })
        product["match"] = candidate_score(query, product, trust_brand_context=trust_brand)


def search_one_site(
    site: SiteConfig,
    query: str,
    debug: bool = False,
    our_price: Optional[float] = None,
    samples: tuple = (),
) -> dict:
    prev = getattr(_SITE_BUDGET, "deadline", None)
    _SITE_BUDGET.deadline = time.monotonic() + SITE_CALL_BUDGET
    try:
        return _search_one_site_body(site, query, debug, our_price, samples)
    finally:
        _SITE_BUDGET.deadline = prev


def _search_one_site_body(
    site: SiteConfig,
    query: str,
    debug: bool = False,
    our_price: Optional[float] = None,
    samples: tuple = (),
) -> dict:
    carries = site_carries_brand(site, query, samples=samples, debug=debug)
    if carries is False:
        return {
            "site": site.name,
            "status": "no_brand",
            "reason": "бренду немає в асортименті магазину",
        }

    incomplete_catalog = False
    shopify_listing = None
    if site.shopify_collection_url:
        brand = extract_brand(query)
        shopify_listing = brand_listing(site, brand, debug=debug) if brand else None
    if site.kind == "brand_catalog":
        brand = extract_brand(query)
        listing = brand_listing(site, brand, debug=debug)
        incomplete_catalog = listing_is_partial(site.name, brand or "")
        searched = None
        if site.search_url_patterns and (listing is None or incomplete_catalog):
            searched = find_card_results(site, query, debug=debug)
        if searched:
            raw_results = searched
            incomplete_catalog = False
        elif listing:
            raw_results = listing
        else:
            raw_results = searched
            if searched == []:
                incomplete_catalog = False
    elif shopify_listing:
        raw_results = shopify_listing
    else:
        raw_results = find_search_results(site, query, debug=debug)
    codes = all_article_codes(query)
    if codes and site.kind != "brand_catalog" and (site.search_url_patterns or site.search_post_url):
        need_article_pass = not raw_results
        if raw_results and extract_brand(query):
            need_article_pass = not any(
                brand_matches(query, it.get("title") or "", it.get("url") or "")
                for it in raw_results
                if isinstance(it, dict)
            )
        if need_article_pass or (codes and raw_results and len(raw_results) > 12):
            for code in codes[:3]:
                if site.kind == "cards":
                    extra = find_card_results(site, code, debug=debug)
                elif site.kind == "jsonld":
                    extra = find_jsonld_results(site, code, debug=debug)
                else:
                    extra = find_search_results(site, code, debug=debug)
                if extra:
                    raw_results = extra
                    break
    if raw_results is None:
        note = _HOST_NOTE.get(urlparse(site.base_url).netloc)
        return {
            "site": site.name,
            "status": "unavailable",
            "reason": note or "сайт не відповів",
        }
    host = urlparse(site.base_url).netloc
    if not raw_results:
        # Порожній список після збоїв хоста — це не «товару немає», а зірваний пошук.
        note = _HOST_NOTE.get(host)
        streak = _note_search_yield(host, False)
        with _HTTP_LOCK:
            cooling = time.time() < _HOST_DOWN_UNTIL.get(host, 0.0) or _HOST_FAILS.get(host, 0) >= 3
        if note or cooling or streak >= _EMPTY_STREAK_LIMIT:
            return {
                "site": site.name,
                "status": "unavailable",
                "reason": note or "сайт не відповів",
            }
        return {
            "site": site.name,
            "status": "not_found",
            "reason": "товар не знайдено в пошуку",
        }
    _note_search_yield(host, True)

    unique, seen = [], set()
    for item in raw_results:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict) or not item.get("url") or item["url"] in seen:
            continue
        seen.add(item["url"])
        unique.append(item)
    branded = [
        item for item in unique
        if brand_matches(query, item.get("title") or "", item.get("url") or "")
    ]
    if branded:
        unique = branded
    elif extract_brand(query) and site.listing_only and site.kind != "brand_catalog":
        # Картки без бренду в назві (типовий шум Shopify) не ганяємо далі.
        # У brand_catalog сторінка вже відфільтрована по бренду — назва часто без «Acnemy».
        unique = []

    if codes:
        by_code = [
            item for item in unique
            if any(
                code.lower() in f"{item.get('title') or ''} {item.get('url') or ''}".lower()
                for code in codes
            )
        ]
        if by_code:
            unique = by_code

    trust_brand = site.kind == "brand_catalog"
    candidates = []
    sitemap_items = [item for item in unique if item.get("from_sitemap")]
    listing_items = [item for item in unique if not item.get("from_sitemap")]

    def _load_pdp_candidates(items: list) -> None:
        if not items:
            return
        scored = sorted(items, key=lambda item: -candidate_prefetch_score(query, item))
        picked, seen_pick = [], set()
        for item in items[:4] + scored:
            if item["url"] in seen_pick:
                continue
            seen_pick.add(item["url"])
            picked.append(item)
            if len(picked) >= MAX_CANDIDATES:
                break

        def load_candidate(item: dict):
            preloaded = item if item.get("preloaded") else None
            detailed = extract_product_from_page(item["url"], query=query, preloaded=preloaded)
            if detailed is None and preloaded and (
                valid_price(preloaded.get("price")) is not None or preloaded.get("in_stock") is False
            ):
                return _preloaded_product(preloaded, query)
            return detailed

        with ThreadPoolExecutor(max_workers=4) as pool:
            for fut in [pool.submit(load_candidate, item) for item in picked]:
                try:
                    product = fut.result()
                except Exception as e:
                    if debug:
                        print(f"    [debug] {site.name} кандидат упав: {e}")
                    continue
                if not product:
                    continue
                product["match"] = candidate_score(query, product)
                if product["match"] <= 0:
                    continue
                if valid_price(product.get("price")) is None and not product.get("options"):
                    if product.get("in_stock") is False and (product.get("title") or "").strip():
                        candidates.append(product)
                    continue
                candidates.append(product)

    if site.listing_only or shopify_listing:
        pool = listing_items
        if site.kind == "brand_catalog" and len(pool) > 30:
            pool = sorted(pool, key=lambda it: -candidate_prefetch_score(query, it))[:140]
        elif len(pool) > LISTING_MATCH_POOL:
            pool = sorted(pool, key=lambda it: -candidate_prefetch_score(query, it))[:LISTING_MATCH_POOL]
        for item in pool:
            has_price = valid_price(item.get("price")) is not None
            out_of_stock = item.get("in_stock") is False
            if not has_price and not out_of_stock:
                continue
            if _is_search_or_listing_url(item.get("url") or "") or _is_junk_product_title(item.get("title") or ""):
                continue
            product = _preloaded_product(item, query)
            product["match"] = candidate_score(query, product, trust_brand_context=trust_brand)
            if product["match"] > 0:
                candidates.append(product)
        _confirm_missing_volume(query, candidates, trust_brand=trust_brand)
        _confirm_missing_strength(query, candidates, trust_brand=trust_brand)
        # Sitemap дає лише URL — ціну й наявність беремо зі сторінки товару.
        _load_pdp_candidates(sitemap_items)
    else:
        _load_pdp_candidates(unique)

    if debug:
        for product in sorted(candidates, key=lambda c: -c["match"])[:6]:
            print(
                f"    [debug] {site.name}: «{product['title']}» {product['match']:.0%} "
                f"обʼєм={product.get('volume')} {product.get('volume_match')} "
                f"{product.get('price')} ({product['url']})"
            )

    if not candidates:
        if incomplete_catalog:
            return {
                "site": site.name,
                "status": "unavailable",
                "reason": "каталог бренду завантажився не повністю",
            }
        return {
            "site": site.name,
            "status": "not_found",
            "reason": "у магазині є бренд, але цього товару не знайдено"
            if carries else "товар не знайдено",
            "brand_items": len(branded),
        }

    candidates.sort(key=lambda c: rank_key(c, our_price))
    viable = [item for item in candidates if item["match"] >= _match_threshold(site, query, item)]
    by_match = sorted(candidates, key=lambda c: -c["match"])
    if not viable:
        best = by_match[0]
        return {
            "site": site.name,
            "status": "low_match",
            "reason": "схожий товар є, але не збігається точно",
            "best_title": best.get("title"),
            "best_url": best.get("url"),
            "best_price": valid_price(best.get("price")),
            "match": best.get("match"),
            "near": _near_misses(by_match),
        }
    in_stock_items = [item for item in viable if item.get("in_stock", True)]
    # Немає в наявності, але з ціною — теж лишаємо: статус out_of_stock + прапорець.
    merged = merge_site_matches(query, in_stock_items or viable)
    merged["in_stock"] = bool(in_stock_items)
    if not merged["in_stock"]:
        merged["price_note"] = merged.get("price_note") or "немає в наявності"
    merged["options"] = [serialize_option(opt) for opt in dedupe_options(merged.get("options") or [])]
    merged["alternatives"] = _near_misses([c for c in by_match if c.get("url") != merged.get("url")], 2)
    if valid_price(merged.get("price")) is None:
        if merged.get("in_stock") is False:
            merged.setdefault("price_note", "немає в наявності")
            return {"site": site.name, "status": "ok", **merged}
        return {
            "site": site.name,
            "status": "low_match",
            "reason": "знайдено товар, але без коректної ціни",
            "best_title": merged.get("title"),
            "best_url": merged.get("url"),
            "match": merged.get("match"),
        }
    return {"site": site.name, "status": "ok", **merged}


def refresh_known_product(
    site: SiteConfig,
    url: str,
    query: str,
    our_price: Optional[float] = None,
) -> Optional[dict]:
    """Оновити ціну з уже відомої картки. None — картка зникла або це вже не той товар."""
    del our_price
    href = (url or "").strip()
    if not href or _is_search_or_listing_url(href):
        return None
    try:
        product = extract_product_from_page(href, query=query)
    except Exception:
        return None
    if not product:
        return None
    title = product.get("title") or ""
    page_url = product.get("url") or href
    if not brand_matches(query, title, page_url):
        return None
    product = dict(product)
    product["url"] = page_url
    product["match"] = candidate_score(query, product)
    if float(product.get("match") or 0) < _match_threshold(site, query, product):
        return None
    price = valid_price(product.get("price"))
    if price is None and product.get("in_stock") is not False:
        return None
    product["price"] = price
    if product.get("in_stock") is False:
        product["price_note"] = product.get("price_note") or "немає в наявності"
    product["options"] = [serialize_option(opt) for opt in dedupe_options(product.get("options") or [])]
    return {"site": site.name, "status": "ok", **product}


def market_summary(results: list, our_price: Optional[float] = None) -> dict:
    priced = []
    for row in results:
        if row.get("in_stock") is False:
            continue
        price = valid_price(row.get("price"))
        if price is None:
            for opt in row.get("options") or []:
                price = valid_price(opt.get("price"))
                if price is not None:
                    break
        if price is not None:
            priced.append({**row, "price": price})
    prices = [row["price"] for row in priced]
    summary = {
        "found": len(results),
        "sites_total": len(SITES),
        "market_avg": None,
        "market_min": None,
        "market_max": None,
        "cheapest_site": None,
        "our_price": our_price,
        "diff_pct": None,
        "position": None,
    }
    if not prices:
        return summary
    avg = sum(prices) / len(prices)
    cheapest = min(priced, key=lambda r: r["price"])
    summary.update(
        {
            "market_avg": round(avg, 2),
            "market_min": round(min(prices), 2),
            "market_max": round(max(prices), 2),
            "cheapest_site": cheapest.get("site"),
        }
    )
    if our_price is not None and avg:
        diff_pct = (our_price - avg) / avg * 100
        if diff_pct > 10:
            position = f"дорожче за ринок на {diff_pct:.1f}%"
        elif diff_pct < -10:
            position = f"дешевше за ринок на {abs(diff_pct):.1f}%"
        else:
            position = f"на рівні ринку ({diff_pct:+.1f}%)"
        summary["diff_pct"] = round(diff_pct, 1)
        summary["position"] = position
    return summary


# Запасний ліміт лише для явного deadline= у повторі одного магазину.
# Каталог його не використовує: магазин або відповідає у свій HTTP-таймаут,
# або чекає своєї черги. Обривати хвіст черги як «не відповів» не можна.
SEARCH_DEADLINE = 85.0
# None — каталоговий пошук не ріже товар. Старий runtime мав тут 85.
CATALOG_PRODUCT_DEADLINE = None
# Один магазин, чий пошук уже виконується і не повернувся. Черга, яка ще не стартувала, не чіпається.
SITE_HARD_TIMEOUT = 50.0
# Скільки один магазин може шукати один товар. Далі нові запити не шлемо,
# потік звільняється, і черга магазинів іде далі.
SITE_CALL_BUDGET = 30.0
_SITE_BUDGET = threading.local()


def _site_budget_exceeded() -> bool:
    deadline = getattr(_SITE_BUDGET, "deadline", None)
    return deadline is not None and time.monotonic() >= deadline
HUNG_SITE_REASON = "магазин завис під час запиту"

_HUNG_SITES: set[str] = set()
_HUNG_LOCK = threading.Lock()


_HUNG_STRIKES: dict[str, int] = {}


def reset_hung_sites() -> None:
    with _HUNG_LOCK:
        _HUNG_SITES.clear()
        _HUNG_STRIKES.clear()


def retry_hung_sites() -> None:
    """Наступна пачка знову питає магазин, який завис лише раз.

    Друге зависання лишає магазин пропущеним до кінця бренду.
    """
    with _HUNG_LOCK:
        for name in list(_HUNG_SITES):
            if _HUNG_STRIKES.get(name, 0) < 2:
                _HUNG_SITES.discard(name)


def clear_hung_site(name: str) -> None:
    """Зняти «завис» лише з магазину, який на сусідньому товарі вже відповів."""
    if not name:
        return
    with _HUNG_LOCK:
        _HUNG_SITES.discard(name)


def _site_is_hung(name: str) -> bool:
    with _HUNG_LOCK:
        return name in _HUNG_SITES


def _note_hung_site(name: str) -> None:
    with _HUNG_LOCK:
        _HUNG_SITES.add(name)
        _HUNG_STRIKES[name] = _HUNG_STRIKES.get(name, 0) + 1
# Залишено для ручного відключення магазину, який стабільно падає з винятком.
SLOW_SITE_STRIKES = 6
SITE_COOLDOWN = 45.0

_SITE_STRIKES: dict[str, int] = {}
_SITE_TRIPPED_AT: dict[str, float] = {}
_STRIKES_LOCK = threading.Lock()


def reset_site_strikes() -> None:
    with _STRIKES_LOCK:
        _SITE_STRIKES.clear()
        _SITE_TRIPPED_AT.clear()


def _site_is_tripped(name: str) -> bool:
    """Магазин відкладено, але через SITE_COOLDOWN він отримує пробний запит («напіввідкритий» стан)."""
    with _STRIKES_LOCK:
        if _SITE_STRIKES.get(name, 0) < SLOW_SITE_STRIKES:
            return False
        since = _SITE_TRIPPED_AT.get(name, 0.0)
        if time.time() - since >= SITE_COOLDOWN:
            _SITE_TRIPPED_AT[name] = time.time()
            return False
        return True


def _site_strike(name: str, *, slow: bool) -> None:
    with _STRIKES_LOCK:
        if slow:
            _SITE_STRIKES[name] = _SITE_STRIKES.get(name, 0) + 1
            if _SITE_STRIKES[name] == SLOW_SITE_STRIKES:
                _SITE_TRIPPED_AT[name] = time.time()
        else:
            _SITE_STRIKES[name] = 0


# Ці магазини дають майже всі точні ціни. Їх питаємо першими, щоб дедлайн
# не зрізав саме їх як «не відповів».
PRIORITY_SITES = (
    "Kosmetolog",
    "Beautis",
    "Krasota.shop",
    "Makeup",
    "Dermal Cosmetics",
    "Pleka",
    "Laserhouse",
    "VBeauty",
    "Bonvivant",
    "Japan Shampoo",
    "The Beauty Room",
    "Notino",
    "MEI Beauty Code",
)


# Скільки магазинів один товар опитує одночасно.
# Окремо від паралелі SKU: 4 товари × 5 сайтів, а не 6×8 у ті самі хости.
SITE_SEARCH_WORKERS: Optional[int] = 5


class SiteSearchExecutor(ThreadPoolExecutor):
    """Пул сайтів одного SKU. Не ділить ліміт із пулом товарів у run_catalog."""

    def __init__(self, max_workers: Optional[int] = None, *args, **kwargs):
        cap = SITE_SEARCH_WORKERS
        try:
            want = int(max_workers) if max_workers is not None else (int(cap) if cap else 5)
        except (TypeError, ValueError):
            want = 5
        if cap is not None:
            try:
                want = max(1, min(want, int(cap)))
            except (TypeError, ValueError):
                want = max(1, want)
        super().__init__(max_workers=max(1, want), *args, **kwargs)
# Каталог: після стількох точних цін решту магазинів не чекаємо (пріоритетні вже перші в черзі).
# 12 — більше порівнянь на SKU; раніше 6 занадто рано різало хвіст сайтів.
CATALOG_ENOUGH_MATCHES = 12


RETRY_SEARCH_DEADLINE = 120.0


def search_all(
    query: str,
    our_price: Optional[float] = None,
    debug: bool = False,
    samples: tuple = (),
    deadline: Optional[float] = None,
    on_site: Optional[Callable] = None,
    max_workers: Optional[int] = None,
    site_names: Optional[tuple] = None,
    catalog: bool = False,
) -> dict:
    reset_site_strikes()
    # Один раз на процес підвантажити Proxy List — далі sticky без API-stampede.
    try:
        if proxy_configured() and not getattr(search_all, "_proxy_warmed", False):
            n = warm_proxy_pool()
            search_all._proxy_warmed = True  # type: ignore[attr-defined]
            if debug:
                print(f"  [debug] proxy pool warmed: {n}")
    except Exception:
        pass
    hits = []
    misses = []
    # Каталог і ремонт пачки дедлайн не беруть: він ріже хвіст черги.
    # «не відповів за N с» лишається лише ручному повтору одного магазину.
    narrow = (not catalog) and bool(site_names) and len(tuple(site_names)) == 1
    limit = deadline if narrow and deadline and deadline > 0 else None
    enough = int(CATALOG_ENOUGH_MATCHES) if catalog and not narrow else 0

    cancelled: BaseException | None = None
    enough_hit = False

    def emit(item: dict) -> None:
        nonlocal cancelled, enough_hit
        if cancelled is not None:
            return
        if item.get("status") == "ok":
            hits.append(item)
            if enough and len(hits) >= enough:
                enough_hit = True
        else:
            misses.append(item)
        if on_site is None:
            return
        try:
            on_site(item)
        except Exception as exc:
            if type(exc).__name__ in ("ParserJobCancelled", "CatalogRunCancelled"):
                cancelled = exc
                return
            if debug:
                print(f"    [debug] on_site упав для {item.get('site')}")

    only = frozenset(site_names) if site_names else None
    active = []
    for site in SITES:
        if only is not None and site.name not in only:
            continue
        if _site_is_hung(site.name):
            emit({
                "site": site.name,
                "status": "unavailable",
                "reason": HUNG_SITE_REASON,
            })
            continue
        if _site_is_tripped(site.name):
            emit({
                "site": site.name,
                "status": "unavailable",
                "reason": "магазин відповідає занадто повільно — пропущено в цьому прогоні",
            })
            continue
        # Вже знаємо, що бренду немає — не займаємо слот пулу.
        if cached_brand_presence(site.name, query) is False:
            emit({
                "site": site.name,
                "status": "no_brand",
                "reason": "бренду немає в асортименті магазину",
            })
            continue
        active.append(site)
    active.sort(key=lambda site: PRIORITY_SITES.index(site.name) if site.name in PRIORITY_SITES else len(PRIORITY_SITES))

    cap = max_workers if max_workers is not None else SITE_SEARCH_WORKERS
    pool_size = max(1, len(active))
    if cap is not None:
        try:
            pool_size = max(1, min(pool_size, int(cap)))
        except (TypeError, ValueError):
            pool_size = max(1, len(active))
    pool = SiteSearchExecutor(max_workers=pool_size)
    futs = {
        pool.submit(search_one_site, site, query, debug, our_price, samples): site
        for site in active
    }
    pending = set(futs)
    end = time.monotonic() + limit if limit else None
    running_since: dict = {}
    abandoned = False
    idle_since: float | None = None
    wedged = False
    try:
        while pending:
            now = time.monotonic()
            if end is not None and now >= end:
                break
            if enough_hit:
                # Добираємо лише те, що вже летить; нову чергу не чекаємо.
                still_running = {fut for fut in pending if fut.running()}
                for fut in list(pending - still_running):
                    pending.discard(fut)
                    site = futs[fut]
                    fut.cancel()
                    emit({
                        "site": site.name,
                        "status": "unavailable",
                        "reason": "достатньо збігів",
                    })
                pending = still_running
                if not pending:
                    break
            slice_timeout = min(2.0, SITE_HARD_TIMEOUT)
            if end is not None:
                slice_timeout = min(slice_timeout, max(0.0, end - now))
            done, pending = wait(pending, timeout=slice_timeout, return_when=FIRST_COMPLETED)
            now = time.monotonic()
            hung_now = []
            for fut in list(pending):
                if not fut.running():
                    continue
                started = running_since.get(fut)
                if started is None:
                    running_since[fut] = now
                    continue
                if now - started >= SITE_HARD_TIMEOUT:
                    hung_now.append(fut)
            for fut in hung_now:
                pending.discard(fut)
                abandoned = True
                site = futs[fut]
                _note_hung_site(site.name)
                fut.cancel()
                emit({
                    "site": site.name,
                    "status": "unavailable",
                    "reason": HUNG_SITE_REASON,
                })
            # Потоки, які вже покинули, так і не звільнились — решта черги ніколи не стартує.
            if pending and abandoned and not done and not any(fut.running() for fut in pending):
                if idle_since is None:
                    idle_since = now
                elif now - idle_since >= 5:
                    wedged = True
                    break
            else:
                idle_since = None
            if not done:
                continue
            for fut in done:
                if cancelled is not None:
                    break
                site = futs[fut]
                try:
                    item = fut.result()
                except Exception as e:
                    item = {"site": site.name, "status": "error", "reason": str(e)}
                    _site_strike(site.name, slow=False)
                else:
                    _site_strike(site.name, slow=False)
                emit(item)
            if cancelled is not None:
                break
    finally:
        for fut in list(pending):
            site = futs[fut]
            if wedged:
                reason = HUNG_SITE_REASON
            elif enough_hit:
                reason = "достатньо збігів"
            elif limit:
                reason = f"не відповів за {limit:.0f} с"
            else:
                reason = "не відповів"
            emit({
                "site": site.name,
                "status": "unavailable",
                "reason": reason,
            })
            fut.cancel()
        # не чекаємо «зависли» запити — вони доробляться у фоні й кешуються
        pool.shutdown(wait=False, cancel_futures=True)

    if cancelled is not None:
        raise cancelled

    hits.sort(key=lambda r: r.get("price") or 0)
    misses.sort(key=lambda r: r.get("site") or "")
    summary = market_summary(hits, our_price)
    return {
        "query": query,
        "our_price": our_price,
        "results": hits,
        "misses": misses,
        **summary,
    }


def check_product(query: str, our_price: Optional[float] = None, debug: bool = True):
    print(f"\nШукаю: «{query}»\n" + "-" * 60)
    payload = search_all(query, our_price, debug=debug)
    for miss in payload["misses"]:
        extra = f" — {miss.get('best_title')}" if miss.get("best_title") else ""
        print(f"[{miss['site']}] {miss.get('reason')}{extra}")
    for row in payload["results"]:
        volume = f", {row['volume']}" if row.get("volume") else ""
        print(
            f"[{row['site']}] {row['title']} — {row['price']:.2f} грн "
            f"(схожість {row['match']:.0%}{volume}, {row.get('volume_match')})"
        )
        print(f"    {row['url']}")
        if row.get("image"):
            print(f"    фото: {row['image']}")

    if not payload["results"]:
        print(
            "\nЖодного результату не знайдено. Перевір назву товару або "
            "конфігурацію пошуку для сайтів у SITES."
        )
        return payload

    print("\n" + "=" * 60)
    print("Посилання на товари:")
    for row in payload["results"]:
        print(f"  {row['site']}: {row['url']}")
    print("-" * 60)
    print(f"Середня ціна по ринку: {payload['market_avg']:.2f} грн")
    print(f"Діапазон: {payload['market_min']:.2f} – {payload['market_max']:.2f} грн")
    if payload.get("position"):
        print(f"Наша ціна: {our_price:.2f} грн → {payload['position']}")
    print("=" * 60)
    return payload


def main():
    print(
        "Перевірка ціни товару відносно конкурентів "
        f"({', '.join(site.name.lower() for site in SITES)})"
    )
    query = input("Назва товару (бренд + назва, бажано з обʼємом): ").strip()
    if not query:
        print("Порожня назва — виходжу.")
        sys.exit(0)
    price_raw = input("Наша ціна (грн), Enter щоб пропустити: ").strip()
    our_price = None
    if price_raw:
        try:
            our_price = float(price_raw.replace(",", "."))
        except ValueError:
            print("Не розпізнав ціну, продовжую без неї.")
    debug = "--debug" in sys.argv
    check_product(query, our_price, debug=debug)


if __name__ == "__main__":
    main()
